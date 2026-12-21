"""cdb 定位、参数拼装、一次性运行、持久会话。

设计要点：
  - 交给 cdb 的永远是 argv 列表，从不拼 shell 字符串。
  - 断点命令串由 quote_cmd() 统一加引号，调用方不用写 \\"。
  - 默认 -hd（不用调试堆）：Qt 这类程序启动快 3 倍以上，见 SKILL.md。
"""

import atexit
import codecs
import os
import re
import shutil
import subprocess
import threading
import time

# 提示符：0:000>   0:001:x86>   1:000>
# 提示符必须独占一行：目标程序自己打印的 "0:000> fake" 不能算
PROMPT_RE = re.compile(r"(?m)^\d+:[0-9a-f]{3}(?::x86)?>\s*$")


def find_cdb():
    """自带的 cdb 优先：它是本 skill 描述的版本；Kits 与 PATH 只是兜底。"""
    env = os.environ.get("CDBG_CDB")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)          # cdbkit/ 的上一级 = scripts/
    kits_root = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    for base in (os.path.dirname(root), root):
        cand = os.path.join(base, "cdb-x64", "cdb.exe")
        if os.path.isfile(cand):
            return cand
    kits = os.path.join(kits_root, r"Windows Kits\10\Debuggers\x64\cdb.exe")
    if os.path.isfile(kits):
        return kits
    return shutil.which("cdb")


MACHINE_X86 = 0x14C
MACHINE_X64 = 0x8664
MACHINE_ARM64 = 0xAA64


def pe_machine(path):
    """PE 头 Machine：0x14C=x86，0x8664=x64，0xAA64=ARM64；读不到返回 None。"""
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"MZ":
                return None
            fh.seek(0x3C)
            off = int.from_bytes(fh.read(4), "little")
            fh.seek(off)
            if fh.read(4) != b"PE\0\0":
                return None
            return int.from_bytes(fh.read(2), "little")
    except (OSError, ValueError):
        return None


def dump_machine(path):
    """minidump 的 SystemInfo.ProcessorArchitecture：0=x86，9=x64，12=ARM64。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if len(head) < 32 or head[:4] != b"MDMP":
                return None
            count = int.from_bytes(head[8:12], "little")
            rva = int.from_bytes(head[12:16], "little")
            fh.seek(rva)
            table = fh.read(12 * min(count, 64))
            for i in range(min(count, 64)):
                kind, _size, off = (
                    int.from_bytes(table[12 * i:12 * i + 4], "little"),
                    int.from_bytes(table[12 * i + 4:12 * i + 8], "little"),
                    int.from_bytes(table[12 * i + 8:12 * i + 12], "little"))
                if kind == 7:                 # SystemInfo
                    fh.seek(off)
                    return int.from_bytes(fh.read(2), "little")
    except (OSError, ValueError):
        return None
    return None


def process_image(pid):
    """通过 pid 拿 exe 路径（QueryFullProcessImageNameW）。"""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        handle = k32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf,
                                                  ctypes.byref(size)):
                return None
            return buf.value
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return None


def target_arch(exe=None, pid=None, dump=None):
    """目标架构：'x86' / 'x64' / 'arm64' / None（判断不了就不猜）。"""
    if dump:
        m = dump_machine(dump)
        if m == 0:
            return "x86"
        if m == 9:
            return "x64"
        if m == 12:
            return "arm64"
        return None
    path = exe or (process_image(pid) if pid else None)
    if not path:
        return None
    m = pe_machine(path)
    if m == MACHINE_X86:
        return "x86"
    if m == MACHINE_X64:
        return "x64"
    if m == MACHINE_ARM64:
        return "arm64"
    return None


def target_bits(exe=None, pid=None, dump=None):
    """目标位数：32 / 64 / None（判断不了就不猜）。ARM64 返回 None。"""
    arch = target_arch(exe=exe, pid=pid, dump=dump)
    if arch == "x86":
        return 32
    if arch == "x64":
        return 64
    return None


def pid_by_name(name):
    """按映像名找一个 PID；多个同名时取快照里的第一个。找不到返回 None。"""
    if not name or os.name != "nt":
        return None
    want = os.path.basename(str(name)).lower()
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                        ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE,
                                       ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not k32.Process32FirstW(snap, ctypes.byref(entry)):
                return None
            while True:
                if entry.szExeFile.lower() == want:
                    return int(entry.th32ProcessID)
                if not k32.Process32NextW(snap, ctypes.byref(entry)):
                    return None
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return None


def cdb_bits(path):
    """调试器自己是多少位。"""
    m = pe_machine(path)
    return 32 if m == MACHINE_X86 else (64 if m else None)


def find_x86_cdb():
    """技能自带的 cdb-x86，其次 Windows Kits 里的 32 位调试器。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))          # skill 根目录
    cands = [os.path.join(root, "cdb-x86", "cdb.exe")]
    for base in (os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("ProgramFiles")):
        if base:
            cands.append(os.path.join(base, "Windows Kits", "10",
                                      "Debuggers", "x86", "cdb.exe"))
    for path in cands:
        if os.path.isfile(path):
            return path
    return None


