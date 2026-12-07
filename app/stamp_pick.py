"""
Escolha da página e da posição do carimbo da assinatura, antes de assinar.

A página aparece pequena, com o carimbo do tamanho real (na mesma escala) por cima. O carimbo é arrastado com o
mouse (ou movido com as setas do teclado; Shift move mais). Os carimbos que já estão na página aparecem em cinza.
Depois de assinado, o carimbo não pode mais mudar de lugar: mudar o PDF invalidaria a assinatura.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

import signing
from i18n import tr


class StampPreview(QWidget):
    moved = Signal()

    def __init__(self, parent=None, height: int = 420):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName(tr("Carimbo da assinatura"))
        self.page: signing.StampPage | None = None
        self.image: QImage | None = None
        self.spot = (0.0, 0.0)              # canto de cima à esquerda, em fração da página
        self.lines: list[str] = []
        self.size_pt, self.lead_pt = 8, 10
        self._grab: QPointF | None = None   # onde o carimbo foi pego (relativo ao canto dele, em pixels)

    # --- dados ---
    def set_page(self, page: signing.StampPage, image: QImage | None, spot: tuple[float, float]):
        self.page, self.image = page, image
        self.set_spot(spot, notify=False)
        self.update()

    def set_lines(self, size: int, lead: int, lines: list[str]):
        self.size_pt, self.lead_pt, self.lines = size, lead, list(lines)
        self.update()

    def set_spot(self, spot: tuple[float, float], notify: bool = True):
        pg = self.page
        if pg is None:
            return
        x, y = signing.clamp_spot(pg, spot[0] * pg.width, spot[1] * pg.height)
        self.spot = (x / pg.width, y / pg.height)
        self.update()
        if notify:
            self.moved.emit()

    # --- geometria ---
    def _page_rect(self) -> QRectF:
        pg = self.page
        if pg is None or pg.width <= 0 or pg.height <= 0:
            return QRectF()
        avail_w, avail_h = self.width() - 2, self.height() - 2
        scale = min(avail_w / pg.width, avail_h / pg.height)
        w, h = pg.width * scale, pg.height * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _scale(self) -> float:
        r = self._page_rect()
        return r.width() / self.page.width if self.page and r.width() else 1.0

    def stamp_rect(self) -> QRectF:
        r = self._page_rect()
        if r.isEmpty():
            return QRectF()
        s = self._scale()
        return QRectF(r.left() + self.spot[0] * r.width(), r.top() + self.spot[1] * r.height(),
                      signing.STAMP_W * s, signing.STAMP_H * s)

    # --- desenho ---
    def paintEvent(self, _e):
        from ios_theme import T
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = self._page_rect()
        if r.isEmpty():
            return
        if self.image is not None and not self.image.isNull():
            p.drawImage(r, self.image)
        else:
            p.fillRect(r, QColor(255, 255, 255))
        p.setPen(QPen(QColor(0, 0, 0, 60), 1))
        p.drawRect(r)
        s = self._scale()
        for (x, y, w, h) in self.page.others:
            o = QRectF(r.left() + x * s, r.top() + y * s, w * s, h * s)
            p.fillRect(o, QColor(120, 120, 120, 70))
            p.setPen(QPen(QColor(90, 90, 90, 200), 1, Qt.DashLine))
            p.drawRect(o)
        st = self.stamp_rect()
        p.fillRect(st, QColor(255, 255, 255, 235))
        if self.lines and s * self.size_pt >= 3:
            f = QFont()
            f.setFamilies(["Arial", "Helvetica", "Liberation Sans"])
            f.setPixelSize(max(1, round(self.size_pt * s)))
            p.setFont(f)
            p.setPen(QColor(0, 0, 0))
            pad_x = signing.STAMP_PAD_X * s
            lead = self.lead_pt * s
            top = st.top() + (st.height() - len(self.lines) * lead) / 2
            for i, line in enumerate(self.lines):
                p.drawText(QRectF(st.left() + pad_x, top + i * lead, st.width() - 2 * pad_x, lead),
                           Qt.AlignLeft | Qt.AlignVCenter, line)
        blue = T.color("blue")
        p.setPen(QPen(blue, 2 if self.hasFocus() else 1.5))
        p.drawRect(st)

    # --- mouse e teclado ---
    def _move_to(self, top_left: QPointF):
        r = self._page_rect()
        if r.isEmpty():
            return
        self.set_spot(((top_left.x() - r.left()) / r.width(), (top_left.y() - r.top()) / r.height()))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.page is None:
            return
        pos = e.position()
        st = self.stamp_rect()
        if st.contains(pos):
            self._grab = pos - st.topLeft()
        else:                                   # clique fora: o carimbo vai para lá (centrado no clique)
            self._grab = QPointF(st.width() / 2, st.height() / 2)
            self._move_to(pos - self._grab)
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._grab is not None:
            self._move_to(pos - self._grab)
        else:
            self.setCursor(Qt.OpenHandCursor if self.stamp_rect().contains(pos) else Qt.PointingHandCursor)

    def mouseReleaseEvent(self, _e):
        self._grab = None
        self.setCursor(Qt.OpenHandCursor)

    def keyPressEvent(self, e):
        step = 0.05 if e.modifiers() & Qt.ShiftModifier else 0.01
        d = {Qt.Key_Left: (-step, 0), Qt.Key_Right: (step, 0), Qt.Key_Up: (0, -step), Qt.Key_Down: (0, step)}
        if e.key() in d:
            dx, dy = d[e.key()]
            self.set_spot((self.spot[0] + dx, self.spot[1] + dy))
            return
        super().keyPressEvent(e)
