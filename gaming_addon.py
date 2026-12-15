"""Canal local com a extensão opcional ReShade. Não instala nem carrega nada no jogo."""
import ctypes as c
import mmap
import secrets
import struct
import time
from ctypes import wintypes as w

from PIL import Image

CAPACITY = 3840 * 2160 * 4
HEADER = 64
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.OpenEventW.argtypes = (w.DWORD, w.BOOL, w.LPCWSTR)
kernel.OpenEventW.restype = w.HANDLE
kernel.CloseHandle.argtypes = (w.HANDLE,)
kernel.GetTickCount.restype = w.DWORD


def connect(source, area):
    if not source.get("id", "").startswith("window:"):
        return None
    _, hwnd, pid = source["id"].split(":")
    name = f"Local\\MyTranslator.1.{int(pid)}.{int(hwnd)}"
    event = kernel.OpenEventW(0x100000, False, name + ".ready")
    if not event:
        return None
    kernel.CloseHandle(event)
    try:
        return Channel(mmap.mmap(-1, HEADER + 2 * CAPACITY, tagname=name), area)
    except (OSError, ValueError):
        return None


class Channel:
    """Cada lado confirma a leitura antes que o outro reutilize o buffer."""
    def __init__(self, data, area):
        self.data = data
        self.bottom = area == "bottom"
        self.frame = None
        self.updated = self.requested = 0
        self.pending = None
        self.seq = 0
        struct.pack_into("<14I", data, 0, *([0] * 11), self.bottom, 0, secrets.randbits(32))

    def close(self):
        struct.pack_into("<I", self.data, 0, 0)
        self.data.close()
        self.frame = self.pending = None

    def poll(self, rect):
        now = time.monotonic()
        data = self.data
        struct.pack_into("<I", data, 0, kernel.GetTickCount() or 1)
        ready, width, height, update, applied = struct.unpack_from("<5I", data, 8)
        if ready and ready == self.seq and self.updated < self.requested:
            if (width, height) == (rect[2] - rect[0], rect[3] - rect[1]) and width * height * 4 <= CAPACITY:
                order = "BGRX" if data[48] else "RGBX"
                self.frame = Image.frombytes("RGB", (width, height), data[HEADER:HEADER + width * height * 4],
                                             "raw", order)
                self.updated = now
        if ready == self.seq and now - self.requested >= .25:
            self.seq = self.seq % 0xffffffff + 1
            self.requested = now
            struct.pack_into("<I", data, 4, self.seq)
        if now - self.updated > 1:
            if self.frame is not None:
                self.hide()
            self.frame = None
        if self.pending is not None and update == applied:
            x, y, w, h, pixels = self.pending
            data[HEADER + CAPACITY:HEADER + CAPACITY + len(pixels)] = pixels
            struct.pack_into("<4I", data, 28, x, y, w, h)
            struct.pack_into("<I", data, 20, update % 0xffffffff + 1)
            self.pending = None
        return self.frame is not None

    def show(self, x, y, page):
        self.pending = (x, y, page.width, page.height, page.tobytes())

    def hide(self):
        self.pending = (0, 0, 0, 0, b"")