def cdb_for_bits(bits, default):
    """按目标位数挑默认调试器；没有 32 位就退回给的默认值。"""
    if bits == 32:
        alt = find_x86_cdb()
        if alt:
            return alt
    return default


def child_env(debug_heap=False, sym=None, sym_server=None):
    """返回子进程环境。

    - 默认关掉调试堆（等价 -hd）
    - 默认把 _NT_SYMBOL_PATH 固定成本地目录，避免 cdb 去试 srv* 符号服务器
      （离线时会卡住，输出里还会混进 DBGHELP: Timeout 噪音）
    - 需要服务器时显式传 sym_server，缓存目录放在临时目录
    """
    env = dict(os.environ)
    if debug_heap:
        env.pop("_NO_DEBUG_HEAP", None)
    else:
        env["_NO_DEBUG_HEAP"] = "1"

    paths = [p for p in ([sym] if isinstance(sym, str) else (sym or [])) if p]
    if sym_server:
        cache = os.path.join(env.get("TEMP", "."), "cdbg_symbols")
        paths.insert(0, "srv*%s*%s" % (cache, sym_server))
    # 一定要显式给值：留空会退回 cdb 自己的默认符号路径（可能含 srv*）
    env["_NT_SYMBOL_PATH"] = ";".join(paths) if paths else "."
    return env


def quote_cmd(command):
    """把一段 cdb 命令变成一个可直接放进 argv 的断点命令串。

    cdb 侧语法是  bp <位置> "<命令>" ，内层引号要写成 \\" 。
    """
    inner = command.replace('"', r"\"")
    return '"%s"' % inner


class Options(object):
    """一次调试调用的全部开关，最终翻译成 cdb 的 argv。"""

    def __init__(self, cdb=None, sym=None, lines=True, debug_heap=False,
                 log=None, append_log=False, evaluator=None, image_path=None,
                 source_path=None, verbose=False, sym_verbose=False,
                 child=False, break_on_start=False, sym_server=None, extra=None):
        self.cdb = cdb or find_cdb()
        self.sym = [sym] if isinstance(sym, str) else [s for s in (sym or []) if s]
        self.lines = lines
        self.debug_heap = debug_heap
        self.log = log
        self.append_log = append_log
        self.evaluator = evaluator      # "MASM" / "C++"
        self.image_path = image_path
        self.source_path = source_path
        self.verbose = verbose
        self.sym_verbose = sym_verbose
        self.child = child              # -o：连带调试子进程
        self.break_on_start = break_on_start  # -bonc
        self.sym_server = sym_server    # 例 https://msdl.microsoft.com/download/symbols
        self.extra = list(extra or [])  # 原样透传给 cdb 的参数

    def env(self):
        return child_env(self.debug_heap, self.sym, self.sym_server)

    def base_argv(self):
        argv = [self.cdb]
        if self.lines:
            argv.append("-lines")
        if not self.debug_heap:
            argv.append("-hd")
        if self.child:
            argv.append("-o")
        if self.break_on_start:
            argv.append("-bonc")
        if self.sym:
            argv += ["-y", ";".join(self.sym)]
        if self.log:
            argv += ["-loga" if self.append_log else "-logo", self.log]
        if self.evaluator:
            argv += ["-ee", self.evaluator]
        if self.image_path:
            argv += ["-i", self.image_path]
        if self.source_path:
            argv += ["-srcpath", self.source_path]
        if self.verbose:
            argv.append("-v")
        if self.sym_verbose:
            argv.append("-n")
        argv += self.extra
        return argv


def launch_argv(opts, exe, commands=None, app_args=None, script=None):
    argv = opts.base_argv()
    if script:
        argv += ["-cf", os.path.abspath(script)]
    elif commands:
        argv += ["-c", "; ".join(commands)]
    argv.append(os.path.abspath(exe))
    argv += list(app_args or [])
    return argv


