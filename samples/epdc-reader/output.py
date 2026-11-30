# SPDX-License-Identifier: MIT
import ctypes as C
import errno
import fcntl
import mmap
import os
from pathlib import Path
import struct

import numpy as np


def area(r):
    x, y, w, h = r
    return np.s_[y:y+h, x:x+w]


class Kms:
    def __init__(self):
        self.lib = C.CDLL(str(Path(__file__).with_name("libreader-kms.so")))
        integer = C.c_int
        ptr = C.POINTER(integer)
        self.lib.reader_open.argtypes = [ptr, ptr]
        self.lib.reader_open.restype = None
        self.lib.reader_buffer.argtypes = [integer, ptr]
        self.lib.reader_buffer.restype = C.c_void_p
        self.lib.reader_present_waveform.argtypes = [integer] * 6
        self.lib.reader_present_waveform.restype = None
        w, h = integer(), integer()
        self.lib.reader_open(C.byref(w), C.byref(h))
        self.w, self.h = w.value, h.value
        self.buffers = []
        for i in range(2):
            stride = integer()
            addr = self.lib.reader_buffer(i, C.byref(stride))
            raw = (C.c_uint8 * (self.h * stride.value)).from_address(addr)
            self.buffers.append(np.ndarray((self.h, self.w), np.uint8, buffer=raw,
                                           strides=(stride.value, 1)))
        self.slot = 0
        self.previous = []
        self.lib.reader_submit.argtypes = [integer, C.POINTER(C.c_int32), C.c_uint, integer]
        self.lib.reader_submit.restype = integer
        self.lib.reader_fence_status.argtypes = [integer]
        self.lib.reader_fence_status.restype = integer

    def stage(self, target, rect):
        self.stage_regions(target, [rect])

    def stage_regions(self, target, rects):
        buf = self.buffers[self.slot]
        for rect in self.previous + rects:
            r = area(rect)
            buf[r] = target[r]

    def submit(self, rects, policy):
        coords = [v for x, y, w, h in rects for v in (x, y, x+w, y+h)]
        raw = (C.c_int32 * len(coords))(*coords)
        fd = self.lib.reader_submit(self.slot, raw, len(rects), policy)
        if fd == -errno.EBUSY:
            return None
        if fd < 0:
            raise OSError(-fd, 'EPDC commit')
        self.previous = list(rects)
        self.slot ^= 1
        return fd

    def present(self, rect, direct_update):
        self.lib.reader_present_waveform(self.slot, *rect, direct_update)
        self.previous = [rect]
        self.slot ^= 1


class Fb:
    def __init__(self):
        sys = Path('/sys/class/graphics/fb0')
        if (sys / 'name').read_text().strip() != 'mxc_epdc_fb':
            raise RuntimeError('expected legacy mxc_epdc_fb at /dev/fb0')
        self.fd = os.open('/dev/fb0', os.O_RDWR)
        var = bytearray(160)
        fcntl.ioctl(self.fd, 0x4600, var)
        self.w, self.h, _, _, xoff, yoff, bpp = struct.unpack_from('=7I', var)
        fields = struct.unpack_from('=9I', var, 32)
        if (xoff, yoff, bpp) != (0, 0, 16) or fields != (11,5,0,5,6,0,0,5,0):
            raise RuntimeError('expected unpanned native RGB565')
        pitch = int((sys / 'stride').read_text())
        self.mapping = mmap.mmap(self.fd, pitch * self.h)
        self.pixels = np.ndarray((self.h, self.w), np.uint16, buffer=self.mapping,
                                 strides=(pitch, 2))
        g = np.arange(256, dtype=np.uint16)
        self.rgb565 = (g >> 3) << 11 | (g >> 2) << 5 | (g >> 3)
        self.marker = (os.getpid() << 12) & 0x7fffffff

    def stage(self, target, rect):
        reg = area(rect)
        self.pixels[reg] = self.rgb565[target[reg]]

    def present(self, rect, direct_update):
        x, y, w, h = rect
        self.marker += 1
        # EVK waveform table: DU = 1, AUTO = 257. Always partial, ambient temperature.
        waveform = 1 if direct_update else 257
        update = struct.pack('=18I', y, x, w, h, waveform, 0, self.marker, 0x1000, *([0]*10))
        fcntl.ioctl(self.fd, 0x4048462e, update)
        marker = bytearray(struct.pack('=2I', self.marker, 0))
        fcntl.ioctl(self.fd, 0xc008462f, marker)
