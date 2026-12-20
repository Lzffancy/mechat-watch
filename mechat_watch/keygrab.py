"""获取微信 4.x 本地库密钥（passphrase）并校验后写入 DPAPI 缓存。

两种已实测的方式：
  scan  只读指针扫描（纯 Python/ctypes，无需第三方模块）—— 针对 4.1.x 的 GetKeyAddrStub 结构；
        4.2.x 已移除该结构，扫描会迅速失败并提示改用 hook。
  hook  启动期短时 hook（自动加载仓库内置 tools/keyhook/wx_key wheel）—— 适用于 4.1.10.31+ / 4.2.x：
        重启微信（默认）→ 等登录窗口 → 安装 hook → 自动点「进入微信」→ 捕获 32 字节密钥
        → page-1 HMAC 校验 → 保存 DPAPI → 立即卸载 hook。

命令行：
    python -m mechat_watch key grab --config watch_config.toml [--method auto|scan|hook]
                                    [--no-restart] [--no-click] [--wait 45] [--exe <Weixin.exe>]
"""

from __future__ import annotations

import ctypes
import glob
import importlib
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from ctypes import wintypes
from pathlib import Path

from .config import WatchConfig
from .keystore import probe_db, save_key, verify_key
from .snapshot import find_account_dir

KEYHOOK_DIR = Path(__file__).resolve().parent.parent / "tools" / "keyhook"

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100

DLL_KEY_RE = re.compile(
    b"\x48\xBA(.{8})"           # mov rdx, imm64
    b".{3,8}?"
    b"\x48\xBA(.{8})"
    b".{3,8}?"
    b"\x48\xBA(.{8})"
    b".{3,8}?"
    b"\x48\xBA(.{8})"
    b".{3,8}?"
    b"\x48\x85\xC0",            # test rax, rax
    re.DOTALL,
)


# --------------------------------------------------------------------------- 进程/窗口


def _psutil():
    try:
        import psutil
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("key grab 需要 psutil：pip install psutil") from exc
    return psutil


def list_weixin_procs() -> list[dict]:
    psutil = _psutil()
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "memory_info", "create_time", "exe"]):
        try:
            if (p.info["name"] or "").lower() == "weixin.exe":
                mi = p.info["memory_info"]
                out.append({"pid": p.info["pid"], "rss": mi.rss if mi else 0,
                            "cmdline": " ".join(p.info["cmdline"] or []), "created": p.info["create_time"] or 0,
                            "exe": p.info["exe"] or ""})
        except Exception:  # noqa: BLE001
            continue
    return sorted(out, key=lambda x: -x["rss"])


def find_weixin_exe(explicit: str | None = None) -> str:
    if explicit:
        if os.path.isfile(explicit):
            return explicit
        raise FileNotFoundError(f"找不到微信可执行文件: {explicit}")
    # 1) 运行中的进程
    for p in list_weixin_procs():
        if p["exe"] and os.path.isfile(p["exe"]) and "--type=" not in p["cmdline"]:
            return p["exe"]
    # 2) 注册表
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin") as k:
            path, _ = winreg.QueryValueEx(k, "InstallPath")
            exe = os.path.join(path, "Weixin.exe")
            if os.path.isfile(exe):
                return exe
    except Exception:  # noqa: BLE001
        pass
    # 3) 常见路径
    for cand in (r"C:\Program Files\Tencent\Weixin\Weixin.exe", r"C:\Program Files (x86)\Tencent\Weixin\Weixin.exe"):
        if os.path.isfile(cand):
            return cand
    raise FileNotFoundError("找不到 Weixin.exe，请用 --exe 指定路径")


def find_weixin_dll(exe_path: str) -> str:
    """<安装目录>/<版本号>/Weixin.dll；兼容 exe 同目录。"""
    root = os.path.dirname(os.path.abspath(exe_path))
    cands = []
    for d in [root] + [os.path.join(root, n) for n in os.listdir(root) if os.path.isdir(os.path.join(root, n))]:
        dll = os.path.join(d, "Weixin.dll")
        if os.path.isfile(dll):
            ver = tuple(int(x) if x.isdigit() else 0 for x in os.path.basename(d).split("."))
            cands.append((ver, os.path.getmtime(dll), dll))
    if not cands:
        raise FileNotFoundError(f"{root} 下找不到 Weixin.dll（升级未完成？）")
    cands.sort(reverse=True)
    return cands[0][2]


