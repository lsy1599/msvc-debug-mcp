---
name: msvc-cdb-debug
description: 用 cdb 调试 MSVC 构建的 Windows exe/dll，无需 Visual Studio。下断点、看局部变量与容器、走调用栈、分析崩溃 dump、处理卡死 hang、附加 PID。适用于任何带 PDB 的 MSVC 二进制。Use when debugging a Windows MSVC C++ EXE/DLL without Visual Studio, or when the user mentions cdb, WinDbg, PDB, crash dump, hang, or attaching to a PID.
---

# 用 cdb 调试 MSVC C++（不装 IDE）

`cdb` 是 Windows SDK / WinDbg 附带的命令行调试器。先进入本 skill 根目录（`SKILL.md` 所在目录），再执行下面的命令。若当前目录是用户工程，把 `scripts/cdbg.py` 换成 skill 根下的绝对路径。

命令表、容器读法、异常码、编译器矩阵见 [reference.md](reference.md)。

## 你需要什么

- 带调试信息的 `.exe` / `.dll`（`/Zi` + `/DEBUG`），以及同一次构建的 `.pdb`。
- 或者一个正在运行的 PID。
- Python 3.8+。
- 本 skill 自带 `cdb-x64/cdb.exe` 和 `cdb-x86/cdb.exe`，默认按目标架构自动选。`python scripts/cdbg.py version` 会列出实际路径。Windows Kits / PATH 上的 cdb 只是兜底。
- 日常调试不写临时文件。`selftest` 和 `--sym-server` 会用 `%TEMP%`。

符号加载不上：`--sym <PDB 目录>`。源码路径变过：`--source-path <源码根>`。

## 先做哪一步

```bat
python scripts/cdbg.py version
```

| 症状 | 命令 |
|---|---|
| 崩溃 | `python scripts/cdbg.py crash app.exe` |
| 卡死 / 无响应 | `python scripts/cdbg.py hang <pid>` |
| 看某函数的变量 | `python scripts/cdbg.py report app.exe --bp app!func --watch count` |
| 附加还在跑的进程 | `python scripts/cdbg.py attach <pid>` 或 `attach --name app.exe` |
| 一次启动采多组值 | `python scripts/cdbg.py probe probes.json` |
| 边跑边加断点 | `python scripts/cdbg.py session app.exe` |

## 架构

| 目标 | 调试器 |
|---|---|
| 64 位 exe / 进程 / dump | `cdb-x64` |
| 32 位 exe / 进程 / dump | `cdb-x86` |
| ARM64 | 直接报不支持，退出码 2 |
| 显式 `--cdb` | 用你指定的那个；32 位 cdb 碰 64 位目标会报错 |

`CDBG_CDB` 只改默认 x64 路径。32 位目标仍会改选 `cdb-x86`。要强制某份 cdb，用 `--cdb`。

找不到 `cdb-x86` 时会退回 x64 cdb 的 WOW64 模式。细节见 [reference.md](reference.md)。

## 命令怎么发

所有调用走 `scripts/cdbg.py`，参数以 argv 交给 cdb。

```bat
python scripts/cdbg.py run app.exe --bp app!main --cmd g --cmd "dv /t /v" --cmd kn
```

`--cmd` 按给出顺序立刻执行。查看类命令必须放在 `--cmd g` **后面**，否则程序还没跑就去看变量。断点命中后再查看，用 `--on-hit`：

```bat
python scripts/cdbg.py run app.exe --bp app!LoadConfig --on-hit "?? cfg.count; gc" --cmd g
```

- `q` 杀掉目标；`qd` 分离、让目标继续跑。
- `--script 脚本.cdb` 与 `--bp/--cmd/--on-hit` 互斥。
- 下文的 `bp` / `dv` / `kn` 是 **cdb 内部命令**，放进 `--cmd` / `--on-hit`，或在 `session` 里敲。
- `--app` 传以 `-` 开头的参数写成 `--app=-x`。
- 目标若在读 stdin，会和调试器抢命令流；改用 `run`/`probe`。

`run` / `session` / `probe` / `crash` / `report` / `step` 会自动 `.reload /f <exe>`。DLL 的源码行断点再加 `--reload demo.dll`。

