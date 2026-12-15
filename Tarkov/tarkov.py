#!/usr/bin/env python

"""监听 Tarkov 战局，局内按快捷键切换放行，结算时结束未标记的游戏。"""

import ctypes
from ctypes import wintypes
from datetime import date
import importlib.util
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import winreg


log = logging.getLogger("tarkov")
GAME_EXE = "EscapeFromTarkov.exe"
STEAM_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 3932890"
POLL_SECONDS = 0.010
SESSION = re.compile(r"log_(\d{4})\.(\d\d)\.(\d\d)_(\d{1,2})-(\d\d)-(\d\d)_[\d.]+")

# 只在启动绑定时检查键盘状态。绑定成功后只处理该组合键的 Windows 消息。
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
PM_REMOVE = 1
HOTKEY_ID = 1
MODIFIERS = (
    ("Ctrl", 2, (0x11,)),
    ("Alt", 1, (0x12,)),
    ("Shift", 4, (0x10,)),
    ("Win", 8, (0x5B, 0x5C)),
)
MAIN_KEYS = tuple(k for k in range(8, 255)
                  if k not in (0x10, 0x11, 0x12, 0x5B, 0x5C) and not 0xA0 <= k <= 0xA5)


# 键是导入名，值是 pip 中的包名。当前版本仅使用标准库和 Windows API。
THIRD_PARTY = {}


def ensure_dependencies() -> None:
    missing = {name: package for name, package in THIRD_PARTY.items()
               if importlib.util.find_spec(name) is None}
    if not missing:
        return
    python = [sys.executable, "-m"]
    if importlib.util.find_spec("pip") is None:
        subprocess.run([*python, "ensurepip", "--upgrade"], check=True)
    log.info("Installing missing dependencies: %s", ", ".join(missing.values()))
    subprocess.run([*python, "pip", "install", "--no-input", *missing.values()], check=True)
    importlib.invalidate_caches()
    for name in missing:
        if importlib.util.find_spec(name) is None:
            raise ImportError(f"Dependency is still unavailable after installation: {name}")


def load_user32():
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    dll.GetAsyncKeyState.restype = ctypes.c_short
    dll.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    dll.RegisterHotKey.restype = wintypes.BOOL
    dll.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    dll.UnregisterHotKey.restype = wintypes.BOOL
    dll.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                 wintypes.UINT, wintypes.UINT, wintypes.UINT)
    dll.PeekMessageW.restype = wintypes.BOOL
    return dll


def key_name(key: int) -> str:
    if 0x70 <= key <= 0x87:
        return f"F{key - 0x70 + 1}"
    if 0x30 <= key <= 0x39 or 0x41 <= key <= 0x5A:
        return chr(key)
    return {8: "Backspace", 9: "Tab", 13: "Enter", 27: "Esc", 32: "Space",
            45: "Insert", 46: "Delete"}.get(key, f"VK_{key:02X}")


def bind_hotkey(user32) -> None:
    def down(key):
        return user32.GetAsyncKeyState(key) & 0x8000

    while True:
        # 避免将启动脚本时仍按住的回车当作快捷键。
        while any(down(key) for key in MAIN_KEYS):
            time.sleep(0.01)
        print("Press a hotkey to toggle KEEP for this raid: ", flush=True)
        while True:
            key = next((key for key in MAIN_KEYS if down(key)), None)
            if key is not None:
                break
            time.sleep(0.01)
        flags = MOD_NOREPEAT
        names = []
        for name, flag, codes in MODIFIERS:
            if any(down(code) for code in codes):
                flags |= flag
                names.append(name)
        label = "+".join(names + [key_name(key)])
        while down(key):
            time.sleep(0.01)
        if key == 0x7B:
            log.error("F12 is reserved by Windows. Choose another hotkey.")
            continue
        if user32.RegisterHotKey(None, HOTKEY_ID, flags, key):
            log.info("Bound %s. Unmarked raids will FORCE CLOSE Tarkov at raid end.", label)
            return
        log.error("Cannot bind %s (Windows error %d). Try another hotkey.",
                  label, ctypes.get_last_error())


def find_logs() -> Path:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, STEAM_KEY, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        location, _ = winreg.QueryValueEx(key, "InstallLocation")
    if not isinstance(location, str) or not Path(location).is_absolute():
        raise ValueError("Invalid Steam InstallLocation for Escape from Tarkov")
    build = Path(location) / "build"
    logs = build / "Logs"
    if not (build / GAME_EXE).is_file():
        raise FileNotFoundError(build / GAME_EXE)
    if not logs.is_dir():
        raise FileNotFoundError(logs)
    return logs


