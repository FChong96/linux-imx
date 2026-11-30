# SPDX-License-Identifier: MIT
"""Fullscreen PDF markup on the i.MX EPDC atomic DRM output."""
import argparse
import hashlib
import os
from pathlib import Path
import select
import sqlite3
import struct
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtCore import QPointF, QRect, QSize, Qt
from PySide6.QtGui import QFont, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtPdf import QPdfDocument

from output import Kms, area
from pen import Pen

AUTO, DU, GC16_FULL = range(3)
SEGMENT = struct.Struct('<4f')


class Display:
    """Keep one fence in flight. New damage always refers to the latest CPU image."""
    def __init__(self, kms):
        self.kms = kms
        self.full = (0, 0, kms.w, kms.h)
        self.image = QImage(kms.w, kms.h, QImage.Format.Format_Grayscale8)
        self.image.fill(255)
        self.gray = np.ndarray((kms.h, kms.w), np.uint8, buffer=self.image.bits(),
                               strides=(self.image.bytesPerLine(), 1))
        self.target = np.full_like(self.gray, 255)
        self.previous = self.target.copy()
        self.levels = ((np.arange(256, dtype=np.uint16)+8)//17*17).astype(np.uint8)
        self.rects = []
        self.policy = DU
        self.fence = None
        self.recovering = False
        self.submitted = self.completed = 0

    def dirty(self, rect, policy):
        if rect == self.full or policy == GC16_FULL:
            self.rects = [self.full]
        elif self.rects != [self.full]:
            self.rects.append(rect)
            if len(self.rects) > 16:
                bound = QRect()
                for r in self.rects:
                    bound = bound.united(QRect(*r))
                self.rects = [bound.getRect()]
        if self.policy == GC16_FULL or policy == GC16_FULL:
            self.policy = GC16_FULL
        elif policy == AUTO:
            self.policy = AUTO

    def submit(self):
        if self.fence is not None or not self.rects:
            return
        policy = self.policy
        for rect in self.rects:
            r = area(rect)
            self.target[r] = self.levels[self.gray[r]]
            if policy == DU:
                # A DU rectangle spanning underlying gray art needs AUTO.
                for buf in (self.target[r], self.previous[r]):
                    if np.any((buf != 0) & (buf != 255)):
                        policy = AUTO
                        break
        self.kms.stage_regions(self.target, self.rects)
        fd = self.kms.submit(self.rects, policy)
        if fd is None:  # DRM is still retiring the last commit
            return
        self.fence = fd
        for rect in self.rects:
            self.previous[area(rect)] = self.target[area(rect)]
        self.submitted += 1
        self.rects = []
        self.policy = DU

    def retire(self):
        status = self.kms.lib.reader_fence_status(self.fence)
        if status == 0:
            return
        os.close(self.fence)
        self.fence = None
        if status < 0:
            if self.recovering:
                raise OSError(-status, 'EPDC recovery refresh failed')
            self.recovering = True
            self.dirty(self.full, GC16_FULL)
        else:
            self.recovering = False
            self.completed += 1

    def flush(self):
        while self.fence is not None or self.rects:
            self.submit()
            if self.fence is None:
                time.sleep(.004)
            elif select.select([self.fence], [], [], 10)[0]:
                self.retire()
            else:
                raise TimeoutError('EPDC completion fence')


class Book:
    def __init__(self, display, path, database, interval):
        self.display = display
        self.pdf = QPdfDocument(None)
        if self.pdf.load(str(path)) != QPdfDocument.Error.None_ or not self.pdf.pageCount():
            raise ValueError(f'Cannot open PDF: {path}')
        digest = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                digest.update(block)
        self.key = digest.digest()
        self.db = sqlite3.connect(database)
        self.db.execute('CREATE TABLE IF NOT EXISTS ink (doc BLOB, page INTEGER, stroke INTEGER, part INTEGER PRIMARY KEY, segments BLOB)')
        self.db.execute('CREATE INDEX IF NOT EXISTS ink_page ON ink(doc,page,stroke)')
        self.page = self.turns = 0
        self.interval = interval
        self.stroke = None
        self.show_page(AUTO)

    def show_page(self, policy):
        d = self.display
        size = self.pdf.pagePointSize(self.page)
        self.scale = min(d.kms.w/size.width(), (d.kms.h-40)/size.height())
        w, h = round(size.width()*self.scale), round(size.height()*self.scale)
        self.box = QRect((d.kms.w-w)//2, (d.kms.h-40-h)//2, w, h)
        page = self.pdf.render(self.page, QSize(w,h))
        if page.isNull():
            raise ValueError(f'PDF render failed on page {self.page+1}')
        d.image.fill(255)
        p = QPainter(d.image)
        p.drawImage(self.box, page)
        font = QFont('DejaVu Sans')
        font.setPixelSize(17)
        p.setFont(font)
        p.drawText(QRect(0,d.kms.h-37,d.kms.w,37), Qt.AlignmentFlag.AlignCenter,
                   f'‹   Previous                 {self.page+1} / {self.pdf.pageCount()}   ·   Refresh                 Next   ›')
        p.end()
        q = self.db.execute('SELECT segments FROM ink WHERE doc=? AND page=? ORDER BY part',
                            (self.key,self.page))
        for (blob,) in q:
            self.draw(SEGMENT.iter_unpack(blob))
        d.dirty(d.full,policy)
        self.stroke = None
        self.next_stroke = self.db.execute('SELECT COALESCE(MAX(stroke),0)+1 FROM ink WHERE doc=? AND page=?',
                                           (self.key,self.page)).fetchone()[0]

    def draw(self, segments):
        p = QPainter(self.display.image)
        p.setClipRect(self.box)
        p.translate(self.box.x(),self.box.y())
        p.scale(self.scale,self.scale)
        p.setPen(QPen(Qt.GlobalColor.black, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for x,y,u,v in segments:
            a,b = QPointF(x,y),QPointF(u,v)
            if a==b:
                p.drawPoint(a)
            else:
                p.drawLine(a,b)
        p.end()

    def turn(self, delta):
        page = max(0,min(self.pdf.pageCount()-1,self.page+delta))
        if page != self.page:
            self.page = page
            self.turns += 1
            self.show_page(GC16_FULL if self.interval and self.turns % self.interval == 0 else AUTO)

    def undo(self):
        args = (self.key,self.page)
        with self.db:
            self.db.execute('DELETE FROM ink WHERE doc=? AND page=? AND stroke='
                            '(SELECT MAX(stroke) FROM ink WHERE doc=? AND page=?)',args+args)
        self.show_page(AUTO)

    def ink(self, lines, starts):
        # Commit each acquired batch before acknowledging it. Store PDF points
        # so a stroke can be redrawn on a different sized viewport.
        groups = []
        bounds = QRect()
        for i,(a,b) in enumerate(lines):
            if i in starts:
                self.stroke = None
            if i in starts and b[1] >= self.display.kms.h-40:
                self.persist(groups,bounds)
                groups, bounds = [], QRect()
                third = self.display.kms.w//3
                if b[0] < third:
                    self.turn(-1)
                elif b[0] >= 2*third:
                    self.turn(1)
                else:
                    self.display.dirty(self.display.full,GC16_FULL)
                continue
            if not (self.box.contains(*a) and self.box.contains(*b)):
                self.stroke = None
                continue
            if self.stroke is None:
                self.stroke = self.next_stroke
                self.next_stroke += 1
            if not groups or groups[-1][0] != self.stroke:
                groups.append((self.stroke, bytearray()))
            coords = [(v-o)/self.scale for pt in (a,b) for v,o in zip(pt,(self.box.x(),self.box.y()))]
            groups[-1][1].extend(SEGMENT.pack(*coords))
            r = QRect(min(a[0],b[0]),min(a[1],b[1]),abs(a[0]-b[0])+1,abs(a[1]-b[1])+1)
            bounds = bounds.united(r)
        self.persist(groups,bounds)

    def persist(self, groups, bounds):
        if not groups:
            return
        with self.db:
            self.db.executemany('INSERT INTO ink(doc,page,stroke,segments) VALUES (?,?,?,?)',
                                [(self.key,self.page,k,b) for k,b in groups])
        for _,blob in groups:
            self.draw(SEGMENT.iter_unpack(blob))
        margin = int(2*self.scale)+2
        rect = bounds.adjusted(-margin,-margin,margin,margin).intersected(self.box)
        self.display.dirty(rect.getRect(), DU)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf',type=Path)
    parser.add_argument('--database',type=Path,default=Path.home()/'epdc-ink.sqlite')
    parser.add_argument('--refresh-pages',type=int,default=0,metavar='N')
    parser.add_argument('--input')
    parser.add_argument('--rotate',type=int,choices=[0,90,180,270],default=0)
    args = parser.parse_args()
    if args.refresh_pages < 0:
        parser.error('refresh-pages must be nonnegative')
    app = QGuiApplication([])
    display = Display(Kms())
    book = Book(display,args.pdf,args.database,args.refresh_pages)
    pen = Pen(args.input,display.kms.w,display.kms.h,args.rotate) if args.input else None
    print('n/p page, r quality refresh, u undo, s replay pen, q quit; press Enter.', flush=True)
    keys = b''
    done = False
    try:
        while not done:
            display.submit()
            inputs = [sys.stdin.fileno()]
            if pen:
                inputs.append(pen.fd)
            if display.fence is not None:
                inputs.append(display.fence)
            retry = display.rects and display.fence is None
            ready,_,_ = select.select(inputs,[],[],.004 if retry else None)
            if display.fence in ready:
                display.retire()
            if pen and pen.fd in ready:
                lines,_ = pen.drain()
                book.ink(lines,pen.starts)
            if inputs[0] in ready:
                data = os.read(inputs[0],4096)
                if not data:
                    break
                keys += data
                while b'\n' in keys and not done:
                    key,keys = keys.split(b'\n',1)
                    key = key.strip()
                    if key in (b'n',b'p'):
                        book.turn(1 if key==b'n' else -1)
                    elif key == b'r':
                        display.dirty(display.full,GC16_FULL)
                    elif key == b'u':
                        book.undo()
                    elif key == b's':
                        x,y = book.box.center().x(),book.box.center().y()
                        pts = [(x-32,y),(x-12,y+16),(x+32,y-20)]
                        book.ink(list(zip(pts,pts[1:])),{0})
                    elif key == b'q':
                        done = True
    finally:
        book.db.close()
        display.flush()
        print(f'EPDC commits={display.submitted} completed={display.completed}',flush=True)


if __name__ == '__main__':
    main()
