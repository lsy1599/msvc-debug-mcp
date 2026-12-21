# msvc-cdb-debug

用 cdb 调试 MSVC 构建的 Windows exe/dll，不需要 Visual Studio。

Agent 先读 [SKILL.md](SKILL.md)。有 MCP 时走常驻会话；没有 MCP 时用 CLI。命令表、容器、异常码和边界见 [reference.md](reference.md)。

## 目录

| 路径 | 作用 |
|---|---|
| `SKILL.md` | Agent 工作流：MCP 优先，CLI 作后备 |
| `reference.md` | 命令表、排障、容器、dump、边界 |
| `scripts/cdb_mcp.py` | MCP server（stdio JSON-RPC） |
| `scripts/cdbg.py` | 命令行入口 |
| `scripts/cdbkit/` | `core`（会话/进程）、`debug`（结构化会话）、`inspect`（对象树）、`cli`、`probe`、`report` |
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

## MCP

stdio 主路径是换行分隔的 JSON-RPC。仍接受 Content-Length 帧。一次只持有一个调试会话。注册后需要重载 MCP 或新开对话，当前会话不会自动出现新工具。

下面的 `<skill根目录>` 换成这份仓库在本机的实际路径，不要写死某个用户名或固定安装位置。

Grok Build TUI 写 `~/.grok/config.toml`：

```toml
[mcp_servers.msvc-cdb-debug]
command = "python"
args = ["<skill根目录>/scripts/cdb_mcp.py"]
```

Agents 窗口 / Cursor 兼容配置写 `~/.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "msvc-cdb-debug": {
      "type": "stdio",
      "command": "python",
      "args": ["<skill根目录>/scripts/cdb_mcp.py"]
    }
  }
}
```

zcode 写 `~/.zcode/cli/config.json` 的 `mcp.servers.msvc-cdb-debug`，`args` 同样指向 `<skill根目录>/scripts/cdb_mcp.py`。

## 跑

```bat
python scripts/cdbg.py version
python scripts/cdbg.py run app.exe --bp app!main --cmd g --cmd "dv /t /v"
python scripts/cdbg.py report app.exe --bp app!main --watch "count"
python scripts/cdb_mcp.py
python tests/run_tests.py
```
