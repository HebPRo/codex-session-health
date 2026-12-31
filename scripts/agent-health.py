#!/usr/bin/env python3
"""本地单次采样。仅读取指定线程及直接子线程的事件和 HTTP 计数。"""
import argparse
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

try:
    HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
except (OSError, RuntimeError, ValueError):
    raise SystemExit("无法确定本地数据目录，请核对 CODEX_HOME。") from None
LIMITS = {"ctx": (60, 80), "mb": (5, 10), "sec": (15, 30)}
EVENT = re.compile(rb'"type"\s*:\s*"(task_started|task_complete|turn_aborted|token_count|compacted)"')


def connect(name):
    path = HOME / name
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)
    except (sqlite3.Error, OSError, ValueError):
        return None


def threads(root):
    db = connect("state_5.sqlite")
    if db is None:
        raise SystemExit("无法只读打开会话索引，请核对 CODEX_HOME 或使用现有状态。")
    try:
        rows = db.execute("""
            SELECT id, rollout_path, archived
            FROM threads WHERE id=? OR id IN
              (SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id=?)
            ORDER BY id != ?, created_at, id
        """, (root, root, root)).fetchall()
    except sqlite3.Error:
        raise SystemExit("会话索引暂不可用或格式已变化。")
    finally:
        db.close()
    if not rows or rows[0][0] != root:
        raise SystemExit("未找到指定线程，请核对 ID。")
    return rows


def history(path, tid):
    state, ctx, peak = "未知", None, None
    try:
        p = Path(path).resolve()
        if HOME not in p.parents or not p.name.endswith(tid + ".jsonl") or not p.is_file():
            return state, ctx, peak
        with p.open("rb") as stream:
            # 仅解析小型 token 事件，分块跳过大行，不解码工具内容或媒体。
            while True:
                line = stream.readline(16384)
                if not line:
                    break
                head = line[:240]
                small = line.endswith(b"\n")
                while line and not line.endswith(b"\n"):
                    line = stream.readline(65536)
                if not line or (b'"event_msg"' not in head and b'"compacted"' not in head):
                    continue
                match = EVENT.search(head)
                if not match:
                    continue
                kind = match[1].decode()
                if kind == "task_started":
                    state = "未结束"
                elif kind in ("task_complete", "turn_aborted"):
                    state = "已完成" if kind == "task_complete" else "已中断"
                elif kind == "compacted":
                    ctx = None
                elif small:
                    try:
                        info = json.loads(line)["payload"]["info"]
                        used = info["last_token_usage"]["input_tokens"]
                        window = info["model_context_window"]
                        if type(used) is int and type(window) is int and used > 0 and window > 0:
                            ctx = 100 * used / window
                            peak = max(peak or 0, ctx)
                    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                        continue
    except (OSError, TypeError, ValueError, RuntimeError):
        return "未知", None, None
    return state, ctx, peak


def network(db, tid):
    """仅取 /responses 的压缩、发送失败与响应头事件，按轮次配对。"""
    if db is None:
        return None
    try:
        rows = db.execute("""
            WITH events AS (
                SELECT ts, ts_nanos, id, target, feedback_log_body AS body
                  FROM logs WHERE thread_id=?
                   AND target IN ('codex_http_client::request','codex_http_client::client')
                   AND instr(feedback_log_body,'api.path="/responses"')>0
                   AND instr(feedback_log_body,'method=POST')>0
            )
            SELECT ts + ts_nanos / 1e9, target,
                   CASE WHEN instr(body,'submission.id=')>0
                        THEN substr(body,instr(body,'submission.id=')+length('submission.id='),37)
                        WHEN instr(body,'turn_id=')>0
                        THEN substr(body,instr(body,'turn_id=')+length('turn_id='),37) END,
                   CASE WHEN instr(body,'post_compression_bytes=')>0
                        THEN CAST(substr(body,instr(body,'post_compression_bytes=')
                                  +length('post_compression_bytes='),18) AS INTEGER) END,
                   instr(body,'Request failed method=POST')>0,
                   CASE WHEN instr(body,' status=')>0
                        THEN substr(body,instr(body,' status=')+8,3) END
              FROM events
             ORDER BY ts,ts_nanos,id
        """, (tid,)).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    requests, pending, errors = [], {}, []
    for stamp, tag, key_text, size, failed, status in rows:
        key = re.match(r'"?([0-9a-fA-F-]+)', key_text or "")
        turn = key[1] if key else ""
        if tag.endswith("::request"):
            if size is not None and size > 0:
                req = dict(start=stamp, mb=size/1e6, sec=None, status="未见响应头")
                requests.append(req)
                pending[turn] = req
        elif failed:
            errors.append(stamp)
            if turn in pending:
                pending[turn]["status"] = "发送失败后未见响应头"
        elif status and status.isdigit():
            req = pending.pop(turn, None)
            if req is not None:
                req.update(sec=stamp-req["start"], end=stamp, status="HTTP " + status)
            if int(status) >= 400:
                errors.append(stamp)
    return requests, errors