def clean_old_logs(logs: Path) -> None:
    today = date.today()
    # 不递归删除目录，不跟随符号链接、目录联接等重解析点。
    if logs.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        log.warning("Skipping cleanup of redirected log directory: %s", logs)
        return
    root = logs.resolve(strict=True)
    for folder in root.iterdir():
        match = SESSION.fullmatch(folder.name)
        if not match:
            continue
        try:
            started = date(*map(int, match.groups()[:3]))
        except ValueError:
            continue
        if started >= today:
            continue
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if folder.resolve(strict=True).parent != root:
                continue
            prefix = folder.name[4:] + " "
            for path in folder.iterdir():
                if not path.name.startswith(prefix) or path.suffix.lower() != ".log":
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    # 旧会话跨过午夜时保留今天仍有写入的文件。
                    if date.fromtimestamp(info.st_mtime) < today:
                        path.unlink()
                except OSError as error:
                    log.warning("Could not remove old log %s: %s", path, error)
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError as error:
            log.warning("Could not clean log folder %s: %s", folder, error)


class ProcessEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    )


def process_exists(exe: str) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ("Process32FirstW", "Process32NextW"):
        function = getattr(kernel32, name)
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
        function.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise RuntimeError(f"Process check failed (Windows error {ctypes.get_last_error()})")
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            if entry.szExeFile.casefold() == exe.casefold():
                return True
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES is the normal end of enumeration.
            raise RuntimeError(f"Process check failed (Windows error {error})")
        return False
    finally:
        if not kernel32.CloseHandle(snapshot):
            raise RuntimeError(f"Snapshot close failed (Windows error {ctypes.get_last_error()})")


