# cdb 参考

主流程见 [SKILL.md](SKILL.md)。这里是命令表、排障和边界。有 MCP 时优先用结构化工具；下面的 cdb 命令是 CLI 和 `debug_raw` 逃生口。

## MCP 工具

| 工具 | 作用 |
|---|---|
| `debug_launch` / `debug_attach` / `debug_open_dump` / `debug_close` | 开会话 / 结束会话 |
| `debug_status` / `debug_modules` / `debug_reload` | 现场与符号 |
| `debug_break` / `debug_breakpoints` / `debug_clear` | 断点 |
| `debug_continue` / `debug_wait` / `debug_step` / `debug_interrupt` | 运行控制。GUI 用 `wait=false` 再 `debug_wait` |
| `debug_snapshot` | 一次取状态、栈、局部变量 |
| `debug_stack` / `debug_threads` / `debug_locals` | 栈、线程、局部变量 |
| `debug_eval` / `debug_inspect` / `debug_memory` | 求值、对象树、内存 |
| `debug_raw` | 只读查看类命令的窄逃生口 |

`debug_inspect` 用 `depth` / `max_items` / `offset` 控制展开。节点 `kind=cycle` 表示指针成环；`truncated=true` 表示还有未展开的下层或元素。

算法中间值按 print 探针用：同一会话里反复 `debug_break` → `debug_continue` → `debug_eval` / `debug_inspect`。不要为每个新变量重新 `debug_launch`。

GUI 或事件循环里 `debug_continue` 超时会打断目标。`reason=interrupt`，当前线程会从 `DbgBreakPoint` 注入线程切回目标线程。`debug_threads` 带 `index` / `current` / `event`。

## 编译器、架构和 PDB

### 为什么 32 位目标要用 32 位 cdb

x64 cdb 能调 32 位目标（WOW64），但有四个代价：

| 现象 | x64 cdb（WOW64） | cdb-x86 |
|---|---|---|
| `--ba` 数据断点 | 停在 `wow64cpu`，看不到写点 | 准确停在写它的源码行 |
| dump 架构标签 | 标成 AMD64（`arch=9`） | 标成 x86（`arch=0`） |
| 模块视图 | 混入 64 位模块 | 只有 32 位模块 |
| 第一次 `g` | 先撞 `WOW64 breakpoint 0x4000001f` | 没有这个断点 |

只有显式 `--cdb <cdb-x64>` 才会进 WOW64；工具会自动 `sxd 4000001f`。

| | 版本 | 说明 |
|---|---|---|
| `cdb-x64` | 10.0.29661.1004 | WinDbg 商店包；natvis 15 个 |
| `cdb-x86` | 10.0.17763.132 | Windows SDK；natvis 11 个，引擎较旧 |

两者都读 PDB 7.0。v141 / v142 / v143 编的 32 位目标已验证。VS2026（14.5x）未实测；符号失败时用 `--cdb` 指向新 SDK 的 `cdb.exe`。

PDB 变体：`/Zi`、`/Z7`、`/DEBUG:FASTLINK` 都能读。FASTLINK 换机器后中间文件缺失会退化。只给 exe 不给 PDB：能跑、能看导出符号，没有行号和局部变量。

dump 的架构标签跟抓 dump 的调试器走。x64 cdb 抓的 32 位 dump 标成 AMD64，回放时工具会按标签选 `cdb-x64`。

## cdb 内部命令

全部作为 `--cmd` / `--on-hit` 传给 `scripts/cdbg.py`，或在 `session` 里直接敲。