## 必踩的坑

### 源码行断点必须先加载符号

`` bp `file.cpp:12` `` 只能解析**符号已经加载**的模块。自带 x64 cdb 在符号未加载时把断点记成 deferred，然后不再重试。模块名必须带扩展名：`.reload /f app.exe`。

### 条件断点

`bp` 后面引号里的是命中后执行的命令，不是条件：

```bat
python scripts/cdbg.py run app.exe --bp app!work --on-hit ".if (poi(app!counter)>=100) {} .else {gc}" --cmd g
```

表达式里符号是地址，取值要 `poi()`。走封装时用 `--on-hit`，不要把条件塞进 `--bp`。

### 表达式

- `??` 用 C++ 求值器，**不能调用成员函数**。
- `?` 和 `r $tN = ...` 用 MASM；C++ 表达式包进 `@@(...)`。
- 一个失败的 `??` 会吞掉 `-c` 里后面的命令。

## 常用路径

**崩溃**

```bat
python scripts/cdbg.py crash app.exe
python scripts/cdbg.py crash app.exe --dump C:\temp\crash.dmp
python scripts/cdbg.py replay C:\temp\crash.dmp --cmd .ecxr --cmd "kn 20"
```

第一次机会异常加 `--first-chance`；C++ `throw` 加 `--sxe eh`。

**报告 / 单步**

```bat
python scripts/cdbg.py report app.exe --bp app!func --watch "count" --format text
python scripts/cdbg.py report app.exe --bp app!work --frame 2
python scripts/cdbg.py step app.exe --bp app!func --steps 10 --watch count
```

`report --dump` / `replay` 按 dump 架构标签自动选调试器。

**卡死**

```bat
python scripts/cdbg.py hang <pid> --json
python scripts/cdbg.py attach <pid>
```

进去后 `~*k` 看所有线程栈，`!runaway` 看谁在烧 CPU。

**符号**

```bat
python scripts/cdbg.py symbols app.exe --symchk
```

**日志**

`run` / `session` 用 `--log dbg.log`。会话过程用 `--record`。

## 工具 `scripts/cdbg.py`

| 子命令 | 用途 |
|---|---|
| `run <exe>` | 启动并执行 `--bp` / `--on-hit` / `--cmd` |
| `session <exe>` | 持久会话；支持 `--record` / `--script` / `--interrupt-on-timeout` |
| `probe <job.json>` | 一次启动，多个断点、多组值，输出 JSON |
| `crash <exe>` | `g` + `.exr -1` + `kn` + `dv` |
| `report <exe\|--dump>` | 栈、Watch、局部变量、线程、模块 |
| `step <exe> --bp …` | 单步跟踪 |
| `attach <pid>` | 附加；`--name` 按进程名 |
| `dump` / `replay` | 抓 dump / 回看 |
| `hang <pid>` | 卡死快照 |
| `symbols <exe> --symchk` | 符号体检 |
| `version` / `selftest` / `cdb` | 版本、自检、原样透传 |

默认 `-hd`（不用调试堆）。查堆越界再加 `--debug-heap`。多数子命令有 `--timeout`；`version` / `selftest` / `cdb` 没有。

### probe 任务文件

```json
{
  "exe": "C:/proj/bin/app.exe",
  "sym": ["C:/proj/bin"],
  "timeout_s": 60,
  "stops": [
    { "bp": "app!LoadConfig", "exprs": ["this", "@$tid"], "cmds": ["kn 3"], "hits": 1, "continue": false }
  ]
}
```

`hits` 收几次；`continue` 为 true 时收完继续跑。源码行断点默认会 reload exe；DLL 写 `"reload": ["demo.dll"]`。

## 限制

- 一次一个进程。批量 `run` 每次重启目标；边跑边加探针用 `session`。
- MinGW / clang 的 DWARF 二进制用 gdb / lldb。
- ARM64 不支持。
- `attach` 受保护进程需要管理员权限。
- 需要系统符号的 `!cs` / `!analyze` / `!heap` 在离线环境会挂起，见 [reference.md](reference.md)。
