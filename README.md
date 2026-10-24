# msvc-cdb-debug

用 cdb 调试 MSVC 构建的 Windows exe/dll，不需要 Visual Studio。

主文档是 [SKILL.md](SKILL.md)：断点、单步、看变量与容器、调用栈、崩溃取证、抓 dump、出报告。

## 目录

| 路径 | 作用 |
|---|---|
| `SKILL.md` | 全部用法与坑（给人和 AI 看的同一份） |
| `scripts/cdbg.py` | 命令行入口 |
| `scripts/cdbkit/` | `core`（会话/进程）、`cli`（子命令）、`probe`（JSON 任务）、`report`（报告与解析） |
| `tests/` | 88 项边界测试，见 [tests/README.md](tests/README.md) |
| `cdb-x64/` | 本地放的调试器，**不入库**（约 300 MB） |

## 依赖

- Python 3.8+
- `cdb.exe`：放进 `cdb-x64\cdb.exe`，或用 `--cdb <路径>`，或放在 PATH 上。
  来源：Windows SDK 的 Debugging Tools for Windows / WinDbg。
- 目标程序要有同一次构建的 `.pdb`。

`cdb-x64/` 是分发时打的包；从仓库 clone 后需要自己补上（或用 PATH 上的 cdb）。
`python scripts\cdbg.py version` 会显示实际在用哪一个。

## 跑

```bat
python scripts\cdbg.py run app.exe --bp app!main --cmd g --cmd "dv /t /v"
python scripts\cdbg.py report app.exe --bp app!main --watch "count"
python tests\run_tests.py
```
