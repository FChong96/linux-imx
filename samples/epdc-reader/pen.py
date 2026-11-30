# SPDX-License-Identifier: MIT
"""Single-pen or first-slot USB evdev input, calibrated to the panel edges."""
import fcntl
import os
import struct

EVENT = struct.Struct('@llHHi')


class Pen:
    def __init__(self, path, w, h, rotation):
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        def limits(code):
            data = bytearray(24)
            fcntl.ioctl(self.fd, 0x80184540 + code, data)  # EVIOCGABS(code)
            _, low, high, *_ = struct.unpack('=6i', data)
            if high <= low:
                raise ValueError('invalid absolute axis range')
            return low, high
        try:
            self.axes = (53, 54)  # ABS_MT_POSITION_X/Y (type B)
            self.limits = [limits(k) for k in self.axes]
        except (OSError, ValueError):
            self.axes = (0, 1)  # ABS_X/Y and BTN_TOUCH
            self.limits = [limits(k) for k in self.axes]
        fcntl.ioctl(self.fd, 0x400445a0, struct.pack('=i', 1))  # EVIOCSCLOCKID MONOTONIC
        self.w, self.h, self.rotation = w, h, rotation
        self.xy = [None, None]
        self.slot = 0
        self.touch = False
        self.prev = None
        self.pending = False

    def drain(self):
        self.starts = set()
        lines, first = [], None
        while True:
            try:
                data = os.read(self.fd, EVENT.size * 256)
            except BlockingIOError:
                break
            if not data:
                raise RuntimeError('pen disconnected')
            for sec, usec, kind, code, val in EVENT.iter_unpack(data):
                if kind == 0 and code == 3:  # SYN_DROPPED
                    self.touch, self.prev = False, None
                    self.xy = [None, None]
                    continue
                if kind == 3 and code == 47:
                    self.slot = val
                if self.axes[0] == 53 and self.slot != 0 and kind == 3:
                    continue
                if kind == 3 and code in self.axes:
                    axis = self.axes.index(code)
                    lo, hi = self.limits[axis]
                    self.xy[axis] = max(0, min(1, (val-lo)/(hi-lo)))
                    self.pending = True
                if ((self.axes[0] == 53 and kind == 3 and code == 57) or
                    (self.axes[0] == 0 and kind == 1 and code == 330)):
                    self.touch = val >= 0 if kind == 3 else bool(val)
                    if not self.touch:
                        self.prev = None
                    self.pending = True
                if kind == 0 and code == 0 and self.pending:
                    self.pending = False
                    if self.touch and None not in self.xy:
                        x, y = self.xy
                        x, y = {0:(x,y),90:(1-y,x),180:(1-x,1-y),270:(y,1-x)}[self.rotation]
                        pt = (round(x*(self.w-1)), round(y*(self.h-1)))
                        if self.prev is None:
                            self.starts.add(len(lines))
                        lines.append((self.prev or pt, pt))
                        self.prev = pt
                        if first is None:
                            first = sec*1000000000 + usec*1000
        return lines, first