class _MBI(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", ctypes.c_ulong), ("RegionSize", ctypes.c_size_t),
                ("State", ctypes.c_ulong), ("Protect", ctypes.c_ulong), ("Type", ctypes.c_ulong)]


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetProcessDPIAware()
    return u


def _find_wechat_windows() -> list[dict]:
    """枚举可见的微信 Qt 主窗口。"""
    u = _user32()
    found: list[dict] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(hwnd, cls, 128)
            if "QWindowIcon" not in cls.value:
                return True
            buf = ctypes.create_unicode_buffer(128)
            u.GetWindowTextW(hwnd, buf, 128)
            if "微信" not in buf.value:
                return True
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            r = wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            found.append({"hwnd": hwnd, "pid": int(pid.value), "title": buf.value,
                          "w": r.right - r.left, "h": r.bottom - r.top})
        except Exception:  # noqa: BLE001
            pass
        return True

    u.EnumWindows(enum_proc(cb), 0)
    return found


def _pick_main_window() -> dict | None:
    """选主窗口：优先窗口所属进程中内存最大的（登录窗口/主窗口都归主进程）。"""
    wins = _find_wechat_windows()
    if not wins:
        return None
    rss = {p["pid"]: p["rss"] for p in list_weixin_procs()}
    wins.sort(key=lambda w: (-rss.get(w["pid"], 0), -(w["w"] * w["h"])))
    return wins[0]


def _bring_to_front(hwnd: int) -> None:
    u = _user32()
    k32 = ctypes.WinDLL("kernel32")
    try:
        u.ShowWindow(hwnd, 9)
        fg = u.GetForegroundWindow()
        tid_cur = k32.GetCurrentThreadId()
        tid_fg = u.GetWindowThreadProcessId(fg, None) if fg else 0
        tid_tgt = u.GetWindowThreadProcessId(hwnd, None)
        for tid in {tid_fg, tid_tgt}:
            if tid and tid != tid_cur:
                u.AttachThreadInput(tid_cur, tid, True)
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        for tid in {tid_fg, tid_tgt}:
            if tid and tid != tid_cur:
                u.AttachThreadInput(tid_cur, tid, False)
    except Exception:  # noqa: BLE001
        pass


def _click_login_button(hwnd: int, *, real: bool) -> None:
    """点击登录窗口的「进入微信」按钮（相对坐标 0.50w, 0.763h）。"""
    u = _user32()
    rect = wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(rect))
    cx, cy = rect.right, rect.bottom
    if cx <= 0 or cy <= 0:
        return
    x, y = int(cx * 0.50), int(cy * 0.763)
    if real:
        pt = wintypes.POINT(x, y)
        u.ClientToScreen(hwnd, ctypes.byref(pt))
        u.SetCursorPos(pt.x, pt.y)
        time.sleep(0.08)
        u.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
        time.sleep(0.05)
        u.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    else:
        lp = (y << 16) | x
        u.PostMessageW(hwnd, 0x0200, 0, lp)       # WM_MOUSEMOVE
        u.PostMessageW(hwnd, 0x0201, 1, lp)       # WM_LBUTTONDOWN
        time.sleep(0.05)
        u.PostMessageW(hwnd, 0x0202, 0, lp)       # WM_LBUTTONUP


# --------------------------------------------------------------------------- 方式一：只读指针扫描（4.1.x）


def extract_internal_keys_from_dll(dll_bytes: bytes) -> list[bytes]:
    """从 Weixin.dll 的机器码里找 4 条 mov rdx, imm64 + test rax,rax，拼出 32 字节内部 key。"""
    out: list[bytes] = []
    for m in DLL_KEY_RE.finditer(dll_bytes):
        k = m.group(1) + m.group(2) + m.group(3) + m.group(4)
        if len(k) == 32 and k not in out:
            out.append(k)
    return out


