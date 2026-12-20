"""
Windows-API über ctypes: alle Prototypen, Strukturen und kleinen Helfer an einer Stelle.

Die DLLs werden hier mit eigenen Prototypen geladen (ctypes.WinDLL statt ctypes.windll),
damit sie sich nicht mit denen anderer Bibliotheken (z.B. pystray) in die Quere kommen.
"""

import ctypes
import ctypes.wintypes as wt
import os

import numpy as np

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
shcore = ctypes.WinDLL("shcore")
ntdll = ctypes.WinDLL("ntdll")

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT),
                                     wt.LPARAM)

WM_QUIT, WM_TIMER, WM_HOTKEY = 0x0012, 0x0113, 0x0312
WM_APP = 0x8000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ALREADY_EXISTS = 183


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


def _declare(dll, restype, name, *argtypes):
    """Prototyp festlegen. Ohne ihn schneidet ctypes 64-Bit-Handles auf 32 Bit ab."""
    try:
        func = getattr(dll, name)
    except AttributeError:  # gibt es erst in neueren Windows-Versionen
        return
    func.restype = restype
    func.argtypes = argtypes


_int, _P = ctypes.c_int, ctypes.POINTER
for _args in (
    (user32, wt.HWND, "GetForegroundWindow"),
    (user32, wt.DWORD, "GetWindowThreadProcessId", wt.HWND, _P(wt.DWORD)),
    (user32, _int, "GetWindowTextW", wt.HWND, wt.LPWSTR, _int),
    (user32, _int, "GetWindowTextLengthW", wt.HWND),
    (user32, _int, "GetClassNameW", wt.HWND, wt.LPWSTR, _int),
    (user32, wt.BOOL, "GetWindowRect", wt.HWND, _P(wt.RECT)),
    (user32, wt.BOOL, "IsZoomed", wt.HWND),
    (user32, wt.HWND, "WindowFromPoint", wt.POINT),
    (user32, wt.HWND, "GetAncestor", wt.HWND, wt.UINT),
    (user32, wt.HANDLE, "MonitorFromWindow", wt.HWND, wt.DWORD),
    (user32, wt.HANDLE, "MonitorFromPoint", wt.POINT, wt.DWORD),
    (user32, wt.BOOL, "GetMonitorInfoW", wt.HANDLE, _P(MONITORINFO)),
    (user32, wt.BOOL, "EnumDisplayMonitors", wt.HDC, ctypes.c_void_p, MONITORENUMPROC, wt.LPARAM),
    (user32, wt.BOOL, "GetCursorPos", _P(wt.POINT)),
    (user32, wt.BOOL, "SetProcessDpiAwarenessContext", ctypes.c_void_p),
    (user32, LRESULT, "DefWindowProcW", wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM),
    (user32, wt.ATOM, "RegisterClassExW", _P(WNDCLASSEXW)),
    (user32, wt.BOOL, "UnregisterClassW", wt.LPCWSTR, wt.HINSTANCE),
    (user32, wt.HWND, "CreateWindowExW", wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, _int, _int,
     _int, _int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID),
    (user32, wt.BOOL, "DestroyWindow", wt.HWND),
    (user32, wt.BOOL, "ShowWindow", wt.HWND, _int),
    (user32, wt.BOOL, "SetWindowPos", wt.HWND, wt.HWND, _int, _int, _int, _int, wt.UINT),
    (user32, wt.BOOL, "SetWindowDisplayAffinity", wt.HWND, wt.DWORD),
    (user32, wt.BOOL, "UpdateLayeredWindow", wt.HWND, wt.HDC, _P(wt.POINT), _P(wt.SIZE), wt.HDC,
     _P(wt.POINT), wt.COLORREF, _P(BLENDFUNCTION), wt.DWORD),
    (user32, ctypes.c_size_t, "SetTimer", wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p),
    (user32, wt.BOOL, "KillTimer", wt.HWND, ctypes.c_size_t),
    (user32, _int, "GetMessageW", _P(wt.MSG), wt.HWND, wt.UINT, wt.UINT),
    (user32, wt.BOOL, "PeekMessageW", _P(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT),
    (user32, wt.BOOL, "TranslateMessage", _P(wt.MSG)),
    (user32, LRESULT, "DispatchMessageW", _P(wt.MSG)),
    (user32, wt.BOOL, "PostMessageW", wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM),
    (user32, wt.BOOL, "PostThreadMessageW", wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM),
    (user32, wt.BOOL, "RegisterHotKey", wt.HWND, _int, wt.UINT, wt.UINT),
    (user32, wt.BOOL, "UnregisterHotKey", wt.HWND, _int),
    (user32, wt.HANDLE, "SetWindowsHookExW", _int, HOOKPROC, wt.HINSTANCE, wt.DWORD),
    (user32, wt.BOOL, "UnhookWindowsHookEx", wt.HANDLE),
    (user32, LRESULT, "CallNextHookEx", wt.HANDLE, _int, wt.WPARAM, wt.LPARAM),
    (user32, _int, "MessageBoxW", wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT),
    (kernel32, wt.HANDLE, "OpenProcess", wt.DWORD, wt.BOOL, wt.DWORD),
    (kernel32, wt.BOOL, "GetExitCodeProcess", wt.HANDLE, _P(wt.DWORD)),
    (kernel32, wt.BOOL, "QueryFullProcessImageNameW", wt.HANDLE, wt.DWORD, wt.LPWSTR,
     _P(wt.DWORD)),
    (kernel32, wt.BOOL, "CloseHandle", wt.HANDLE),
    (kernel32, wt.HANDLE, "CreateMutexW", ctypes.c_void_p, wt.BOOL, wt.LPCWSTR),
    (kernel32, wt.HINSTANCE, "GetModuleHandleW", wt.LPCWSTR),
    (kernel32, wt.DWORD, "GetCurrentThreadId"),
    (gdi32, wt.HBITMAP, "CreateDIBSection", wt.HDC, ctypes.c_void_p, wt.UINT,
     _P(ctypes.c_void_p), wt.HANDLE, wt.DWORD),
    (gdi32, wt.HDC, "CreateCompatibleDC", wt.HDC),
    (gdi32, wt.HANDLE, "SelectObject", wt.HDC, wt.HANDLE),
    (gdi32, wt.BOOL, "DeleteObject", wt.HANDLE),
    (gdi32, wt.BOOL, "DeleteDC", wt.HDC),
    (shcore, ctypes.c_long, "GetDpiForMonitor", wt.HANDLE, _int, _P(wt.UINT), _P(wt.UINT)),
    (shcore, ctypes.c_long, "SetProcessDpiAwareness", _int),
    (ntdll, ctypes.c_long, "NtSetInformationProcess", wt.HANDLE, _int, ctypes.c_void_p, wt.ULONG),
):
    _declare(*_args)


# ---------------------------------------------------------------- Prozesse

def pid_alive(pid: int) -> bool:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = wt.DWORD()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                    and code.value == STILL_ACTIVE)
    finally:
        kernel32.CloseHandle(handle)