def fmt(value, unit="", digits=1):
    return "?" if value is None else f"{value:.{digits}f}{unit}"


def level(key, value):
    return sum(value >= threshold for threshold in LIMITS[key]) if value is not None else 0


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效。请检查线程 UUID 或运行 --help 查看用法。\n")


def main():
    parser = PrivateParser(prog="agent-health.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--thread", default=os.getenv("CODEX_THREAD_ID"), help="默认当前 CODEX_THREAD_ID")
    parser.add_argument("--all", action="store_true", help="同时列出已结束子任务及保留样本峰值")
    args = parser.parse_args()
    try:
        root = str(uuid.UUID(args.thread or ""))
    except ValueError:
        parser.error("请用 --thread 指定有效的线程 UUID。")
    agents = threads(root)
    db = connect("logs_2.sqlite")
    now = time.time()
    skipped = 0
    actions = set()
    error_times = []
    print("最近样本｜上下文 · 压缩后请求体 · 响应头等待(含重试) · 近5分钟错误事件｜? 表示未知")
    for index, (tid, path, archived) in enumerate(agents):
        if archived and tid != root and not args.all:
            skipped += 1
            continue
        state, ctx, peak = history(path, tid)
        if archived:
            state = "已归档"
        ended = state in ("已完成", "已中断", "已归档")
        if ended and tid != root and not args.all:
            skipped += 1
            continue
        label = "主会话" if tid == root else f"Agent-{index:02d}"
        data = network(db, tid)
        requests, errors = data or ([], [])
        recent = [s for s in errors if 0 <= now-s <= 300]
        req = requests[-1] if requests else {}
        mb, sec, start = req.get("mb"), req.get("sec"), req.get("start")
        previous = next((r for r in reversed(requests) if r["sec"] is not None), None)
        note = req.get("status", "")
        if sec is None and previous:
            note += "，上次已返回 " + fmt(previous["sec"], "s")
        fresh = start is not None and 0 <= now-start <= 300
        stamp = "近5分钟" if fresh else "较早" if start and start < now else "时间未知"
        values = f"{fmt(ctx,'%')} · {fmt(mb,'MB',2)} · {fmt(sec,'s')} · {len(recent) if data else '?'}"
        badge = "历史" if ended else "待核实"
        if not ended and state == "未结束":
            delay = previous["sec"] if previous and 0 <= now-previous["end"] <= 300 else None
            gap = None
            if start and sec is None and now >= start:
                if fresh:
                    gap = now - start
                    note += f"，距压缩 {int(gap)}s"
                else:
                    note += "，核实是否仍在途"
            levels = [level("ctx", ctx), level("mb", mb) if fresh else 0,
                      max(level("sec", delay), level("sec", gap))]
            if levels[0] or levels[1]:
                actions.add("精简输出、缩批，复用前评估剩余量和交接成本")
            if levels[2] or recent:
                actions.add("查传输、重试和服务进度")
            if recent:
                error_times.append(recent)
            severity = max(*levels, int(bool(recent)))
            if severity:
                badge = ("", "预警", "重点诊断")[severity]
            elif fresh and ctx is not None and sec is not None:
                badge = "未超阈值"
        print(f"{label} {state} {badge}｜{values}｜{stamp} {note}")
        if args.all:
            top = max((r["mb"] for r in requests), default=None)
            slow = max((r["sec"] for r in requests if r["sec"] is not None), default=None)
            print(f"  峰值 {fmt(peak,'%')} · {fmt(top,'MB',2)} · {fmt(slow,'s')}  HTTP样本 {len(requests) if data else '?'}")
    if db:
        db.close()
    if skipped:
        print(f"已略过 {skipped} 个结束的子任务。--all 可查历史峰值。")
    if any(abs(x-y) <= 60 for i,a in enumerate(error_times) for b in error_times[:i] for x in a for y in b):
        actions.add("多路同期出错，先查共享链路或服务，暂缓增并发")
    if actions:
        print("建议先" + "，".join(sorted(actions)) + "。勿仅凭阈值中断。")


if __name__ == "__main__":
    main()
