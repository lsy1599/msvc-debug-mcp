# msvc-cdb-debug

用 cdb 调试 MSVC 构建的 Windows exe/dll，不需要 Visual Studio。

Agent 先读 [SKILL.md](SKILL.md)。命令表、容器、异常码和边界见 [reference.md](reference.md)。

## 目录

| 路径 | 作用 |
|---|---|
| `SKILL.md` | Agent 工作流：何时用、先跑哪条、必踩的坑 |
| `reference.md` | 命令表、排障、容器、dump、边界 |
| `scripts/cdbg.py` | 命令行入口 |
| `scripts/cdbkit/` | `core`（会话/进程）、`cli`（子命令）、`probe`（JSON 任务）、`report`（报告与解析） |
| `tests/` | 回归测试，见 [tests/README.md](tests/README.md) |
| `cdb-x64/` | 64 位调试器，**不入库**（本机约 140 MB，不含符号缓存） |
| `cdb-x86/` | 32 位调试器，**不入库**（本机约 56 MB，不含符号缓存） |

## 依赖

- Python 3.8+
- `cdb.exe`：放进 `cdb-x64\cdb.exe` 与 `cdb-x86\cdb.exe`，或用 `--cdb <路径>`，或放在 PATH 上。
  来源：Windows SDK 的 Debugging Tools for Windows / WinDbg。
- 目标程序要有同一次构建的 `.pdb`。

从仓库 clone 后需要自己补上这两份调试器（或用 PATH 上的 cdb）。
`python scripts/cdbg.py version` 会显示实际在用哪一个。

## 跑

```bat
python scripts/cdbg.py version
python scripts/cdbg.py run app.exe --bp app!main --cmd g --cmd "dv /t /v"
python scripts/cdbg.py report app.exe --bp app!main --watch "count"
python tests/run_tests.py
```