def is_potential_key(key: bytes) -> bool:
    if len(key) != 32 or len(set(key)) < 15:
        return False
    return sum(32 <= b <= 126 for b in key) <= 24


def scan_memory_candidates(pid: int) -> tuple[list[bytes], int]:
    """扫私有可读内存里的 GetKeyAddrStub 形态：[ptr][0*8][0x20][0*6][0x2f][0*8]，返回指针所指 32 字节候选。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, ctypes.c_void_p, ctypes.c_size_t]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        raise OSError(f"OpenProcess({pid}) 失败: {ctypes.get_last_error()}")
    marker = b"\x20" + b"\x00" * 6 + b"\x2f" + b"\x00" * 8
    zeros10 = b"\x00" * 10
    cands: list[bytes] = []
    scanned = 0
    try:
        mbi = _MBI()
        addr = 0
        while k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            base, size = mbi.BaseAddress or 0, mbi.RegionSize
            if (mbi.State == MEM_COMMIT and mbi.Type == MEM_PRIVATE and size <= 512 * 1024 * 1024
                    and not (mbi.Protect & PAGE_NOACCESS) and not (mbi.Protect & PAGE_GUARD)):
                buf = ctypes.create_string_buffer(size)
                n = ctypes.c_size_t(0)
                if k32.ReadProcessMemory(h, ctypes.c_void_p(base), buf, size, ctypes.byref(n)) and n.value:
                    data = buf.raw[:n.value]
                    scanned += len(data)
                    pos = 0
                    while True:
                        i = data.find(marker, pos)
                        if i == -1:
                            break
                        pos = i + 1
                        if i >= 16 and data[i - 10:i] == zeros10:
                            ptr = struct.unpack_from("<Q", data, i - 16)[0]
                            if ptr:
                                kb = ctypes.create_string_buffer(32)
                                nr = ctypes.c_size_t(0)
                                if (k32.ReadProcessMemory(h, ctypes.c_void_p(ptr), kb, 32, ctypes.byref(nr))
                                        and nr.value == 32):
                                    cands.append(kb.raw)
            nxt = base + size
            if nxt <= addr:
                break
            addr = nxt
    finally:
        k32.CloseHandle(h)
    uniq = list(dict.fromkeys(cands))
    return uniq, scanned


def grab_key_scan(cfg: WatchConfig, *, exe: str | None = None, log=print) -> dict:
    """只读指针扫描（适用于 4.1.x；4.2.x 已移除旧结构）。不重启微信、不写目标进程。"""
    account_dir = find_account_dir(cfg.data_root, cfg.account)
    probe = probe_db(account_dir)
    head = open(probe, "rb").read(4096)
    procs = [p for p in list_weixin_procs() if "--type=" not in p["cmdline"]]
    if not procs:
        raise RuntimeError("没有运行中的 Weixin.exe（只读扫描需要微信已登录并在运行）")
    exe_path = exe or procs[0]["exe"] or find_weixin_exe(exe)
    dll = find_weixin_dll(exe_path)
    log(f"[scan] 读取 DLL：{dll}")
    internal_keys = extract_internal_keys_from_dll(open(dll, "rb").read())
    if not internal_keys:
        raise RuntimeError("DLL 里没找到内部 key 特征（新版可能已改），请改用 --method hook")
    for p in procs:
        log(f"[scan] 扫描进程 {p['pid']}（RSS {p['rss'] / 1048576:.0f} MB）…")
        try:
            cands, scanned = scan_memory_candidates(p["pid"])
        except OSError as exc:
            log(f"[scan] 跳过：{exc}")
            continue
        log(f"[scan] 扫描 {scanned / 1048576:.0f} MB，候选 {len(cands)} 个")
        for raw in cands:
            if not is_potential_key(raw):
                continue
            for ik in internal_keys:
                from .sqlcipher import check_page1
                if check_page1(head, raw, ik) is not None:
                    real = bytes(a ^ b for a, b in zip(raw, ik))
                    log("[scan] 命中并通过 page-1 HMAC 校验")
                    return {"method": "scan", "key": real, "pid": p["pid"], "dll": dll}
    raise RuntimeError("只读扫描未命中：4.2.x 已移除旧版密钥结构，请用 --method hook（需要 wx_key 模块，见 README）")


# --------------------------------------------------------------------------- 方式二：启动期短时 hook（4.1.10.31+ / 4.2.x）


def _launch_weixin(exe_path: str) -> None:
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([exe_path], creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        subprocess.Popen([exe_path], creationflags=flags, close_fds=True)


def _restart_weixin(exe_path: str, log=print) -> None:
    psutil = _psutil()
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info["name"] or "").lower() == "weixin.exe":
                p.terminate()
        except Exception:  # noqa: BLE001
            pass
    t0 = time.time()
    while time.time() - t0 < 6 and any((p.info.get("name") or "").lower() == "weixin.exe"
                                      for p in psutil.process_iter(["name"])):
        time.sleep(0.3)
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info["name"] or "").lower() == "weixin.exe":
                p.kill()
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.8)
    log(f"[hook] 启动微信：{exe_path}")
    _launch_weixin(exe_path)


def _wait_main_window(timeout: float = 25.0) -> dict | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        w = _pick_main_window()
        if w and w["pid"] in {p["pid"] for p in list_weixin_procs()}:
            return w
        time.sleep(0.4)
    return None


def wheel_for_current_python() -> Path | None:
    """仓库内置 tools/keyhook/ 下匹配当前 Python 版本的 wx_key wheel。"""
    tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    cands = sorted(KEYHOOK_DIR.glob(f"wx_key-*-{tag}-{tag}-win_amd64.whl"))
    return cands[-1] if cands else None


def extract_wheel(wheel: Path) -> Path:
    """把 wheel 解压到 tools/keyhook/_extracted/<wheel名>/（可重复使用），返回可加入 sys.path 的目录。"""
    target = KEYHOOK_DIR / "_extracted" / wheel.stem
    if (target / "wx_key" / "__init__.py").is_file():
        return target
    tmp = target.parent / (wheel.stem + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as z:
        z.extractall(tmp)
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    tmp.rename(target)
    return target


def load_wx_key():
    """加载 wx_key：优先用已安装的；没有则自动解压仓库内置 wheel（tools/keyhook/）后导入。

    这样 clone 仓库后无需手动 pip install 即可使用 `key grab --method hook`。
    """
    try:
        mod = importlib.import_module("wx_key")
        if mod is not None:
            return mod
    except ImportError:
        pass
    if sys.modules.get("wx_key", "missing") is None:
        del sys.modules["wx_key"]
    if os.name != "nt" or sys.maxsize <= 2 ** 32:
        raise RuntimeError("hook 方式仅支持 Windows x64")
    wheel = wheel_for_current_python()
    if wheel is None:
        raise RuntimeError(
            f"没有找到匹配 Python {sys.version_info.major}.{sys.version_info.minor} 的内置 wx_key wheel"
            f"（{KEYHOOK_DIR}）；可手动安装 https://github.com/H3CoF6/py_wx_key 的对应 wheel，"
            "或使用 --method scan（4.1.x）/ key set --hex。"
        )
    base = extract_wheel(wheel)
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    return importlib.import_module("wx_key")


def grab_key_hook(cfg: WatchConfig, *, exe: str | None = None, restart: bool = True, click: bool = True,
                  wait: float = 45.0, log=print) -> dict:
    """启动期短时 hook 捕获密钥（内置 wx_key wheel 自动加载）。"""
    wx_key = load_wx_key()

    account_dir = find_account_dir(cfg.data_root, cfg.account)
    head = open(probe_db(account_dir), "rb").read(4096)

    if restart:
        _restart_weixin(exe or find_weixin_exe(exe), log=log)
    win = _wait_main_window(25.0)
    if not win:
        raise RuntimeError("等待微信窗口超时（未出现登录/主窗口）")
    log(f"[hook] 主进程 PID={win['pid']} 窗口 {win['w']}x{win['h']}，安装 hook…")

    ok = False
    last_err = ""
    for _ in range(15):
        try:
            ok = bool(wx_key.initialize_hook(win["pid"]))
        except Exception as exc:  # noqa: BLE001
            ok, last_err = False, str(exc)
        if ok:
            break
        last_err = wx_key.get_last_error_msg() or last_err
        # 进程可能被拉起器替换：重新定位主窗口/PID 再试
        time.sleep(1.0)
        w2 = _pick_main_window()
        if w2:
            win = w2
    if not ok:
        raise RuntimeError(f"hook 初始化失败：{last_err}")
    log("[hook] 安装成功，等待捕获（登录窗口会自动点「进入微信」）…")

    found = None
    t0 = time.time()
    next_post = 0.0 if click else None
    next_real = 1.5 if click else None
    try:
        while time.time() - t0 < wait:
            while True:
                msg, level = wx_key.get_status_message()
                if msg is None:
                    break
                log(f"[hook] {msg}")
            data = wx_key.poll_key_data()
            if data and data.get("key"):
                raw = data["key"]
                kb = bytes.fromhex(raw) if isinstance(raw, str) and len(raw) == 64 else (raw if isinstance(raw, bytes) else None)
                if kb and len(kb) == 32 and verify_key(kb, probe_db(account_dir)):
                    found = kb
                    log(f"[hook] 捕获到密钥（{time.time() - t0:.1f}s），page-1 HMAC 校验通过")
                    break
            if click:
                wins = _find_wechat_windows()
                cur = next((w for w in wins if w["pid"] == win["pid"]), wins[0] if wins else None)
                if cur and next_post is not None and time.time() - t0 >= next_post:
                    if not (cur["w"] <= 520 and cur["h"] <= 720):
                        next_post = None  # 已是主窗口（已登录），不需要点
                    else:
                        _click_login_button(cur["hwnd"], real=False)
                        next_post = time.time() - t0 + 4.0
                if cur and next_real is not None and time.time() - t0 >= next_real:
                    if cur["w"] <= 520 and cur["h"] <= 720:
                        _bring_to_front(cur["hwnd"])
                        time.sleep(0.15)
                        _click_login_button(cur["hwnd"], real=True)
                    next_real = time.time() - t0 + 4.0
            time.sleep(0.1)
    finally:
        try:
            wx_key.cleanup_hook()
            log("[hook] hook 已卸载")
        except Exception as exc:  # noqa: BLE001
            log(f"[hook] 卸载 hook 异常：{exc}")
    if not found:
        raise RuntimeError("未捕获到密钥：微信可能停留在登录界面（请手动点「进入微信」，或用 --no-click 检查）")
    return {"method": "hook", "key": found, "pid": win["pid"]}


def grab_key(cfg: WatchConfig, *, method: str = "auto", exe: str | None = None, restart: bool = True,
             click: bool = True, wait: float = 45.0, log=print) -> dict:
    """按 method 取密钥并校验，成功后写入 DPAPI 缓存。返回 {method, key_file, verify_ok}。"""
    attempts: list[dict] = []
    errors: list[str] = []
    order = ["scan", "hook"] if method == "auto" else [method]
    for m in order:
        try:
            if m == "scan":
                res = grab_key_scan(cfg, exe=exe, log=log)
            elif m == "hook":
                res = grab_key_hook(cfg, exe=exe, restart=restart, click=click, wait=wait, log=log)
            else:
                raise ValueError(f"未知 method: {m}")
            account_dir = find_account_dir(cfg.data_root, cfg.account)
            if not verify_key(res["key"], probe_db(account_dir)):
                raise RuntimeError("page-1 HMAC 校验失败")
            path = save_key(res["key"], cfg.key_file)
            return {"method": res["method"], "key_file": str(path), "verify_ok": True}
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{m}: {exc}")
            attempts.append({"method": m, "ok": False, "error": str(exc)})
            log(f"[{m}] 失败：{exc}")
    raise RuntimeError("取密钥失败：\n" + "\n".join(errors))
