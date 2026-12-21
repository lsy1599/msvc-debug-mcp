"""cdbkit - 把 cdb 的调用从 shell 字符串搬到 Python 的 argv 列表。

模块：
  core     找 cdb、拼参数、一次性运行、持久会话
  debug    不依赖 TTY 的结构化会话 API
  inspect  对象树展开
  probe    JSON 任务文件 → 一次启动采集多组值
  report   报告与解析
  cli      命令行入口（由 scripts/cdbg.py 调用）
"""

__all__ = ["core", "debug", "inspect", "probe", "report", "cli"]