def process_exe(pid: int) -> str:
    """Dateiname des Programms in Kleinbuchstaben, "" wenn nicht ermittelbar."""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(handle)


def set_low_io_priority(proc):
    """Festplatten-Priorität eines Popen-Prozesses auf "niedrig" setzen."""
    value = wt.ULONG(1)
    ntdll.NtSetInformationProcess(int(proc._handle), 33, ctypes.byref(value), 4)


class SingleInstance:
    """Benannte Sperre: Nur ein Programm gleichzeitig bekommt sie (`acquired`)."""

    def __init__(self, name):
        self._handle = kernel32.CreateMutexW(None, False, f"Local\\{name}")
        self.acquired = ctypes.get_last_error() != ERROR_ALREADY_EXISTS

    def release(self):
        if self._handle:
            kernel32.CloseHandle(self._handle)
            self._handle = None


# ---------------------------------------------------------------- Fenster und Monitore

def foreground_window():
    """(Fenster, Prozess-ID) im Vordergrund, (None, 0) wenn es keins gibt."""
    hwnd = user32.GetForegroundWindow()
    pid = wt.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return hwnd, pid.value


def window_title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def monitor_info(hmon) -> MONITORINFO:
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(hmon, ctypes.byref(info))
    return info


def monitors():
    """[(Handle, MONITORINFO)], Hauptmonitor zuerst."""
    handles = []
    callback = MONITORENUMPROC(lambda h, dc, rect, param: handles.append(h) or True)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return sorted(((h, monitor_info(h)) for h in handles), key=lambda x: not x[1].dwFlags & 1)


def monitor_scale(hmon) -> float:
    """Anzeigeskalierung, 1.25 = 125 %."""
    x, y = wt.UINT(96), wt.UINT(96)
    shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(x), ctypes.byref(y))
    return (x.value or 96) / 96


