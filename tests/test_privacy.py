"""仅在临时目录生成合成数据。运行 python3 -m unittest discover -s tests"""
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "agent-health.py"

# 钩子只在被测子进程生效，检查常见写入和外联途径。
RUNNER = """
import os, runpy, sys

def audit(event, args):
    if event.startswith(("socket.", "subprocess.")) or event == "os.system":
        raise SystemExit("audit-failed")
    if event == "sqlite3.connect" and "mode=ro" not in str(args[0]):
        raise SystemExit("audit-failed")
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise SystemExit("audit-failed")

sys.addaudithook(audit)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.ids = [str(uuid.uuid4()) for _ in range(5)]
        self.root = self.ids[0]

    def invoke(self, *args, success=True):
        env = {"HOME": str(self.home), "CODEX_HOME": str(self.home), "CODEX_THREAD_ID": self.root}
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", RUNNER, str(SCRIPT), *args],
            cwd=self.home, env=env, capture_output=True, encoding="utf-8", timeout=10,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, success, output)
        for marker in ("audit-failed", "Traceback", "Private", str(self.home), str(SCRIPT),
                       ".jsonl", ".sqlite", *self.ids, *(tid[-8:] for tid in self.ids)):
            self.assertNotIn(marker, output)
        self.assertNotRegex(output, r"\d{2}:\d{2}|\d{2}-\d{2}|\d{10,}")
        return output

    def seed(self):
        states = ["task_started", "task_started", "task_complete", "turn_aborted", "task_started"]
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads(id, rollout_path, agent_path, archived, created_at)")
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)")
            for i, (tid, state) in enumerate(zip(self.ids, states)):
                path = self.home / f"rollout-{tid}.jsonl"
                events = [
                    {"type": "event_msg", "payload": {"type": state}},
                    {"type": "event_msg", "payload": {"type": "user_message", "message": "PrivateChat"}},
                    {"type": "event_msg", "payload": {"type": "token_count", "info": {
                        "last_token_usage": {"input_tokens": 823}, "model_context_window": 1000}}},
                ]
                path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
                agent = "/PrivateTeam/PrivateName" if i == 1 else None
                db.execute("INSERT INTO threads VALUES (?,?,?,?,?)", (tid, str(path), agent, i == 4, i))
                if i:
                    db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (self.root, tid))
            db.commit()
        with closing(sqlite3.connect(self.home / "logs_2.sqlite")) as db:
            db.execute("CREATE TABLE logs(id, thread_id, ts, ts_nanos, target, feedback_log_body)")
            start = int(time.time()) - 40
            prefix = 'PrivateHTTP api.path="/responses" method=POST '
            db.executemany("INSERT INTO logs VALUES (?,?,?,?,?,?)", [
                (1, self.root, start, 0, "codex_http_client::request", prefix + "post_compression_bytes=12345678"),
                (2, self.root, start + 31, 200000000, "codex_http_client::client", prefix + "status=200"),
            ])
            db.commit()

    def test_anonymous_reports(self):
        self.seed()
        before = {p: p.read_bytes() for p in self.home.iterdir()}
        for args, count in [((), 1), (("--all",), 4)]:
            with self.subTest(args=args):
                report = self.invoke(*args)
                self.assertEqual(re.findall(r"Agent-\d+", report),
                                 [f"Agent-{i:02d}" for i in range(1, count + 1)])
                for value in ("主会话", "重点诊断", "82.3%", "12.35MB", "31.2s"):
                    self.assertIn(value, report)
                for status in ("已完成", "已中断", "已归档"):
                    self.assertEqual(status in report, bool(args))
                self.assertEqual(before, {p: p.read_bytes() for p in self.home.iterdir()})

    def test_invalid_or_missing_thread(self):
        self.seed()
        for value in ("PrivateInput", self.root + "PrivateInput", str(uuid.uuid4())):
            with self.subTest(value=value):
                self.assertNotIn(value, self.invoke("--thread", value, success=False))
        self.invoke("--PrivateOption", success=False)

    def test_unavailable_data_does_not_expose_paths(self):
        self.seed()
        # 文件路径仍带正确线程后缀，但指向允许目录以外。
        with tempfile.TemporaryDirectory() as outside:
            path = self.home / f"rollout-{self.root}.jsonl"
            target = Path(outside) / path.name
            target.write_bytes(path.read_bytes())
            with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db:
                db.execute("UPDATE threads SET rollout_path=? WHERE id=?", (str(target), self.root))
                db.commit()
            (self.home / "logs_2.sqlite").unlink()
            report = self.invoke()
            self.assertIn("主会话 未知 待核实｜? · ? · ? · ?", report)
            self.assertNotIn(outside, report)
            self.assertFalse((self.home / "logs_2.sqlite").exists())

    def test_retries_and_pending_request(self):
        self.seed()
        start = int(time.time()) - 38
        prefix = 'PrivateHTTP api.path="/responses" method=POST '
        with closing(sqlite3.connect(self.home / "logs_2.sqlite")) as db:
            for i, key in enumerate(("submission.id", "turn_id"), 1):
                marker = prefix + f'{key}="{self.ids[i]}" '
                for delay, tag, suffix in [
                    (0, "request", "post_compression_bytes=6000000"),
                    (1, "client", "Request failed method=POST"),
                    (21, "client", "status=200"),
                    (30, "request", "post_compression_bytes=7000000"),
                ]:
                    db.execute("INSERT INTO logs VALUES (?,?,?,?,?,?)", (
                        i * 100 + delay, self.ids[i], start + delay, 0,
                        "codex_http_client::" + tag, marker + suffix))
            db.commit()
        report = self.invoke("--all")
        self.assertEqual(report.count("7.00MB · ? · 1"), 2)
        self.assertEqual(report.count("上次已返回 21.0s"), 2)

    def test_missing_database_is_not_created(self):
        self.invoke(success=False)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
