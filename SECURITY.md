# 安全使用与报告

[返回首页](README.md) · [数据访问范围](PRIVACY.md)

## 使用前

- 先阅读模板和脚本，再合并自己需要的部分。备份已有配置，只使用可信的本地副本。不要以管理员身份运行，也不要向他人提供账号数据目录。
- 规则模板会影响助手的工作方式。模板本身不授予额外的读写、委派、上传、付费或发布权限。需要独立上下文时，只传任务必需的内容。
- 脚本面向受信任的个人环境，使用 Python 标准库和 SQLite 只读连接。它会检查事件文件的解析路径，并跳过符号链接形式的索引库与日志库。不要让不可信的项目、共享账号或外部文件决定 `CODEX_HOME`。
- 既有登录态需要独立核对目标站点、账号、浏览器配置和工作区。遇到不匹配或无法确认时，暂停相关操作。最近使用记录不能证明授权。
- 告警只用于判断何时进一步检查。不要根据临时编号、单次超时或缺少日志直接中断任务或重新提交。

## 报告安全问题

1. 如果仓库已开启 GitHub 私密漏洞报告，请从仓库的 **Security → Advisories → Report a vulnerability** 提交。参见 [GitHub 私密报告设置](https://docs.github.com/en/code-security/security-advisories/working-with-repository-security-advisories/configuring-private-vulnerability-reporting-for-a-repository)。
2. 如果入口不可用且没有已确认的私密联系方式，可在公开 Issue 中仅请求开通私密渠道。不要把安全细节、账号信息、凭据或受影响的数据写入公开讨论。
3. 通过已确认的私密渠道提供受影响的版本、可观察的影响、必要的环境范围和最小合成示例。不要附带真实数据库、会话文件、原始日志、访问令牌或截图。
4. 若疑似泄露了可用凭据，先通过对应服务撤销或轮换，核对提交历史、附件和副本。删除最新版本中的文件可能仍留下历史副本。参见 [GitHub 敏感数据处理指南](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)。

## 维护者发布前

- 在仓库根目录运行 `python3 -I -B -m unittest discover -s tests -v`。测试使用虚构数据，检查匿名输出、无效输入、只读行为和数据缺失时的处理。
- 对实际发布包逐项检查目录、隐藏文件、元数据和源码差异。禁止直接归档整个工作区或用户的数据目录。验证解压后仍能运行测试。
- 核实提交邮箱和权限范围。仓库公开后，检查私密报告入口及通知是否可用。这里列出的是配置建议，不代表已经为任何仓库启用该功能。