def fullscreen_app(hwnd=None) -> bool:
    """True, wenn das Fenster (Standard: das im Vordergrund) seinen ganzen Monitor bedeckt,
    also z.B. ein Spiel im Vollbild. Maximierte Fenster zählen nicht (bei ausgeblendeter
    Taskleiste sind sie auch bildfüllend)."""
    hwnd = hwnd or user32.GetForegroundWindow()
    if not hwnd:
        return False
    cls = ctypes.create_unicode_buffer(32)
    user32.GetClassNameW(hwnd, cls, 32)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd") or user32.IsZoomed(hwnd):
        return False
    r = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return False
    m = monitor_info(user32.MonitorFromWindow(hwnd, 2)).rcMonitor
    return (r.left, r.top, r.right, r.bottom) == (m.left, m.top, m.right, m.bottom)


def enable_dpi_awareness():
    """Dem System sagen, dass wir hohe DPI selbst beherrschen. Sonst zeichnet Windows
    Tray-Symbol und Menüs klein und vergrößert sie danach unscharf (z.B. bei 125 %)."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-Monitor V2
    except (AttributeError, OSError):
        try:
            shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass


def messages():
    """Nachrichtenschleife des aktuellen Threads, bis WM_QUIT kommt."""
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        yield msg


def dispatch(msg):
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))


def bgra_premultiplied(image) -> np.ndarray:
    """PIL-Bild (RGBA) in das Format, das UpdateLayeredWindow erwartet."""
    px = np.asarray(image, dtype=np.float32)
    alpha = px[..., 3:4]
    bgra = np.concatenate([px[..., 2::-1] * (alpha / 255), alpha], axis=2)
    return np.ascontiguousarray(bgra.round().astype(np.uint8))


class OverlayWindow:
    """Rahmenloses Fenster mit Transparenz, immer ganz oben. Klicks gehen hindurch, und es
    bekommt nie den Fokus. Muss in dem Thread benutzt werden, der es erstellt hat."""

    # LAYERED | TRANSPARENT (Klicks gehen durch) | TOPMOST | TOOLWINDOW | NOACTIVATE
    EX_STYLE = 0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000
    WS_POPUP = 0x80000000
    KEEP = 0x1 | 0x2 | 0x10  # SWP_NOSIZE | NOMOVE | NOACTIVATE

    def __init__(self, class_name):
        self._class = class_name
        self._hinst = kernel32.GetModuleHandleW(None)
        self._proc = WNDPROC(lambda h, m, w, l: user32.DefWindowProcW(h, m, w, l))
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc,
                         hInstance=self._hinst, lpszClassName=class_name)
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(self.EX_STYLE, class_name, "Replay-Recorder",
                                           self.WS_POPUP, 0, 0, 1, 1, None, None,
                                           self._hinst, None)
        if not self.hwnd:
            raise OSError("Fenster konnte nicht erstellt werden")

    def hide_from_capture(self) -> bool:
        """Fenster aus Bildschirmaufnahmen heraushalten (ab Windows 10 2004)."""
        return bool(user32.SetWindowDisplayAffinity(self.hwnd, 0x11))

    def draw(self, image, x, y, opacity=255):
        """Bild zeigen. Danach liegt das Fenster ganz oben."""
        data = bgra_premultiplied(image)
        h, w = data.shape[:2]
        header = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w,
                                  biHeight=-h, biPlanes=1, biBitCount=32)
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits),
                                        None, 0)
        if not bitmap:
            raise OSError("Bild konnte nicht erstellt werden")
        ctypes.memmove(bits, data.ctypes.data, data.nbytes)
        hdc = gdi32.CreateCompatibleDC(None)
        old = gdi32.SelectObject(hdc, bitmap)
        try:
            user32.UpdateLayeredWindow(
                self.hwnd, None, ctypes.byref(wt.POINT(x, y)), ctypes.byref(wt.SIZE(w, h)), hdc,
                ctypes.byref(wt.POINT(0, 0)), 0,
                ctypes.byref(BLENDFUNCTION(0, 0, opacity, 1)), 2)
        finally:
            gdi32.SelectObject(hdc, old)
            gdi32.DeleteDC(hdc)
            gdi32.DeleteObject(bitmap)
        self.to_top(show=True)

    def to_top(self, show=False):
        user32.SetWindowPos(self.hwnd, wt.HWND(-1), 0, 0, 0, 0, self.KEEP | (0x40 if show else 0))

    def hide(self):
        user32.ShowWindow(self.hwnd, 0)

    def set_timer(self, timer_id, milliseconds):
        user32.SetTimer(self.hwnd, timer_id, int(milliseconds), None)

    def kill_timer(self, timer_id):
        user32.KillTimer(self.hwnd, timer_id)

    def post(self, message):
        """Nachricht an die Schleife des Fensters schicken (aus jedem Thread erlaubt)."""
        user32.PostMessageW(self.hwnd, message, 0, 0)

    def destroy(self):
        user32.DestroyWindow(self.hwnd)
        user32.UnregisterClassW(self._class, self._hinst)
