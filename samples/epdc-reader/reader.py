# SPDX-License-Identifier: MIT
"""Qt offscreen reader and ink demo for the i.MX8ULP EVK's 1024x758 EPD."""
import argparse
import csv
import hashlib
import os
import select
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

from output import Fb, Kms, area
from pen import Pen

PAGES = [
    ("The tide clock", "At low tide the island had two paths. One ran up to the lighthouse. "
     "The other crossed the sand to the old post office. Mara chose the second. "
     "In her pocket a brass key ticked against a smooth stone."),
    ("A letter in salt", "The post office door opened an inch. On the sill lay an envelope, "
     "its blue ink faded to grey. Someone had drawn the outline of a boat on the back. "
     "Mara turned it over and read her mother's name."),
    ("The long return", "When she stepped outside the sea was already on its way back. "
     "The lighthouse flashed once across the channel. Mara put the letter inside her coat "
     "and followed the last dry line of stones toward home."),
]
MODES = ("bayer16", "gray16", "bw")
FULL = (0, 0, 1024, 758)
PATCH = (716, 312, 100, 120)
PAD = QRect(54, 507, 916, 191)
CLOCK = time.monotonic_ns


def font(family, size):
    f = QFont(family)
    f.setPixelSize(size)
    return f


class Reader:
    def __init__(self, out, args, log):
        if (out.w, out.h) != FULL[2:]:
            raise ValueError(f'This layout is for 1024x758; found {out.w}x{out.h}')
        self.out, self.args, self.log = out, args, log
        self.page, self.mode = 0, args.dither
        self.img = QImage(out.w, out.h, QImage.Format.Format_Grayscale8)
        self.gray = np.ndarray((out.h, out.w), np.uint8, buffer=self.img.bits(),
                               strides=(self.img.bytesPerLine(), 1))
        self.target = np.full_like(self.gray, 255)
        bayer = np.array([[0,8,2,10],[12,4,14,6],[3,11,1,9],[15,7,13,5]], np.uint8)
        self.phase = np.tile(bayer, ((out.h+3)//4, (out.w+3)//4))[:out.h, :out.w]
        values = np.arange(256, dtype=np.int32)[None, :]
        ranks = np.arange(16)[:, None]
        def ordered(levels):
            scaled = values*(levels-1)
            up = (scaled % 255)*32 > (2*ranks+1)*255
            return ((scaled//255 + up) * (255//(levels-1))).astype(np.uint8)
        self.tables = {"bayer16": ordered(16), "bw": ordered(2),
                       "gray16": np.tile(((values+8)//17*17).astype(np.uint8), (16,1))}

    def draw_page(self):
        self.img.fill(255)
        p = QPainter(self.img)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        serif = "DejaVu Serif"
        sans = "DejaVu Sans"
        def text(x, y, family, size, label):
            p.setFont(font(family, size))
            p.drawText(x, y, label)
        text(54, 48, sans, 18, 'FIELD NOTES     /     SHORT FICTION')
        text(859, 48, sans, 18, f'{self.page+1}   /   {len(PAGES)}')
        p.drawLine(54, 64, 970, 64)
        title, body = PAGES[self.page]
        text(54, 141, serif, 49, title)
        p.setFont(font(serif, 27))
        p.drawText(QRect(56, 183, 598, 270), Qt.TextFlag.TextWordWrap, body)
        text(716, 191, sans, 18, 'TONE STRIP')
        ramp = QLinearGradient(716, 0, 948, 0)
        ramp.setColorAt(0, QColor(0,0,0))
        ramp.setColorAt(1, QColor(255,255,255))
        p.fillRect(QRect(716, 211, 232, 53), ramp)
        text(716, 294, sans, 15, 'TEST')
        text(848, 294, sans, 15, 'REFERENCE')
        for x in [716,848]:
            p.drawRect(x-2, 310, 103, 123)
        text(54, 481, sans, 21, 'Margin notes')
        p.drawLine(54, 493, 970, 493)
        p.drawLine(54, 705, 970, 705)
        text(54, 736, sans, 15, 'THE ISLAND LETTERS')
        text(750, 736, sans, 15, f'Page dither  /  {self.mode}')
        p.end()
        return FULL

    def change_dither(self):
        self.mode = MODES[(MODES.index(self.mode)+1) % len(MODES)]
        # Keep the unquantized page, including live ink and the optical patch.
        p = QPainter(self.img)
        p.fillRect(QRect(740, 710, 284, 48), Qt.GlobalColor.white)
        p.setFont(font("DejaVu Sans", 15))
        p.drawText(750, 736, f'Page dither  /  {self.mode}')
        p.end()
        return FULL

    def ink(self, lines):
        p = QPainter(self.img)
        p.setClipRect(PAD)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(Qt.GlobalColor.black, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        bounds = QRect()
        for a, b in lines:
            a, b = QPoint(*a), QPoint(*b)
            if a == b:
                p.drawPoint(a)
            else:
                p.drawLine(a, b)
            bounds = bounds.united(QRect(a,b).normalized().adjusted(-4,-4,4,4))
        p.end()
        r = bounds.intersected(PAD)
        return None if r.isEmpty() else r.getRect()

    def patch(self, dark):
        p = QPainter(self.img)
        p.fillRect(QRect(*PATCH), Qt.GlobalColor.black if dark else Qt.GlobalColor.white)
        p.end()
        return PATCH

    def frame(self, name, paint, event=None, *, direct_update=False):
        start = CLOCK()
        rect = paint()
        if not rect:
            return
        r = area(rect)
        if direct_update:
            # Ink is drawn solid black on a white pad. No page dither or gray edges.
            self.target[r] = self.gray[r]
        else:
            self.target[r] = self.tables[self.mode][self.phase[r], self.gray[r]]
        self.out.stage(self.target, rect)
        sent = CLOCK()
        slot = getattr(self.out, 'slot', '-')
        self.out.present(rect, direct_update)
        done = CLOCK()
        ms = lambda delta: round(delta/1e6, 3)
        signature = hashlib.sha256(self.target.tobytes()).hexdigest() if self.args.replay else ''
        self.log.writerow([self.args.backend, self.mode, name, "DU" if direct_update else "AUTO", *rect, slot, ms(sent-start),
                           ms(done-sent), ms(done-start), ms(done-event) if event else '', signature])
        sys.stdout.flush()

    def flip(self, step):
        self.page = (self.page + step) % len(PAGES)
        self.frame('page', self.draw_page)

    def sample_ink(self):
        # One cursive "hello" in panel coordinates. Keep the geometry, sample
        # spacing and six update boundaries identical on both display backends.
        path = QPainterPath()
        path.moveTo(0, 62)
        curves = [
            (16,52, 48,1, 34,2), (23,3, 16,47, 11,65),     # h
            (23,42, 43,17, 37,41), (33,56, 30,72, 50,52),
            (66,40, 69,27, 60,32), (44,39, 44,81, 74,52),  # e
            (94,31, 109,-2, 97,2), (86,4, 66,85, 99,53),  # l
            (119,33, 133,-3, 121,1), (107,8, 90,87, 127,53),
            (143,29, 154,28, 151,38), (143,28, 123,58, 134,65),  # o
            (148,73, 164,42, 151,38), (156,50, 168,52, 182,41),
        ]
        for curve in curves:
            path.cubicTo(*curve)
        points = []
        length = path.length()
        per_batch = 36
        intervals = 6 * per_batch
        for i in range(intervals + 1):
            pt = path.pointAtPercent(path.percentAtLength(length*i/intervals))
            points.append((round(85 + 2.25*pt.x()), round(531 + 1.8*pt.y())))
        for k in range(0, intervals, per_batch):
            lines = list(zip(points[k:k+per_batch], points[k+1:k+per_batch+1]))
            self.frame('ink', lambda: self.ink(lines), direct_update=True)

    def ghost(self):
        for dark in [False, True, False]:
            self.frame('test-black' if dark else 'test-white', lambda: self.patch(dark))
            if self.args.hold:
                time.sleep(self.args.hold)

    def run(self):
        self.frame('initial', self.draw_page)
        if self.args.replay:
            for _ in range(self.args.rounds):
                self.flip(1)
                self.sample_ink()
                self.ghost()
            return
        print('n / p: page; s: replay ink; d: change dither; b / w: test patch; '
              'g: white-black-white; c: clear notes; q: quit. Enter after each command.',
              file=sys.stderr, flush=True)
        pen = Pen(self.args.input, *FULL[2:], self.args.rotate) if self.args.input else None
        inputs = [sys.stdin] + ([pen.fd] if pen else [])
        while True:
            ready, _, _ = select.select(inputs, [], [])
            if pen and pen.fd in ready:
                lines, event = pen.drain()
                if lines:
                    self.frame('live-ink', lambda: self.ink(lines), event, direct_update=True)
            if sys.stdin in ready:
                cmd = sys.stdin.readline()
                if not cmd or cmd.strip() == 'q':
                    break
                cmd = cmd.strip()
                if cmd in ('n','p'):
                    self.flip(1 if cmd == 'n' else -1)
                elif cmd == 's':
                    self.sample_ink()
                elif cmd == 'g':
                    self.ghost()
                elif cmd in ('b','w'):
                    self.frame('test-'+cmd, lambda: self.patch(cmd == 'b'))
                elif cmd == 'd':
                    self.frame('dither', self.change_dither)
                elif cmd == 'c':
                    def clear():
                        self.gray[area(PAD.getRect())] = 255
                        return PAD.getRect()
                    self.frame('clear', clear, direct_update=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', required=True, choices=['drm','fb'])
    parser.add_argument('--dither', choices=MODES, default='bayer16')
    parser.add_argument('--replay', action='store_true')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--hold', type=float, default=0,
                        help='seconds after each optical patch update')
    parser.add_argument('--input', help='absolute USB pen/touch /dev/input/eventN')
    parser.add_argument('--rotate', type=int, choices=[0,90,180,270], default=0)
    args = parser.parse_args()
    if args.rounds < 1 or args.hold < 0:
        parser.error('rounds must be positive and hold non-negative')
    app = QGuiApplication([])
    writer = csv.writer(sys.stdout)
    writer.writerow('backend dither action waveform_request x y width height slot prepare_ms present_ms total_ms input_to_done_ms target_sha256'.split())
    Reader(Kms() if args.backend == 'drm' else Fb(), args, writer).run()


if __name__ == '__main__':
    main()