| 动作 | 命令 |
|---|---|
| 断点：函数 / 源码行 / 条件 | `bp app!func` / `` bp `file.cpp:12` `` / `bp app!func ".if (poi(x)>=5) {} .else {gc}"` |
| 一次性断点 | `bp /1 app!func` |
| 重载函数 | `bm app!Class::Method` |
| 模块还没加载 | `bu app!func`，或 `sxe ld:app.dll; g` 之后再 `bp` |
| 断点管理 | `bl` / `bc 2` / `bd 2` / `be 2` |
| 数据断点 | `ba r1 @addr` / `ba w4 @addr` / `ba e1 @addr` |
| 谁改了这个值 | `r $t9=@@(&var); ba w8 @$t9+0x30; g; kn` |
| 统计调用次数 | `r $t0=0` + `bp app!func "r $t0=@$t0+1; gc"`，之后 `? @$t0` |
| 运行 / 单步 | `g` / `p` / `t` / `gu` |
| 异常配置 | `sx`；`sxe av`；`sxd av`；`sxn`；`sxi av` |
| 异常后放行 | `gn` / `gh` |
| 局部变量 | `dv /t /v` |
| 展开结构体 / 容器 | `dx var`、`dx -r2 var` |
| 类型布局 | `dt module!Type @@(&var)` |
| C++ 表达式 | `?? result`（不能调用成员函数） |
| 格式化打印 | `.printf "n=%d\n", @@(n)` |
| 读字符串 / 内存 | `da` / `du` / `db` / `dd` / `dq` |
| 搜内存 | `s -a <起始> L?<长度> "text"`；`L?0` 是零长度 |
| 调用栈 | `kn`（`.frame 2` 切帧）/ `kb` / `kv` / `kp` |
| 线程 | `~` / `~*k` / `~3s` / `~*f` / `~*u` |
| 看源码 | `lsf <绝对路径>\file.cpp; ls 25,8` |
| 最后一次异常 | `.exr -1`；dump 里用 `.ecxr` |
| 崩溃分析 | `!analyze -v`（慢，要系统符号） |
| 模块 / 符号 | `lm`、`x module!pattern`、`.reload /f <模块>`、`!sym noisy` |
| 退出 | `q` 杀 / `qd` 分离 |

给断点挂命令串时，PowerShell 5.1 / cmd 里内层双引号要写成 `\"`。走 `--on-hit` 时脚本会加引号，不用自己写。

### DLL

| 场景 | 做法 |
|---|---|
| 符号断点 | DLL 还没加载也能下 |
| DLL 源码行断点 | `--reload demo.dll` |
| 从 EXE 步入 DLL | `t` 或 `step --mode into` |
| DLL 没有 PDB | 栈里是 `demo!NearestExport+0x…` |

`run` / `session` / `probe` / `step` / `crash` / `report` 会自动 `.reload /f <exe>`。`attach` 时模块名未知，需要自己 `.reload /f`。

## 符号没加载 / PDB 对不上

```
lm
.reload /f app.exe
!sym noisy
```

| `lm` 末尾 | 含义 | 怎么办 |
|---|---|---|
| `(deferred)` | 符号还没加载 | `.reload /f <模块>`（带扩展名） |
| `(private pdb symbols)` | 正常 | 不用管 |
| `(no symbols)` | PDB 不在路径里，或 GUID/age 不匹配 | PDB 放到 exe 旁边，或 `--sym` |

- `<unavailable>` / `value optimized away`：优化构建，换 Debug 或 `/Od`。
- 行号对不上：没重编，或源码路径变了，用 `--source-path`。
- 栈里只有系统 DLL：你的模块符号没加载。

## 卡死 / 死循环 / 死锁

```
python scripts/cdbg.py attach <pid>
~*k
!runaway
~3s
kb
.frame 2
dv /t /v
```

`hang <pid>` 内部就是 `~*k` + `!runaway` + `qd`。

死锁：`!cs -l`、`!critsec <地址>`，依赖 ntdll 等系统 PDB。

死循环：嫌疑函数上 `bp` 反复 `g`；或 `r $t0=0` + `bp app!func "r $t0=@$t0+1; gc"`。谁改了变量：`ba w4 @addr`。

`~*k` 里出现 `NtWaitForSingleObject` / `NtDelayExecution` 是在等锁或等事件，不是空转。

竞态：`~*f` 冻结所有线程，`~3u` 解冻，`bp app!func ".if (@$tid != 0x1a2b) {gc}"` 只停某个线程。

## 扩展命令与系统符号

| 命令 | 依赖 | 用途 |
|---|---|---|
| `!runaway` | 无 | 每线程 CPU 时间 |
| `!cs` / `!critsec` | 系统 PDB | 临界区与持有者 |
| `!heap` | 系统 PDB | 堆损坏 |
| `!analyze -v` | 系统 PDB + 时间 | dump 归纳，不要对活进程随手用 |

```bat
set _NT_SYMBOL_PATH=srv*C:\symbols*https://msdl.microsoft.com/download/symbols
```

工具默认不访问网络。需要时用 `--sym-server`。没缓存又没网时只用 `!runaway` + `~*k`。