def attach_argv(opts, pid=None, commands=None, noninvasive=False, script=None,
                name=None):
    argv = opts.base_argv()
    if noninvasive:
        argv.append("-pv")
    if script:
        argv += ["-cf", os.path.abspath(script)]
    elif commands:
        argv += ["-c", "; ".join(commands)]
    argv += ["-pn" if name else "-p", str(name if name else pid)]
    return argv


def replay_argv(opts, dump, commands=None):
    argv = opts.base_argv()
    if commands:
        argv += ["-c", "; ".join(commands)]
    argv += ["-z", os.path.abspath(dump)]
    return argv


_LIVE_CHILDREN = set()
_JOB_HANDLE = None


def _kill_tree(pid):
    """连子树一起杀：cdb 死了目标进程不能留。"""
    try:
        subprocess.call(["taskkill", "/T", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _ensure_job():
    """父进程一死就回收整棵调试树（KILL_ON_JOB_CLOSE）。"""
    global _JOB_HANDLE
    if os.name != "nt":
        return None
    if _JOB_HANDLE is None:
        import ctypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                        ("WriteOperationCount", ctypes.c_ulonglong),
                        ("OtherOperationCount", ctypes.c_ulonglong),
                        ("ReadTransferCount", ctypes.c_ulonglong),
                        ("WriteTransferCount", ctypes.c_ulonglong),
                        ("OtherTransferCount", ctypes.c_ulonglong)]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", ctypes.c_uint32),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", ctypes.c_uint32),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", ctypes.c_uint32),
                        ("SchedulingClass", ctypes.c_uint32)]

        class EXT_LIMITS(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC_LIMITS),
                        ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = EXT_LIMITS()
        info.BasicLimitInformation.LimitFlags = 0x2000   # KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(handle, 9, ctypes.byref(info),
                                           ctypes.sizeof(info)):
            k32.CloseHandle(handle)
            return None
        _JOB_HANDLE = handle
    return _JOB_HANDLE


def _track(proc):
    _LIVE_CHILDREN.add(proc.pid)
    job = _ensure_job()
    if job:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        try:
            if not k32.AssignProcessToJobObject(job, int(proc._handle)):
                import sys
                sys.stderr.write("cdbg: 无法把调试进程加入 Job 对象\n")
        except Exception as exc:
            import sys
            sys.stderr.write("cdbg: Job 对象附加失败：%s\n" % exc)


def _untrack(proc):
    _LIVE_CHILDREN.discard(proc.pid)


def _cleanup_children():
    for pid in list(_LIVE_CHILDREN):
        _kill_tree(pid)
    _LIVE_CHILDREN.clear()


atexit.register(_cleanup_children)


