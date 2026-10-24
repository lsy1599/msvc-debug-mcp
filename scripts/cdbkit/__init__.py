"""cdbkit - 把 cdb 的调用从 shell 字符串搬到 Python 的 argv 列表。

模块：
  core   找 cdb、拼参数、一次性运行、持久会话
  probe  JSON 任务文件 → 一次启动采集多组值
  cli    命令行入口（由 scripts/cdbg.py 调用）
"""

__all__ = ["core", "probe", "cli"]