## 表达式与容器

- 引用参数在 `dv` 里显示成指针，用 `->`。
- 函数第一条指令处参数可能还没落栈（`0xcccccccc`），断在函数内部某一行。

没有 natvis 时：对象地址 → begin/end 指针 → 个数 = `end - begin`。

### STL：`dx` 直接展开

```
dx -r2 items
dx -r3 graph
dx tags
dx trip
dx -r2 up
```

### Qt：没有 natvis，用 `d->` 手读

```
?? entities.d->end - entities.d->begin
?? entities.d->array[0]
dx -r1 *(GraphicsEntity*)entities.d->array[0]
```

`QString` 用 `du`（UTF-16）。

## 崩溃与 C++ 异常

`crash` 内部是 `g` → `.exr -1` → `kn 20` → `dv /t`。读到 `0x28` 通常是空指针 + 字段偏移。

```
sx
sxe eh
sxe 0xE06D7363
```

Qt 的 `qFatal` / `Q_ASSERT` 走 `abort()`，表现为 `0xC0000409`。

| 码 | 含义 |
|---|---|
| `0xC0000005` | 访问违例 |
| `0xC0000409` | fastfail / abort |
| `0xE06D7363` | MSVC C++ 异常 |
| `0xC00000FD` | 栈溢出 |
| `0xC0000135` | 缺 DLL |
| `0x80000003` | 断点指令 |

## 转储

调试中：`.dump /ma C:\temp\crash.dmp`。

```bat
python scripts/cdbg.py dump --pid <pid> --out C:\temp\hang.dmp
python scripts/cdbg.py dump --pid <pid> --out C:\temp\hang.dmp --kind mini
```

程序自己崩、接不上调试器时，可用 Windows LocalDumps（要管理员，本 skill 不改注册表）：

```
reg add "HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps" /v DumpFolder /t REG_EXPAND_SZ /d C:\dumps /f
reg add "HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps" /v DumpType /t REG_DWORD /d 2 /f
```

`/ma` 带全部内存；`/m` 只留栈和少量内存。

## 报告与单步

`report` 默认：栈 12 帧、局部变量、Watch、异常、5 个线程、10 个模块。`--full` 放开。`--frame N` / `--thread N` 看调用者或其它线程。`--ba "w4 app!counter"` 看谁改了内存。`--source N` 附源码。`--bp-pass N` 跳过前 N 次命中。`--cmd` 在收集之后执行，输出附在报告里。

Watch 里的 STL 容器会按 natvis 展开，默认 3 层 / 24 行；`--full` 为 5 层 / 200 行。Qt 容器不展开，用 `--watch "entities.d->end - entities.d->begin"`。

`step`：`--mode over|into|out` 对应 `p` / `t` / `gu`。内部会发 `l+t` 切到源码级单步。`session` 里手动单步前先敲 `l+t`。

## 调试堆

cdb 默认给新启动的进程开调试堆，分配变慢。本工具默认 `-hd`。实测 Qt 程序：不带调试器 0.6–0.8 s，`-hd` 约 2.2 s，开调试堆约 7.7 s。`-hd` 不影响已 `attach` 的进程。

## 已知边界

| 边界 | 行为 |
|---|---|
| 栈极深 | 默认走 1000 帧统计总数，`--full` 走 2000 |
| 容器元素极多 | 默认 24 行，`--full` 200 行 |
| 路径 > 260 字符 | 工具报「路径过长」，用 `subst` |
| 父进程被杀 | Job 对象回收 cdb 和目标 |
| `--timeout` 到点 | 多数命令返回 130 |
| 会话里 `g` 卡死 | `--interrupt-on-timeout` 会 `DebugBreakProcess` |
| 32 位目标 | 默认 `cdb-x86` |
| ARM64 | 明确报不支持 |

回归测试见 [tests/README.md](tests/README.md)。

## 其它限制

- UTF-8 源码里的中文注释在 `ls` 里可能显示成 `?`；以 `kn` 行号为准。
- 一次排查固定用一个 cdb，两次结果才可比。旧版 Kits 会自己重解 deferred 行断点，新版不会。
- `cdb` 以目标退出码退出，`q` 中途杀掉可能返回非 0。
- `!wow64exts` 未验证；默认按架构选调试器，正常不会进 WOW64。
- PageHeap 要用 `gflags`，本 skill 不含。