def run(argv, workdir=None, timeout=120, env=None):
    """跑一次 cdb，返回 (exit_code, output, timed_out)。"""
    try:
        proc = subprocess.Popen(
            argv, cwd=workdir, env=env or child_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        return 2, "cdbg: 启动 cdb 失败：%s（检查路径长度/权限）\n" % exc, False
    _track(proc)
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        out, _ = proc.communicate()
    except BaseException:
        _kill_tree(proc.pid)
        raise
    finally:
        _untrack(proc)
    return proc.returncode, out or "", timed_out


class Session(object):
    """持久 cdb 会话：可以在运行中途加断点、取值，不用重启目标。"""

    def __init__(self, argv, workdir=None, env=None, timeout=60.0,
                 interrupt_on_timeout=False):
        self.timeout = timeout
        self.interrupt_on_timeout = interrupt_on_timeout
        self._target_pid = None
        self.proc = subprocess.Popen(
            argv, cwd=workdir, env=env or child_env(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        _track(self.proc)
        self._buf = ""
        self._lock = threading.Condition()
        self._eof = False
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def target_pid(self):
        """目标进程 pid（cdb `|` 里的 id），拿不到返回 None。"""
        if self._target_pid is None:
            try:
                out = self.send("|")
            except Exception:
                return None
            m = re.search(r"id:\s*([0-9a-fA-F]+)", out)
            if m:
                self._target_pid = int(m.group(1), 16)
        return self._target_pid

    def interrupt(self):
        """打断正在运行的目标，让 cdb 回到提示符。"""
        pid = self.target_pid()
        return bool(pid) and debug_break(pid)

    # 后台把 cdb 输出读进缓冲区（cdb 的提示符不带换行，只能按块读）
    def _pump(self):
        fd = self.proc.stdout.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            text = decoder.decode(chunk)   # 跨块的多字节字符不会被截断
            with self._lock:
                self._buf += text
                self._lock.notify_all()
        with self._lock:
            tail = decoder.decode(b"", final=True)
            if tail:
                self._buf += tail
            self._eof = True
            self._lock.notify_all()

    def _wait(self, pattern, timeout):
        """等到缓冲区里出现 pattern，返回它之后的文本位置。"""
        deadline = time.time() + timeout
        with self._lock:
            while True:
                m = pattern.search(self._buf)
                if m:
                    return m
                if self._eof and self.proc.poll() is not None:
                    return None
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError("等待 cdb 输出超时")
                self._lock.wait(min(remaining, 0.05))

    def sync(self, timeout=None):
        """等第一条提示符，返回启动横幅。"""
        m = self._wait(PROMPT_RE, timeout or self.timeout)
        if m is None:
            raise RuntimeError(
                "cdb 在启动阶段就退出了，没进到命令提示符"
                "（检查 exe 路径、依赖 DLL、架构是否匹配）：\n%s"
                % self._buf[-2000:])
        text, self._buf = self._buf[:m.end()], self._buf[m.end():]
        if self.interrupt_on_timeout:
            self.target_pid()          # 提前拿到 pid，超时才好打断
        return text

    def send_async(self, command):
        """只把命令写给 cdb，不等提示符。给 GUI 继续跑、同时操作界面用。"""
        if self.proc.poll() is not None:
            raise RuntimeError("cdb 已退出")
        self.proc.stdin.write((command + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def wait_prompt(self, timeout=None, command="g"):
        """等到下一条提示符。超时且允许打断时，打断目标再等。"""
        try:
            m = self._wait(PROMPT_RE, timeout or self.timeout)
        except TimeoutError:
            if not (self.interrupt_on_timeout and str(command).strip().startswith("g")):
                raise
            if not self.interrupt():
                raise
            m = self._wait(PROMPT_RE, 15)
            if m is None:
                raise RuntimeError("中断后 cdb 仍未回到提示符")
            text, self._buf = self._buf[:m.end()], self._buf[m.end():]
            return clean_output(text, command) + "\n… (已中断)"
        if m is None:
            raise RuntimeError("cdb 在命令 %r 后退出" % command)
        text, self._buf = self._buf[:m.end()], self._buf[m.end():]
        return clean_output(text, command)

    def send(self, command):
        """发一条命令，返回它的输出（到下一个提示符为止）。"""
        self.send_async(command)
        return self.wait_prompt(self.timeout, command)

    def alive(self):
        return self.proc.poll() is None

    def close(self, quit_cmd="q", timeout=10):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write((quit_cmd + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        finally:
            _untrack(self.proc)
            for stream in (self.proc.stdin, self.proc.stdout):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass
        return self.proc.returncode


def debug_break(pid):
    """让目标进程产生一次断点异常，调试器随即停下。

    只需要 CREATE_THREAD / VM_OPERATION / VM_WRITE 三个权限，
    同一用户下的普通进程都能用。
    """
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.DebugBreakProcess.restype = wintypes.BOOL
    k32.DebugBreakProcess.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    access = 0x0002 | 0x0008 | 0x0020
    handle = k32.OpenProcess(access, False, int(pid))
    if not handle:
        return False
    try:
        return bool(k32.DebugBreakProcess(handle))
    except Exception:
        return False
    finally:
        k32.CloseHandle(handle)


PROMPT_ECHO_RE = re.compile(r"^\s*\d+:[0-9a-f]{3}(?::x86)?>\s*")


def clean_output(text, command=None):
    """去掉回显的命令行和结尾提示符，保留正文。

    只删"提示符 + 命令"形状的行。以前用 `command in lines[0]`，
    命令是 `g` 时会把任何含 g 的首行输出（比如 `g_sink = 0n5`）一起删掉。
    """
    lines = text.splitlines()
    if command and lines:
        head = PROMPT_ECHO_RE.sub("", lines[0]).strip()
        if head == command.strip():
            lines = lines[1:]
    out = []
    for line in lines:
        if PROMPT_RE.fullmatch(line.strip()):
            continue
        out.append(line)
    return "\n".join(out).strip("\n")