def stop_tarkov() -> None:
    if not process_exists(GAME_EXE):
        return
    taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
    result = subprocess.run(
        [str(taskkill), "/F", "/IM", GAME_EXE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    # 检查与执行之间游戏可能已自行退出。
    if result.returncode and process_exists(GAME_EXE):
        raise RuntimeError(f"taskkill failed for {GAME_EXE} (exit code {result.returncode})")


def load_display_api(user32):
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    handle, integer, uint = wintypes.HANDLE, ctypes.c_int, wintypes.UINT
    text, rect = wintypes.LPCWSTR, ctypes.POINTER(wintypes.RECT)
    user32.CreateWindowExW.argtypes = [uint, text, text, uint] + [integer]*4 + [handle]*4
    user32.CreateWindowExW.restype = handle
    user32.SetLayeredWindowAttributes.argtypes = [handle, uint, ctypes.c_ubyte, uint]
    user32.SetWindowPos.argtypes = [handle, handle] + [integer]*4 + [uint]
    user32.ShowWindow.argtypes = [handle, integer]
    user32.DestroyWindow.argtypes = [handle]
    user32.SendMessageW.argtypes = [handle, uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.GetSystemMetrics.argtypes = [integer]
    user32.GetDC.argtypes = [handle]
    user32.GetDC.restype = handle
    user32.ReleaseDC.argtypes = [handle, handle]
    user32.FillRect.argtypes = [handle, rect, handle]
    user32.DrawTextW.argtypes = [handle, text, integer, rect, uint]
    gdi.CreateCompatibleDC.argtypes = [handle]
    gdi.CreateCompatibleBitmap.argtypes = [handle, integer, integer]
    gdi.CreateFontW.argtypes = [integer]*5 + [uint]*8 + [text]
    gdi.CreateSolidBrush.argtypes = [uint]
    gdi.SelectObject.argtypes = [handle, handle]
    for func in (gdi.CreateCompatibleDC, gdi.CreateCompatibleBitmap, gdi.CreateFontW,
                 gdi.CreateSolidBrush, gdi.SelectObject):
        func.restype = handle
    gdi.SetTextColor.argtypes = [handle, uint]
    gdi.SetBkMode.argtypes = [handle, integer]
    gdi.DeleteObject.argtypes = [handle]
    gdi.DeleteDC.argtypes = [handle]
    return gdi


class StatusWindow:
    WIDTH, HEIGHT = 148, 48
    MARGIN = 1
    COLOR_KEY = 0x201913  # 位图底色由分层窗口完全透明化。
    LWA_COLORKEY = 0x0001
    # 分层、鼠标穿透、工具窗、不激活、置顶。STATIC 使用位图，不进入游戏进程。
    EX_STYLE = 0x80000 | 0x20 | 0x80 | 0x08000000 | 0x8
    STM_SETIMAGE = 0x0172
    HWND_TOPMOST = -1
    SWP_SHOW_NOACTIVATE = 0x0040 | 0x0010

    def __init__(self, user32):
        self.ui = user32
        self.gdi = load_display_api(user32)
        self.message = wintypes.MSG()
        self.images = {}
        self.hwnd = user32.CreateWindowExW(
            self.EX_STYLE, "STATIC", "", 0x80000000 | 0x0E, 0, 0,
            self.WIDTH, self.HEIGHT, None, None, None, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not user32.SetLayeredWindowAttributes(self.hwnd, self.COLOR_KEY, 0, self.LWA_COLORKEY):
                raise ctypes.WinError(ctypes.get_last_error())
            # Windows COLORREF 按 BGR 排列。
            self.images[False] = self.render("BLOCKED", 0x5050FF)
            self.images[True] = self.render("ALLOWED", 0x87ED45)
        except BaseException:
            self.close()
            raise

    def render(self, label, color):
        ui, gdi = self.ui, self.gdi
        screen = ui.GetDC(None)
        if not screen:
            raise ctypes.WinError(ctypes.get_last_error())
        dc = gdi.CreateCompatibleDC(screen)
        image = gdi.CreateCompatibleBitmap(screen, self.WIDTH, self.HEIGHT)
        ui.ReleaseDC(None, screen)
        font = gdi.CreateFontW(-23, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 4, 0,
                               "Microsoft YaHei UI")
        brush = gdi.CreateSolidBrush(self.COLOR_KEY)
        bounds = wintypes.RECT(0, 0, self.WIDTH, self.HEIGHT)
        try:
            if not (dc and image and font and brush and gdi.SelectObject(dc, image)
                    and gdi.SelectObject(dc, font)):
                raise OSError("Could not allocate raid status graphics")
            if not ui.FillRect(dc, ctypes.byref(bounds), brush):
                raise OSError("Could not draw raid status background")
            gdi.SetBkMode(dc, 1)
            gdi.SetTextColor(dc, color)
            if not ui.DrawTextW(dc, label, -1, ctypes.byref(bounds), 0x25):
                raise OSError("Could not draw raid status text")
        except BaseException:
            gdi.DeleteDC(dc)
            gdi.DeleteObject(image)
            raise
        else:
            gdi.DeleteDC(dc)
        finally:
            gdi.DeleteObject(font)
            gdi.DeleteObject(brush)
        return image

    def show(self, marked: bool) -> None:
        self.ui.SendMessageW(self.hwnd, self.STM_SETIMAGE, 0, self.images[marked])
        x = self.ui.GetSystemMetrics(0) - self.WIDTH - self.MARGIN
        y = self.ui.GetSystemMetrics(1) - self.HEIGHT - self.MARGIN
        if not self.ui.SetWindowPos(self.hwnd, self.HWND_TOPMOST, x, y,
                                    self.WIDTH, self.HEIGHT, self.SWP_SHOW_NOACTIVATE):
            raise ctypes.WinError(ctypes.get_last_error())
        self.pump()

    def pump(self) -> None:
        while self.ui.PeekMessageW(ctypes.byref(self.message), self.hwnd, 0, 0, PM_REMOVE):
            if self.message.message == 0x0012:  # WM_QUIT
                raise KeyboardInterrupt
            self.ui.DispatchMessageW(ctypes.byref(self.message))

    def hide(self) -> None:
        self.ui.ShowWindow(self.hwnd, 0)

    def close(self) -> None:
        self.ui.SendMessageW(self.hwnd, self.STM_SETIMAGE, 0, 0)
        self.ui.DestroyWindow(self.hwnd)
        for image in self.images.values():
            self.gdi.DeleteObject(image)


def is_raid_start(line: bytes) -> bool:
    return b"|output|application|GameStarted:" in line


def is_raid_end(line: bytes) -> bool:
    # 本地结算可能重复打印调用栈；若没有调用栈，仍可识别结算请求。
    return line.startswith(b"EFT.LocalPlayer:OnGameSessionEnd(") or (
        b"|output|backend|---> Request HTTPS" in line and b"/client/match/local/end." in line
    )


class Raid:
    def __init__(self, user32, status: StatusWindow):
        self.user32 = user32
        self.status = status
        self.message = wintypes.MSG()
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.marked = False
        self.status.hide()

    def read_hotkeys(self) -> None:
        while self.user32.PeekMessageW(ctypes.byref(self.message), None,
                                      WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
            if self.message.message != WM_HOTKEY:
                raise KeyboardInterrupt
            if self.active and self.message.wParam == HOTKEY_ID:
                self.marked = not self.marked
                self.status.show(self.marked)
                log.info("Raid marked: KEEP Tarkov." if self.marked
                         else "Mark cancelled: FORCE CLOSE at raid end.")

    def start(self) -> None:
        self.reset()
        self.read_hotkeys()
        self.active = True
        self.status.show(False)
        log.info("Raid started.")

    def handle_line(self, line: bytes) -> None:
        if is_raid_start(line):
            self.start()
        elif self.active and is_raid_end(line):
            # 先处理同一轮询周期内已排队的按键，在执行外部命令前消费本局。
            self.read_hotkeys()
            keep = self.marked
            self.reset()
            if keep:
                log.info("Raid ended: keeping Tarkov open.")
                return
            try:
                stop_tarkov()
                log.info("Unmarked raid ended: stop request handled.")
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                log.error("Could not stop Tarkov: %s", error)


def latest_session(logs: Path):
    # 小时可能为一位数，按日期时间分量比较，避免把早晨排在晚上之后。
    latest = None
    stamp = ()
    for folder in logs.iterdir():
        match = SESSION.fullmatch(folder.name)
        if match:
            key = tuple(map(int, match.groups()))
            if key > stamp and folder.is_dir():
                latest, stamp = folder, key
    return latest, stamp


class LogTail:
    def __init__(self, logs: Path, raid: Raid):
        self.raid = raid
        self.logs = logs
        self.root_stamp = None
        self.session = None
        self.latest_time = ()
        self.session_stamp = None
        self.path = None
        self.offset = 0
        self.partial = b""
        self.refresh()
        if self.path:
            self.resume()

    def resume(self) -> None:
        # 从末尾向前找最近的开局或结算。历史记录只用于恢复状态，不执行动作。
        with self.path.open("rb") as stream:
            self.offset = position = stream.seek(0, os.SEEK_END)
            suffix = b""
            while position:
                size = min(position, 65536)
                position -= size
                stream.seek(position)
                lines = (stream.read(size) + suffix).split(b"\n")
                if position + size == self.offset:
                    self.partial = lines.pop()
                suffix = lines.pop(0) if position and lines else b""
                for line in reversed(lines):
                    if is_raid_end(line):
                        return
                    if is_raid_start(line):
                        self.raid.start()
                        return

    def refresh(self) -> None:
        root_stamp = self.logs.stat().st_mtime_ns
        if root_stamp != self.root_stamp:
            folder, timestamp = latest_session(self.logs)
            if timestamp > self.latest_time:
                self.raid.reset()
                self.latest_time = timestamp
                self.session = folder
                self.session_stamp = None
            self.root_stamp = root_stamp
        if not self.session:
            return
        try:
            stamp = self.session.stat().st_mtime_ns
        except FileNotFoundError:
            self.raid.reset()
            self.session = self.path = None
            return
        if stamp == self.session_stamp:
            return
        current = max(self.session.glob("* output_*.log"), default=None)
        if current != self.path:
            self.path = current
            self.offset = 0
            self.partial = b""
        self.session_stamp = stamp

    def poll(self) -> None:
        self.refresh()
        if not self.path:
            return
        with self.path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            if size < self.offset:
                self.raid.reset()
                self.offset = 0
                self.partial = b""
            if size == self.offset:
                return
            stream.seek(self.offset)
            while self.offset < size:
                chunk = stream.read(min(65536, size - self.offset))
                if not chunk:
                    break
                self.offset += len(chunk)
                lines = (self.partial + chunk).split(b"\n")
                self.partial = lines.pop()
                for line in lines:
                    if line:
                        self.raid.handle_line(line.rstrip(b"\r"))


def watch_logs(logs: Path, user32, status: StatusWindow) -> None:
    raid = Raid(user32, status)
    tail = LogTail(logs, raid)
    last_error = None
    deadline = time.monotonic()
    while True:
        try:
            raid.read_hotkeys()
            tail.poll()
            status.pump()
            last_error = None
        except OSError as error:
            if str(error) != last_error:
                last_error = str(error)
                log.error("Log read failed, retrying: %s", error)
        # 用固定节拍抵消唤醒延迟，处理超时时跳过已错过的轮次。
        deadline += POLL_SECONDS
        now = time.monotonic()
        if deadline > now:
            time.sleep(deadline - now)
        else:
            deadline = now


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    try:
        ensure_dependencies()
        logs = find_logs()
        try:
            clean_old_logs(logs)
        except OSError as error:
            log.warning("Could not complete log cleanup: %s", error)
        user32 = load_user32()
        bind_hotkey(user32)
        try:
            status = StatusWindow(user32)
            try:
                watch_logs(logs, user32, status)
            finally:
                status.close()
        finally:
            if not user32.UnregisterHotKey(None, HOTKEY_ID):
                log.error("Could not release hotkey (Windows error %d)", ctypes.get_last_error())
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, ImportError, subprocess.CalledProcessError) as error:
        log.error("Cannot start Tarkov log monitor: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
