"""Captura da área visível e janela transparente do Modo Gaming no Windows."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import os
import struct

from PIL import Image

from pipeline import UserError


def bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    return fn


user = c.WinDLL("user32", use_last_error=True)
gdi = c.WinDLL("gdi32", use_last_error=True)
ptr = c.c_void_p
hwnd = w.HWND
integer = c.c_int
window_cb = c.WINFUNCTYPE(w.BOOL, hwnd, w.LPARAM)
monitor_cb = c.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, c.POINTER(w.RECT), w.LPARAM)
bind(user, "EnumWindows", w.BOOL, window_cb, w.LPARAM)
bind(user, "EnumDisplayMonitors", w.BOOL, w.HDC, ptr, monitor_cb, w.LPARAM)
bind(user, "GetMonitorInfoW", w.BOOL, w.HMONITOR, ptr)
bind(user, "MonitorFromRect", w.HMONITOR, ptr, w.DWORD)
bind(user, "GetWindowTextW", integer, hwnd, w.LPWSTR, integer)
bind(user, "GetWindowThreadProcessId", w.DWORD, hwnd, c.POINTER(w.DWORD))
bind(user, "GetClientRect", w.BOOL, hwnd, c.POINTER(w.RECT))
bind(user, "ClientToScreen", w.BOOL, hwnd, c.POINTER(w.POINT))
bind(user, "GetForegroundWindow", hwnd)
bind(user, "IsWindowVisible", w.BOOL, hwnd)
bind(user, "IsIconic", w.BOOL, hwnd)
bind(user, "SetThreadDpiAwarenessContext", ptr, ptr)
bind(user, "GetDC", w.HDC, hwnd)
bind(user, "ReleaseDC", integer, hwnd, w.HDC)
bind(user, "CreateWindowExW", hwnd, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, integer, integer,
     integer, integer, hwnd, ptr, ptr, ptr)
bind(user, "SetWindowDisplayAffinity", w.BOOL, hwnd, w.DWORD)
bind(user, "ShowWindow", w.BOOL, hwnd, integer)
bind(user, "SetWindowPos", w.BOOL, hwnd, hwnd, integer, integer, integer, integer, w.UINT)
bind(user, "DestroyWindow", w.BOOL, hwnd)
bind(user, "UpdateLayeredWindow", w.BOOL, hwnd, w.HDC, ptr, ptr, w.HDC, ptr, w.DWORD, ptr, w.DWORD)
bind(user, "RegisterHotKey", w.BOOL, hwnd, integer, w.UINT, w.UINT)
bind(user, "UnregisterHotKey", w.BOOL, hwnd, integer)
bind(user, "PeekMessageW", w.BOOL, ptr, hwnd, w.UINT, w.UINT, w.UINT)
bind(user, "DispatchMessageW", w.LPARAM, ptr)
bind(gdi, "CreateCompatibleDC", w.HDC, w.HDC)
bind(gdi, "CreateDIBSection", w.HBITMAP, w.HDC, ptr, w.UINT, ptr, ptr, w.DWORD)
bind(gdi, "SelectObject", ptr, w.HDC, ptr)
bind(gdi, "DeleteObject", w.BOOL, ptr)
bind(gdi, "DeleteDC", w.BOOL, w.HDC)
bind(gdi, "BitBlt", w.BOOL, w.HDC, integer, integer, integer, integer, w.HDC, integer, integer, w.DWORD)


@contextmanager
def physical_pixels():
    previous = user.SetThreadDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2
    try:
        yield
    finally:
        if previous:
            user.SetThreadDpiAwarenessContext(previous)


def owner(handle):
    pid = w.DWORD()
    user.GetWindowThreadProcessId(handle, c.byref(pid))
    return pid.value


def sources():
    result = []

    @monitor_cb
    def monitor(handle, dc, rect, data):
        r = rect.contents
        result.append({"id": f"screen:{handle}", "name": f"Monitor {len(result)+1} · {r.right-r.left} × {r.bottom-r.top}",
                       "rect": (r.left, r.top, r.right, r.bottom)})
        return True

    @window_cb
    def window(handle, data):
        title, rect = c.create_unicode_buffer(512), w.RECT()
        if (user.IsWindowVisible(handle) and owner(handle) != os.getpid()
                and user.GetWindowTextW(handle, title, len(title)) and user.GetClientRect(handle, c.byref(rect))
                and rect.right >= 100 and rect.bottom >= 60 and title.value != "Program Manager"):
            result.append({"id": f"window:{handle}:{owner(handle)}", "name": title.value})
        return True

    with physical_pixels():
        user.EnumDisplayMonitors(None, None, monitor, 0)
        user.EnumWindows(window, 0)
    return result


class MonitorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT),
                ("flags", w.DWORD), ("device", w.WCHAR * 32)]


class DisplayAdapter(c.Structure):
    _fields_ = [("device", w.WCHAR * 32), ("handle", w.UINT), ("luid", w.DWORD * 2), ("source", w.UINT)]


def covers_monitor(rect):
    """Confere a área inteira da janela inclusive quando o OCR usa só a faixa inferior."""
    monitor = user.MonitorFromRect(c.byref(w.RECT(*rect)), 0)
    info = MonitorInfo(c.sizeof(MonitorInfo))
    if not monitor or not user.GetMonitorInfoW(monitor, c.byref(info)):
        return False
    m = info.monitor
    return rect == (m.left, m.top, m.right, m.bottom)


def capture_blocked(rect):
    """Verifica a saída real. O tamanho de uma janela sem bordas também pode ser o do monitor."""
    monitor = user.MonitorFromRect(c.byref(w.RECT(*rect)), 0)
    info = MonitorInfo(c.sizeof(MonitorInfo))
    if not monitor or not user.GetMonitorInfoW(monitor, c.byref(info)):
        return False
    try:
        open_adapter = gdi.D3DKMTOpenAdapterFromGdiDisplayName
        check = gdi.D3DKMTCheckVidPnExclusiveOwnership
        close = gdi.D3DKMTCloseAdapter
    except AttributeError:
        return False
    adapter = DisplayAdapter(info.device)
    if open_adapter(c.byref(adapter)) != 0:
        return False
    try:
        params = (w.UINT * 2)(adapter.handle, adapter.source)
        status = check(params) & 0xffffffff
        return status in (
            0xC01E0342,  # STATUS_GRAPHICS_VIDPN_SOURCE_IN_USE
            0xC01E0006,  # STATUS_GRAPHICS_PRESENT_OCCLUDED (Direct3D 9 em tela cheia)
        )
    finally:
        close(c.byref(w.UINT(adapter.handle)))


def bounds(source, area):
    if "rect" in source:
        info = (w.LONG * 10)()
        info[0] = c.sizeof(info)
        if not user.GetMonitorInfoW(int(source["id"].split(":")[1]), info):
            raise UserError("O monitor foi desconectado. Atualize a lista de telas.")
        x, y, right, bottom = info[1:5]
    else:
        _, handle, pid = source["id"].split(":")
        handle = int(handle)
        if owner(handle) != int(pid):
            raise UserError("A janela foi fechada. Atualize a lista para selecionar outra.")
        if user.GetForegroundWindow() != handle or user.IsIconic(handle) or not user.IsWindowVisible(handle):
            return None
        origin, rect = w.POINT(), w.RECT()
        if not user.GetClientRect(handle, c.byref(rect)) or not user.ClientToScreen(handle, c.byref(origin)):
            return None
        x, y = origin.x, origin.y
        right, bottom = x + rect.right, y + rect.bottom
    if area == "bottom":
        y += (bottom - y) * 3 // 5
    if right - x < 40 or bottom - y < 20:
        return None
    return x, y, right, bottom


@contextmanager
def bitmap(width, height):
    # DIB de cima para baixo, 32 bits por pixel. Não copia os outros monitores.
    info = struct.pack("<IiiHH6I", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ptr()
    dc = gdi.CreateCompatibleDC(None)
    handle = gdi.CreateDIBSection(dc, info, 0, c.byref(bits), None, 0)
    old = gdi.SelectObject(dc, handle) if handle else None
    try:
        if not old or not bits.value:
            raise c.WinError(c.get_last_error())
        yield dc, bits
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if handle:
            gdi.DeleteObject(handle)
        if dc:
            gdi.DeleteDC(dc)


def capture(rect):
    x, y, right, bottom = rect
    width, height = right - x, bottom - y
    with bitmap(width, height) as (dc, bits):
        screen = user.GetDC(None)
        try:
            if not screen or not gdi.BitBlt(dc, 0, 0, width, height, screen, x, y, 0x00CC0020):
                raise UserError("Falha ao capturar a tela. Tente usar o jogo em janela sem bordas.")
            gdi.GdiFlush()
            return Image.frombytes("RGB", (width, height), c.string_at(bits, width * height * 4), "raw", "BGRX")
        finally:
            if screen:
                user.ReleaseDC(None, screen)


class Overlay:
    """Janela sem foco, fora do Alt+Tab e transparente aos cliques. Pertence à thread de captura."""

    def __enter__(self):
        # LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW | TOPMOST
        flags = 0x80000 | 0x20 | 0x8000000 | 0x80 | 0x8
        self.handle = user.CreateWindowExW(flags, "STATIC", "", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        if not user.SetWindowDisplayAffinity(self.handle, 0x11):  # WDA_EXCLUDEFROMCAPTURE
            user.DestroyWindow(self.handle)
            raise UserError("O Windows não conseguiu separar a tradução da captura. Use o Windows 10 atualizado ou 11.")
        self.hotkey = bool(user.RegisterHotKey(None, 1, 0x4003, 0x77))  # Ctrl+Alt+F8, sem repetição
        return self

    def pump(self):
        message = w.MSG()
        while user.PeekMessageW(c.byref(message), None, 0, 0, 1):
            if message.message == 0x0312 and message.wParam == 1:
                return False
            user.DispatchMessageW(c.byref(message))
        return True

    def hide(self):
        user.ShowWindow(self.handle, 0)

    def show(self, origin, image):
        with bitmap(*image.size) as (dc, bits):
            raw = image.convert("RGBa").tobytes("raw", "BGRa")
            c.memmove(bits, raw, len(raw))
            blend = (c.c_ubyte * 4)(0, 0, 255, 1)
            if not user.UpdateLayeredWindow(self.handle, None, c.byref(w.POINT(*origin)),
                                            c.byref(w.SIZE(*image.size)), dc, c.byref(w.POINT()), 0, blend, 2):
                raise c.WinError(c.get_last_error())
        # Reposiciona no topo após o jogo voltar ao primeiro plano, sem roubar o foco.
        if not user.SetWindowPos(self.handle, -1, 0, 0, 0, 0, 0x0013 | 0x0040):
            raise c.WinError(c.get_last_error())

    def __exit__(self, *args):
        if self.hotkey:
            user.UnregisterHotKey(None, 1)
        user.DestroyWindow(self.handle)
