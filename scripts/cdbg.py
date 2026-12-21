#!/usr/bin/env python3
"""cdbg - cdb 的 Python 封装入口。

子命令：
  run / session / probe / crash / report / step / attach / dump / replay /
  hang / symbols / version / selftest / cdb

也兼容旧写法：
  python scripts/cdbg.py <exe> [--sym 目录] [--no-quit] [--cdb 路径] [程序参数...] -- "<命令>" ["<命令>"...]
  python scripts/cdbg.py -p <pid> [--sym 目录] [--no-quit] [--cdb 路径] -- "<命令>" ["<命令>"...]
  python scripts/cdbg.py <exe> -cf <脚本.cdb> [程序参数...]

用法示例：
  python scripts/cdbg.py run app.exe --bp "app!main" --on-hit "dv /t /v; gc"
  python scripts/cdbg.py session app.exe
  python scripts/cdbg.py probe probes.json --out result.json
  python scripts/cdbg.py attach 1234 --cmd "~*k 8" --cmd qd
  python scripts/cdbg.py dump --pid 1234 --out C:\\temp\\hang.dmp
  python scripts/cdbg.py replay C:\\temp\\hang.dmp --cmd "kn 20"
  python scripts/cdbg.py hang 1234 --json
  python scripts/cdbg.py symbols app.exe --symchk
  python scripts/cdbg.py cdb -z C:\\temp\\x.dmp -c "kn; q"
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream.isatty():
            # 控制台（常见 cp936）：交给系统编码，只把画不出的字符替换掉
            _stream.reconfigure(errors="replace")
        else:
            # 管道/重定向：统一 UTF-8，避免调用方按别的编码解码
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from cdbkit.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
