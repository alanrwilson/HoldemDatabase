#!/usr/bin/env python3
"""
Unified Scenario Builder + Analyzer (PySide6).

Action buttons along the top, visual poker table + action tree + card picker
in the middle, and live range panels with equity calculation at the bottom.
"""

import json

import solver_bridge
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QAbstractButton,
    QComboBox, QSpinBox, QDoubleSpinBox, QMessageBox, QSplitter, QDialog,
    QTreeWidget, QTreeWidgetItem, QLineEdit, QTableWidget, QTableWidgetItem,
    QHeaderView, QScrollArea, QSizePolicy, QSlider, QStyleFactory, QFileDialog,
    QCheckBox, QStyledItemDelegate, QApplication, QStyle, QFrame, QGridLayout
)
from PySide6.QtCore import Qt, Signal, QRectF, QPointF, QTimer, QThread, QEvent, QSettings
from PySide6.QtGui import QPainter, QPen, QFont, QColor, QMouseEvent, QBrush, QTextDocument

from typing import Callable, Dict, List, Optional, Set, Tuple

from poker_ranges import (
    HAND_GRID, HAND_GRID_INDEX, RANKS, SUITS, ALL_CANONICAL, PREFLOP_HAND_RANK,
    TheoreticalRanges, RangeNarrower, HybridRangeEngine, cards_to_canonical, preflop_facing
)
from poker_widgets import PokerTableWidget, EditableRangePanel, MiniRangeGrid, _RangeSlider


# ---------------------------------------------------------------------------
# _SuitColorDelegate — renders ♥/♦ in red inside QTreeWidget items
# ---------------------------------------------------------------------------

class _SuitColorDelegate(QStyledItemDelegate):
    @staticmethod
    def _to_html(text: str) -> str:
        text = text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        text = text.replace('♥', '<font color="#cc2222">♥</font>')
        text = text.replace('♦', '<font color="#cc2222">♦</font>')
        return text

    def paint(self, painter, option, index):
        text = index.data(Qt.ItemDataRole.DisplayRole) or ''
        if '♥' not in text and '♦' not in text:
            super().paint(painter, option, index)
            return

        self.initStyleOption(option, index)
        style = option.widget.style() if option.widget else QApplication.style()

        # Draw background/selection highlight without text
        option.text = ''
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)

        # Compute text rect (same indent logic as default delegate)
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, option, option.widget)

        doc = QTextDocument()
        doc.setDefaultFont(option.font)
        doc.setHtml(self._to_html(text))
        doc.setTextWidth(text_rect.width())

        painter.save()
        painter.translate(text_rect.topLeft())
        doc.drawContents(painter, QRectF(0, 0, text_rect.width(), text_rect.height()))
        painter.restore()


# ---------------------------------------------------------------------------
# _NavButton  — custom-painted nav button that bypasses Qt platform styling
# ---------------------------------------------------------------------------

class _NavButton(QWidget):
    """Pure QWidget nav button — no QPushButton/QAbstractButton ancestry at all.

    The Windows 11 platform style only hooks into QPushButton/QAbstractButton
    rendering.  By using a plain QWidget we bypass it entirely.
    clicked signal is emitted manually on mouse release.
    """

    clicked = Signal()

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self._text = text
        self._hovered = False
        self._pressed = False
        self._enabled = True
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)

    # --- QWidget API compatibility expected by callers ---
    def text(self):
        return self._text

    def isEnabled(self):
        return self._enabled

    def setEnabled(self, enabled: bool):
        self._enabled = enabled
        self.update()

    def setFixedSize(self, w, h):
        super().setFixedSize(w, h)

    # --- Mouse handling ---
    def enterEvent(self, event):
        self._hovered = True
        self.update()

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._enabled:
            self._pressed = True
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressed and self._enabled:
            self._pressed = False
            self.update()
            self.clicked.emit()
        else:
            self._pressed = False
            self.update()

    # --- Painting ---
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(1, 1, -1, -1)

        if not self._enabled:
            bg, border, fg = QColor('#1e1e1e'), QColor('#3a3a3a'), QColor('#555')
        elif self._pressed:
            bg, border, fg = QColor('#1a1a1a'), QColor('#666'), QColor('#ccc')
        elif self._hovered:
            bg, border, fg = QColor('#484848'), QColor('#888'), QColor('#fff')
        else:
            bg, border, fg = QColor('#2e2e2e'), QColor('#555'), QColor('#e0e0e0')

        # Rounded rect with border
        p.setPen(QPen(border, 1))
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(r, 4, 4)

        p.setPen(fg)
        p.setFont(QFont('Segoe UI Symbol', 10, QFont.Weight.Bold))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


# ---------------------------------------------------------------------------
# CollapsibleFrame
# ---------------------------------------------------------------------------

class CollapsibleFrame(QWidget):
    """A frame with a clickable title bar that expands/collapses its content.

    Works well inside a QSplitter — when collapsed, shrinks to just the header.
    """

    toggled = Signal(bool)  # emits True when collapsed, False when expanded

    def __init__(self, title: str, parent=None, collapsed: bool = False):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._toggle_btn = QPushButton(f"\u25bc {title}")
        self._toggle_btn.setFixedHeight(24)
        self._toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; font-weight: bold; font-size: 10px;"
            " background: #3a3a3a; color: #ddd; border: 1px solid #555;"
            " border-radius: 2px; padding: 4px 8px; }"
            "QPushButton:hover { background: #4a4a4a; }"
        )
        self._toggle_btn.clicked.connect(self._toggle)
        layout.addWidget(self._toggle_btn)

        self._content = QWidget()
        self._content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(2, 2, 2, 2)
        self._content_layout.setSpacing(2)
        layout.addWidget(self._content, stretch=1)

        self._title = title
        self._collapsed = False
        if collapsed:
            self._toggle()

    def content_layout(self) -> QVBoxLayout:
        return self._content_layout

    def set_collapsed(self, collapsed: bool):
        if collapsed != self._collapsed:
            self._toggle()

    def _toggle(self):
        self._collapsed = not self._collapsed
        self._content.setVisible(not self._collapsed)
        arrow = "\u25b6" if self._collapsed else "\u25bc"
        self._toggle_btn.setText(f"{arrow} {self._title}")
        if self._collapsed:
            self.setMaximumHeight(self._toggle_btn.height())
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        else:
            self.setMaximumHeight(16777215)  # QWIDGETSIZE_MAX
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.toggled.emit(self._collapsed)


# ---------------------------------------------------------------------------
# CardPickerWidget
# ---------------------------------------------------------------------------

class CardPickerWidget(QWidget):
    """Snowie-style 4x13 clickable card grid drawn with QPainter.

    Each card shows rank + suit symbol side by side.
    Rows: clubs, diamonds, hearts, spades (top to bottom).
    """

    cardToggled = Signal(str)

    CARD_W = 26
    CARD_H = 48
    PAD = 2
    HEADER_H = 0

    SUIT_ORDER = ['c', 'd', 'h', 's']
    SUIT_SYM = {'h': '\u2665', 'd': '\u2666', 'c': '\u2663', 's': '\u2660'}
    SUIT_CLR = {
        'h': QColor(200, 30, 30), 'd': QColor(200, 30, 30),
        'c': QColor(30, 30, 30), 's': QColor(30, 30, 30),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._selected: set = set()
        self._dead: set = set()
        w = 13 * (self.CARD_W + self.PAD) + self.PAD
        h = self.HEADER_H + 4 * (self.CARD_H + self.PAD) + self.PAD
        self.setMinimumSize(w, h)
        self.setMaximumHeight(h)

    def set_selected(self, cards: set):
        self._selected = set(cards)
        self.update()

    def set_dead(self, cards: set):
        self._dead = set(cards)
        self.update()

    def _card_rect(self, row: int, col: int) -> QRectF:
        x = self.PAD + col * (self.CARD_W + self.PAD)
        y = self.HEADER_H + self.PAD + row * (self.CARD_H + self.PAD)
        return QRectF(x, y, self.CARD_W, self.CARD_H)

    def _card_at(self, pos) -> Optional[str]:
        for row, suit in enumerate(self.SUIT_ORDER):
            for col, rank in enumerate(RANKS):
                if self._card_rect(row, col).contains(pos.x(), pos.y()):
                    return f"{rank}{suit}"
        return None

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        card = self._card_at(event.position())
        if card and card not in self._dead:
            self.cardToggled.emit(card)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        for row, suit in enumerate(self.SUIT_ORDER):
            for col, rank in enumerate(RANKS):
                card = f"{rank}{suit}"
                rect = self._card_rect(row, col)
                self._draw_card(painter, rect, rank, suit, card)
        painter.end()

    def _draw_card(self, painter: QPainter, rect: QRectF,
                   rank: str, suit: str, card: str):
        is_dead = card in self._dead
        is_selected = card in self._selected

        if is_dead:
            bg = QColor(180, 180, 180)
            border_pen = QPen(QColor(150, 150, 150), 1)
        elif is_selected:
            bg = QColor(255, 255, 200)
            border_pen = QPen(QColor(218, 165, 32), 2)
        else:
            bg = QColor(255, 255, 255)
            border_pen = QPen(QColor(160, 160, 160), 1)

        painter.setPen(border_pen)
        painter.setBrush(bg)
        painter.drawRect(rect)

        color = QColor(190, 190, 190) if is_dead else self.SUIT_CLR.get(suit, QColor(0, 0, 0))
        painter.setPen(color)

        # Rank on top
        painter.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        rank_rect = QRectF(rect.x(), rect.y() + 1, rect.width(), rect.height() * 0.42)
        painter.drawText(rank_rect,
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                         | Qt.TextFlag.TextDontClip, rank)

        # Suit below
        sym = self.SUIT_SYM.get(suit, '?')
        painter.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        suit_rect = QRectF(rect.x(), rect.y() + rect.height() * 0.38, rect.width(), rect.height() * 0.55)
        painter.drawText(suit_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, sym)


class CardSelectorPopup(QFrame):
    """Card selector floating over the middle of the poker table (Snowie-style).

    Opened by clicking a player's or the board's card slot; hosts a CardPickerWidget.
    """

    cardToggled = Signal(str)
    clearRequested = Signal()
    closed = Signal()

    def __init__(self, table: QWidget):
        super().__init__(table)
        self.setObjectName("cardSelectorPopup")
        self.setStyleSheet(
            "QFrame#cardSelectorPopup { background: #ffffff; border: 1px solid #888; border-radius: 6px; }"
            "QLabel { background: transparent; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 10)
        lay.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("CARD SELECTOR")
        title.setStyleSheet("color: #333; font-size: 12px; font-weight: bold; letter-spacing: 1px;")
        header.addWidget(title)
        self._target_label = QLabel("")
        self._target_label.setStyleSheet("color: #1a5276; font-size: 12px; font-weight: bold;")
        header.addWidget(self._target_label)
        self.cards_label = QLabel("(none)")
        self.cards_label.setStyleSheet("color: #333; font-size: 12px; font-weight: bold;")
        header.addWidget(self.cards_label)
        header.addStretch()
        clear_btn = QPushButton("Clear")
        clear_btn.setToolTip("Remove all cards from this player / board street")
        clear_btn.setFixedHeight(22)
        clear_btn.clicked.connect(self.clearRequested)
        header.addWidget(clear_btn)
        close_btn = QPushButton("\u00d7")
        close_btn.setToolTip("Close (Esc)")
        close_btn.setFixedSize(22, 22)
        close_btn.setStyleSheet(
            "QPushButton { border: none; color: #555; font-family: 'Segoe UI'; font-size: 18px; "
            "background: transparent; padding: 0px 0px 3px 0px; }"
            "QPushButton:hover { color: #000; background: #eee; border-radius: 3px; }")
        close_btn.clicked.connect(self.close_popup)
        header.addWidget(close_btn)
        lay.addLayout(header)

        self.picker = CardPickerWidget()
        self.picker.cardToggled.connect(self.cardToggled)
        lay.addWidget(self.picker)

        self.hide()
        table.installEventFilter(self)     # stay centred when the table resizes

    def set_target(self, text: str):
        self._target_label.setText(f"\u2014 {text}" if text else "")

    def open_popup(self):
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self.setFocus()

    def close_popup(self):
        if self.isVisible():
            self.hide()
            self.closed.emit()

    def _reposition(self):
        table = self.parentWidget()
        self.move(max(0, (table.width() - self.width()) // 2),
                  max(0, (table.height() - self.height()) // 2))

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
            self._reposition()
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close_popup()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        event.accept()      # don't let clicks fall through to the table underneath


class _StreetRangeGrid(QWidget):
    """13x13 hand grid in a light style. Hands in the range are filled in proportion to their
    weight in the colour of their action (bet / raise / call / check), lavender when no action
    is set; greyed text = available but not in the range; shaded = not available (it wasn't in
    the previous street's range). Selected hands (from the slider / Top % / Select buttons) are
    outlined in blue. Click applies the paint mode, drag paints."""

    changed = Signal()

    ACTION_COLORS = {
        'bet': QColor(168, 222, 150),
        'raise': QColor(250, 190, 120),
        'call': QColor(150, 195, 240),
        'check': QColor(255, 230, 150),
    }
    IN_RANGE = QColor(222, 212, 242)
    BLOCKED = QColor(232, 232, 232)
    BORDER = QColor(205, 205, 205)
    SELECT = QColor(40, 90, 200)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._w = [[0.0] * 13 for _ in range(13)]
        self._act: List[List[Optional[str]]] = [[None] * 13 for _ in range(13)]
        self._valid = [[True] * 13 for _ in range(13)]
        self._no_bet = [[False] * 13 for _ in range(13)]   # can't be bet / raised (checked before)
        self._mode = 'bet'                      # bet | raise | call | check | range | remove
        self._sel: Set[Tuple[int, int]] = set()  # selected cells (outlined)
        self._drag: Optional[Tuple[float, Optional[str]]] = None
        self._dragged: set = set()
        self.setMinimumSize(13 * 32, 13 * 26)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_mode(self, mode: str):
        self._mode = mode

    def set_selection(self, cells: Set[Tuple[int, int]]):
        self._sel = set(cells)
        self.update()

    def state(self):
        return [row[:] for row in self._w], [row[:] for row in self._act]

    def set_state(self, weights, actions, valid, no_bet=None):
        self._w = [row[:] for row in weights]
        self._act = [row[:] for row in actions]
        self._valid = [row[:] for row in valid]
        self._no_bet = [row[:] for row in no_bet] if no_bet else [[False] * 13 for _ in range(13)]
        self.update()

    def _cell_at(self, pos) -> Optional[Tuple[int, int]]:
        cw, ch = self.width() / 13.0, self.height() / 13.0
        col, row = int(pos.x() // cw), int(pos.y() // ch)
        return (row, col) if 0 <= row < 13 and 0 <= col < 13 else None

    def _target(self, r: int, c: int) -> Tuple[float, Optional[str]]:
        """(weight, action) a click on (r, c) sets — clicking a hand already in the
        chosen state removes it."""
        w, act = self._w[r][c], self._act[r][c]
        if self._mode == 'remove':
            return 0.0, None
        if self._mode == 'range':
            return (0.0, None) if w > 0 and act is None else ((w if w > 0 else 1.0), None)
        if w > 0 and act == self._mode:
            return 0.0, None
        return (w if w > 0 else 1.0), self._mode

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        cell = self._cell_at(event.position())
        if cell is None or not self._valid[cell[0]][cell[1]]:
            return
        self._drag = self._target(*cell)
        self._dragged = set()
        self._apply(cell)

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._drag is None:
            return
        cell = self._cell_at(event.position())
        if cell is not None and cell not in self._dragged and self._valid[cell[0]][cell[1]]:
            self._apply(cell)

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._drag = None

    def _apply(self, cell):
        r, c = cell
        self._dragged.add(cell)
        weight, act = self._drag
        if act in ('bet', 'raise') and self._no_bet[r][c]:
            return                               # checked / called last street: can't bet now
        if weight > 0 and self._w[r][c] > 0:
            weight = self._w[r][c]               # keep a partial weight when only the action changes
        if (self._w[r][c], self._act[r][c]) != (weight, act):
            self._w[r][c], self._act[r][c] = weight, act
            self.update()
            self.changed.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        cw, ch = self.width() / 13.0, self.height() / 13.0
        painter.setFont(QFont("Segoe UI", max(8, int(min(cw, ch) * 0.30))))
        for r in range(13):
            for c in range(13):
                rect = QRectF(c * cw, r * ch, cw, ch)
                w, act = self._w[r][c], self._act[r][c]
                if not self._valid[r][c]:
                    painter.fillRect(rect, self.BLOCKED)
                    painter.setPen(QPen(self.BORDER, 1))
                    painter.drawRect(rect)
                    painter.setPen(QColor(205, 205, 205))
                    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, HAND_GRID[r][c])
                    continue
                painter.fillRect(rect, QColor(255, 255, 255))
                if w > 0:
                    color = self.ACTION_COLORS.get(act, self.IN_RANGE)
                    painter.fillRect(QRectF(rect.x(), rect.y(), cw * min(w, 1.0), ch), color)
                if (r, c) in self._sel:
                    painter.fillRect(rect, QColor(40, 90, 200, 40))
                if self._no_bet[r][c]:
                    # small corner mark: checked / called last street, so no bet / raise here
                    k = min(cw, ch) * 0.28
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(200, 150, 40))
                    painter.drawPolygon([QPointF(rect.right() - k, rect.top()),
                                         QPointF(rect.right(), rect.top()),
                                         QPointF(rect.right(), rect.top() + k)])
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(self.BORDER, 1))
                painter.drawRect(rect)
                painter.setPen(QColor(20, 20, 20) if w > 0 or (r, c) in self._sel else QColor(170, 170, 170))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, HAND_GRID[r][c])
        # Selection outline on top so neighbouring cells don't cover it
        painter.setPen(QPen(self.SELECT, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for r, c in self._sel:
            painter.drawRect(QRectF(c * cw + 1, r * ch + 1, cw - 2, ch - 2))
        painter.end()


class _BoardStrip(QWidget):
    """The community cards for a street: dealt cards face up, undealt slots dashed."""

    CW, CH, GAP = 28, 38, 4
    SUIT_SYM = {'h': '♥', 'd': '♦', 'c': '♣', 's': '♠'}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cards: List[str] = []
        self._slots = 0
        self.setFixedSize(5 * self.CW + 4 * self.GAP + 2, self.CH + 2)

    def set_board(self, cards: List[str], slots: int):
        self._cards, self._slots = list(cards)[:slots], slots
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._slots == 0:
            painter.setPen(QColor(150, 150, 150))
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Normal, True))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             "No board (preflop)")
            return
        for i in range(self._slots):
            rect = QRectF(1 + i * (self.CW + self.GAP), 1, self.CW, self.CH)
            if i < len(self._cards):
                card = self._cards[i]
                rank, suit = card[:-1], card[-1]
                red = suit in 'hd'
                painter.setPen(QPen(QColor(150, 150, 150), 1))
                painter.setBrush(QColor(255, 255, 255))
                painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(QColor(200, 30, 30) if red else QColor(25, 25, 25))
                painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
                painter.drawText(QRectF(rect.x(), rect.y() + 1, rect.width(), rect.height() * 0.48),
                                 Qt.AlignmentFlag.AlignCenter, rank)
                painter.setFont(QFont("Segoe UI", 12))
                painter.drawText(QRectF(rect.x(), rect.y() + rect.height() * 0.42, rect.width(),
                                        rect.height() * 0.55),
                                 Qt.AlignmentFlag.AlignCenter, self.SUIT_SYM.get(suit, suit))
            else:
                painter.setPen(QPen(QColor(170, 170, 170), 1, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(rect, 4, 4)
        painter.end()


class _ActionPie(QWidget):
    """Pie of the range split: bet / check / no action (by combos)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parts: List[Tuple[float, QColor]] = []
        self.setFixedSize(62, 62)

    def set_parts(self, parts: List[Tuple[float, QColor]]):
        self._parts = parts
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(4, 4, self.width() - 8, self.height() - 8)
        total = sum(v for v, _ in self._parts)
        painter.setPen(QPen(QColor(150, 150, 150), 1))
        if total <= 0:
            painter.setBrush(QColor(245, 245, 245))
            painter.drawEllipse(rect)
            return
        start = 90 * 16
        for v, color in self._parts:
            if v <= 0:
                continue
            span = -int(round(v / total * 360 * 16))
            painter.setBrush(color)
            painter.drawPie(rect, start, span)
            start += span
        painter.end()


class StreetRangeDialog(QDialog):
    """Pick a player's range street by street (Preflop / Flop / Turn / River), and for each
    hand in it whether the player bets or checks.

    On the flop, turn and river only hands still in the previous street's range can be picked.
    Each street starts from its saved (locked) range, or from the automatic one.
    "Save → next street" stores the street and carries its range on to the next one (unless
    that street already has its own range). OK saves the edited streets.
    """

    STREETS = [('preflop', 'Preflop'), ('flop', 'Flop'), ('turn', 'Turn'), ('river', 'River')]
    MODES = [('bet', 'Bet'), ('raise', 'Raise'), ('call', 'Call'), ('check', 'Check'),
             ('range', 'In range'), ('remove', 'Remove')]
    ACTION_LABELS = [('bet', 'Bet'), ('raise', 'Raise'), ('call', 'Call'), ('check', 'Check')]

    def __init__(self, parent, player_name: str, start_street: str,
                 initial: Dict[str, Dict[str, float]], locked_streets: Set[str],
                 actions: Optional[Dict[str, Dict[str, str]]] = None,
                 board: Optional[Dict[str, List[str]]] = None,
                 on_save: Optional[Callable[[Dict[str, Optional[Dict[str, float]]],
                                             Dict[str, Dict[str, str]]], None]] = None):
        super().__init__(parent)
        self._on_save = on_save         # called with (ranges, actions) on every Save / OK
        self.setWindowTitle(f"Range — {player_name}")
        actions = actions or {}
        self._board = board or {}       # street -> community cards on that street
        # street -> 13x13 weights / actions; 'saved' = streets with their own range
        self._ranges = {st: self._to_grid(initial.get(st, {})) for st, _ in self.STREETS}
        self._acts = {st: [[(actions.get(st) or {}).get(HAND_GRID[r][c]) for c in range(13)]
                           for r in range(13)] for st, _ in self.STREETS}
        self._auto = {st: self._to_grid(initial.get('_auto_' + st, initial.get(st, {})))
                      for st, _ in self.STREETS}
        self._saved: Set[str] = set(locked_streets)
        self._edited: Set[str] = set()
        self._street = start_street if start_street in self._ranges else 'preflop'

        root = QHBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)
        root.setSpacing(8)

        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(3)

        side.addWidget(self._section("Street"))
        self._street_btns: Dict[str, QPushButton] = {}
        street_row = QHBoxLayout()
        street_row.setSpacing(3)
        for st, label in self.STREETS:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setStyleSheet(
                "QPushButton { padding: 2px 2px; font-size: 11px; border: 1px solid #ccc; "
                "border-radius: 3px; background: #fafafa; }"
                "QPushButton:checked { background: #3a7abf; color: white; border-color: #2a5a9f; "
                "font-weight: bold; }")
            btn.clicked.connect(lambda _=False, s=st: self._switch(s))
            self._street_btns[st] = btn
            street_row.addWidget(btn)
        side.addLayout(street_row)

        side.addWidget(self._section("Board"))
        self._board_strip = _BoardStrip()
        side.addWidget(self._board_strip)

        # Action split (pie + bet / raise / call / check percentages), Snowie-style
        side.addWidget(self._section("Action split"))
        pie_row = QHBoxLayout()
        pie_row.setSpacing(6)
        self._pie = _ActionPie()
        pie_row.addWidget(self._pie, 0, Qt.AlignmentFlag.AlignTop)
        pie_text = QVBoxLayout()
        pie_text.setSpacing(1)
        self._split = QLabel("")
        self._split.setStyleSheet("font-size: 11px;")
        pie_text.addWidget(self._split)
        self._stats = QLabel("")
        self._stats.setStyleSheet("font-size: 11px;")
        pie_text.addWidget(self._stats)
        self._state = QLabel("")
        self._state.setStyleSheet("font-size: 10px; color: #777;")
        self._state.setWordWrap(True)
        pie_text.addWidget(self._state)
        pie_row.addLayout(pie_text, 1)
        side.addLayout(pie_row)

        assign_lbl = self._section("Assign action")
        assign_lbl.setToolTip("Select hands with the Range % slider, Top % or the Select buttons, then\n"
                              "click an action to assign it. Or click / drag hands to paint them.\n"
                              "Only hands with an action go on to the next street; shaded hands\n"
                              "didn't have one on the previous street.")
        side.addWidget(assign_lbl)
        self._mode_btns: Dict[str, QPushButton] = {}
        colors = {m: c.name() for m, c in _StreetRangeGrid.ACTION_COLORS.items()}
        colors.update({'range': _StreetRangeGrid.IN_RANGE.name(), 'remove': '#ffffff'})
        mode_grid = QGridLayout()
        mode_grid.setSpacing(4)
        for i, (mode, label) in enumerate(self.MODES):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setStyleSheet(
                f"QPushButton {{ padding: 3px 2px; border: 1px solid #bbb; border-radius: 3px; "
                f"background: {colors[mode]}; color: #222; }}"
                "QPushButton:checked { border: 2px solid #2a5a9f; font-weight: bold; }")
            btn.setToolTip(("Remove the selected hands from the range" if mode == 'remove' else
                            "Put the selected hands in the range with no action" if mode == 'range' else
                            f"{label} with the selected hands")
                           + "\n(also what clicking / dragging on the grid does)")
            btn.clicked.connect(lambda _=False, m=mode: self._set_mode(m))
            self._mode_btns[mode] = btn
            mode_grid.addWidget(btn, i // 3, i % 3)
        side.addLayout(mode_grid)
        check_rest = QPushButton("Check all not bet")
        check_rest.setStyleSheet(
            f"QPushButton {{ padding: 3px 2px; border: 1px solid #bbb; border-radius: 3px; "
            f"background: {colors['check']}; color: #222; }}"
            "QPushButton:hover { border: 1px solid #2a5a9f; }")
        check_rest.setToolTip("Mark every available hand that has no action yet as Check\n"
                              "(hands marked Bet / Raise / Call keep their action)")
        check_rest.clicked.connect(self._check_rest)
        side.addWidget(check_rest)
        self._bet_only_cb = QCheckBox("Only bet/raise hands bet/raised last street")
        self._bet_only_cb.setStyleSheet("font-size: 10px;")
        self._bet_only_cb.setToolTip("On the flop, turn and river only hands that were bet or raised on the\n"
                                     "previous street can be bet or raised; hands that checked or called\n"
                                     "(marked with an orange corner) can only check, call or be removed")
        self._bet_only_cb.setChecked(QSettings("PokerAnalyzer", "HoldemDatabase")
                                     .value("scenario/bet_only_after_bet", False, type=bool))
        self._bet_only_cb.toggled.connect(self._on_bet_only)
        side.addWidget(self._bet_only_cb)
        sel_row = QHBoxLayout()
        sel_row.setSpacing(4)
        self._sel_label = QLabel("")
        self._sel_label.setStyleSheet("font-size: 11px; color: #2858c8; font-weight: bold;")
        sel_row.addWidget(self._sel_label, 1)
        self._sel_clear = QPushButton("Clear selection")
        self._sel_clear.setStyleSheet("QPushButton { font-size: 10px; padding: 2px 6px; }")
        self._sel_clear.clicked.connect(lambda: self._set_selection(set()))
        sel_row.addWidget(self._sel_clear)
        side.addLayout(sel_row)
        side.addWidget(self._section("Select"))
        quick = QGridLayout()
        quick.setSpacing(4)
        for i, label in enumerate(("All", "Clear", "Pairs", "Suited", "Broadway", "Auto")):
            b = QPushButton(label)
            b.setStyleSheet(
                "QPushButton { padding: 2px; border: 1px solid #bbb; border-radius: 3px; background: #f4f4f4; }"
                "QPushButton:hover { background: #e6e6e6; }")
            b.setToolTip("Back to the automatic (action-based) range for this street" if label == "Auto"
                         else "Remove every hand from this street's range" if label == "Clear"
                         else f"Select {label.lower()} (available hands) — then click an action")
            b.clicked.connect(lambda _=False, l=label: self._quick(l))
            quick.addWidget(b, i // 3, i % 3)
        side.addLayout(quick)

        # Range % — strongest hands by preflop strength, as a band (slider) or top X% (box)
        side.addWidget(self._section("Range %"))
        pct_row = QHBoxLayout()
        pct_row.setSpacing(6)
        self._pct_label = QLabel("0-100%")
        self._pct_label.setStyleSheet("font-size: 10px; min-width: 46px;")
        pct_row.addWidget(self._pct_label)
        self._pct_slider = _RangeSlider()
        self._pct_slider.setToolTip("Drag the handles to select a band of the hands in this street's range\n"
                                    "by strength (e.g. 0-15% = the strongest 15% of the range,\n"
                                    "10-25% = the next 15%). With an empty range: of all available hands.")
        self._pct_slider.valueChanged.connect(self._on_pct_slider)
        pct_row.addWidget(self._pct_slider, 1)
        side.addLayout(pct_row)
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        top_row.addWidget(QLabel("Top"))
        self._pct_spin = QDoubleSpinBox()
        self._pct_spin.setRange(0.0, 100.0)
        self._pct_spin.setDecimals(1)
        self._pct_spin.setSingleStep(1.0)
        self._pct_spin.setSuffix(" %")
        self._pct_spin.setToolTip("Select the strongest X% of the combos in this street's range\n"
                                  "(of all available hands when the range is empty) — then click an action")
        self._pct_spin.setKeyboardTracking(False)      # apply on Enter / arrows, not every keystroke
        self._pct_spin.valueChanged.connect(self._on_pct_spin)
        # Enter re-applies the same number too (e.g. 50% again on the next street)
        self._pct_spin.editingFinished.connect(lambda: self._on_pct_spin(self._pct_spin.value()))
        top_row.addWidget(self._pct_spin)
        top_row.addWidget(QLabel("of range"))
        top_row.addStretch()
        side.addLayout(top_row)
        # Shortcuts: select the top X% of the range
        pct_btns = QHBoxLayout()
        pct_btns.setSpacing(3)
        for pct in (100, 80, 70, 60, 50, 40, 30):
            b = QPushButton(f"{pct}%")
            b.setStyleSheet(
                "QPushButton { padding: 3px 0px; font-size: 10px; border: 1px solid #bbb; "
                "border-radius: 3px; background: #eef3fb; } QPushButton:hover { background: #dce7f7; }")
            b.setToolTip(f"Select the strongest {pct}% of this street's range — then click an action")
            b.clicked.connect(lambda _=False, v=pct: self._select_top(v))
            pct_btns.addWidget(b)
        side.addLayout(pct_btns)
        side.addStretch()

        ok_row = QHBoxLayout()
        ok_row.setSpacing(4)
        self._next_btn = QPushButton("")
        self._next_btn.setStyleSheet(
            "QPushButton { background: #3a7abf; color: white; font-weight: bold; padding: 4px 6px; "
            "border-radius: 3px; } QPushButton:hover { background: #4a8acf; }")
        self._next_btn.clicked.connect(self._save_and_next)
        ok_row.addWidget(self._next_btn, 1)
        ok_btn = QPushButton("OK")
        ok_btn.setStyleSheet(
            "QPushButton { background: #4caf3a; color: white; font-weight: bold; padding: 4px 10px; "
            "border-radius: 3px; } QPushButton:hover { background: #5cc04a; }")
        ok_btn.clicked.connect(self._accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_row.addWidget(ok_btn)
        ok_row.addWidget(cancel_btn)
        side.addLayout(ok_row)

        side_w = QWidget()
        side_w.setLayout(side)
        side_w.setFixedWidth(230)
        root.addWidget(side_w)

        self._grid = _StreetRangeGrid()
        self._grid.changed.connect(self._on_grid_changed)
        root.addWidget(self._grid, 1)

        self._selection: Set[Tuple[int, int]] = set()
        self._set_mode('bet')
        self._show()
        self._fit_to_screen()

    def _fit_to_screen(self):
        """Open at a size that fits the screen's work area (with room for the title bar), centred."""
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        if avail is None:
            self.resize(860, 640)
            return
        w = min(880, avail.width() - 40)
        h = min(660, avail.height() - 60)
        hint = self.minimumSizeHint()
        self.resize(max(w, hint.width()), max(h, hint.height()))
        self.move(avail.x() + (avail.width() - self.width()) // 2,
                  avail.y() + max(0, (avail.height() - self.height() - 30) // 2))

    # ── helpers ──
    @staticmethod
    def _section(text: str) -> QLabel:
        lbl = QLabel(text.upper())
        lbl.setStyleSheet("color: #666; font-size: 10px; font-weight: bold; padding-top: 3px;")
        return lbl

    @staticmethod
    def _to_grid(rng: Dict[str, float]) -> List[List[float]]:
        return [[float(rng.get(HAND_GRID[r][c], 0.0)) for c in range(13)] for r in range(13)]

    @staticmethod
    def _to_dict(grid: List[List[float]]) -> Dict[str, float]:
        return {HAND_GRID[r][c]: grid[r][c] for r in range(13) for c in range(13)}

    @staticmethod
    def _n(r: int, c: int) -> int:
        return 6 if r == c else 4 if c > r else 12

    def _names(self) -> List[str]:
        return [st for st, _ in self.STREETS]

    def _prev_street(self, street: str) -> Optional[str]:
        i = self._names().index(street)
        return self._names()[i - 1] if i > 0 else None

    def _next_street(self) -> Optional[str]:
        names = self._names()
        i = names.index(self._street)
        return names[i + 1] if i + 1 < len(names) else None

    def _carried(self, street: str) -> List[List[float]]:
        """Weights of the hands that go on from this street to the next: those with an action
        (bet / raise / call / check) — being in the range isn't enough. A street with no
        actions at all (e.g. an untouched automatic range) passes its whole range on."""
        w = self._mask_to_valid(street)
        a = self._acts[street]
        if not any(a[r][c] and w[r][c] > 0 for r in range(13) for c in range(13)):
            return [row[:] for row in w]
        return [[w[r][c] if a[r][c] else 0.0 for c in range(13)] for r in range(13)]

    def _valid(self, street: str) -> List[List[bool]]:
        """Hands that can be in this street's range: those carried on from the previous street."""
        prev = self._prev_street(street)
        if prev is None:
            return [[True] * 13 for _ in range(13)]
        pw = self._carried(prev)
        return [[pw[r][c] > 0 for c in range(13)] for r in range(13)]

    def _mask_to_valid(self, street: str) -> List[List[float]]:
        """Street's weights with hands that aren't available any more removed."""
        valid = self._valid(street)
        w, a = self._ranges[street], self._acts[street]
        for r in range(13):
            for c in range(13):
                if not valid[r][c]:
                    w[r][c], a[r][c] = 0.0, None
        return w

    def _set_mode(self, mode: str):
        """Pick the action for grid clicks; with hands selected, also assign it to them."""
        for m, btn in self._mode_btns.items():
            btn.setChecked(m == mode)
        self._grid.set_mode(mode)
        if getattr(self, '_selection', None):
            self._assign_to_selection(mode)

    def _reset_pct(self):
        """Slider back to 0-100% and the Top % box to 0 (a new street has a new range)."""
        self._pct_slider.setValues(0, 100)
        self._pct_label.setText("0-100%")
        self._pct_spin.blockSignals(True)
        self._pct_spin.setValue(0.0)
        self._pct_spin.blockSignals(False)

    def _set_selection(self, cells: Set[Tuple[int, int]]):
        valid = self._valid(self._street)
        self._selection = {(r, c) for r, c in cells if valid[r][c]}
        self._grid.set_selection(self._selection)
        n = sum(self._n(r, c) for r, c in self._selection)
        blocked = self._bet_blocked(self._street)
        rng = sum(self._n(r, c) for r in range(13) for c in range(13)
                  if self._ranges[self._street][r][c] > 0 and not blocked[r][c])
        share = f"{n / rng * 100:.0f}%" if rng else f"{n / 1326 * 100:.1f}% of all"
        self._sel_label.setText(f"{len(self._selection)} hands · {n} combos ({share})"
                                if self._selection else "")
        self._sel_clear.setVisible(bool(self._selection))

    def _assign_to_selection(self, mode: str):
        """Give every selected hand the action (adding it to the range), put it in the range
        with no action ('range'), or take it out ('remove'); then clear the selection."""
        self._store_grid()
        w, a = self._ranges[self._street], self._acts[self._street]
        blocked = self._bet_blocked(self._street) if mode in ('bet', 'raise') else None
        for r, c in self._selection:
            if blocked and blocked[r][c]:
                continue                         # checked / called last street: can't bet now
            if mode == 'remove':
                w[r][c], a[r][c] = 0.0, None
            else:
                w[r][c] = w[r][c] if w[r][c] > 0 else 1.0
                a[r][c] = None if mode == 'range' else mode
        self._mark_edited(self._street)
        self._set_selection(set())
        self._show()

    def _bet_blocked(self, street: str) -> List[List[bool]]:
        """Hands that can't be bet / raised on this street: with the option on, those that
        were checked or called (not bet / raised) on the previous street."""
        prev = self._prev_street(street)
        none = [[False] * 13 for _ in range(13)]
        cb = getattr(self, "_bet_only_cb", None)
        if prev is None or cb is None or not cb.isChecked():
            return none
        pa = self._acts[prev]
        if not any(pa[r][c] for r in range(13) for c in range(13)):
            return none                          # previous street has no actions set
        return [[pa[r][c] not in ('bet', 'raise') for c in range(13)] for r in range(13)]

    def _on_bet_only(self, on: bool):
        QSettings("PokerAnalyzer", "HoldemDatabase").setValue("scenario/bet_only_after_bet", on)
        self._store_grid()
        self._set_selection(set())
        self._reset_pct()
        self._show()

    def _check_rest(self):
        """Every available hand with no action yet (in the range or not) becomes a Check."""
        self._store_grid()
        self._mask_to_valid(self._street)
        valid = self._valid(self._street)
        w, a = self._ranges[self._street], self._acts[self._street]
        changed = False
        for r in range(13):
            for c in range(13):
                if valid[r][c] and not a[r][c]:
                    w[r][c] = w[r][c] if w[r][c] > 0 else 1.0
                    a[r][c] = 'check'
                    changed = True
        if changed:
            self._mark_edited(self._street)
        self._set_selection(set())
        self._show()

    def _show(self):
        for st, btn in self._street_btns.items():
            btn.setChecked(st == self._street)
            label = dict(self.STREETS)[st]
            btn.setText(label + (" \u2713" if st in self._saved else ""))
        self._board_strip.set_board(self._board.get(self._street, []),
                                    {'preflop': 0, 'flop': 3, 'turn': 4, 'river': 5}[self._street])
        self._mask_to_valid(self._street)
        self._grid.set_state(self._ranges[self._street], self._acts[self._street],
                             self._valid(self._street), self._bet_blocked(self._street))
        nxt = self._next_street()
        self._next_btn.setText(f"Save \u2192 {dict(self.STREETS)[nxt]}" if nxt else "Save")
        self._update_stats()

    def _update_stats(self):
        w, a = self._ranges[self._street], self._acts[self._street]
        tot = 0.0
        by_act = {k: 0.0 for k, _ in self.ACTION_LABELS}
        for r in range(13):
            for c in range(13):
                n = w[r][c] * self._n(r, c)
                tot += n
                if a[r][c] in by_act:
                    by_act[a[r][c]] += n
        # Anything in the range not marked as an action counts as a check
        by_act['check'] += tot - sum(by_act.values())
        colors = _StreetRangeGrid.ACTION_COLORS
        self._pie.set_parts([(by_act[k], colors[k]) for k, _ in self.ACTION_LABELS])
        pct = (lambda v: f"{100 * v / tot:.1f}%") if tot else (lambda v: "—")
        lines = [f"<b>{label}</b> {pct(by_act[k])} &nbsp;<span style='color:#555'>{by_act[k]:.0f} combos</span>"
                 for k, label in self.ACTION_LABELS if by_act[k] > 0.5]
        if not lines:
            lines.append("<span style='color:#777'>Empty range</span>")
        self._split.setText("<br>".join(lines))
        self._stats.setText(f"<b>{tot / 1326 * 100:.1f}%</b> of hands &nbsp;·&nbsp; {tot:.0f} combos")
        self._state.setText("Saved range for this street" if self._street in self._saved
                            else "Automatic range (from the actions) — edit to set your own")

    def _mark_edited(self, street: str):
        self._saved.add(street)
        self._edited.add(street)

    # ── actions ──
    def _store_grid(self):
        w, a = self._grid.state()
        self._ranges[self._street], self._acts[self._street] = w, a

    def _switch(self, street: str):
        self._store_grid()
        self._street = street
        self._set_selection(set())
        self._reset_pct()
        self._show()

    def _on_grid_changed(self):
        self._store_grid()
        self._mark_edited(self._street)
        self._show()

    def _quick(self, label: str):
        valid = self._valid(self._street)
        if label == 'Auto':
            self._ranges[self._street] = [row[:] for row in self._auto[self._street]]
            self._acts[self._street] = [[None] * 13 for _ in range(13)]
            self._saved.discard(self._street)
            self._edited.add(self._street)
            self._show()
            return
        if label == 'Clear':
            self._ranges[self._street] = [[0.0] * 13 for _ in range(13)]
            self._acts[self._street] = [[None] * 13 for _ in range(13)]
            self._mark_edited(self._street)
            self._set_selection(set())
            self._show()
            return
        # All / Pairs / Suited / Broadway: select those hands (then click an action)
        broadway = set('AKQJT')
        cells = set()
        for r in range(13):
            for c in range(13):
                hand = HAND_GRID[r][c]
                pick = (label == 'All' or (label == 'Pairs' and r == c)
                        or (label == 'Suited' and c > r)
                        or (label == 'Broadway' and hand[0] in broadway and hand[1] in broadway))
                if pick and valid[r][c]:
                    cells.add((r, c))
        self._set_selection(cells)

    # ── Range % ──
    def _on_pct_slider(self, lo: int, hi: int):
        self._pct_label.setText(f"{lo}-{hi}%")
        self._pct_spin.blockSignals(True)
        self._pct_spin.setValue(hi - lo)
        self._pct_spin.blockSignals(False)
        self._select_band(lo, hi)

    def _select_top(self, pct: float):
        """Shortcut button: select the top pct% of the range (and show it on the box / slider)."""
        self._pct_spin.blockSignals(True)
        self._pct_spin.setValue(pct)
        self._pct_spin.blockSignals(False)
        self._on_pct_spin(pct)

    def _on_pct_spin(self, value: float):
        self._pct_slider.setValues(0, int(round(value)))
        self._pct_label.setText(f"0-{int(round(value))}%")
        self._select_band(0.0, value)

    def _band_base(self) -> List[Tuple[int, int]]:
        """Hands the Range % slider / Top % box work over, strongest first: those in this
        street's range (or, with an empty range, every hand available on the street). With
        "Only bet/raise hands bet/raised last street" on, hands that only checked / called on
        the previous street are left out."""
        self._store_grid()
        w = self._ranges[self._street]
        valid = self._valid(self._street)
        blocked = self._bet_blocked(self._street)
        valid = [[valid[r][c] and not blocked[r][c] for c in range(13)] for r in range(13)]
        order = [HAND_GRID_INDEX[h] for h in PREFLOP_HAND_RANK]
        in_range = [(r, c) for r, c in order if valid[r][c] and w[r][c] > 0]
        return in_range or [(r, c) for r, c in order if valid[r][c]]

    def _select_band(self, lo: float, hi: float):
        """Select the hands whose place in the strength order falls in [lo, hi]% of the
        combos in this street's range (see _band_base) — then click an action."""
        base = self._band_base()
        w = self._ranges[self._street]
        weight = {(r, c): self._n(r, c) * (w[r][c] if w[r][c] > 0 else 1.0) for r, c in base}
        total = sum(weight.values()) or 1.0
        cells = set()
        cum = 0.0
        for cell in base:
            start = cum / total * 100
            cum += weight[cell]
            if lo <= start < hi:
                cells.add(cell)
        self._set_selection(cells)

    def _save_and_next(self):
        """Save this street and carry its range to the next street."""
        self._store_grid()
        self._mark_edited(self._street)
        nxt = self._next_street()
        if nxt is None:
            self._accept()
            return
        # The next street = the hands with an action here; hands it already had keep their
        # action there, newly carried hands come in with none, the rest drop out
        carried = self._carried(self._street)
        old_w, old_a = self._ranges[nxt], self._acts[nxt]
        self._ranges[nxt] = [[(old_w[r][c] if old_w[r][c] > 0 else carried[r][c]) if carried[r][c] > 0
                              else 0.0 for c in range(13)] for r in range(13)]
        self._acts[nxt] = [[old_a[r][c] if carried[r][c] > 0 and old_w[r][c] > 0 else None
                            for c in range(13)] for r in range(13)]
        self._mark_edited(nxt)
        self._commit()
        self._street = nxt
        self._set_selection(set())
        self._reset_pct()
        self._show()

    def _commit(self):
        """Hand the edited streets to the scenario now (so its views update) — Cancel then
        only drops changes made after the last Save."""
        self._store_grid()
        # A change on an earlier street can make hands on later streets unavailable
        for st in self._names():
            before = [row[:] for row in self._ranges[st]]
            if self._mask_to_valid(st) != before and st in self._saved:
                self._edited.add(st)
        if self._edited and self._on_save:
            self._on_save(self.result_ranges(), self.result_actions())
            self._edited = set()

    def _accept(self):
        self._commit()
        self.accept()

    def result_ranges(self) -> Dict[str, Optional[Dict[str, float]]]:
        """Edited streets: street -> range dict to lock, or None to unlock (back to auto)."""
        return {st: (self._to_dict(self._ranges[st]) if st in self._saved else None)
                for st in self._edited}

    def result_actions(self) -> Dict[str, Dict[str, str]]:
        """Edited streets: street -> {hand: 'bet' | 'check'} for hands in the range."""
        out = {}
        for st in self._edited:
            w, a = self._ranges[st], self._acts[st]
            out[st] = {HAND_GRID[r][c]: a[r][c] for r in range(13) for c in range(13)
                       if a[r][c] and w[r][c] > 0}
        return out


# ---------------------------------------------------------------------------
# PlayerEditDialog
# ---------------------------------------------------------------------------

class PlayerEditDialog(QDialog):
    """Edit player names and stacks."""

    def __init__(self, parent, player_data: Dict[int, Dict]):
        super().__init__(parent)
        self.setWindowTitle("Edit Players")
        self.resize(350, 300)
        self._data = {k: dict(v) for k, v in player_data.items()}

        layout = QVBoxLayout(self)
        self._table = QTableWidget(len(self._data), 3)
        self._table.setHorizontalHeaderLabels(["Seat", "Name", "Stack"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        for i, (seat, info) in enumerate(sorted(self._data.items())):
            item = QTableWidgetItem(str(seat))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self._table.setItem(i, 0, item)
            name_edit = QLineEdit(info['name'])
            self._table.setCellWidget(i, 1, name_edit)
            stack_spin = QDoubleSpinBox()
            stack_spin.setRange(0, 100000)
            stack_spin.setDecimals(2)
            stack_spin.setValue(info['stack'])
            stack_spin.setPrefix("$")
            self._table.setCellWidget(i, 2, stack_spin)

        layout.addWidget(self._table)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("OK")
        ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(ok_btn)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    def get_data(self) -> Dict[int, Dict]:
        for i, seat in enumerate(sorted(self._data.keys())):
            self._data[seat] = {
                'name': self._table.cellWidget(i, 1).text(),
                'stack': self._table.cellWidget(i, 2).value(),
            }
        return self._data


# ---------------------------------------------------------------------------
# _parse_card_text
# ---------------------------------------------------------------------------

def _parse_card_text(text: str):
    """Parse 'AsKh' → (['As','Kh'], None) or (None, 'error message')."""
    _RANKS = 'AKQJT98765432'
    _SUITS = 'shdc'
    text = text.strip().replace(' ', '')
    if not text:
        return [], None
    cards = []
    i = 0
    while i < len(text):
        if i + 1 >= len(text):
            return None, f"Incomplete card at char {i + 1}"
        rank = text[i].upper()
        suit = text[i + 1].lower()
        if rank not in _RANKS:
            return None, f"Invalid rank '{text[i]}'"
        if suit not in _SUITS:
            return None, f"Invalid suit '{text[i + 1]}'"
        cards.append(rank + suit)
        i += 2
    return cards, None


# ---------------------------------------------------------------------------
# QuickSetupDialog
# ---------------------------------------------------------------------------

class QuickSetupDialog(QDialog):
    """Type hands quickly — e.g. 'AsKh' for Ace-of-spades + King-of-hearts."""

    def __init__(self, player_seats: List[Tuple[int, str]],
                 card_assignments: Dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Quick Card Setup")
        self.setMinimumWidth(380)

        self._player_seats = player_seats
        self._inputs: Dict[str, QLineEdit] = {}
        self._status: Dict[str, QLabel] = {}

        layout = QVBoxLayout(self)

        # --- Player rows ---
        for seat, name in player_seats:
            key = f'player_{seat}'
            row = QHBoxLayout()
            lbl = QLabel(name)
            lbl.setFixedWidth(90)
            row.addWidget(lbl)
            le = QLineEdit()
            le.setPlaceholderText("e.g. AsKh")
            le.setFixedWidth(120)
            # Pre-fill from existing assignments (skip None slots)
            existing = card_assignments.get(key, [])
            le.setText(''.join(c for c in existing if c))
            self._inputs[key] = le
            row.addWidget(le)
            st = QLabel()
            st.setFixedWidth(120)
            self._status[key] = st
            row.addWidget(st)
            layout.addLayout(row)

        # --- Separator ---
        sep = QLabel()
        sep.setFrameShape(QLabel.Shape.HLine)
        sep.setStyleSheet("color: #888;")
        layout.addWidget(sep)

        # --- Board row ---
        board_key = 'board'
        row = QHBoxLayout()
        lbl = QLabel("Board")
        lbl.setFixedWidth(90)
        row.addWidget(lbl)
        le = QLineEdit()
        le.setPlaceholderText("e.g. AhKdQcJsTs")
        le.setFixedWidth(120)
        # Pre-fill board from existing assignments
        flop = card_assignments.get('board_flop', [])
        turn = card_assignments.get('board_turn', [])
        river = card_assignments.get('board_river', [])
        all_board = [c for c in flop + turn + river if c]
        le.setText(''.join(all_board))
        self._inputs[board_key] = le
        row.addWidget(le)
        st = QLabel()
        st.setFixedWidth(120)
        self._status[board_key] = st
        row.addWidget(st)
        layout.addLayout(row)

        # --- Separator ---
        sep2 = QLabel()
        sep2.setFrameShape(QLabel.Shape.HLine)
        sep2.setStyleSheet("color: #888;")
        layout.addWidget(sep2)

        # --- Buttons ---
        btn_row = QHBoxLayout()
        clear_btn = QPushButton("Clear All")
        clear_btn.clicked.connect(self._clear_all)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        self._ok_btn = QPushButton("OK")
        self._ok_btn.setDefault(True)
        self._ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._ok_btn)
        layout.addLayout(btn_row)

        # Connect validation to all inputs
        for le in self._inputs.values():
            le.textChanged.connect(self._validate)

        self._validate()

    # ------------------------------------------------------------------

    def _validate(self):
        seen: Dict[str, str] = {}  # card → field key that first claimed it
        has_error = False

        for key, le in self._inputs.items():
            max_cards = 5 if key == 'board' else 2
            cards, err = _parse_card_text(le.text())
            st = self._status[key]

            if err:
                st.setText(err)
                st.setStyleSheet("color: red; font-size: 9px;")
                has_error = True
                continue

            if len(cards) > max_cards:
                msg = f"Max {max_cards} cards"
                st.setText(msg)
                st.setStyleSheet("color: red; font-size: 9px;")
                has_error = True
                continue

            # Check duplicates
            dup = None
            for c in cards:
                if c in seen:
                    dup = c
                    break
                seen[c] = key

            if dup:
                st.setText(f"Duplicate: {dup}")
                st.setStyleSheet("color: red; font-size: 9px;")
                has_error = True
            elif cards:
                st.setText("\u2713")
                st.setStyleSheet("color: green; font-weight: bold;")
            else:
                st.setText("")
                st.setStyleSheet("")

        self._ok_btn.setEnabled(not has_error)

    def _clear_all(self):
        for le in self._inputs.values():
            le.clear()

    def get_assignments(self) -> Dict[str, List[str]]:
        result: Dict[str, List[str]] = {}
        for key, le in self._inputs.items():
            cards, _ = _parse_card_text(le.text())
            if not cards:
                continue
            if key == 'board':
                if len(cards) >= 3:
                    result['board_flop'] = cards[0:3]
                if len(cards) >= 4:
                    result['board_turn'] = [cards[3]]
                if len(cards) >= 5:
                    result['board_river'] = [cards[4]]
            else:
                result[key] = cards
        return result


# ---------------------------------------------------------------------------
# Solver Tree
# ---------------------------------------------------------------------------

from poker_solver import (
    _range_dict_to_grid, _SolverAction, _SolverNode,
    _build_solver_tree, _TreeCanvas, SolverTreeDialog,
)



# ---------------------------------------------------------------------------
# ScenarioTab (unified builder + analyzer)
# ---------------------------------------------------------------------------

class ScenarioTab(QWidget):
    """Unified scenario builder + range analyzer.

    Action buttons along the top, visual table + tree + card picker in middle,
    live range panels with equity at the bottom.
    """

    SUIT_SYM = {'h': '\u2665', 'd': '\u2666', 'c': '\u2663', 's': '\u2660'}

    def __init__(self, parent=None):
        super().__init__(parent)

        # Scenario state
        self._card_assignments: Dict[str, List[str]] = {}
        self._actions: List[Dict] = []
        self._player_data: Dict[int, Dict] = {}
        self._action_index: int = -1
        self._initial_pot_size: float = 0.0  # pot_size from hand_info (pre-action history)
        self._hero_awaiting_action: Optional[str] = None  # hero name when it's their turn (JSON load)
        self._hero_awaiting_street: Optional[str] = None  # street of the awaiting action (copy scenario)

        # Range estimation state
        self._hero_info: Dict = {}
        self._opponent_info: Dict[str, Dict] = {}
        self._hero_engine = HybridRangeEngine(None)
        self._opponent_engines: Dict[str, HybridRangeEngine] = {}
        self._locked_ranges: Dict[str, Dict[str, Dict[str, float]]] = {}
        # player -> street -> {hand: 'bet' | 'check'} set in the street range selector
        self._range_actions: Dict[str, Dict[str, Dict[str, str]]] = {}
        self._current_ranges: Dict[str, Dict[str, float]] = {}

        # Board card caches
        self._all_board_card_strs: List[str] = []
        self._all_board_cards: list = []

        # Equity state
        self._runout_board_n: Optional[int] = None   # set when navigating to a runout node
        self._equity_version: int = 0
        self._equity_workers: list = []
        self._equity_timer = QTimer(self)
        self._equity_timer.setSingleShot(True)
        self._equity_timer.setInterval(200)
        self._equity_timer.timeout.connect(self._run_equity_calc)
        self._equity_pending = False     # state changed while a calc was running

        # Per-villain "use range" override state (True = show range, False = show exact hand)
        self._villain_use_range: Dict[str, bool] = {}

        # Tree action items for click navigation
        self._tree_action_items: list = []

        # Hand navigation state (for DB hands loaded from browser)
        self._get_conn_str = None
        self._hand_ids: List[str] = []
        self._hand_index: int = 0
        self._hand_detail_fetcher = None
        self._hand_version: int = 0
        self._showdown_workers: list = []
        self._current_hand_id: Optional[str] = None
        self._current_hand_ts = None  # datetime or None

        # Edit mode state
        self._in_edit_mode: bool = False
        # (key, slot, card) removed by clicking it; put back if the card selector is cancelled
        self._popup_restore: Optional[Tuple[str, int, str]] = None
        self._edit_snapshot: Optional[Dict] = None  # saved hand data for cancel

        # Hero player name (configurable from connection tab)
        self._hero_player_name: str = 'Hero'

        # Claude API key (configurable from connection tab)
        self._api_key: str = ''

        # Mini grid state
        self._mini_grids: Dict[str, MiniRangeGrid] = {}
        self._active_range_player: str = 'Hero'
        self._mini_col: Optional[QVBoxLayout] = None   # set in _build_ui

        self.setStyleSheet(
            "QPushButton { border-radius: 4px; padding: 4px 10px; }"
        )
        self._build_ui()
        self._on_player_count_changed()

    # ==================================================================
    # UI Layout
    # ==================================================================

    def _build_ui(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(0, 0, 0, 4)
        main.setSpacing(4)

        # --- Setup bar (hidden when viewing a DB hand; shown after Copy Scenario) ---
        self._setup_bar = QWidget()
        setup = QHBoxLayout(self._setup_bar)
        setup.setContentsMargins(0, 0, 0, 0)
        setup.setSpacing(6)

        setup.addWidget(QLabel("Players:"))
        self._player_count_spin = QSpinBox()
        self._player_count_spin.setRange(3, 9)
        self._player_count_spin.setValue(6)
        self._player_count_spin.valueChanged.connect(self._on_player_count_changed)
        setup.addWidget(self._player_count_spin)

        setup.addWidget(QLabel("SB:"))
        self._sb_spin = QDoubleSpinBox()
        self._sb_spin.setRange(0.01, 10000)
        self._sb_spin.setValue(0.25)
        self._sb_spin.setDecimals(2)
        self._sb_spin.setPrefix("$")
        setup.addWidget(self._sb_spin)

        setup.addWidget(QLabel("BB:"))
        self._bb_spin = QDoubleSpinBox()
        self._bb_spin.setRange(0.01, 10000)
        self._bb_spin.setValue(0.50)
        self._bb_spin.setDecimals(2)
        self._bb_spin.setPrefix("$")
        setup.addWidget(self._bb_spin)

        setup.addWidget(QLabel("BTN:"))
        self._button_combo = QComboBox()
        self._button_combo.currentIndexChanged.connect(
            lambda: self._rebuild_display())
        setup.addWidget(self._button_combo)

        setup.addWidget(QLabel("Hero:"))
        self._hero_combo = QComboBox()
        self._hero_combo.currentIndexChanged.connect(self._on_hero_seat_changed)
        setup.addWidget(self._hero_combo)

        edit_btn = QPushButton("Edit Players...")
        edit_btn.clicked.connect(self._edit_players)
        setup.addWidget(edit_btn)

        quick_btn = QPushButton("Quick Cards...")
        quick_btn.clicked.connect(self._open_quick_setup)
        setup.addWidget(quick_btn)

        setup.addStretch()
        main.addWidget(self._setup_bar)

        # --- Hand navigation bar (shown when browsing DB hands) ---
        self._hand_nav_widget = QWidget()
        self._hand_nav_widget.setStyleSheet("background-color: #e8e8e8;")
        hand_nav = QHBoxLayout(self._hand_nav_widget)
        hand_nav.setContentsMargins(4, 2, 4, 2)
        hand_nav.setSpacing(2)

        for btn_attr, symbol, slot in [
            ('_btn_first_hand', '\u23ee\ufe0e', self._first_hand),
            ('_btn_prev_hand',  '\u23ea\ufe0e', self._prev_hand),
        ]:
            b = _NavButton(symbol)
            b.setFixedSize(36, 26)
            b.clicked.connect(slot)
            setattr(self, btn_attr, b)
            hand_nav.addWidget(b)

        self._hand_nav_label = QLabel()
        self._hand_nav_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hand_nav_label.setStyleSheet(
            "font-weight: bold; font-size: 11px; color: #111; background: transparent;")
        hand_nav.addWidget(self._hand_nav_label, stretch=1)

        for btn_attr, symbol, slot in [
            ('_btn_next_hand', '\u23e9\ufe0e', self._next_hand),
            ('_btn_last_hand', '\u23ed\ufe0e', self._last_hand),
        ]:
            b = _NavButton(symbol)
            b.setFixedSize(36, 26)
            b.clicked.connect(slot)
            setattr(self, btn_attr, b)
            hand_nav.addWidget(b)


        # visibility managed via _hand_nav_wrapper (set up in _build_ui)

        # --- Hidden state combos (still needed for action logic) ---
        self._street_combo = QComboBox()
        self._street_combo.addItems(["Preflop", "Flop", "Turn", "River"])
        self._street_combo.hide()

        self._act_player_combo = QComboBox()
        self._act_player_combo.currentTextChanged.connect(
            lambda _: self._update_action_buttons())
        self._act_player_combo.hide()

        self._amount_spin = QDoubleSpinBox()
        self._amount_spin.setRange(0, 100000)
        self._amount_spin.setDecimals(2)
        self._amount_spin.hide()

        # --- Main horizontal splitter: left sidebar | right (table + ranges) ---
        h_splitter = QSplitter(Qt.Orientation.Horizontal)

        # ====== RIGHT SIDEBAR: collapsible frames in vertical splitter ======
        right_sidebar = QSplitter(Qt.Orientation.Vertical)
        right_sidebar.setHandleWidth(0)

        # -- Action Tree frame --
        _panel_style = "QWidget#{name} {{ border: 1px solid #bbb; border-radius: 4px; }}"

        # -- Hand navigation panel (own border, hidden until DB hand loaded) --
        self._hand_nav_wrapper = QWidget()
        self._hand_nav_wrapper.setObjectName("handNavPanel")
        self._hand_nav_wrapper.setStyleSheet(_panel_style.format(name="handNavPanel"))
        hnw_layout = QVBoxLayout(self._hand_nav_wrapper)
        hnw_layout.setContentsMargins(2, 2, 2, 2)
        hnw_layout.setSpacing(0)
        hnw_layout.addWidget(self._hand_nav_widget)
        self._hand_nav_wrapper.hide()
        right_sidebar.addWidget(self._hand_nav_wrapper)

        # -- Move navigation panel (own border, always visible) --
        nav_bar = QWidget()
        nav_bar.setObjectName("moveNavPanel")
        nav_bar.setStyleSheet(_panel_style.format(name="moveNavPanel"))
        nav_layout = QHBoxLayout(nav_bar)
        nav_layout.setContentsMargins(4, 2, 4, 2)
        nav_layout.setSpacing(2)

        for btn_attr, symbol, slot in [
            ('_btn_first', '\u23ee\ufe0e', self._first_action),
            ('_btn_prev',  '\u23ea\ufe0e', self._prev_action),
        ]:
            b = _NavButton(symbol)
            b.setFixedSize(36, 26)
            b.clicked.connect(slot)
            setattr(self, btn_attr, b)
            nav_layout.addWidget(b)

        self._action_label = QLabel("Move 0 of 0")
        self._action_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._action_label.setStyleSheet(
            "font-weight: bold; font-size: 10px; color: #111; background: transparent; padding: 2px;")
        nav_layout.addWidget(self._action_label, stretch=1)

        for btn_attr, symbol, slot in [
            ('_btn_next', '\u23e9\ufe0e', self._next_action),
            ('_btn_last', '\u23ed\ufe0e', self._last_action),
        ]:
            b = _NavButton(symbol)
            b.setFixedSize(36, 26)
            b.clicked.connect(slot)
            setattr(self, btn_attr, b)
            nav_layout.addWidget(b)

        # -- Action tree panel combined with nav bar (single splitter item) --
        # nav_bar is fixed height at top; tree stretches below.
        # They share one splitter slot so the nav bar never resizes independently.
        nav_bar.setFixedHeight(30)

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setIndentation(16)
        self._tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._tree.itemClicked.connect(self._on_tree_clicked)
        self._tree.setItemDelegate(_SuitColorDelegate(self._tree))

        tree_wrapper = QWidget()
        tree_wrapper.setObjectName("treePanel")
        tree_wrapper.setStyleSheet(_panel_style.format(name="treePanel"))
        tw_layout = QVBoxLayout(tree_wrapper)
        tw_layout.setContentsMargins(0, 0, 0, 0)
        tw_layout.setSpacing(0)
        tw_layout.addWidget(self._tree)

        nav_tree_widget = QWidget()
        nav_tree_layout = QVBoxLayout(nav_tree_widget)
        nav_tree_layout.setContentsMargins(0, 0, 0, 0)
        nav_tree_layout.setSpacing(2)
        nav_tree_layout.addWidget(nav_bar)
        nav_tree_layout.addWidget(tree_wrapper, stretch=1)
        right_sidebar.addWidget(nav_tree_widget)

        # -- Scenario buttons --
        scenario_btn_widget = QWidget()
        scenario_btn_widget.setObjectName("scenarioBtnPanel")
        scenario_btn_widget.setStyleSheet(
            "QWidget#scenarioBtnPanel { border: 1px solid #bbb; border-radius: 4px; }"
        )
        scenario_btn_layout = QVBoxLayout(scenario_btn_widget)
        scenario_btn_layout.setContentsMargins(4, 4, 4, 4)
        scenario_btn_layout.setSpacing(4)

        dark_btn_style = (
            "QPushButton { background: #3a3a3a; color: #ddd; border: 1px solid #555;"
            " border-radius: 4px; padding: 5px 12px; font-size: 10px; }"
            "QPushButton:hover { background: #4a4a4a; }"
        )

        row1 = QHBoxLayout()
        row1.setSpacing(4)
        load_json_btn = QPushButton("Load JSON")
        load_json_btn.setStyleSheet(dark_btn_style)
        load_json_btn.clicked.connect(self._load_json_scenario)
        row1.addWidget(load_json_btn)

        show_json_btn = QPushButton("Show JSON")
        show_json_btn.setStyleSheet(dark_btn_style)
        show_json_btn.clicked.connect(self._show_json_dialog)
        row1.addWidget(show_json_btn)

        copy_btn = QPushButton("Copy")
        copy_btn.setStyleSheet(dark_btn_style)
        copy_btn.clicked.connect(self._copy_scenario)
        row1.addWidget(copy_btn)
        scenario_btn_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(4)
        new_scenario_btn = QPushButton("New")
        new_scenario_btn.setStyleSheet(dark_btn_style)
        new_scenario_btn.clicked.connect(self._new_scenario)
        row2.addWidget(new_scenario_btn)

        go_hands_btn = QPushButton("Go to Hands")
        go_hands_btn.setStyleSheet(dark_btn_style)
        go_hands_btn.clicked.connect(self._go_to_hands)
        row2.addWidget(go_hands_btn)

        self._edit_btn = QPushButton("Edit Scenario")
        self._edit_btn.setStyleSheet(dark_btn_style)
        self._edit_btn.clicked.connect(self._toggle_edit_scenario)
        row2.addWidget(self._edit_btn)
        scenario_btn_layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(4)
        self._ai_notes_btn = QPushButton("AI Notes")
        self._ai_notes_btn.setStyleSheet(dark_btn_style)
        self._ai_notes_btn.clicked.connect(self._generate_notes)
        row3.addWidget(self._ai_notes_btn)

        self._save_notes_btn = QPushButton("Save Notes")
        self._save_notes_btn.setStyleSheet("""
            QPushButton {
                background-color: #1a6e2e; color: #ffffff;
                border: 1px solid #27913e; border-radius: 4px;
                padding: 4px 10px; font-family: 'Segoe UI'; font-weight: bold;
            }
            QPushButton:hover { background-color: #228b3b; border-color: #4caf68; }
            QPushButton:pressed { background-color: #145a26; }
            QPushButton:disabled {
                background-color: #2e2e2e; color: #555555;
                border: 1px solid #444444;
            }
        """)
        self._save_notes_btn.clicked.connect(self._save_notes_to_db)
        self._save_notes_btn.setEnabled(False)
        row3.addWidget(self._save_notes_btn)

        solver_btn = QPushButton("Solver Tree…")
        solver_btn.setStyleSheet(dark_btn_style)
        solver_btn.clicked.connect(self._open_solver_tree)
        row3.addWidget(solver_btn)

        send_solver_btn = QPushButton("Send to Solver")
        send_solver_btn.setStyleSheet(dark_btn_style)
        send_solver_btn.setToolTip("Open this street in pokersolver (../poker-solver) with both players' "
                                   "estimated ranges, the pot and the effective stack")
        send_solver_btn.clicked.connect(self._send_to_solver)
        row3.addWidget(send_solver_btn)
        scenario_btn_layout.addLayout(row3)

        self._scenario_btn_widget = scenario_btn_widget
        # NOTE: scenario_btn_widget is added to sw_layout (outside the splitter) below

        # Card target (player / board street) for the card selector popup over the table.
        # Not shown: the target is picked by clicking a card slot on the table.
        self._target_combo = QComboBox()
        self._target_combo.currentIndexChanged.connect(self._on_target_changed)

        # -- Notes frame (shown when a JSON scenario with notes is loaded) --
        from PySide6.QtWidgets import QTextEdit
        self._notes_frame = CollapsibleFrame("Notes")
        notes_content = self._notes_frame.content_layout()
        self._notes_text = QTextEdit()
        self._notes_text.setReadOnly(True)
        self._notes_text.setMinimumHeight(80)
        self._notes_text.setStyleSheet(
            "font-size: 11px; background: #f8f8f0; border: none;"
        )
        self._notes_text.mouseDoubleClickEvent = self._open_notes_window
        self._notes_text.textChanged.connect(self._update_save_notes_btn)
        notes_content.addWidget(self._notes_text)

        self._notes_wrapper = QWidget()
        self._notes_wrapper.setObjectName("notesPanel")
        self._notes_wrapper.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self._notes_wrapper.setStyleSheet(
            "QWidget#notesPanel { border: 1px solid #bbb; border-radius: 4px; }"
        )
        self._notes_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        nw_layout = QVBoxLayout(self._notes_wrapper)
        nw_layout.setContentsMargins(2, 2, 2, 2)
        nw_layout.setSpacing(0)
        nw_layout.addWidget(self._notes_frame, stretch=1)
        self._notes_frame.toggled.connect(
            lambda collapsed: self._notes_wrapper.setMaximumHeight(
                self._notes_frame.maximumHeight() + 4 if collapsed else 16777215
            )
        )
        self._notes_wrapper.hide()
        right_sidebar.addWidget(self._notes_wrapper)

        right_sidebar.setStretchFactor(0, 0)  # hand nav (hidden until multi-hand)
        right_sidebar.setStretchFactor(1, 1)  # nav+tree expands
        right_sidebar.setStretchFactor(2, 0)  # notes (updated to 1 when visible)

        # ====== LEFT SIDE: table frame (top) + ranges frame (bottom) ======
        _panel_style = "QWidget#{name} {{ border: 1px solid #bbb; border-radius: 4px; }}"
        v_splitter = QSplitter(Qt.Orientation.Vertical)

        # -- Poker Table --
        self._table_widget = PokerTableWidget(self)
        self._table_widget.playerCardClicked.connect(self._on_table_card_clicked)
        self._table_widget.boardCardClicked.connect(self._on_board_card_clicked)
        self._table_widget.playerBoxClicked.connect(self._on_player_box_clicked)
        v_splitter.addWidget(self._table_widget)

        self._card_popup = CardSelectorPopup(self._table_widget)
        self._card_popup.cardToggled.connect(self._on_card_toggled)
        self._card_popup.clearRequested.connect(self._clear_current_target)
        self._card_popup.closed.connect(self._on_card_popup_closed)
        self._card_picker = self._card_popup.picker
        self._current_cards_label = self._card_popup.cards_label

        # -- Action Buttons Panel (below table) --
        self._action_panel = QWidget()
        action_outer = QHBoxLayout(self._action_panel)
        action_outer.setContentsMargins(4, 2, 4, 2)
        action_outer.setSpacing(6)

        orange_btn_style = (
            "QPushButton { background-color: #E88A1A; color: #000; "
            "font-weight: bold; font-size: 11px; border: 1px solid #C07010; "
            "border-radius: 4px; padding: 4px 12px; min-height: 28px; }"
            "QPushButton:hover { background-color: #F09A2A; }"
            "QPushButton:pressed { background-color: #D07A10; }"
            "QPushButton:disabled { background-color: #999; color: #666; "
            "border-color: #888; }"
        )
        small_btn_style = (
            "QPushButton { background-color: #E88A1A; color: #000; "
            "font-weight: bold; font-size: 9px; border: 1px solid #C07010; "
            "border-radius: 3px; padding: 2px 6px; min-height: 20px; }"
            "QPushButton:hover { background-color: #F09A2A; }"
            "QPushButton:pressed { background-color: #D07A10; }"
        )

        # Main action buttons: Fold | Check/Call | Raise To
        self._fold_btn = QPushButton("Fold")
        self._fold_btn.setStyleSheet(orange_btn_style)
        self._fold_btn.setFixedWidth(80)
        self._fold_btn.clicked.connect(self._do_fold)
        action_outer.addWidget(self._fold_btn)

        self._check_btn = QPushButton("Check")
        self._check_btn.setStyleSheet(orange_btn_style)
        self._check_btn.setFixedWidth(100)
        self._check_btn.clicked.connect(self._do_check)
        action_outer.addWidget(self._check_btn)

        self._call_btn = QPushButton("Call $0.25")
        self._call_btn.setStyleSheet(orange_btn_style)
        self._call_btn.setFixedWidth(100)
        self._call_btn.clicked.connect(self._do_call)
        action_outer.addWidget(self._call_btn)

        self._bet_raise_btn = QPushButton("Raise To $0.50")
        self._bet_raise_btn.setStyleSheet(orange_btn_style)
        self._bet_raise_btn.setFixedWidth(120)
        self._bet_raise_btn.clicked.connect(self._do_bet_raise)
        action_outer.addWidget(self._bet_raise_btn)

        action_outer.addSpacing(8)

        # Right side: sizing buttons on top, slider + amount below
        sizing_col = QVBoxLayout()
        sizing_col.setSpacing(2)

        sizing_btns = QHBoxLayout()
        sizing_btns.setSpacing(3)
        for label, frac in [("1/4 Pot", 0.25), ("1/2 Pot", 0.5),
                            ("Pot", 1.0), ("All-in", 'all')]:
            btn = QPushButton(label)
            btn.setStyleSheet(small_btn_style)
            btn.setFixedWidth(50)
            btn.clicked.connect(lambda checked, f=frac: self._set_bet_fraction(f))
            sizing_btns.addWidget(btn)

        self._bet_amount_edit = QLineEdit("0.50")
        self._bet_amount_edit.setFixedWidth(50)
        self._bet_amount_edit.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._bet_amount_edit.setStyleSheet("font-weight: bold; font-size: 10px;")
        self._bet_amount_edit.editingFinished.connect(self._on_bet_amount_edited)
        sizing_btns.addWidget(self._bet_amount_edit)
        sizing_col.addLayout(sizing_btns)

        self._bet_slider = QSlider(Qt.Orientation.Horizontal)
        self._bet_slider.setRange(0, 1000)
        self._bet_slider.setValue(0)
        self._bet_slider.valueChanged.connect(self._on_bet_slider_changed)
        sizing_col.addWidget(self._bet_slider)

        action_outer.addLayout(sizing_col, stretch=1)

        self._action_panel.setFixedHeight(58)
        self._action_panel.hide()   # hidden until copy/new scenario
        v_splitter.addWidget(self._action_panel)

        # -- Range Analysis (in scroll area so splitter can shrink it) --
        range_inner = QWidget()
        range_row = QHBoxLayout(range_inner)
        range_row.setContentsMargins(4, 1, 4, 4)
        range_row.setSpacing(4)

        # LEFT: scrollable column of mini grids
        mini_container = QWidget()
        mini_container.setFixedWidth(92)
        self._mini_col = QVBoxLayout(mini_container)
        self._mini_col.setContentsMargins(2, 2, 2, 2)
        self._mini_col.setSpacing(4)
        self._mini_col.setAlignment(Qt.AlignmentFlag.AlignTop)
        mini_scroll = QScrollArea()
        mini_scroll.setWidget(mini_container)
        mini_scroll.setWidgetResizable(True)
        mini_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        mini_scroll.setFixedWidth(96)
        mini_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        range_row.addWidget(mini_scroll)

        # RIGHT: hero + opponent panels (only one visible at a time)
        self._hero_panel = EditableRangePanel(mode='hero')
        self._hero_panel.cellWeightChanged.connect(
            lambda r, c, w: self._on_cell_weight_changed('Hero', r, c, w))
        self._hero_panel.streetLockChanged.connect(
            lambda st, locked: self._on_street_lock('Hero', st, locked))
        self._hero_panel.rangePercentChanged.connect(
            lambda lo, hi: self._on_range_pct_changed('Hero', lo, hi))
        self._hero_panel.rangeWeightsSet.connect(
            lambda wts: self._on_range_weights_set('Hero', wts))
        self._hero_panel.useRangeChanged.connect(
            lambda _: self._on_use_range_changed())
        self._hero_panel.streetRangeClicked.connect(
            lambda st: self._open_street_range_dialog('Hero', st))

        self._opponent_panel = EditableRangePanel(mode='opponent')
        self._opponent_panel.cellWeightChanged.connect(
            lambda r, c, w: self._on_cell_weight_changed(
                self._opponent_panel.current_opponent(), r, c, w))
        self._opponent_panel.streetLockChanged.connect(
            lambda st, locked: self._on_street_lock(
                self._opponent_panel.current_opponent(), st, locked))
        self._opponent_panel.rangePercentChanged.connect(
            lambda lo, hi: self._on_range_pct_changed(
                self._opponent_panel.current_opponent(), lo, hi))
        self._opponent_panel.rangeWeightsSet.connect(
            lambda wts: self._on_range_weights_set(
                self._opponent_panel.current_opponent(), wts))
        self._opponent_panel.playerChanged.connect(self._on_opponent_selected)
        self._opponent_panel.useRangeChanged.connect(
            self._on_villain_use_range_changed)
        self._opponent_panel.streetRangeClicked.connect(
            lambda st: self._open_street_range_dialog(self._opponent_panel.current_opponent(), st))
        self._opponent_panel.hide()   # hero shown by default

        panel_container = QWidget()
        panel_layout = QVBoxLayout(panel_container)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        # Auto Equity / Use range / Lock Range / Breakdown — thin shared bar across the top
        # of the whole range pane (above the player mini grids too), always visible
        cb_bar = QWidget()
        cb_bar.setFixedHeight(26)
        cb_bar_lay = QHBoxLayout(cb_bar)
        cb_bar_lay.setContentsMargins(6, 0, 6, 3)
        cb_bar_lay.setSpacing(0)
        cb_bar_lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._auto_equity_cb = QCheckBox("Auto Equity")
        self._auto_equity_cb.setChecked(True)
        self._auto_equity_cb.setToolTip("Automatically calculate equity when range or board changes")
        self._auto_equity_cb.setStyleSheet("font-size: 10px; color: #aaa;")
        self._auto_equity_cb.toggled.connect(self._on_auto_equity_toggled)
        # Player / Equity / PO / EV line of whichever panel is visible, first in the bar
        cb_bar_lay.addWidget(self._hero_panel.header_controls)
        cb_bar_lay.addWidget(self._opponent_panel.header_controls)
        self._opponent_panel.header_controls.hide()
        cb_bar_lay.addSpacing(14)
        cb_bar_lay.addWidget(self._auto_equity_cb)
        cb_bar_lay.setSpacing(6)
        _bd_style = (
            "QPushButton { background-color: #2a5fa8; color: #fff; font-size: 9px; "
            "font-weight: bold; border: 1px solid #1a3f80; border-radius: 3px; padding: 1px 6px; }"
            "QPushButton:hover { background-color: #3a6fc8; }"
            "QPushButton:pressed { background-color: #1a3f80; }"
        )
        _breakdown_shared_btn = QPushButton("Breakdown…")
        _breakdown_shared_btn.setFixedHeight(18)
        _breakdown_shared_btn.setStyleSheet(_bd_style)
        _breakdown_shared_btn.setToolTip("Show all possible river hands and their final hand category")
        _breakdown_shared_btn.clicked.connect(self._open_active_breakdown)
        # Use range / Lock Range for whichever panel is visible
        cb_bar_lay.addWidget(self._hero_panel.range_controls)
        cb_bar_lay.addWidget(self._opponent_panel.range_controls)
        self._opponent_panel.range_controls.hide()
        cb_bar_lay.addSpacing(6)
        cb_bar_lay.addWidget(_breakdown_shared_btn)
        cb_bar_lay.addStretch()

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #666;")
        sep.setFixedHeight(1)

        panel_layout.addWidget(self._hero_panel)
        panel_layout.addWidget(self._opponent_panel)
        range_row.addWidget(panel_container, stretch=1)

        range_scroll = QScrollArea()
        range_scroll.setWidget(range_inner)
        range_scroll.setWidgetResizable(True)
        range_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        range_outer = QWidget()
        range_outer.setObjectName("rangeOuterPanel")
        range_outer.setStyleSheet(_panel_style.format(name="rangeOuterPanel"))
        ro_lay = QVBoxLayout(range_outer)
        ro_lay.setContentsMargins(2, 2, 2, 2)
        ro_lay.setSpacing(0)
        ro_lay.addWidget(cb_bar)
        ro_lay.addWidget(sep)
        ro_lay.addWidget(range_scroll)
        v_splitter.addWidget(range_outer)

        # Add Hero mini grid now that _mini_col exists
        self._add_mini_grid('Hero')

        v_splitter.setStretchFactor(0, 50)  # table
        v_splitter.setStretchFactor(1, 0)   # action buttons (fixed)
        v_splitter.setStretchFactor(2, 45)  # ranges

        sidebar_wrapper = QWidget()
        sw_layout = QVBoxLayout(sidebar_wrapper)
        sw_layout.setContentsMargins(0, 6, 0, 0)
        sw_layout.setSpacing(0)
        sw_layout.addWidget(right_sidebar, stretch=1)
        sw_layout.addWidget(self._scenario_btn_widget)  # fixed height, outside splitter
        h_splitter.addWidget(v_splitter)
        h_splitter.addWidget(sidebar_wrapper)

        h_splitter.setStretchFactor(0, 3)  # left (table + ranges)
        h_splitter.setStretchFactor(1, 1)  # right sidebar

        self._h_splitter = h_splitter
        self._right_sidebar = right_sidebar
        self._sidebar_width = 100  # default; updated after first real render

        # Set initial split after widget is shown and has a real size
        QTimer.singleShot(50, lambda: self._h_splitter.setSizes(
            [self._h_splitter.width() - self._sidebar_width, self._sidebar_width]))

        main.addWidget(h_splitter, stretch=1)

    # ==================================================================
    # Player management
    # ==================================================================

    def _on_player_count_changed(self):
        count = self._player_count_spin.value()

        self._button_combo.blockSignals(True)
        self._hero_combo.blockSignals(True)
        old_btn = self._button_combo.currentText()
        old_hero = self._hero_combo.currentText()
        self._button_combo.clear()
        self._hero_combo.clear()
        for i in range(1, count + 1):
            self._button_combo.addItem(str(i))
            self._hero_combo.addItem(str(i))
        if old_btn and int(old_btn) <= count:
            self._button_combo.setCurrentText(old_btn)
        if old_hero and int(old_hero) <= count:
            self._hero_combo.setCurrentText(old_hero)
        self._button_combo.blockSignals(False)
        self._hero_combo.blockSignals(False)

        hero_seat = int(self._hero_combo.currentText() or '1')
        for seat in range(1, count + 1):
            if seat not in self._player_data:
                name = "Hero" if seat == hero_seat else f"Player {seat}"
                self._player_data[seat] = {'name': name, 'stack': 100.0}
        for seat in list(self._player_data.keys()):
            if seat > count:
                del self._player_data[seat]

        # Remove card assignments for removed seats
        for key in list(self._card_assignments.keys()):
            if key.startswith('player_'):
                s = int(key.split('_')[1])
                if s > count:
                    del self._card_assignments[key]

        # Remove actions referencing removed players
        valid = {self._player_data[s]['name'] for s in range(1, count + 1)}
        self._actions = [a for a in self._actions if a['player_name'] in valid]

        self._refresh_target_combo()
        self._refresh_act_player_combo()
        self._rebuild_display()

    def _on_hero_seat_changed(self):
        hero_seat = int(self._hero_combo.currentText() or '1')
        for seat, d in self._player_data.items():
            if seat == hero_seat and d['name'] != 'Hero':
                d['name'] = 'Hero'
            elif seat != hero_seat and d['name'] == 'Hero':
                d['name'] = f'Player {seat}'
        self._refresh_target_combo()
        self._refresh_act_player_combo()
        self._rebuild_display()

    def _edit_players(self):
        dlg = PlayerEditDialog(self, self._player_data)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._player_data = dlg.get_data()
            self._refresh_target_combo()
            self._refresh_act_player_combo()
            self._rebuild_display()

    def _open_quick_setup(self):
        count = self._player_count_spin.value()
        hero_seat = int(self._hero_combo.currentText() or '1')
        all_seat_nums = list(range(1, count + 1))
        # Clockwise from hero: hero first, then hero+1, hero+2, ... wrapping
        try:
            hi = all_seat_nums.index(hero_seat)
        except ValueError:
            hi = 0
        ordered = all_seat_nums[hi:] + all_seat_nums[:hi]
        seats = []
        for s in ordered:
            d = self._player_data.get(s, {})
            seats.append((s, d.get('name', f'Player {s}')))

        dlg = QuickSetupDialog(seats, self._card_assignments, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_assignments = dlg.get_assignments()
            for s in range(1, count + 1):
                self._card_assignments.pop(f'player_{s}', None)
            for k in ('board_flop', 'board_turn', 'board_river'):
                self._card_assignments.pop(k, None)
            self._card_assignments.update(new_assignments)
            self._rebuild_display()

    # ==================================================================
    # Card assignment
    # ==================================================================

    def _refresh_target_combo(self):
        old = self._target_combo.currentText()
        self._target_combo.blockSignals(True)
        self._target_combo.clear()
        count = self._player_count_spin.value()
        for seat in range(1, count + 1):
            name = self._player_data.get(seat, {}).get('name', f'Player {seat}')
            self._target_combo.addItem(name, f"player_{seat}")
        self._target_combo.addItem("Board - Flop", "board_flop")
        self._target_combo.addItem("Board - Turn", "board_turn")
        self._target_combo.addItem("Board - River", "board_river")
        idx = self._target_combo.findText(old)
        if idx >= 0:
            self._target_combo.setCurrentIndex(idx)
        self._target_combo.blockSignals(False)
        self._on_target_changed()

    def _refresh_act_player_combo(self):
        old = self._act_player_combo.currentText()
        self._act_player_combo.blockSignals(True)
        self._act_player_combo.clear()
        for seat in sorted(self._player_data.keys()):
            self._act_player_combo.addItem(self._player_data[seat]['name'])
        idx = self._act_player_combo.findText(old)
        if idx >= 0:
            self._act_player_combo.setCurrentIndex(idx)
        self._act_player_combo.blockSignals(False)

    def _on_table_card_clicked(self, seat: int, card_idx: int):
        """When a player's card is clicked, remove it and return it to the picker."""
        key = f"player_{seat}"
        cards = self._card_assignments.get(key, [])
        # Remember the card so cancelling the selector puts it back
        self._popup_restore = ((key, card_idx, cards[card_idx])
                               if card_idx < len(cards) and cards[card_idx] else None)

        # Blank this slot but keep positions — use None as placeholder
        if card_idx < len(cards) and cards[card_idx]:
            cards[card_idx] = None
            # Clean up: remove trailing Nones
            while cards and cards[-1] is None:
                cards.pop()
            if cards:
                self._card_assignments[key] = cards
            elif key in self._card_assignments:
                del self._card_assignments[key]

        # Show red border on the now-empty slot for next pick
        self._table_widget.set_edit_card(seat, card_idx)

        # Set this player as the card picker target
        idx = self._target_combo.findData(key)
        if idx >= 0:
            self._target_combo.setCurrentIndex(idx)
        self._open_card_popup()                      # show the selector first ...
        QTimer.singleShot(0, self._rebuild_display)  # ... then redraw the table / ranges

    def _on_board_card_clicked(self, board_key: str, card_idx: int):
        """When a community card is clicked, remove it and enter edit mode for that slot."""
        cards = list(self._card_assignments.get(board_key, []))

        # Extend with Nones if needed (e.g. clicking an empty trailing slot)
        while len(cards) <= card_idx:
            cards.append(None)

        # Remove the card at that slot (remembered so cancelling the selector puts it back)
        self._popup_restore = (board_key, card_idx, cards[card_idx]) if cards[card_idx] else None
        cards[card_idx] = None
        self._card_assignments[board_key] = cards

        # Set the red edit border on that slot
        self._table_widget.set_edit_board_card(board_key, card_idx)

        # Switch target combo to this board street
        idx = self._target_combo.findData(board_key)
        if idx >= 0:
            self._target_combo.setCurrentIndex(idx)

        self._open_card_popup()                      # show the selector first ...
        QTimer.singleShot(0, self._rebuild_display)  # ... then redraw the table / ranges

    def _on_player_box_clicked(self, seat: int):
        """Click on a player's name/stack bar → show that player's range and open the
        street-by-street range selector."""
        d = self._player_data.get(seat, {})
        name = d.get('name', f'Player {seat}')
        if name in self._mini_grids or name == 'Hero':
            self._select_active_range_player(name)
            self._refresh_all_ranges()
            self._open_street_range_dialog(name)

    def _open_street_range_dialog(self, name: str, street: Optional[str] = None):
        info = self._hero_info if name == 'Hero' else self._opponent_info.get(name)
        if not name or not info:
            return
        locked = self._locked_ranges.get(name, {})
        initial: Dict[str, Dict[str, float]] = {}
        for st in ('preflop', 'flop', 'turn', 'river'):
            auto = self._compute_range_at_street(name, st)
            initial['_auto_' + st] = auto
            initial[st] = locked.get(st, auto)
        a = self._card_assignments
        flop = [c for c in a.get('board_flop', []) if c][:3]
        turn = flop + [c for c in a.get('board_turn', []) if c][:1]
        river = turn + [c for c in a.get('board_river', []) if c][:1]
        board = {'preflop': [], 'flop': flop, 'turn': turn if len(flop) == 3 else flop,
                 'river': river if len(turn) == 4 else turn}
        dlg = StreetRangeDialog(self, name, street or self._get_current_street(), initial, set(locked),
                                self._range_actions.get(name, {}), board,
                                on_save=lambda ranges, acts: self._apply_street_ranges(name, ranges, acts))
        dlg.exec()

    def _apply_street_ranges(self, name: str, changes: Dict[str, Optional[Dict[str, float]]],
                             actions: Dict[str, Dict[str, str]]):
        """Store ranges / actions saved in the street range selector and refresh the views:
        a range dict locks that street, None puts it back to automatic."""
        info = self._hero_info if name == 'Hero' else self._opponent_info.get(name, {})
        for st, rng in changes.items():
            if rng is None:
                self._locked_ranges.get(name, {}).pop(st, None)
                self._range_actions.get(name, {}).pop(st, None)
            else:
                self._locked_ranges.setdefault(name, {})[st] = dict(rng)
                self._range_actions.setdefault(name, {})[st] = dict(actions.get(st, {}))
        if name in self._locked_ranges and not self._locked_ranges[name]:
            del self._locked_ranges[name]
        # Known hole cards would otherwise hide the range: show the range that was just set
        if info.get('hole_cards') and any(r is not None for r in changes.values()):
            if name == 'Hero':
                self._hero_panel.set_use_range(True)
            else:
                self._villain_use_range[name] = True
                if self._opponent_panel.current_opponent() == name:
                    self._opponent_panel.set_use_range(True)
        self._refresh_all_ranges()

    def _current_target_key(self) -> Optional[str]:
        idx = self._target_combo.currentIndex()
        if idx < 0:
            return None
        return self._target_combo.itemData(idx)

    def _on_target_changed(self):
        self._update_picker_state()
        self._update_current_cards_label()

    def _on_card_toggled(self, card: str):
        key = self._current_target_key()
        if not key:
            return
        self._popup_restore = None      # a card was picked: nothing to put back on cancel
        cards = self._card_assignments.get(key, [])
        real_cards = [c for c in cards if c]

        if card in real_cards:
            # Clicking an already-assigned card removes it
            idx = cards.index(card)
            cards[idx] = None
            # Clean up trailing Nones
            while cards and cards[-1] is None:
                cards.pop()
        else:
            max_cards = self._max_cards_for_key(key)
            # If a specific player card slot has the red border, fill that slot
            edit_card = self._table_widget._edit_card
            edit_bc = self._table_widget._edit_board_card
            if (edit_card and key.startswith('player_')
                    and edit_card[0] == int(key.split('_')[1])):
                slot_idx = edit_card[1]
                while len(cards) <= slot_idx:
                    cards.append(None)
                cards[slot_idx] = card
            elif edit_bc and key.startswith('board_') and edit_bc[0] == key:
                # Fill the specific board edit slot
                slot_idx = edit_bc[1]
                while len(cards) <= slot_idx:
                    cards.append(None)
                cards[slot_idx] = card
                self._table_widget.set_edit_board_card(None)
            else:
                # Fill first None slot, or append if room
                none_idx = next((i for i, c in enumerate(cards) if c is None), None)
                if none_idx is not None:
                    cards[none_idx] = card
                elif len(real_cards) < max_cards:
                    cards.append(card)
                else:
                    # Full — replace first slot
                    cards[0] = card

        # Clean up trailing Nones, but preserve any active board edit slot position
        ebc = self._table_widget._edit_board_card
        while cards and cards[-1] is None:
            if ebc and ebc[0] == key and ebc[1] == len(cards) - 1:
                break  # keep the edit slot placeholder
            cards.pop()

        if cards:
            self._card_assignments[key] = cards
        elif key in self._card_assignments:
            del self._card_assignments[key]

        # Clear player card edit border
        self._table_widget.set_edit_card(None)
        self._rebuild_display()
        self._advance_card_popup(key)

    def _clear_current_target(self):
        self._popup_restore = None
        key = self._current_target_key()
        if key and key in self._card_assignments:
            del self._card_assignments[key]
        if key and key.startswith('player_'):
            self._table_widget.set_edit_card(int(key.split('_')[1]), 0)
        elif key and key.startswith('board_'):
            self._table_widget.set_edit_board_card(key, 0)
        self._rebuild_display()

    def _open_card_popup(self):
        """Show the card selector over the table for the current target."""
        self._card_popup.set_target(self._target_combo.currentText())
        self._update_picker_state()
        self._update_current_cards_label()
        self._card_popup.open_popup()

    def _advance_card_popup(self, key: str):
        """After a pick: move the red edit border to the target's next empty slot and keep
        the selector open, or close it once the player / board street is full."""
        cards = self._card_assignments.get(key, [])
        empty = next((i for i, c in enumerate(cards) if not c), None)
        if empty is None and len(cards) < self._max_cards_for_key(key):
            empty = len(cards)
        if empty is None:
            self._card_popup.close_popup()
            return
        if key.startswith('player_'):
            self._table_widget.set_edit_card(int(key.split('_')[1]), empty)
        else:
            self._table_widget.set_edit_board_card(key, empty)
        self._table_widget.update()      # just the red border moving: no full rebuild needed
        self._update_picker_state()

    def _on_card_popup_closed(self):
        """Selector closed: put back a card removed by clicking it if nothing was picked
        (cancelled), and drop the red edit borders (the board's empty slot placeholder stays
        only while it is being edited)."""
        restore, self._popup_restore = self._popup_restore, None
        if restore:
            key, idx, card = restore
            cards = self._card_assignments.setdefault(key, [])
            while len(cards) <= idx:
                cards.append(None)
            if cards[idx] is None and card not in self._all_assigned_cards():
                cards[idx] = card
            while cards and cards[-1] is None:
                cards.pop()
            if not cards:
                self._card_assignments.pop(key, None)
        self._table_widget.set_edit_card(None)
        bc = self._table_widget._edit_board_card
        if bc:
            self._table_widget.set_edit_board_card(None)
            cards = self._card_assignments.get(bc[0], [])
            while cards and cards[-1] is None:
                cards.pop()
            if not cards:
                self._card_assignments.pop(bc[0], None)
        self._rebuild_display()
        self._trigger_equity_calc()

    def _max_cards_for_key(self, key: str) -> int:
        if key.startswith('player_'):
            return 2
        elif key == 'board_flop':
            return 3
        return 1

    def _all_assigned_cards(self) -> set:
        out = set()
        for cards in self._card_assignments.values():
            out.update(c for c in cards if c)
        return out

    def _update_picker_state(self):
        # All assigned cards are dead (greyed out, not clickable)
        dead = self._all_assigned_cards()

        # If a specific card slot has the red edit border, free that card
        # so it can be replaced
        edit_card = getattr(self._table_widget, '_edit_card', None)
        if edit_card:
            edit_seat, slot_idx = edit_card
            edit_key = f"player_{edit_seat}"
            cards = self._card_assignments.get(edit_key, [])
            if slot_idx < len(cards):
                dead.discard(cards[slot_idx])

        self._card_picker.set_selected(set())
        self._card_picker.set_dead(dead)

    def _update_current_cards_label(self):
        key = self._current_target_key()
        cards = [c for c in self._card_assignments.get(key, []) if c]
        if cards:
            parts = []
            for c in cards:
                rank, suit = c[:-1], c[-1]
                parts.append(f"{rank}{self.SUIT_SYM.get(suit, suit)}")
            self._current_cards_label.setText(' '.join(parts))
        else:
            self._current_cards_label.setText("(none)")

    # ==================================================================
    # Board card helpers
    # ==================================================================

    def _push_hero_cards_to_panels(self):
        """Push Hero's current hole cards to both panels."""
        hero_key = self._get_hero_player_key()
        cards = [c for c in self._card_assignments.get(hero_key, []) if c] if hero_key else []
        self._opponent_panel.set_hero_cards(cards)
        self._hero_panel.set_known_hand(cards)  # restrict hero dist to exact combo

    def _get_hero_player_key(self) -> Optional[str]:
        """Return the card-assignment key for the Hero seat."""
        hero_seat = None
        for seat, d in self._player_data.items():
            if d.get('name') == 'Hero':
                hero_seat = seat
                break
        return f'player_{hero_seat}' if hero_seat else None

    def _sync_board_cards(self):
        """Update board card caches from card assignments (Nones filtered out)."""
        strs = []
        for key in ('board_flop', 'board_turn', 'board_river'):
            strs.extend(c for c in self._card_assignments.get(key, []) if c)
        self._all_board_card_strs = strs
        self._all_board_cards = (
            PokerTableWidget._parse_cards(','.join(strs)) if strs else []
        )

    def _get_display_board(self, max_cards: int) -> list:
        """Build board list for the table widget, including None for empty edit slots.

        Returns up to max_cards items as (rank, suit) tuples or None.
        """
        flop_raw = self._card_assignments.get('board_flop', [])
        turn_raw = self._card_assignments.get('board_turn', [])
        river_raw = self._card_assignments.get('board_river', [])

        def parse_one(c):
            if not c:
                return None
            p = PokerTableWidget._parse_cards(c)
            return p[0] if p else None

        slots = []
        for c in flop_raw[:3]:
            slots.append(parse_one(c))
        for c in turn_raw[:1]:
            slots.append(parse_one(c))
        for c in river_raw[:1]:
            slots.append(parse_one(c))

        # Ensure the active edit slot exists in the list
        ebc = self._table_widget._edit_board_card
        if ebc:
            ek, ei = ebc
            edit_abs = ei if ek == 'board_flop' else (3 if ek == 'board_turn' else 4)
            while len(slots) <= edit_abs:
                slots.append(None)
        else:
            edit_abs = -1

        slots = slots[:max_cards]

        # Trim trailing Nones, but keep the edit slot if it's at the end
        while slots and slots[-1] is None and (len(slots) - 1) != edit_abs:
            slots.pop()

        return slots

    # ==================================================================
    # Betting state (for action button logic — always at end of actions)
    # ==================================================================

    def _players_in_hand(self) -> set:
        """Return names of players who have at least one recorded action.

        Players seated at the table but absent from _actions were never in
        the hand (e.g. sat out, or fold not recorded) and must be excluded
        from active-player logic.
        """
        return {a['player_name'] for a in self._actions if a.get('player_name')}

    def _get_betting_state(self) -> Dict:
        """Compute full betting state from the action list."""
        count = self._player_count_spin.value()
        stacks = {}
        for seat in range(1, count + 1):
            d = self._player_data.get(seat, {})
            stacks[d.get('name', f'Player {seat}')] = d.get('stack', 100.0)

        folded: set = set()
        current_street = 'preflop'
        street_bets: Dict[str, float] = {}
        collected_pot = 0.0

        for action in self._actions:
            street = action['street']
            name = action['player_name']
            atype = action['action_type']
            amount = float(action.get('amount', 0) or 0)

            if street != current_street:
                collected_pot += sum(street_bets.values())
                street_bets = {}
                current_street = street

            if atype == 'fold':
                folded.add(name)
            elif atype in ('post_sb', 'post_bb', 'bet', 'call'):
                street_bets[name] = street_bets.get(name, 0) + amount
                stacks[name] = stacks.get(name, 0) - amount
            elif atype == 'raise':
                total = float(action.get('total_bet', 0) or 0)
                if total > 0:
                    prev = street_bets.get(name, 0)
                    added = total - prev
                    street_bets[name] = total
                    stacks[name] = stacks.get(name, 0) - added
                else:
                    street_bets[name] = street_bets.get(name, 0) + amount
                    stacks[name] = stacks.get(name, 0) - amount

        # If the UI street combo is set to a later street than the last action,
        # sweep remaining street bets into the pot (e.g. flop bets swept when on Turn).
        _street_order = ['preflop', 'flop', 'turn', 'river']
        ui_street = self._street_combo.currentText().lower()
        if (ui_street in _street_order and current_street in _street_order and
                _street_order.index(ui_street) > _street_order.index(current_street)):
            collected_pot += sum(street_bets.values())
            street_bets = {}
            current_street = ui_street

        street_bet = max(street_bets.values()) if street_bets else 0.0
        total_pot = collected_pot + sum(street_bets.values())

        return {
            'current_street': current_street,
            'collected_pot': collected_pot,
            'street_bets': dict(street_bets),
            'street_bet': street_bet,
            'total_pot': total_pot,
            'stacks': dict(stacks),
            'folded': set(folded),
        }

    def _is_street_action_closed(self, state: Dict) -> bool:
        """Return True if no non-folded, non-all-in player still needs to act.

        Two cases close a street:
        1. There is an outstanding bet and every active player has matched it.
        2. No bet (street_bet == 0) and every active player has already checked.
        """
        in_hand = self._players_in_hand()
        active = {
            name for name, stack in state['stacks'].items()
            if name in in_hand and name not in state['folded'] and stack > 0
        }
        if not active:
            return True  # nobody left to act

        street_bet = state['street_bet']
        if street_bet > 0:
            # Bet/raise outstanding — closed when all active players have matched
            for name in active:
                if state['street_bets'].get(name, 0) < street_bet:
                    return False
            return True

        # No bet — closed only when every active player has checked this street
        current_street = state['current_street']
        checked = {
            a['player_name'] for a in self._actions
            if a.get('street') == current_street and a.get('action_type') == 'check'
        }
        return active.issubset(checked)

    def _advance_awaiting(self):
        """After an action is entered, advance _hero_awaiting_action to the next player.

        Called after _advance_player() so the combo already reflects the next player.

        When the current street's action closes:
        - If players remain with chips, advance the street combo to the next street
          and keep the awaiting state (the hand continues).
        - If all remaining players are all-in (or it's the river), clear awaiting
          so the runout board is shown without a decision node.
        """
        if not getattr(self, '_hero_awaiting_action', None):
            return

        state = self._get_betting_state()

        if not self._is_street_action_closed(state):
            # Street still open — update awaiting to next player
            next_player = self._act_player_combo.currentText()
            if next_player and state['stacks'].get(next_player, 0) > 0:
                self._hero_awaiting_action = next_player
            else:
                self._hero_awaiting_action = None
                self._hero_awaiting_street = None
            return

        # Street is closed. Check if any non-folded, in-hand players still have chips.
        in_hand = self._players_in_hand()
        active = [
            name for name, stack in state['stacks'].items()
            if name in in_hand and name not in state['folded'] and stack > 0
        ]

        _street_seq = ['preflop', 'flop', 'turn', 'river']
        current_street = state['current_street']

        if not active or current_street == 'river':
            # All-in runout or hand over — clear awaiting, show board runout
            self._hero_awaiting_action = None
            self._hero_awaiting_street = None
            return

        # Advance to the next street
        si = _street_seq.index(current_street) if current_street in _street_seq else 0
        next_street = _street_seq[si + 1] if si + 1 < len(_street_seq) else 'river'
        combo_idx = {'preflop': 0, 'flop': 1, 'turn': 2, 'river': 3}.get(next_street, 0)
        self._street_combo.blockSignals(True)
        self._street_combo.setCurrentIndex(combo_idx)
        self._street_combo.blockSignals(False)
        self._hero_awaiting_street = next_street

        # Keep whichever player _advance_player already put in the combo
        next_player = self._act_player_combo.currentText()
        if next_player and state['stacks'].get(next_player, 0) > 0:
            self._hero_awaiting_action = next_player
        else:
            self._hero_awaiting_action = None
            self._hero_awaiting_street = None
            return

        # If the next street's board card is not yet assigned, activate the edit
        # slot so a blank placeholder appears on the board and the user can click it.
        board_key = {'turn': 'board_turn', 'river': 'board_river'}.get(next_street)
        if board_key:
            existing = [c for c in self._card_assignments.get(board_key, []) if c]
            if not existing:
                self._table_widget.set_edit_board_card(board_key, 0)
                idx = self._target_combo.findData(board_key)
                if idx >= 0:
                    self._target_combo.setCurrentIndex(idx)

    def _advance_player(self):
        """Auto-advance the player combo to the next non-folded, non-all-in player."""
        count = self._player_count_spin.value()
        current = self._act_player_combo.currentText()
        state = self._get_betting_state()

        current_seat = None
        for seat, d in self._player_data.items():
            if d['name'] == current:
                current_seat = seat
                break
        if current_seat is None:
            return

        in_hand = self._players_in_hand()
        for i in range(1, count):
            next_seat = ((current_seat - 1 + i) % count) + 1
            name = self._player_data.get(next_seat, {}).get('name', '')
            if (name and name in in_hand
                    and name not in state['folded']
                    and state['stacks'].get(name, 0) > 0):
                idx = self._act_player_combo.findText(name)
                if idx >= 0:
                    self._act_player_combo.setCurrentIndex(idx)
                return

    def _update_action_buttons(self):
        """Enable/disable action buttons and update labels from betting state."""
        if not hasattr(self, '_fold_btn'):
            return
        state = self._get_betting_state()
        player = self._act_player_combo.currentText()
        if not player:
            return

        player_bet = state['street_bets'].get(player, 0)
        stack = state['stacks'].get(player, 0)
        to_call = state['street_bet'] - player_bet
        to_call = min(to_call, stack)  # cap at player's remaining stack
        is_folded = player in state['folded']
        has_bet = state['street_bet'] > 0

        self._fold_btn.setEnabled(not is_folded)

        # Check vs Call
        if to_call > 0 and not is_folded:
            self._call_btn.setText(f"Call ${to_call:.2f}")
            self._call_btn.setEnabled(True)
            self._call_btn.show()
            self._check_btn.hide()
        else:
            self._check_btn.setEnabled(not is_folded)
            self._check_btn.show()
            self._call_btn.hide()

        # Bet/Raise button with amount
        amount = self._amount_spin.value()
        if has_bet:
            self._bet_raise_btn.setText(f"Raise To ${amount:.2f}")
        else:
            self._bet_raise_btn.setText(f"Bet ${amount:.2f}")
        self._bet_raise_btn.setEnabled(not is_folded)

        # Update slider range: min bet to all-in
        player_bet = state['street_bets'].get(player, 0)
        max_bet = stack + player_bet
        min_bet = max(state['street_bet'] * 2, self._bb_spin.value()) if has_bet else self._bb_spin.value()
        min_bet = min(min_bet, max_bet)

        self._bet_slider.blockSignals(True)
        self._bet_slider.setRange(int(min_bet * 100), int(max_bet * 100))
        self._bet_slider.setValue(int(amount * 100))
        self._bet_slider.blockSignals(False)

        self._bet_amount_edit.setText(f"{amount:.2f}")

    # ==================================================================
    # Action buttons
    # ==================================================================

    def _do_fold(self):
        player = self._act_player_combo.currentText()
        if not player:
            return
        street = self._street_combo.currentText().lower()
        self._actions.append({
            'player_name': player, 'action_type': 'fold',
            'amount': 0, 'street': street,
        })
        self._action_index = len(self._actions) - 1
        self._advance_player()
        self._advance_awaiting()
        self._rebuild_display()

    def _do_check(self):
        player = self._act_player_combo.currentText()
        if not player:
            return
        street = self._street_combo.currentText().lower()
        self._actions.append({
            'player_name': player, 'action_type': 'check',
            'amount': 0, 'street': street,
        })
        self._action_index = len(self._actions) - 1
        self._advance_player()
        self._advance_awaiting()
        self._rebuild_display()

    def _do_call(self):
        player = self._act_player_combo.currentText()
        if not player:
            return
        state = self._get_betting_state()
        to_call = state['street_bet'] - state['street_bets'].get(player, 0)
        if to_call <= 0:
            return
        # Cap call at player's remaining stack (all-in call)
        stack = state['stacks'].get(player, 0)
        to_call = min(to_call, stack)
        street = self._street_combo.currentText().lower()
        is_allin = (to_call >= stack - 0.001)
        self._actions.append({
            'player_name': player, 'action_type': 'call',
            'amount': to_call, 'street': street,
            'all_in': is_allin,
        })
        self._action_index = len(self._actions) - 1
        self._advance_player()
        self._advance_awaiting()
        self._rebuild_display()

    def _do_bet_raise(self):
        player = self._act_player_combo.currentText()
        if not player:
            return
        state = self._get_betting_state()
        amount = self._amount_spin.value()
        has_bet = state['street_bet'] > 0
        street = self._street_combo.currentText().lower()
        stack = state['stacks'].get(player, 0)

        if has_bet:
            prev = state['street_bets'].get(player, 0)
            additional = amount - prev
            if additional <= 0:
                QMessageBox.warning(self, "Invalid",
                                    f"Raise must be more than current bet (${prev:.2f}).")
                return
            is_allin = (additional >= stack - 0.001)
            self._actions.append({
                'player_name': player, 'action_type': 'raise',
                'amount': additional, 'total_bet': amount,
                'street': street, 'all_in': is_allin,
            })
        else:
            if amount <= 0:
                return
            is_allin = (amount >= stack - 0.001)
            self._actions.append({
                'player_name': player, 'action_type': 'bet',
                'amount': amount, 'street': street, 'all_in': is_allin,
            })
        self._action_index = len(self._actions) - 1
        self._advance_player()
        self._advance_awaiting()
        self._rebuild_display()

    def _load_json_scenario(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load Scenario JSON", "", "JSON Files (*.json);;All Files (*)")
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "Load Error", f"Could not read JSON:\n{e}")
            return

        def _strip_dollar(val):
            if isinstance(val, str):
                return val.lstrip('$').strip()
            return val

        for p in data.get('players', []):
            p['starting_stack'] = _strip_dollar(p.get('starting_stack', ''))
            p['ending_stack'] = _strip_dollar(p.get('ending_stack', ''))
            p['net_result'] = _strip_dollar(p.get('net_result', ''))

        hand_info = data.get('hand_info', {})
        for key in ('small_blind', 'big_blind', 'pot_size', 'rake'):
            hand_info[key] = _strip_dollar(hand_info.get(key, ''))

        for a in data.get('actions', []):
            a['amount'] = _strip_dollar(a.get('amount', '0'))

        # Identify and rename hero to 'Hero' in the data
        configured_hero = getattr(self, '_hero_player_name', 'Hero') or 'Hero'
        players_list = data.get('players', [])

        # Priority: explicit 'Hero' → configured name → player with hole_cards+not_folded
        if any(p.get('player_name') == 'Hero' for p in players_list):
            original_hero_name = 'Hero'
        elif any(p.get('player_name') == configured_hero for p in players_list):
            original_hero_name = configured_hero
        else:
            original_hero_name = next(
                (p['player_name'] for p in players_list
                 if p.get('hole_cards') and not p.get('folded', True)),
                'Hero'
            )

        # Rename hero to 'Hero' in both players and actions
        if original_hero_name != 'Hero':
            for p in players_list:
                if p.get('player_name') == original_hero_name:
                    p['player_name'] = 'Hero'
            for a in data.get('actions', []):
                if a.get('player_name') == original_hero_name:
                    a['player_name'] = 'Hero'

        hero_id = 'Hero'

        # Detect hero-awaiting state
        actions_raw = data.get('actions', [])
        hero_names_raw = {'Hero'}
        hero_folded_raw = any(
            a.get('player_name') in hero_names_raw and a.get('action_type') == 'fold'
            for a in actions_raw
        )
        last_actor_raw = actions_raw[-1].get('player_name', '') if actions_raw else ''
        hero_is_awaiting = bool(
            actions_raw and not hero_folded_raw and last_actor_raw not in hero_names_raw
        )

        if hero_is_awaiting:
            # Compute call amount and pot from the raw action data
            street_bets: Dict[str, float] = {}
            cur_st = ''
            for a in actions_raw:
                st = a.get('street', '')
                if st != cur_st:
                    street_bets = {}
                    cur_st = st
                if a.get('action_type') in ('bet', 'call', 'raise', 'post_sb', 'post_bb'):
                    aname = a.get('player_name', '')
                    amt = float(str(a.get('amount', 0) or 0).lstrip('$').strip() or 0)
                    street_bets[aname] = street_bets.get(aname, 0) + amt
            max_bet = max(street_bets.values()) if street_bets else 0.0
            hero_already_in = max((street_bets.get(hn, 0) for hn in hero_names_raw), default=0.0)
            _call_amount = max(0.0, max_bet - hero_already_in)
            _street_bets_total = sum(street_bets.values())
        else:
            _call_amount = 0.0
            _street_bets_total = 0.0

        self.load_hand_data(data, connection_string_getter=None)
        # Note: load_hand_data resets _hero_awaiting_action to None — set it here after load

        # Apply hero-turn state to UI after load
        if hero_is_awaiting:
            self._hero_awaiting_action = hero_id
            # Rebuild tree to include "Hero ?" item (load_hand_data cleared the flag)
            self._rebuild_tree()

            pre_pot = self._initial_pot_size + _street_bets_total
            self._hero_panel.set_pot_odds(_call_amount, pre_pot)
            self._set_ev_context(pre_pot, _call_amount, 'Hero')

            # Set action combo to Hero
            idx = self._act_player_combo.findText(self._hero_awaiting_action)
            if idx >= 0:
                self._act_player_combo.setCurrentIndex(idx)

            # Navigate to awaiting state so Hero ? is highlighted in the tree
            self._go_to_action(len(self._actions))

        # Display notes if present
        notes = data.get('notes', [])
        if notes:
            self._notes_text.setPlainText('\n'.join(f'• {n}' for n in notes))
            self._set_notes_visible(True)
            self._notes_frame.show()
        else:
            self._notes_text.clear()
            self._set_notes_visible(False)

    def _show_json_dialog(self):
        """Show the current scenario state as formatted JSON in a popup dialog."""
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextEdit, QPushButton, QHBoxLayout, QApplication

        # Build JSON from current state
        board_cards = []
        for key in ('board_flop', 'board_turn', 'board_river'):
            board_cards.extend(c for c in self._card_assignments.get(key, []) if c)

        hand_info = {
            'hand_id': self._current_hand_id,
            'game_timestamp': str(self._current_hand_ts) if self._current_hand_ts else None,
            'button_seat': int(self._button_combo.currentText()) if self._button_combo.currentText() else 1,
            'total_players': self._player_count_spin.value(),
            'small_blind': self._sb_spin.value(),
            'big_blind': self._bb_spin.value(),
            'board_cards': ','.join(board_cards) if board_cards else '',
        }

        players = []
        for seat in range(1, self._player_count_spin.value() + 1):
            pdata = self._player_data.get(seat, {})
            cards = [c for c in self._card_assignments.get(f'player_{seat}', []) if c]
            players.append({
                'seat_number': seat,
                'player_name': pdata.get('name', f'Player {seat}'),
                'starting_stack': pdata.get('stack', 100),
                'hole_cards': ','.join(cards),
                'net_result': pdata.get('net_result', None),
                'final_hand': pdata.get('final_hand', ''),
            })

        actions = []
        for a in self._actions:
            actions.append({
                'player_name': a.get('player_name', ''),
                'action_type': a.get('action_type', ''),
                'amount': a.get('amount', 0),
                'street': a.get('street', 'preflop'),
            })

        data = {'hand_info': hand_info, 'players': players, 'actions': actions}
        json_str = json.dumps(data, indent=2, default=str)

        dlg = QDialog(self)
        dlg.setWindowTitle("Scenario JSON")
        dlg.resize(600, 500)
        layout = QVBoxLayout(dlg)

        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(json_str)
        text.setStyleSheet("font-family: monospace; font-size: 11px;")
        layout.addWidget(text)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("Copy to Clipboard")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(json_str))
        btn_row.addWidget(copy_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        dlg.exec()

    def _open_solver_tree(self):
        """Open the solver tree dialog for the current hand/scenario."""
        hero = self._hero_player_name or 'Hero'
        board = []
        for key in ('board_flop', 'board_turn', 'board_river'):
            board.extend(c for c in self._card_assignments.get(key, []) if c)
        # Build name → starting stack from _player_data
        stacks: Dict[str, float] = {}
        for d in self._player_data.values():
            name = d.get('name', '')
            if name:
                stacks[name] = float(d.get('stack', 0) or 0)
        dlg = SolverTreeDialog(
            actions=list(self._actions),
            current_ranges=dict(self._current_ranges),
            hero_name=hero,
            board=board,
            initial_stacks=stacks,
            parent=self,
        )
        dlg.exec()

    def _send_to_solver(self):
        """Open the current street in the pokersolver GUI, heads-up against the selected opponent.

        The spot also carries the pot, stack and ranges at the start of each earlier street, so the solver
        can re-solve from the flop or turn with the figures from this hand."""
        board = list(self._all_board_card_strs)
        street = self._get_current_street()
        if street == 'preflop':
            street = 'flop'
        players = {}
        for seat, d in self._player_data.items():
            name = d.get('name', f'Player {seat}')
            cards = ','.join(c for c in self._card_assignments.get(f'player_{seat}', []) if c)
            players[name] = {'seat': seat, 'stack': float(d.get('stack', 0) or 0), 'cards': cards}

        def spot_at(st):
            ranges, loose = self._ranges_at_street_start(st, players)
            spot = solver_bridge.build_spot(
                actions=self._actions, players=players,
                button_seat=int(self._button_combo.currentText() or '1'), board=board, street=st,
                ranges=ranges, big_blind=self._bb_spin.value(), hero='Hero',
                villain=self._opponent_panel.current_opponent(), hand_id=self._current_hand_id)
            sent = {spot['players'][k]['name'] for k in ('oop', 'ip')}
            return spot, [n for n in loose if n in sent]

        try:
            spot, loose = spot_at(street)
            earlier = {}
            for st in solver_bridge.STREETS[1:solver_bridge.STREETS.index(street)]:
                try:
                    earlier[st] = spot_at(st)[0]
                except solver_bridge.SpotError:
                    pass  # e.g. more players were in on that street; the solver then keeps the current spot
            solver_bridge.attach_earlier_streets(spot, earlier)
            if loose:
                spot['source'] += (f" · {', '.join(loose)}: range estimate skipped actions that would "
                                   "have emptied it; check it before solving")
            solver_bridge.launch(spot)
        except (solver_bridge.SpotError, FileNotFoundError, OSError) as exc:
            QMessageBox.warning(self, "Send to Solver", str(exc))

    def _ranges_at_street_start(self, street: str, players: Dict) -> Tuple[Dict[str, Dict[str, float]], List[str]]:
        """Each player's range at the start of `street`, replaying every action before it wherever the
        replay is positioned now. Also returns the players whose estimate had to skip actions."""
        prev = solver_bridge.STREETS[solver_bridge.STREETS.index(street) - 1]
        rank = {s: i for i, s in enumerate(solver_bridge.STREETS)}
        before = [i for i, a in enumerate(self._actions)
                  if rank.get((a.get('street') or 'preflop').lower(), len(rank)) < rank[street]]
        saved_index = self._action_index
        self._action_index = before[-1] if before else -1
        ranges, loose = {}, []
        try:
            for name in players:
                if (name == 'Hero' and self._hero_info) or name in self._opponent_info:
                    ranges[name] = self._compute_range_at_street(name, prev)
                    if not any(w > 0 for w in ranges[name].values()):
                        ranges[name] = self._tolerant_range(name, before)
                        loose.append(name)
        finally:
            self._action_index = saved_index
        return ranges, loose

    def _tolerant_range(self, player_name: str, action_indexes: List[int]) -> Dict[str, float]:
        """Range from replaying the given actions, skipping any narrowing step that would empty it.

        The preflop reference ranges treat every raise as a 3-bet and every call as open-minus-3-bet, so a
        player who raises and then calls a 3-bet ends with nothing. The solver needs some range, so here a
        step that leaves no hands is ignored instead.
        """
        if player_name == 'Hero':
            info, engine = self._hero_info, self._hero_engine
        else:
            info = self._opponent_info.get(player_name, {})
            engine = self._opponent_engines.get(player_name, HybridRangeEngine(None))
        position = info.get('position', 'UTG')
        narrower = RangeNarrower(engine.get_initial_range(position, 'open', 'none'),
                                 self._get_hero_dead_cards())
        board_n = {'flop': 3, 'turn': 4, 'river': 5}
        street_now, board_so_far = 'preflop', []
        for i in action_indexes:
            action = self._actions[i]
            street = (action.get('street') or 'preflop').lower()
            if street != street_now and street in board_n:
                street_now = street
                board_so_far = self._all_board_card_strs[:board_n[street]]
                narrower.add_dead_cards(board_so_far)
            if action.get('player_name') != player_name:
                continue
            kind = action.get('action_type', '')
            if kind in ('post_sb', 'post_bb', 'fold'):
                continue
            before = narrower.range
            if street_now == 'preflop':
                narrower.apply_preflop_action(kind, position, preflop_facing(self._actions, i))
            else:
                narrower.apply_postflop_action(kind, street_now, board_so_far,
                                               pot_size=max(self._get_betting_state()['total_pot'], 1.0),
                                               bet_amount=float(action.get('amount', 0) or 0))
            if not any(w > 0 for w in narrower.range.values()):
                narrower.set_range(before)
        return narrower.range

    def _next_street(self):
        idx = self._street_combo.currentIndex()
        if idx < self._street_combo.count() - 1:
            self._street_combo.setCurrentIndex(idx + 1)

    def _set_bet_fraction(self, fraction):
        state = self._get_betting_state()
        player = self._act_player_combo.currentText()
        stack = state['stacks'].get(player, 0)
        player_bet = state['street_bets'].get(player, 0)
        pot = state['total_pot']

        if fraction == 'all':
            val = stack + player_bet
        else:
            if state['street_bet'] > 0:
                val = state['street_bet'] + pot * fraction
            else:
                val = pot * fraction if pot > 0 else self._bb_spin.value() * fraction
            val = max(val, self._bb_spin.value())
            val = min(val, stack + player_bet)
        self._amount_spin.setValue(val)
        self._update_action_buttons()

    def _on_bet_slider_changed(self, value: int):
        """Slider moved — update amount and button labels."""
        amount = value / 100.0
        self._amount_spin.setValue(amount)
        self._bet_amount_edit.setText(f"{amount:.2f}")
        # Update bet/raise button label
        state = self._get_betting_state()
        has_bet = state['street_bet'] > 0
        if has_bet:
            self._bet_raise_btn.setText(f"Raise To ${amount:.2f}")
        else:
            self._bet_raise_btn.setText(f"Bet ${amount:.2f}")

    def _on_bet_amount_edited(self):
        """Amount text field edited — update slider and button labels."""
        try:
            val = float(self._bet_amount_edit.text())
        except ValueError:
            return
        self._amount_spin.setValue(val)
        self._bet_slider.blockSignals(True)
        self._bet_slider.setValue(int(val * 100))
        self._bet_slider.blockSignals(False)
        self._update_action_buttons()

    def _auto_fill_blinds(self):
        count = self._player_count_spin.value()
        button = int(self._button_combo.currentText() or '1')
        occupied = list(range(1, count + 1))

        sb_seat = bb_seat = None
        for seat in occupied:
            pos = TheoreticalRanges.get_position(seat, button, occupied)
            if pos == 'SB':
                sb_seat = seat
            elif pos == 'BB':
                bb_seat = seat

        if sb_seat is None or bb_seat is None:
            QMessageBox.warning(self, "Error",
                                "Could not determine blind positions.")
            return

        sb_name = self._player_data[sb_seat]['name']
        bb_name = self._player_data[bb_seat]['name']

        blind_actions = [
            {'player_name': sb_name, 'action_type': 'post_sb',
             'amount': self._sb_spin.value(), 'street': 'preflop'},
            {'player_name': bb_name, 'action_type': 'post_bb',
             'amount': self._bb_spin.value(), 'street': 'preflop'},
        ]
        self._actions = blind_actions + self._actions
        self._action_index = len(self._actions) - 1
        self._rebuild_display()

    # ==================================================================
    # Replay navigation
    # ==================================================================

    def _on_tree_clicked(self, item):
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None:
            board_n = item.data(0, Qt.ItemDataRole.UserRole + 1)
            self._go_to_action(idx, runout_board_n=board_n)

    def _first_action(self):
        self._go_to_action(-1)

    def _prev_action(self):
        if self._action_index > -1:
            self._go_to_action(self._action_index - 1)

    def _next_action(self):
        awaiting = getattr(self, '_hero_awaiting_action', None)
        max_idx = len(self._actions) if awaiting else len(self._actions) + 1
        if self._action_index < max_idx:
            self._go_to_action(self._action_index + 1)

    def _last_action(self):
        if self._actions:
            awaiting = getattr(self, '_hero_awaiting_action', None)
            max_idx = len(self._actions) if awaiting else len(self._actions) + 1
            self._go_to_action(max_idx)

    @staticmethod
    def _streets_beyond(street: str) -> set:
        """Return the set of streets that come after *street*."""
        order = ['preflop', 'flop', 'turn', 'river']
        try:
            idx = order.index(street)
        except ValueError:
            return set()
        return set(order[idx + 1:])

    def _go_to_action(self, target_index: int, runout_board_n: int = None):
        """Core replay: reset table then replay actions 0..target_index."""
        self._action_index = target_index
        self._runout_board_n = runout_board_n  # save for _get_current_board()
        num_actions = len(self._actions)

        # Reset table to initial state
        self._table_widget.reset_players()

        # Initialize stacks from player data
        player_stacks: Dict[str, float] = {}
        count = self._player_count_spin.value()
        for seat in range(1, count + 1):
            d = self._player_data.get(seat, {})
            player_stacks[d.get('name', f'Player {seat}')] = d.get('stack', 100.0)

        if target_index < 0:
            # Show all currently-assigned board cards (with edit placeholder if active)
            self._table_widget.set_board_cards(self._get_display_board(5))
            self._action_label.setText(f"Move 0 of {len(self._actions)}")
            self._select_active_range_player('Hero')
            self._update_nav_buttons()
            self._highlight_tree_item()
            self._refresh_all_ranges()
            board = [c for key in ('board_flop', 'board_turn', 'board_river')
                     for c in self._card_assignments.get(key, []) if c]
            self._hero_panel.set_board_cards(board)
            self._opponent_panel.set_board_cards(board)
            self._hero_panel.set_pot_odds(0, 0)
            self._opponent_panel.set_pot_odds(0, 0)
            self._set_ev_context(0, 0, '')
            return

        main_pot = 0.0
        player_bets: Dict[str, float] = {}
        current_street = ''
        pre_action_main_pot = 0.0
        pre_action_bets: Dict[str, float] = {}

        replay_end = min(target_index, num_actions - 1)

        for i in range(replay_end + 1):
            action = self._actions[i]
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            player = action.get('player_name', '')
            amount = float(action.get('amount', 0) or 0)

            # On street change, sweep bets into main pot
            if street and street != current_street:
                main_pot += sum(player_bets.values())
                player_bets.clear()
                current_street = street
                if street == 'flop':
                    self._table_widget.set_board_cards(self._get_display_board(3))
                elif street == 'turn':
                    self._table_widget.set_board_cards(self._get_display_board(4))
                elif street == 'river':
                    self._table_widget.set_board_cards(self._get_display_board(5))

            # Save state before processing the current action for pot odds
            if i == replay_end:
                pre_action_main_pot = main_pot
                pre_action_bets = dict(player_bets)

            # Process action
            if action_type == 'fold':
                self._table_widget.set_player_folded(player)
            elif action_type == 'raise':
                total_bet = float(action.get('total_bet', 0) or 0)
                if total_bet > 0:
                    prev = player_bets.get(player, 0)
                    added = total_bet - prev
                    player_bets[player] = total_bet
                    player_stacks[player] = player_stacks.get(player, 0) - added
                else:
                    player_bets[player] = player_bets.get(player, 0) + amount
                    player_stacks[player] = player_stacks.get(player, 0) - amount
            elif action_type == 'call':
                player_bets[player] = player_bets.get(player, 0) + amount
                player_stacks[player] = player_stacks.get(player, 0) - amount
                # All-in for less: return uncalled portion to the bettor(s)
                my_bet = player_bets[player]
                for other, other_bet in list(player_bets.items()):
                    if other != player and other_bet > my_bet:
                        excess = other_bet - my_bet
                        player_bets[other] = my_bet
                        player_stacks[other] = max(0.0, player_stacks.get(other, 0) + excess)
            elif action_type in ('bet', 'post_sb', 'post_bb'):
                player_bets[player] = player_bets.get(player, 0) + amount
                player_stacks[player] = player_stacks.get(player, 0) - amount

        # Players with no recorded actions were never in the hand — mark them folded.
        in_hand = self._players_in_hand()
        for seat in range(1, self._player_count_spin.value() + 1):
            name = self._player_data.get(seat, {}).get('name', '')
            if name and name not in in_hand:
                self._table_widget.set_player_folded(name)

        # When awaiting a decision on a new street, sweep the previous street's bets
        # into the pot (the street-change loop only sweeps when a new street action exists).
        _awaiting_street = getattr(self, '_hero_awaiting_street', None)
        _street_order_replay = ['preflop', 'flop', 'turn', 'river']
        if (target_index >= num_actions and _awaiting_street and current_street
                and _awaiting_street in _street_order_replay
                and current_street in _street_order_replay
                and _street_order_replay.index(_awaiting_street)
                    > _street_order_replay.index(current_street)):
            main_pot += sum(player_bets.values())
            player_bets.clear()
            current_street = _awaiting_street
            # Also update the board for the new street
            board_counts = {'flop': 3, 'turn': 4, 'river': 5}
            self._table_widget.set_board_cards(
                self._get_display_board(board_counts.get(_awaiting_street, 3)))

        # All-in runout: at the final action the street-change loop may have set fewer
        # board cards than hand_info actually contains (e.g. flop all-in with 5 board
        # cards, or preflop all-in with any board cards). Override with the full runout,
        # but ONLY when the extra board cards belong to streets with no recorded actions
        # (i.e. a genuine runout, not simply a hand that ended early with more streets stored).
        if target_index >= num_actions and self._all_board_card_strs:
            street_limit = {'river': 5, 'turn': 4, 'flop': 3}.get(current_street, 0)
            if len(self._all_board_card_strs) > street_limit:
                # Only apply runout if there are no recorded actions on the extra streets
                beyond = self._streets_beyond(current_street)
                extra_street_actions = any(
                    a.get('street', '').lower() in beyond
                    for a in self._actions
                )
                if not extra_street_actions:
                    n = runout_board_n if runout_board_n is not None else len(self._all_board_card_strs)
                    self._table_widget.set_board_cards(self._get_display_board(n))

        # When hero is awaiting action, there is no showdown/win — hand is unresolved
        _awaiting = getattr(self, '_hero_awaiting_action', None)
        is_showdown = (not _awaiting) and (target_index >= num_actions)
        is_win = (not _awaiting) and (target_index >= num_actions + 1)

        # Showdown and win both sweep remaining bets to center
        if is_showdown:
            main_pot += sum(player_bets.values())
            player_bets.clear()

        # Push state to table widget
        self._table_widget.set_main_pot(main_pot)
        for name, bet in player_bets.items():
            self._table_widget.set_player_bet(name, bet)

        total_pot = main_pot + sum(player_bets.values())
        self._table_widget.set_pot_size(total_pot)

        if is_win:
            self._table_widget.set_pot_size(0)
            self._table_widget.set_main_pot(0)
            count = self._player_count_spin.value()
            winners = []
            for seat in range(1, count + 1):
                d = self._player_data.get(seat, {})
                if float(d.get('net_result', 0) or 0) > 0:
                    winners.append(d.get('name', ''))
            if not winners:
                # Fallback: last non-folded player from actions
                folded_names = {a['player_name'] for a in self._actions if a['action_type'] == 'fold'}
                for seat in range(1, count + 1):
                    d = self._player_data.get(seat, {})
                    name = d.get('name', '')
                    if name and name not in folded_names:
                        winners = [name]
                        break
            if winners:
                share = total_pot / len(winners) if total_pot > 0 else 0
                for name in winners:
                    self._table_widget.set_player_winnings(name, max(share, 0.01))
                    player_stacks[name] = player_stacks.get(name, 0) + share
                win_text = ", ".join(f"{n} wins" + (f" ${share:.2f}" if share > 0 else "") for n in winners)
            else:
                win_text = "Win"
            self._table_widget.set_active_player(None)
            self._action_label.setText(win_text)
        elif is_showdown:
            self._table_widget.set_active_player(None)
            self._action_label.setText("Showdown")
        else:
            last_action = self._actions[replay_end]
            # Hero-awaiting state: only when we've stepped PAST the last real action
            at_last = (target_index >= num_actions)
            awaiting = getattr(self, '_hero_awaiting_action', None)
            if at_last and awaiting:
                self._table_widget.set_active_player(awaiting)
                self._action_label.setText(f"{awaiting} ?")
                self._select_active_range_player('Hero')
                # Correct the pot to include initial_pot_size (pre-action history)
                if self._initial_pot_size > 0:
                    corrected_pot = self._initial_pot_size + sum(player_bets.values()) + main_pot
                    self._table_widget.set_main_pot(self._initial_pot_size + main_pot)
                    self._table_widget.set_pot_size(corrected_pot)
            else:
                self._table_widget.set_active_player(last_action.get('player_name', ''))
                self._action_label.setText(f"Move {replay_end + 1} of {num_actions}")

        for name, stack in player_stacks.items():
            self._table_widget.set_player_stack(name, stack)

        self._update_nav_buttons()
        self._highlight_tree_item()

        # Auto-switch range panel to the player of the current action
        if 0 <= self._action_index < len(self._actions):
            cur_player = self._actions[self._action_index].get('player_name', '')
            if cur_player and cur_player in self._mini_grids:
                self._select_active_range_player(cur_player)

        self._reorder_mini_grids()
        self._refresh_all_ranges()

        all_board = [c for key in ('board_flop', 'board_turn', 'board_river')
                     for c in self._card_assignments.get(key, []) if c]
        _street_board_len = {'preflop': 0, 'flop': 3, 'turn': 4, 'river': 5}
        if runout_board_n is not None:
            board = all_board[:runout_board_n]
        else:
            board = all_board[:_street_board_len.get(current_street, len(all_board))]
        self._hero_panel.set_board_cards(board)
        self._opponent_panel.set_board_cards(board)
        self._push_hero_cards_to_panels()

        # Pot odds: not applicable at showdown/win step
        if not is_showdown and num_actions > 0:
            awaiting = getattr(self, '_hero_awaiting_action', None)
            at_last = (target_index >= num_actions)
            if at_last and awaiting:
                # Hero is next to act: compute pot odds from Hero's perspective
                max_bet = max(player_bets.values()) if player_bets else 0.0
                hero_in = player_bets.get(awaiting, 0.0)
                call_amount = max(0.0, max_bet - hero_in)
                pre_pot = self._initial_pot_size + main_pot + sum(player_bets.values())
                self._hero_panel.set_pot_odds(call_amount, pre_pot)
                self._set_ev_context(pre_pot, call_amount, 'Hero')
            else:
                cur_action = self._actions[replay_end]
                cur_player = cur_action.get('player_name', '')
                max_bet = max(pre_action_bets.values()) if pre_action_bets else 0.0
                player_already_in = pre_action_bets.get(cur_player, 0.0)
                call_amount = max(0.0, max_bet - player_already_in)
                pre_pot = pre_action_main_pot + sum(pre_action_bets.values())
                self._hero_panel.set_pot_odds(call_amount, pre_pot)
                self._opponent_panel.set_pot_odds(call_amount, pre_pot)
                # Posting a blind isn't a decision, so no EV of calling for it
                is_blind = cur_action.get('action_type', '') in ('post_sb', 'post_bb')
                self._set_ev_context(pre_pot, 0 if is_blind else call_amount, cur_player)
        else:
            self._set_ev_context(0, 0, '')

    def _set_ev_context(self, pot: float, call_amount: float, actor: str):
        """Give both range panels the pot/call figures their EV readout needs."""
        bb = self._bb_spin.value()
        self._hero_panel.set_ev_context(pot, call_amount, actor, bb)
        self._opponent_panel.set_ev_context(pot, call_amount, actor, bb)

    def _update_nav_buttons(self):
        awaiting = getattr(self, '_hero_awaiting_action', None)
        max_idx = len(self._actions) if awaiting else len(self._actions) + 1
        at_start = self._action_index == -1
        at_end = self._action_index >= max_idx
        self._btn_first.setEnabled(not at_start)
        self._btn_prev.setEnabled(not at_start)
        self._btn_next.setEnabled(not at_end and len(self._actions) > 0)
        self._btn_last.setEnabled(not at_end and len(self._actions) > 0)

    def _highlight_tree_item(self):
        normal_font = QFont()
        bold_font = QFont()
        bold_font.setBold(True)

        for item, idx in self._tree_action_items:
            if idx == self._action_index:
                item.setFont(0, bold_font)
                item.setBackground(0, QColor(255, 215, 0, 80))
                self._tree.setCurrentItem(item)
                self._tree.scrollToItem(item)
            else:
                item.setFont(0, normal_font)
                item.setBackground(0, QColor(0, 0, 0, 0))

    # ==================================================================
    # Display rebuild
    # ==================================================================

    def _rebuild_display(self):
        """Full refresh: update hand data, table, tree, ranges, buttons."""
        if not hasattr(self, '_table_widget'):
            return

        # Sync board cards from card assignments
        self._sync_board_cards()

        # Build hand data and push to table widget
        hand_data = self._build_hand_data()
        self._table_widget.set_hand_data(hand_data)

        # Compute player info for range estimation
        self._compute_player_info()

        # Update opponent panel dropdown
        opponent_names = sorted(self._opponent_info.keys())
        current_opp = self._opponent_panel.current_opponent()
        self._opponent_panel.set_opponents(opponent_names)
        if current_opp in opponent_names:
            self._opponent_panel.select_opponent(current_opp)

        # Add mini grids for new opponents; remove for ones no longer in hand
        for name in opponent_names:
            self._add_mini_grid(name)
        for name in list(self._mini_grids.keys()):
            if name != 'Hero' and name not in opponent_names:
                self._remove_mini_grid(name)
        self._reorder_mini_grids()

        # Update hero panel label
        hero_pos = self._hero_info.get('position', '?')
        self._hero_panel.set_player_label(f"Hero ({hero_pos})")

        # Ensure range engines exist
        self._hero_engine = HybridRangeEngine(None)
        for name in opponent_names:
            if name not in self._opponent_engines:
                self._opponent_engines[name] = HybridRangeEngine(None)

        # Update street lock buttons
        available = self._get_available_streets()
        self._hero_panel.set_lock_buttons_enabled(available)
        self._opponent_panel.set_lock_buttons_enabled(available)

        # Rebuild action tree
        self._rebuild_tree()

        # Clamp action index (allow num_actions when hero is awaiting)
        if self._actions:
            _awaiting_clamp = getattr(self, '_hero_awaiting_action', None)
            max_clamp = len(self._actions) if _awaiting_clamp else len(self._actions) - 1
            self._action_index = min(self._action_index, max_clamp)
        else:
            self._action_index = -1

        # Replay to current action (updates table, ranges, equity)
        self._go_to_action(self._action_index)

        # Update card picker and action buttons
        self._update_picker_state()
        self._update_current_cards_label()
        self._update_action_buttons()

    def _rebuild_tree(self):
        self._tree.clear()
        self._tree_action_items = []

        count = self._player_count_spin.value()
        sb = self._sb_spin.value()
        bb = self._bb_spin.value()

        # Hero cards for header
        hero_seat = int(self._hero_combo.currentText() or '1')
        hero_cards = self._card_assignments.get(f'player_{hero_seat}', [])
        hero_fmt = self._fmt_cards(hero_cards) if hero_cards else ''

        parts = []
        if self._current_hand_id:
            parts.append(f"Hand #{self._current_hand_id}")
        if self._current_hand_ts:
            try:
                ts_str = self._current_hand_ts.strftime('%Y-%m-%d %H:%M')
            except Exception:
                ts_str = str(self._current_hand_ts)
            parts.append(ts_str)
        if hero_fmt:
            parts.append(f"({hero_fmt})")
        root_text = "  ".join(parts) if parts else "Scenario"
        root = QTreeWidgetItem(self._tree, [root_text])

        game_node = QTreeWidgetItem(root,
                                    [f"Hold'em NL ${sb:.2f}/${bb:.2f}"])
        for seat in range(1, count + 1):
            d = self._player_data.get(seat)
            if d is None:
                continue
            QTreeWidgetItem(game_node,
                            [f"Seat {seat}: {d['name']} ${d['stack']:.2f}"])

        blind_actions = []
        street_actions: Dict[str, list] = {}
        street_order: list = []
        action_idx = 0

        # Track running pot at start of each street for labels
        running_pot = 0.0
        street_start_pot: Dict[str, float] = {}
        bets_in_street: Dict[str, float] = {}
        prev_st = None
        for a in self._actions:
            is_blind = a['action_type'] in ('post_sb', 'post_bb')
            st = 'blinds' if is_blind else a['street']
            if st != prev_st:
                if prev_st is not None:
                    running_pot += sum(bets_in_street.values())
                    bets_in_street.clear()
                street_start_pot[st] = running_pot
                prev_st = st
            if a['action_type'] in ('bet', 'call', 'raise', 'post_sb', 'post_bb'):
                amt = float(a.get('amount', 0) or 0)
                name = a['player_name']
                bets_in_street[name] = bets_in_street.get(name, 0) + amt

        # Pre-compute which action indices are all-ins by tracking stacks
        _stacks: Dict[str, float] = {}
        for seat in range(1, count + 1):
            d = self._player_data.get(seat, {})
            n = d.get('name', '')
            if n:
                _stacks[n] = float(d.get('stack', 0) or 0)
        _allin_idxs: set = set()
        for _i, _a in enumerate(self._actions):
            _at = _a['action_type']
            _pn = _a['player_name']
            _amt = float(_a.get('amount', 0) or 0)
            if _at in ('post_sb', 'post_bb', 'call', 'bet', 'raise') and _amt > 0:
                _before = _stacks.get(_pn, 0.0)
                if _before > 0 and round(_before - _amt, 6) <= 0:
                    _allin_idxs.add(_i)
                if _pn in _stacks and _at not in ('fold', 'check'):
                    _stacks[_pn] = max(0.0, _stacks[_pn] - _amt)

        for a in self._actions:
            if a['action_type'] in ('post_sb', 'post_bb'):
                blind_actions.append((a, action_idx))
            else:
                st = a['street']
                if st not in street_actions:
                    street_actions[st] = []
                    street_order.append(st)
                street_actions[st].append((a, action_idx))
            action_idx += 1

        def _fmt_a(a, idx):
            if idx in _allin_idxs:
                a = dict(a, all_in=True)
            return self._fmt_action(a)

        if blind_actions:
            blinds_pot = street_start_pot.get('blinds', 0)
            blinds_label = f"Blinds (${blinds_pot:.2f})" if blinds_pot > 0 else "Blinds"
            bnode = QTreeWidgetItem(root, [blinds_label])
            for a, idx in blind_actions:
                item = QTreeWidgetItem(bnode, [_fmt_a(a, idx)])
                item.setData(0, Qt.ItemDataRole.UserRole, idx)
                self._tree_action_items.append((item, idx))

        board_flop = self._card_assignments.get('board_flop', [])
        board_turn = self._card_assignments.get('board_turn', [])
        board_river = self._card_assignments.get('board_river', [])

        # Pot remaining after all actions (used for runout street labels)
        final_pot = running_pot + sum(bets_in_street.values())

        _street_seq = ['flop', 'turn', 'river']
        awaiting = getattr(self, '_hero_awaiting_action', None)
        awaiting_street = (getattr(self, '_hero_awaiting_street', None) or '') if awaiting else ''

        last_snode = None
        street_nodes: Dict[str, QTreeWidgetItem] = {}
        for st in street_order:
            pot = street_start_pot.get(st, 0)
            pot_str = f" ${pot:.2f}" if pot > 0 else ""
            if st == 'flop' and len(board_flop) == 3:
                title = f"Flop{pot_str} ({self._fmt_cards(board_flop)})"
            elif st == 'turn' and board_turn:
                all_board = board_flop + board_turn
                title = f"Turn{pot_str} ({self._fmt_cards(all_board)})"
            elif st == 'river' and board_river:
                all_board = board_flop + board_turn + board_river
                title = f"River{pot_str} ({self._fmt_cards(all_board)})"
            else:
                title = f"{st.title()}{pot_str}"
            snode = QTreeWidgetItem(root, [title])
            last_snode = snode
            street_nodes[st] = snode
            for a, idx in street_actions[st]:
                item = QTreeWidgetItem(snode, [_fmt_a(a, idx)])
                item.setData(0, Qt.ItemDataRole.UserRole, idx)
                self._tree_action_items.append((item, idx))
            # Set street header's UserRole to its first action so clicking it navigates there
            if street_actions[st]:
                snode.setData(0, Qt.ItemDataRole.UserRole, street_actions[st][0][1])

        # All-in runout: add empty nodes for streets with board cards but no actions.
        # When an awaiting action exists, only show runout streets strictly before the
        # awaiting street (the awaiting street node is created below for the "?" child).
        runout_idx = action_idx  # use num_actions so full runout board is shown
        pot_str = f" ${final_pot:.2f}" if final_pot > 0 else ""
        for st, cards, full_board in [
            ('flop',  board_flop,  board_flop),
            ('turn',  board_turn,  board_flop + board_turn),
            ('river', board_river, board_flop + board_turn + board_river),
        ]:
            if st in street_order or not cards:
                continue  # already shown, or no board cards for this street
            # Skip this runout street if we're awaiting an action on it or a later street
            if awaiting_street and st in _street_seq and awaiting_street in _street_seq:
                if _street_seq.index(st) >= _street_seq.index(awaiting_street):
                    continue
            cards_str = self._fmt_cards(full_board)
            title = f"{st.title()}{pot_str} ({cards_str})"
            snode = QTreeWidgetItem(root, [title])
            snode.setData(0, Qt.ItemDataRole.UserRole, runout_idx)
            snode.setData(0, Qt.ItemDataRole.UserRole + 1, len(full_board))  # board cards to show
            # Not added to _tree_action_items — runout headers are navigable but not highlighted
            last_snode = snode
            street_nodes[st] = snode
            pot_str = ""  # only show pot on first runout street

        # Showdown / winner section
        count = self._player_count_spin.value()
        showdown_players = []
        winners = []
        for seat in range(1, count + 1):
            d = self._player_data.get(seat, {})
            if d.get('final_hand'):
                showdown_players.append(d)
            net = float(d.get('net_result', 0) or 0)
            if net > 0:
                winners.append(d)

        # Fallback: find winner as last non-folded player from actions
        if not winners and not showdown_players:
            folded_names = {a['player_name'] for a in self._actions if a['action_type'] == 'fold'}
            for seat in range(1, count + 1):
                d = self._player_data.get(seat, {})
                if d.get('name') and d['name'] not in folded_names:
                    winners = [d]
                    break

        win_step_idx = action_idx + 1  # num_actions + 1 → triggers animation

        awaiting = getattr(self, '_hero_awaiting_action', None)
        if awaiting:
            # Hand is at decision point — don't reveal outcome, show pending action.
            # Place the "?" node under the correct street node (or create it if needed).
            hero_await_idx = action_idx  # = num_actions, triggers awaiting state
            if awaiting_street and awaiting_street not in street_nodes:
                # Create the street header node for the awaiting street
                board_map = {
                    'flop':  (board_flop,  board_flop),
                    'turn':  (board_turn,  board_flop + board_turn),
                    'river': (board_river, board_flop + board_turn + board_river),
                }
                cards, full_board = board_map.get(awaiting_street, ([], []))
                pot_label = f" ${final_pot:.2f}" if final_pot > 0 else ""
                if full_board:
                    title = f"{awaiting_street.title()}{pot_label} ({self._fmt_cards(full_board)})"
                else:
                    title = f"{awaiting_street.title()}{pot_label}"
                await_snode = QTreeWidgetItem(root, [title])
                await_snode.setData(0, Qt.ItemDataRole.UserRole, runout_idx)
                street_nodes[awaiting_street] = await_snode
                last_snode = await_snode
            parent_node = street_nodes.get(awaiting_street) or last_snode or root
            pending = QTreeWidgetItem(parent_node, [f"{awaiting} ?"])
            pending.setData(0, Qt.ItemDataRole.UserRole, hero_await_idx)
            self._tree_action_items.append((pending, hero_await_idx))
        elif showdown_players:
            sd_node = QTreeWidgetItem(root, ["Show down"])
            sd_node.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
            self._tree_action_items.append((sd_node, win_step_idx))
            for d in showdown_players:
                QTreeWidgetItem(sd_node,
                                [f"{d['name']} shows {d['final_hand']}."])
            # Winner is a sibling of Show down, not a child
            for w in winners:
                net = float(w.get('net_result', 0) or 0)
                item = QTreeWidgetItem(root, [f"{w['name']} wins ${net:.2f}"])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))
        elif winners:
            # No showdown — winner goes at root level after last street
            for w in winners:
                net = float(w.get('net_result', 0) or 0)
                label = f"{w['name']} wins" + (f" ${net:.2f}" if net > 0 else "")
                item = QTreeWidgetItem(root, [label])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))

        self._tree.expandAll()
        QTimer.singleShot(0, self._lock_sidebar_width)

    def _lock_sidebar_width(self):
        sizes = self._h_splitter.sizes()
        if len(sizes) != 2:
            return
        # Update saved width only when the sidebar has a real painted size
        if sizes[1] > 100:
            self._sidebar_width = sizes[1]
        # Restore if Qt tried to expand it beyond the saved width
        if sizes[1] > self._sidebar_width:
            total = sum(sizes)
            self._h_splitter.setSizes([total - self._sidebar_width, self._sidebar_width])

    @staticmethod
    def _fmt_action(a: Dict) -> str:
        name = a['player_name']
        atype = a['action_type']
        amount = float(a.get('amount', 0) or 0)
        allin = " (all-in)" if a.get('all_in') else ""
        if atype == 'post_sb':
            return f"{name} posts SB ${amount:.2f}"
        if atype == 'post_bb':
            return f"{name} posts BB ${amount:.2f}"
        if atype == 'fold':
            return f"{name} folds"
        if atype == 'check':
            return f"{name} checks"
        if atype == 'call':
            return f"{name} calls ${amount:.2f}{allin}"
        if atype == 'bet':
            return f"{name} bets ${amount:.2f}{allin}"
        if atype == 'raise':
            total = float(a.get('total_bet', amount) or amount)
            return f"{name} raises to ${total:.2f}{allin}"
        return f"{name} {atype}"

    def _fmt_cards(self, cards: List[str]) -> str:
        parts = []
        for c in cards:
            if not c:
                continue
            rank, suit = c[:-1], c[-1]
            parts.append(f"{rank}{self.SUIT_SYM.get(suit, suit)}")
        return ' '.join(parts)

    # ==================================================================
    # Build hand data
    # ==================================================================

    def _build_hand_data(self) -> Dict:
        count = self._player_count_spin.value()
        button = int(self._button_combo.currentText() or '1')
        sb = self._sb_spin.value()
        bb = self._bb_spin.value()

        board_str = (','.join(self._all_board_card_strs)
                     if self._all_board_card_strs else '')

        pot = sum(float(a.get('amount', 0) or 0) for a in self._actions)

        players = []
        for seat in range(1, count + 1):
            d = self._player_data.get(seat)
            if d is None:
                continue
            # Build positional 2-slot string so the table widget knows which slot is empty.
            # e.g. [None, 'Kd'] → ',Kd'  (left empty, right Kd)
            raw = self._card_assignments.get(f'player_{seat}', [])
            slots = (list(raw) + [None, None])[:2]
            hole = ','.join(c if c else '' for c in slots)
            if hole == ',':
                hole = ''
            players.append({
                'seat_number': seat,
                'player_name': d['name'],
                'starting_stack': d['stack'],
                'hole_cards': hole or None,
                'net_result': d.get('net_result', 0),
                'final_hand': d.get('final_hand', '') or None,
            })

        actions = []
        for i, a in enumerate(self._actions):
            act = {
                'action_sequence': i + 1,
                'player_name': a['player_name'],
                'action_type': a['action_type'],
                'amount': a.get('amount', 0),
                'street': a['street'],
            }
            if 'total_bet' in a:
                act['total_bet'] = a['total_bet']
            actions.append(act)

        return {
            'hand_info': {
                'hand_id': 'SCENARIO',
                'button_seat': button,
                'small_blind': sb,
                'big_blind': bb,
                'max_players': count,
                'board_cards': board_str,
                'pot_size': pot,
                'game_timestamp': None,
            },
            'players': players,
            'actions': actions,
        }

    # ==================================================================
    # Range estimation (ported from HandDetailDialog)
    # ==================================================================

    def _compute_player_info(self):
        """Build info dicts for Hero and all opponents.

        Only players who appear in the action list (or have known hole cards) are
        included as opponents — players sitting out have a seat entry but no actions
        and must be excluded from range panels and equity calculations.
        """
        button = int(self._button_combo.currentText() or '1')
        occupied = sorted(self._player_data.keys())

        # Names that actually participated: appeared in actions or have hole cards
        active_names: Set[str] = {
            a.get('player_name', '') for a in self._actions if a.get('player_name')
        }

        self._hero_info = {}
        self._opponent_info = {}

        for seat, d in self._player_data.items():
            name = d.get('name', f'Player {seat}')
            hole = ','.join(c for c in self._card_assignments.get(f'player_{seat}', []) if c)
            # Skip players who never acted and have no known cards (sitting out)
            if name != 'Hero' and name not in active_names and not hole:
                print(f"[ScenarioTab] Excluding '{name}' (seat {seat}): no actions, no hole cards")
                continue
            position = TheoreticalRanges.get_position(seat, button, occupied)
            info = {'seat': seat, 'position': position, 'hole_cards': hole}
            if name == 'Hero':
                self._hero_info = info
            else:
                self._opponent_info[name] = info

        # Warn about action names that don't match any known player
        known_names = set(self._opponent_info.keys()) | ({'Hero'} if self._hero_info else set())
        unmatched = active_names - known_names
        if unmatched:
            print(f"[ScenarioTab] WARNING: action player names not in player data: {unmatched}")

    def _get_current_street(self) -> str:
        current = 'preflop'
        num_actions = len(self._actions)
        replay_end = min(self._action_index, num_actions - 1)
        for i in range(replay_end + 1):
            street = self._actions[i].get('street', '').lower()
            if street:
                current = street
        return current

    def _get_available_streets(self) -> List[str]:
        streets = {'preflop'}
        for action in self._actions:
            street = action.get('street', '').lower()
            if street:
                streets.add(street)
        return list(streets)

    def _get_hero_dead_cards(self) -> Set[str]:
        dead_cards: Set[str] = set()
        hc = self._hero_info.get('hole_cards', '')
        if hc:
            for c in hc.split(','):
                c = c.strip()
                if c:
                    dead_cards.add(c)
        return dead_cards

    def _refresh_all_ranges(self):
        """Update range displays for Hero, active opponent, and all mini grids."""
        folded = self._get_folded_players()
        self._update_range_for_player('Hero')
        opponent = self._opponent_panel.current_opponent()
        if opponent:
            self._update_range_for_player(opponent)
        # Update mini grid thumbnails for all other opponents without touching the panel
        self._range_mini_only = True
        try:
            for name in list(self._mini_grids.keys()):
                if name != opponent:
                    mini = self._mini_grids.get(name)
                    if name != 'Hero' and name in folded:
                        if mini:
                            mini.set_folded(True)
                    else:
                        if mini:
                            mini.set_folded(False)
                        self._update_range_for_player(name)
        finally:
            self._range_mini_only = False
        # Also mark the active opponent's mini grid folded state
        if opponent and opponent in self._mini_grids:
            self._mini_grids[opponent].set_folded(opponent in folded)
        self._update_lock_button_states()
        self._trigger_equity_calc()

    def _on_opponent_selected(self, name: str):
        # Update checkbox visibility and restore per-villain use-range state
        opp_info = self._opponent_info.get(name, {})
        has_cards = bool(opp_info.get('hole_cards', ''))
        self._opponent_panel.set_has_known_cards(has_cards)
        # Restore this villain's saved use-range toggle (default: off = show exact hand)
        if has_cards:
            saved = self._villain_use_range.get(name, False)
            self._opponent_panel.set_use_range(saved)
        self._update_range_for_player(name)
        self._update_lock_button_states()
        self._trigger_equity_calc()

    def _on_use_range_changed(self):
        """Handle toggling the 'Use range' checkbox on the hero panel."""
        self._refresh_all_ranges()

    def _on_villain_use_range_changed(self, checked: bool):
        """Store per-villain use-range state and refresh."""
        opponent = self._opponent_panel.current_opponent()
        if opponent:
            self._villain_use_range[opponent] = checked
        self._refresh_all_ranges()

    # ------------------------------------------------------------------
    # Mini grid helpers
    # ------------------------------------------------------------------

    def _add_mini_grid(self, player_name: str):
        if player_name in self._mini_grids:
            return
        mini = MiniRangeGrid(player_name)
        mini.clicked.connect(lambda name=player_name: self._on_mini_grid_clicked(name))
        self._mini_grids[player_name] = mini
        self._mini_col.addWidget(mini)
        if player_name == self._active_range_player:
            mini.set_selected(True)

    def _remove_mini_grid(self, player_name: str):
        mini = self._mini_grids.pop(player_name, None)
        if mini:
            self._mini_col.removeWidget(mini)
            mini.deleteLater()
        if self._active_range_player == player_name:
            self._select_active_range_player('Hero')

    def _select_active_range_player(self, name: str):
        """Switch the visible full-size panel and mini grid highlight (no range update)."""
        self._active_range_player = name
        for pname, mini in self._mini_grids.items():
            mini.set_selected(pname == name)
        if name == 'Hero':
            self._hero_panel.show()
            self._opponent_panel.hide()
        else:
            self._hero_panel.hide()
            self._opponent_panel.show()
            self._opponent_panel.select_opponent(name)
            opp_info = self._opponent_info.get(name, {})
            self._opponent_panel.set_has_known_cards(bool(opp_info.get('hole_cards', '')))
        self._hero_panel.range_controls.setVisible(name == 'Hero')
        self._opponent_panel.range_controls.setVisible(name != 'Hero')
        self._hero_panel.header_controls.setVisible(name == 'Hero')
        self._opponent_panel.header_controls.setVisible(name != 'Hero')

    def _on_mini_grid_clicked(self, name: str):
        """Handle clicking a mini grid thumbnail: switch panel and refresh ranges."""
        self._select_active_range_player(name)
        self._refresh_all_ranges()

    def _get_folded_players(self) -> Set[str]:
        """Return names of players who have folded up to the current action index."""
        folded: Set[str] = set()
        limit = min(self._action_index + 1, len(self._actions))
        for i in range(limit):
            action = self._actions[i]
            if action.get('action_type') == 'fold':
                folded.add(action.get('player_name', ''))
        return folded

    def _reorder_mini_grids(self):
        """Re-order mini grid thumbnails: Hero first, active opponents, folded last."""
        if not self._mini_col:
            return
        folded = self._get_folded_players()
        for mini in self._mini_grids.values():
            self._mini_col.removeWidget(mini)
        active_opps = sorted(n for n in self._mini_grids if n != 'Hero' and n not in folded)
        folded_opps = sorted(n for n in self._mini_grids if n != 'Hero' and n in folded)
        for name in ['Hero'] + active_opps + folded_opps:
            if name in self._mini_grids:
                self._mini_col.addWidget(self._mini_grids[name])


    def _on_street_lock(self, player_name: str, street: str, is_locked: bool):
        if is_locked:
            snapshot = self._compute_range_at_street(player_name, street)
            self._locked_ranges.setdefault(player_name, {})[street] = snapshot
        else:
            if player_name in self._locked_ranges:
                self._locked_ranges[player_name].pop(street, None)
                if not self._locked_ranges[player_name]:
                    del self._locked_ranges[player_name]
        self._update_range_for_player(player_name)
        self._trigger_equity_calc()

    def _on_cell_weight_changed(self, player_name: str, row: int, col: int, weight: float):
        current_street = self._get_current_street()

        # Auto-lock if not already locked
        player_locks = self._locked_ranges.get(player_name, {})
        if current_street not in player_locks:
            snapshot = self._compute_range_at_street(player_name, current_street)
            self._locked_ranges.setdefault(player_name, {})[current_street] = snapshot
            panel = self._hero_panel if player_name == 'Hero' else self._opponent_panel
            panel.set_street_lock_state(current_street, True)

        hand = HAND_GRID[row][col]
        self._locked_ranges[player_name][current_street][hand] = weight

        self._update_range_for_player(player_name)
        self._trigger_equity_calc()

    def _on_range_weights_set(self, player_name: str, weights_2d: list):
        """Handle bulk range set from shortcut buttons or range text edit."""
        if not player_name:
            return
        current_street = self._get_current_street()

        # Auto-lock if not already locked
        player_locks = self._locked_ranges.get(player_name, {})
        if current_street not in player_locks:
            snapshot = self._compute_range_at_street(player_name, current_street)
            self._locked_ranges.setdefault(player_name, {})[current_street] = snapshot
            panel = self._hero_panel if player_name == 'Hero' else self._opponent_panel
            panel.set_street_lock_state(current_street, True)

        locked = self._locked_ranges[player_name][current_street]
        for row in range(13):
            for col in range(13):
                hand = HAND_GRID[row][col]
                locked[hand] = weights_2d[row][col]

        self._update_range_for_player(player_name)
        self._trigger_equity_calc()

    def _on_range_pct_changed(self, player_name: str, lo: float, hi: float):
        """Select hands in the [lo, hi] strength band and lock the current street."""
        current_street = self._get_current_street()

        # Auto-lock the current street so edits stick
        player_locks = self._locked_ranges.get(player_name, {})
        if current_street not in player_locks:
            snapshot = self._compute_range_at_street(player_name, current_street)
            self._locked_ranges.setdefault(player_name, {})[current_street] = snapshot
            panel = self._hero_panel if player_name == 'Hero' else self._opponent_panel
            panel.set_street_lock_state(current_street, True)

        total = len(PREFLOP_HAND_RANK)
        n_lo = int(round(total * lo))
        n_hi = int(round(total * hi))
        selected = set(PREFLOP_HAND_RANK[n_lo:n_hi])
        locked = self._locked_ranges[player_name][current_street]
        for hand in ALL_CANONICAL:
            locked[hand] = 1.0 if hand in selected else 0.0

        self._update_range_for_player(player_name)
        self._trigger_equity_calc()

    @staticmethod
    def _street_order(street: str) -> int:
        return {'preflop': 0, 'flop': 1, 'turn': 2, 'river': 3}.get(street, -1)

    def _compute_range_at_street(self, player_name: str,
                                  target_street: str) -> Dict[str, float]:
        """Compute auto-narrowed range at end of target street (for snapshots)."""
        if player_name == 'Hero':
            info = self._hero_info
            engine = self._hero_engine
        else:
            info = self._opponent_info.get(player_name, {})
            engine = self._opponent_engines.get(
                player_name, HybridRangeEngine(None))

        position = info.get('position', 'UTG')
        dead_cards = self._get_hero_dead_cards()

        initial_range = engine.get_initial_range(position, 'open', 'none')
        narrower = RangeNarrower(initial_range, dead_cards)

        num_actions = len(self._actions)
        replay_end = min(self._action_index, num_actions - 1)

        current_street = ''
        board_so_far: List[str] = []
        street_locked = False

        for i in range(replay_end + 1):
            action = self._actions[i]
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            player = action.get('player_name', '')
            amount = float(action.get('amount', 0) or 0)

            if street and street != current_street:
                current_street = street
                if street == 'flop' and len(self._all_board_card_strs) >= 3:
                    board_so_far = self._all_board_card_strs[:3]
                    narrower.add_dead_cards(self._all_board_card_strs[:3])
                elif street == 'turn' and len(self._all_board_card_strs) >= 4:
                    board_so_far = self._all_board_card_strs[:4]
                    narrower.add_dead_cards(self._all_board_card_strs[3:4])
                elif street == 'river' and len(self._all_board_card_strs) >= 5:
                    board_so_far = self._all_board_card_strs[:5]
                    narrower.add_dead_cards(self._all_board_card_strs[4:5])

                locked_for = self._locked_ranges.get(player_name, {})
                if current_street in locked_for and current_street != target_street:
                    narrower.set_range(locked_for[current_street])
                    street_locked = True
                else:
                    street_locked = False

            if street_locked:
                continue

            if self._street_order(current_street) > self._street_order(target_street):
                break

            if player != player_name:
                continue
            if action_type in ('post_sb', 'post_bb'):
                continue

            if current_street == 'preflop' or not current_street:
                narrower.apply_preflop_action(action_type, position, preflop_facing(self._actions, i))
            else:
                pot_est = self._get_betting_state()['total_pot']
                narrower.apply_postflop_action(
                    action_type, current_street, board_so_far,
                    pot_size=max(pot_est, 1.0), bet_amount=amount
                )

        return narrower.range

    def _update_range_for_player(self, player_name: str):
        """Replay actions up to current index and update the range panel."""
        if player_name == 'Hero':
            info = self._hero_info
            if not info:
                self._hero_panel.clear_range()
                return
            engine = self._hero_engine
            panel = self._hero_panel
        else:
            info = self._opponent_info.get(player_name)
            if not info:
                self._opponent_panel.clear_range()
                return
            engine = self._opponent_engines.get(
                player_name, HybridRangeEngine(None))
            panel = self._opponent_panel

        mini_only = getattr(self, '_range_mini_only', False)

        # Show/hide the "Use range" checkbox based on known cards (skip for mini-only updates)
        if not mini_only:
            panel.set_has_known_cards(bool(info.get('hole_cards', '')))
            self._update_street_minis(player_name, panel)

        # Determine whether to show exact hand or range
        hc = info.get('hole_cards', '')
        if player_name == 'Hero':
            use_range_flag = panel.use_range()
        else:
            # Use per-villain state; fall back to panel state for the active opponent
            use_range_flag = self._villain_use_range.get(
                player_name, panel.use_range() if not mini_only else True)

        # If player has known hole cards and "Use range" is not active, show exact hand
        if hc and not use_range_flag:
            parts = [c.strip() for c in hc.split(',') if c.strip()]
            if len(parts) == 2:
                canon = cards_to_canonical(parts[0], parts[1])
                # Build grid with only the known hand at 100%
                exact_grid = [[0.0] * 13 for _ in range(13)]
                highlight = None
                for gi in range(13):
                    for gj in range(13):
                        if HAND_GRID[gi][gj] == canon:
                            exact_grid[gi][gj] = 1.0
                            highlight = (gi, gj)
                            break
                    if highlight:
                        break
                # Only include the known hand (non-zero) so equity calc works
                self._current_ranges[player_name] = {canon: 1.0}
                if not mini_only:
                    panel.update_range(
                        exact_grid,
                        {'percentage': 0.6, 'combo_count': 1},
                        [(canon, 1.0)],
                        'Known cards',
                        highlight,
                    )
                if player_name in self._mini_grids:
                    self._mini_grids[player_name].set_weights(exact_grid)
                return

        position = info.get('position', 'UTG')
        dead_cards = self._get_hero_dead_cards()

        initial_range = engine.get_initial_range(position, 'open', 'none')
        narrower = RangeNarrower(initial_range, dead_cards)

        target_index = self._action_index
        num_actions = len(self._actions)
        replay_end = min(target_index, num_actions - 1)

        current_street = ''
        board_so_far: List[str] = []
        street_locked = False

        for i in range(replay_end + 1):
            action = self._actions[i]
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            player = action.get('player_name', '')
            amount = float(action.get('amount', 0) or 0)

            if street and street != current_street:
                current_street = street
                if street == 'flop' and len(self._all_board_card_strs) >= 3:
                    board_so_far = self._all_board_card_strs[:3]
                    narrower.add_dead_cards(self._all_board_card_strs[:3])
                elif street == 'turn' and len(self._all_board_card_strs) >= 4:
                    board_so_far = self._all_board_card_strs[:4]
                    narrower.add_dead_cards(self._all_board_card_strs[3:4])
                elif street == 'river' and len(self._all_board_card_strs) >= 5:
                    board_so_far = self._all_board_card_strs[:5]
                    narrower.add_dead_cards(self._all_board_card_strs[4:5])

                locked_for = self._locked_ranges.get(player_name, {})
                if current_street in locked_for:
                    narrower.set_range(locked_for[current_street])
                    street_locked = True
                else:
                    street_locked = False

            if street_locked:
                continue
            if player != player_name:
                continue
            if action_type in ('post_sb', 'post_bb'):
                continue

            if current_street == 'preflop' or not current_street:
                narrower.apply_preflop_action(action_type, position, preflop_facing(self._actions, i))
            else:
                pot_est = self._get_betting_state()['total_pot']
                narrower.apply_postflop_action(
                    action_type, current_street, board_so_far,
                    pot_size=max(pot_est, 1.0), bet_amount=amount
                )

        # Check if current street is locked (preflop-only case)
        locked_for = self._locked_ranges.get(player_name, {})
        effective_street = current_street or 'preflop'
        if effective_street in locked_for and not street_locked:
            narrower.set_range(locked_for[effective_street])

        # Store range for equity calculation
        self._current_ranges[player_name] = narrower.range

        grid_weights = narrower.get_grid_weights()
        stats = narrower.get_range_stats()
        top_hands = narrower.get_top_hands(15)
        source = engine.source_label()

        # Highlight hero's actual hand if known
        highlight = None
        if info.get('hole_cards'):
            hc = info['hole_cards']
            parts = hc.split(',')
            if len(parts) == 2:
                canon = cards_to_canonical(parts[0].strip(), parts[1].strip())
                for gi in range(13):
                    for gj in range(13):
                        if HAND_GRID[gi][gj] == canon:
                            highlight = (gi, gj)
                            break
                    if highlight:
                        break

        if not getattr(self, '_range_mini_only', False):
            panel.update_range(grid_weights, stats, top_hands, source, highlight)
        if player_name in self._mini_grids:
            self._mini_grids[player_name].set_weights(grid_weights)

    def _update_street_minis(self, player_name: str, panel):
        """Per-street range thumbnails in the panel: saved range, else the automatic one."""
        locked = self._locked_ranges.get(player_name, {})
        grids = {}
        for street in EditableRangePanel.STREET_NAMES:
            rng = locked.get(street)
            if rng is None:
                rng = self._compute_range_at_street(player_name, street)
            grids[street] = [[float(rng.get(HAND_GRID[r][c], 0.0)) for c in range(13)]
                             for r in range(13)]
        panel.set_street_ranges(grids, set(locked), self._get_current_street(),
                                self._range_actions.get(player_name, {}))

    def _update_lock_button_states(self):
        """Sync lock button visual states with _locked_ranges."""
        for street in EditableRangePanel.STREET_NAMES:
            hero_locked = street in self._locked_ranges.get('Hero', {})
            self._hero_panel.set_street_lock_state(street, hero_locked)

            opp = self._opponent_panel.current_opponent()
            opp_locked = street in self._locked_ranges.get(opp, {})
            self._opponent_panel.set_street_lock_state(street, opp_locked)

    # ==================================================================
    # Equity calculation
    # ==================================================================

    def _get_current_board(self) -> List[str]:
        """Return board cards visible at the current action index.

        For all-in runouts the action list ends before all streets are played,
        but hand_info.board_cards has the full run-out board.  When we're at
        the final action we show all cards from hand_info regardless of street.
        """
        current_street = ''
        num_actions = len(self._actions)
        replay_end = min(self._action_index, num_actions - 1)
        for i in range(replay_end + 1):
            street = self._actions[i].get('street', '').lower()
            if street:
                current_street = street

        # Normal per-street limits
        street_limit = {'river': 5, 'turn': 4, 'flop': 3}.get(current_street, 0)
        normal_board = self._all_board_card_strs[:street_limit] if street_limit else []

        # All-in runout: only show extra board cards when we're past the last action.
        # If a specific runout_board_n was stored (from clicking a runout node), use that.
        if self._action_index >= num_actions and self._all_board_card_strs:
            if self._runout_board_n is not None:
                return self._all_board_card_strs[:self._runout_board_n]
            if len(self._all_board_card_strs) > street_limit:
                beyond = self._streets_beyond(current_street)
                if not any(a.get('street', '').lower() in beyond for a in self._actions):
                    return list(self._all_board_card_strs)

        return normal_board

    def _open_active_breakdown(self):
        """Open breakdown dialog for whichever range panel is currently visible."""
        if self._hero_panel.isVisible():
            self._hero_panel._open_breakdown()
        else:
            self._opponent_panel._open_breakdown()

    def _on_auto_equity_toggled(self, enabled: bool):
        if not enabled:
            self._equity_timer.stop()
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            self._hero_panel._equity_label.setText("Equity: --")
            self._opponent_panel._equity_label.setText("Equity: --")
        else:
            self._trigger_equity_calc()

    def _trigger_equity_calc(self):
        """Start debounce timer for equity calculation."""
        if not self._auto_equity_cb.isChecked():
            return
        self._equity_version += 1
        self._hero_panel.set_equity(None)
        self._opponent_panel.set_equity(None)
        self._hero_panel._equity_label.setText("Equity: calculating...")
        self._opponent_panel._equity_label.setText("Equity: calculating...")
        for mini in self._mini_grids.values():
            mini.set_equity(None)
        self._equity_timer.start()

    def _run_equity_calc(self):
        """Timer callback — launch equity worker with current state."""
        # Not while cards are being picked: the selector's close triggers a fresh calc
        if self._card_popup.isVisible():
            return
        # Prune finished workers to prevent unbounded list growth
        self._equity_workers = [w for w in self._equity_workers if w.isRunning()]
        # One calculation at a time: the Monte Carlo is pure Python, so parallel runs fight the
        # UI thread for the GIL and make clicks laggy. Re-run with the latest state when it ends.
        if self._equity_workers:
            self._equity_pending = True
            return
        self._equity_pending = False

        opponent = self._opponent_panel.current_opponent()
        if not opponent or opponent not in self._opponent_info:
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            return

        # No equity for folded opponents
        if opponent in self._get_folded_players():
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            return

        # Ensure ranges are populated (can be missing if display hasn't refreshed yet)
        if 'Hero' not in self._current_ranges and self._hero_info:
            self._update_range_for_player('Hero')
        if opponent not in self._current_ranges and self._opponent_info.get(opponent):
            self._update_range_for_player(opponent)

        hero_range = self._current_ranges.get('Hero', {})
        villain_range = self._current_ranges.get(opponent, {})

        if not hero_range or not villain_range:
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            return

        board = self._get_current_board()
        dead_cards = self._get_hero_dead_cards()

        hero_hand = None
        hc = self._hero_info.get('hole_cards', '')
        if hc and not self._hero_panel.use_range():
            parts = [c.strip() for c in hc.split(',') if c.strip()]
            if len(parts) == 2:
                hero_hand = (parts[0], parts[1])

        villain_hand = None
        opp_info = self._opponent_info.get(opponent, {})
        vhc = opp_info.get('hole_cards', '')
        if vhc and not self._villain_use_range.get(opponent, self._opponent_panel.use_range()):
            vparts = [c.strip() for c in vhc.split(',') if c.strip()]
            if len(vparts) == 2:
                villain_hand = (vparts[0], vparts[1])

        version = self._equity_version

        class _EquityWorker(QThread):
            resultReady = Signal(float, float, float, int)

            def __init__(self, h_range, v_range, brd, dead, h_hand, v_hand, ver):
                super().__init__()
                self._h_range = h_range
                self._v_range = v_range
                self._board = brd
                self._dead = dead
                self._h_hand = h_hand
                self._v_hand = v_hand
                self._version = ver

            def run(self):
                try:
                    from poker_eval import calculate_equity
                    h, v, t = calculate_equity(
                        self._h_range, self._v_range, self._board,
                        dead_cards=self._dead, hero_hand=self._h_hand,
                        villain_hand=self._v_hand,
                        num_trials=10000,
                    )
                    self.resultReady.emit(h, v, t, self._version)
                except Exception as e:
                    print(f"Equity calc error: {e}")
                    self.resultReady.emit(0.0, 0.0, 0.0, self._version)

        worker = _EquityWorker(hero_range, villain_range, board, dead_cards,
                               hero_hand, villain_hand, version)
        worker.resultReady.connect(self._on_equity_result)
        worker.finished.connect(self._on_equity_worker_finished)
        self._equity_workers.append(worker)
        worker.start()

    def _on_equity_worker_finished(self):
        if self._equity_pending:
            self._equity_pending = False
            self._run_equity_calc()

    def _on_equity_result(self, hero_eq: float, villain_eq: float,
                          tie_pct: float, version: int):
        """Handle equity result from background worker."""
        if version != self._equity_version:
            return  # stale
        self._hero_panel.set_equity(hero_eq * 100, tie_pct * 100)
        self._opponent_panel.set_equity(villain_eq * 100, tie_pct * 100)
        # Update mini grid equity overlays
        if 'Hero' in self._mini_grids:
            self._mini_grids['Hero'].set_equity(hero_eq * 100)
        opponent = self._opponent_panel.current_opponent()
        if opponent and opponent in self._mini_grids:
            self._mini_grids[opponent].set_equity(villain_eq * 100)

    # ==================================================================
    # Load hand from database / hand navigation
    # ==================================================================

    def set_hero_player_name(self, name: str):
        """Set the player name treated as Hero when loading JSON scenarios."""
        self._hero_player_name = name.strip() if name else 'Hero'

    def set_api_key(self, key: str):
        """Set the Claude API key for AI note generation."""
        self._api_key = key.strip()

    def _open_notes_window(self, event=None):
        """Open notes in a larger standalone window on double-click."""
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextEdit, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle("Notes")
        dlg.resize(700, 500)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(12, 12, 12, 12)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self._notes_text.toPlainText())
        text.setStyleSheet("font-size: 13px; background: #f8f8f0;")
        layout.addWidget(text)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btns.rejected.connect(dlg.close)
        layout.addWidget(btns)
        dlg.exec()

    def _set_notes_visible(self, visible: bool):
        """Show or hide the notes panel and update its splitter stretch so it fills freed space."""
        # Notes is at index 2 in _right_sidebar
        if visible:
            self._notes_wrapper.show()
            self._right_sidebar.setStretchFactor(2, 1)
        else:
            self._notes_wrapper.hide()
            self._right_sidebar.setStretchFactor(2, 0)
        self._update_save_notes_btn()

    def _update_save_notes_btn(self):
        """Enable Save Notes only when notes are populated and a DB hand is loaded."""
        has_notes = bool(self._notes_text.toPlainText().strip())
        has_hand = bool(self._current_hand_id) and self._get_conn_str is not None
        self._save_notes_btn.setEnabled(has_notes and has_hand)

    def _generate_notes(self):
        """Submit current scenario JSON to Claude API to generate notes."""
        if not self._api_key:
            QMessageBox.warning(self, "No API Key",
                                "Please enter a Claude API key in the Connection tab.")
            return

        # Only generate if notes pane is currently empty
        existing = self._notes_text.toPlainText().strip()
        if existing:
            reply = QMessageBox.question(
                self, "Notes Exist",
                "Notes already exist. Overwrite with AI-generated notes?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return

        # Build scenario JSON
        board_cards = []
        for key in ('board_flop', 'board_turn', 'board_river'):
            board_cards.extend(c for c in self._card_assignments.get(key, []) if c)

        players = []
        for seat in range(1, self._player_count_spin.value() + 1):
            pdata = self._player_data.get(seat, {})
            cards = [c for c in self._card_assignments.get(f'player_{seat}', []) if c]
            players.append({
                'seat_number': seat,
                'player_name': pdata.get('name', f'Player {seat}'),
                'starting_stack': pdata.get('stack', 100),
                'hole_cards': ','.join(cards),
            })

        actions = [
            {'player_name': a.get('player_name', ''),
             'action_type': a.get('action_type', ''),
             'amount': a.get('amount', 0),
             'street': a.get('street', 'preflop')}
            for a in self._actions
        ]

        scenario_json = json.dumps({
            'hand_info': {
                'button_seat': int(self._button_combo.currentText() or '1'),
                'small_blind': self._sb_spin.value(),
                'big_blind': self._bb_spin.value(),
                'board_cards': ','.join(board_cards),
            },
            'players': players,
            'actions': actions,
        }, indent=2)

        self._ai_notes_btn.setEnabled(False)
        self._ai_notes_btn.setText("Thinking…")

        class _NotesWorker(QThread):
            resultReady = Signal(str)
            error = Signal(str)

            def __init__(self, api_key, scenario_json):
                super().__init__()
                self._api_key = api_key
                self._json = scenario_json

            def run(self):
                try:
                    import anthropic
                    client = anthropic.Anthropic(api_key=self._api_key)
                    resp = client.messages.create(
                        model="claude-sonnet-4-6",
                        max_tokens=1024,
                        messages=[{
                            "role": "user",
                            "content": (
                                "You are a poker analysis assistant. Analyse the following "
                                "hand scenario and provide concise bullet-point notes covering: "
                                "board texture, hero hand strength, pot odds, and any key "
                                "strategic observations. Keep it brief and practical.\n\n"
                                f"{self._json}"
                            )
                        }]
                    )
                    self.resultReady.emit(resp.content[0].text)
                except Exception as e:
                    self.error.emit(str(e))

        worker = _NotesWorker(self._api_key, scenario_json)

        def on_result(text):
            lines = [l.strip() for l in text.splitlines() if l.strip()]
            self._notes_text.setPlainText('\n'.join(lines))
            self._set_notes_visible(True)
            self._notes_frame.show()
            self._ai_notes_btn.setEnabled(True)
            self._ai_notes_btn.setText("AI Notes")

        def on_error(msg):
            QMessageBox.critical(self, "API Error", f"Failed to generate notes:\n{msg}")
            self._ai_notes_btn.setEnabled(True)
            self._ai_notes_btn.setText("AI Notes")

        worker.resultReady.connect(on_result)
        worker.error.connect(on_error)
        self._notes_workers = getattr(self, '_notes_workers', [])
        self._notes_workers.append(worker)
        worker.start()

    def _save_notes_to_db(self):
        """Save the current notes text to the database for the loaded hand."""
        if not self._current_hand_id or not self._get_conn_str:
            QMessageBox.warning(self, "Cannot Save",
                                "No database-backed hand is currently loaded.")
            return
        note_text = self._notes_text.toPlainText().strip()
        if not note_text:
            QMessageBox.warning(self, "Nothing to Save", "Notes are empty.")
            return
        try:
            from poker_database import HandNotesQuery
            q = HandNotesQuery(self._get_conn_str())
            q.ensure_table()
            if q.save_note(self._current_hand_id, note_text):
                self._save_notes_btn.setText("Saved ✓")
                QTimer.singleShot(2000, lambda: self._save_notes_btn.setText("Save Notes"))
            else:
                QMessageBox.critical(self, "Save Failed",
                                     "Could not save notes to the database.")
        except Exception as e:
            QMessageBox.critical(self, "Save Failed", str(e))

    def load_hand_data(self, hand_data: Dict,
                       connection_string_getter=None,
                       hand_ids: Optional[List[str]] = None,
                       hand_index: int = 0,
                       hand_detail_fetcher=None):
        """Load a hand from the database into the scenario builder.

        This populates all fields (players, cards, actions, blinds) from
        the hand_data dict, then rebuilds the display with full analysis.
        """
        import copy
        self._get_conn_str = connection_string_getter
        self._hand_ids = hand_ids or []
        self._hand_index = hand_index
        self._hand_detail_fetcher = hand_detail_fetcher
        self._hand_version += 1

        # Save snapshot for cancel-edit and reset edit state
        self._edit_snapshot = {
            'hand_data': copy.deepcopy(hand_data),
            'conn_getter': connection_string_getter,
            'hand_ids': list(hand_ids or []),
            'hand_index': hand_index,
            'fetcher': hand_detail_fetcher,
        }
        self._in_edit_mode = False
        if hasattr(self, '_edit_btn'):
            self._edit_btn.setText("Edit Scenario")

        # Hide the setup bar while viewing a DB hand
        self._setup_bar.hide()

        # Clear current state (reset awaiting flag — set again by _load_json_scenario if needed)
        self._hero_awaiting_action = None
        self._hero_awaiting_street = None
        self._villain_use_range.clear()
        self._table_widget.set_edit_card(None)
        self._table_widget.set_edit_board_card(None)
        self._card_assignments.clear()
        self._actions.clear()
        self._player_data.clear()
        self._locked_ranges.clear()
        self._range_actions.clear()
        self._current_ranges.clear()
        self._opponent_engines.clear()
        self._notes_text.clear()
        self._set_notes_visible(False)
        self._popup_restore = None      # a new hand: don't restore a card from the old one
        self._card_popup.close_popup()
        self._action_index = -1

        # Parse hand_info
        hand_info = hand_data.get('hand_info', {})
        players = hand_data.get('players', [])
        actions = hand_data.get('actions', [])

        self._current_hand_id = str(hand_info.get('hand_id', '')) or None
        self._current_hand_ts = hand_info.get('game_timestamp')
        # Store initial pot size from hand_info (used when action list doesn't cover full history)
        try:
            pot_str = str(hand_info.get('pot_size', '') or '').lstrip('$').strip()
            self._initial_pot_size = float(pot_str) if pot_str else 0.0
        except (ValueError, TypeError):
            self._initial_pot_size = 0.0

        seat_numbers = [int(p.get('seat_number', 0)) for p in players if p.get('seat_number')]
        count = max(seat_numbers) if seat_numbers else 6
        sb = float(hand_info.get('small_blind', 0.25) or 0.25)
        bb = float(hand_info.get('big_blind', 0.50) or 0.50)
        button = int(hand_info.get('button_seat', 1) or 1)

        # Set controls (block signals to avoid premature rebuilds)
        self._player_count_spin.blockSignals(True)
        self._player_count_spin.setValue(count)
        self._player_count_spin.blockSignals(False)
        self._sb_spin.setValue(sb)
        self._bb_spin.setValue(bb)

        self._button_combo.blockSignals(True)
        self._hero_combo.blockSignals(True)
        self._button_combo.clear()
        self._hero_combo.clear()
        for i in range(1, count + 1):
            self._button_combo.addItem(str(i))
            self._hero_combo.addItem(str(i))
        self._button_combo.setCurrentText(str(button))
        self._button_combo.blockSignals(False)
        self._hero_combo.blockSignals(False)

        # Set up players and hole card assignments
        hero_seat = 1
        for p in players:
            seat = int(p.get('seat_number', 0))
            name = p.get('player_name', f'Player {seat}')
            def _to_float(val, default):
                try:
                    return float(val) if val else default
                except (TypeError, ValueError):
                    return default
            stack = _to_float(p.get('starting_stack'), 100)
            net_result = _to_float(p.get('net_result'), 0)
            final_hand = p.get('final_hand', '') or ''
            self._player_data[seat] = {
                'name': name, 'stack': stack,
                'net_result': net_result, 'final_hand': final_hand,
            }

            hc = p.get('hole_cards', '') or ''
            if hc:
                cards = [c.strip() for c in hc.split(',') if c.strip()]
                if len(cards) == 2:
                    self._card_assignments[f'player_{seat}'] = cards

            if name == 'Hero':
                hero_seat = seat

        self._hero_combo.blockSignals(True)
        self._hero_combo.setCurrentText(str(hero_seat))
        self._hero_combo.blockSignals(False)

        # Board cards
        board_str = hand_info.get('board_cards', '') or ''
        if board_str:
            board = [c.strip() for c in board_str.split(',') if c.strip()]
            if len(board) >= 3:
                self._card_assignments['board_flop'] = board[:3]
            if len(board) >= 4:
                self._card_assignments['board_turn'] = board[3:4]
            if len(board) >= 5:
                self._card_assignments['board_river'] = board[4:5]

        # Actions (blinds first, then street actions — same ordering as HandDetailDialog)
        blind_acts = []
        street_acts = []
        for a in actions:
            act = {
                'player_name': a.get('player_name', ''),
                'action_type': a.get('action_type', ''),
                'amount': float(a.get('amount', 0) or 0),
                'street': a.get('street', 'preflop'),
            }
            if 'total_bet' in a:
                act['total_bet'] = float(a['total_bet'])
            if act['action_type'] in ('post_sb', 'post_bb'):
                blind_acts.append(act)
            else:
                street_acts.append(act)

        self._actions = blind_acts + street_acts
        self._action_index = len(self._actions) - 1

        # Set street combo to last street
        if self._actions:
            last_street = self._actions[-1].get('street', 'preflop')
            idx = {'preflop': 0, 'flop': 1, 'turn': 2, 'river': 3}.get(last_street, 0)
            self._street_combo.setCurrentIndex(idx)

        # Refresh combos
        self._refresh_target_combo()
        self._refresh_act_player_combo()

        # Show/hide hand navigation bar
        self._update_hand_nav()

        # Rebuild everything (table, tree, ranges, equity)
        self._rebuild_display()

        # Load showdown data for better range estimation
        if self._get_conn_str:
            self._load_showdown_data()

        # Load any previously saved AI notes for this hand from the database
        if self._current_hand_id and self._get_conn_str:
            try:
                from poker_database import HandNotesQuery
                q = HandNotesQuery(self._get_conn_str())
                q.ensure_table()
                saved_note = q.load_note(self._current_hand_id)
                if saved_note and saved_note.strip():
                    self._notes_text.setPlainText(saved_note)
                    self._notes_frame.set_collapsed(False)
                    self._notes_frame.show()
                    self._set_notes_visible(True)
            except Exception as e:
                import traceback
                print(f"[Notes load error] {e}\n{traceback.format_exc()}")

    def _update_hand_nav(self):
        """Show/hide hand navigation bar, action panel, and update button states."""
        if self._hand_ids and len(self._hand_ids) > 1:
            self._hand_nav_wrapper.show()
            total = len(self._hand_ids)
            current = self._hand_index + 1
            self._hand_nav_label.setText(f"Hand {current} of {total}")
            self._btn_first_hand.setEnabled(self._hand_index > 0)
            self._btn_prev_hand.setEnabled(self._hand_index > 0)
            self._btn_next_hand.setEnabled(self._hand_index < total - 1)
            self._btn_last_hand.setEnabled(self._hand_index < total - 1)
        else:
            self._hand_nav_wrapper.hide()

        # Action buttons and assign row only available in edit mode
        self._action_panel.setVisible(self._in_edit_mode)

    def _navigate_to_hand(self, new_index: int):
        """Load a different hand from the hand list."""
        if not self._hand_detail_fetcher or not self._hand_ids:
            return
        hand_id = self._hand_ids[new_index]
        try:
            details = self._hand_detail_fetcher(hand_id)
        except Exception:
            return
        self._hand_index = new_index
        self.load_hand_data(details, self._get_conn_str,
                            self._hand_ids, self._hand_index,
                            self._hand_detail_fetcher)

    def _first_hand(self):
        if self._hand_index > 0:
            self._navigate_to_hand(0)

    def _prev_hand(self):
        if self._hand_index > 0:
            self._navigate_to_hand(self._hand_index - 1)

    def _next_hand(self):
        if self._hand_index < len(self._hand_ids) - 1:
            self._navigate_to_hand(self._hand_index + 1)

    def _last_hand(self):
        last = len(self._hand_ids) - 1
        if self._hand_index < last:
            self._navigate_to_hand(last)

    def _new_scenario(self):
        """Clear loaded hand and return to new scenario mode."""
        self._hand_ids = []
        self._hand_index = 0
        self._hand_detail_fetcher = None
        self._get_conn_str = None
        self._current_hand_id = None
        self._current_hand_ts = None
        self._edit_snapshot = None
        self._in_edit_mode = True
        self._edit_btn.setText("Edit Scenario")
        self._update_hand_nav()
        self._reset()

    def _load_showdown_data(self):
        """Fetch opponent showdown data from DB for better range estimation."""
        conn_str = self._get_conn_str() if self._get_conn_str else None
        if not conn_str:
            return

        from poker_database import OpponentAnalysisQuery

        class _ShowdownWorker(QThread):
            resultReady = Signal(dict)

            def __init__(self, connection_string, opponent_names):
                super().__init__()
                self._conn = connection_string
                self._names = opponent_names

            def run(self):
                q = OpponentAnalysisQuery(self._conn)
                results = {}
                for name in self._names:
                    rows = q.get_opponent_showdown_hands(name)
                    canon_counts: Dict[str, int] = {}
                    for row in rows:
                        hc = row.get('hole_cards', '')
                        if hc and ',' in hc:
                            parts = hc.split(',')
                            if len(parts) == 2:
                                c = cards_to_canonical(
                                    parts[0].strip(), parts[1].strip())
                                canon_counts[c] = canon_counts.get(c, 0) + 1
                    showdown_list = [
                        {'canonical_hand': h, 'count': ct}
                        for h, ct in canon_counts.items()
                    ]
                    results[name] = showdown_list
                self.resultReady.emit(results)

        version = self._hand_version
        worker = _ShowdownWorker(conn_str, list(self._opponent_info.keys()))
        worker.resultReady.connect(
            lambda results, v=version: self._on_showdown_loaded(results, v))
        self._showdown_workers.append(worker)
        worker.start()

    def _on_showdown_loaded(self, results: Dict, version: int):
        """Replace engines with hybrid versions using real showdown data."""
        if version != self._hand_version:
            return
        for name, showdown_list in results.items():
            self._opponent_engines[name] = HybridRangeEngine(
                showdown_list if showdown_list else None)
        self._update_range_for_player('Hero')
        opponent = self._opponent_panel.current_opponent()
        if opponent:
            self._update_range_for_player(opponent)
        self._trigger_equity_calc()

    # ==================================================================
    # Reset
    # ==================================================================

    def _copy_scenario(self):
        """Detach the current hand into a standalone editable scenario.

        The highlighted action becomes a "Player ?" awaiting decision: actions
        from that point onwards are dropped and the player is set as awaiting.
        """
        saved_idx = self._action_index
        num_actions = len(self._actions)

        # Always clear stale awaiting state first
        self._hero_awaiting_action = None
        self._hero_awaiting_street = None

        # The highlighted action becomes the "?" decision point: it is excluded from
        # history and the player who would have acted becomes the awaiting player.
        awaiting_player: Optional[str] = None
        # Clamp to valid action range (saved_idx may be at the virtual awaiting step)
        effective_idx = min(saved_idx, num_actions - 1) if num_actions > 0 else -1
        if 0 <= effective_idx < num_actions:
            highlighted = self._actions[effective_idx]
            awaiting_player = highlighted.get('player_name', '') or None
            self._hero_awaiting_street = (highlighted.get('street', '') or '').lower() or None
            # Truncate to exclude the highlighted action — it becomes the "?" node
            self._actions = self._actions[:effective_idx]

        # Detach from database and enter edit mode
        self._hand_ids = []
        self._hand_index = 0
        self._hand_detail_fetcher = None
        self._get_conn_str = None
        self._in_edit_mode = True
        self._edit_btn.setText("Cancel Edit")
        self._setup_bar.show()
        self._update_hand_nav()

        # Set awaiting state before rebuild so tree includes the "?" node
        if awaiting_player:
            self._hero_awaiting_action = awaiting_player
            # Ensure the action combo reflects this player
            idx = self._act_player_combo.findText(awaiting_player)
            if idx >= 0:
                self._act_player_combo.setCurrentIndex(idx)
            # Set the street combo to the awaiting street so new actions land on the right street
            street_idx = {'preflop': 0, 'flop': 1, 'turn': 2, 'river': 3}.get(
                self._hero_awaiting_street or '', 0)
            self._street_combo.setCurrentIndex(street_idx)

        self._rebuild_display()

        # Navigate to the awaiting step (one past the last real action)
        if awaiting_player:
            self._go_to_action(len(self._actions))

    def _toggle_edit_scenario(self):
        if not self._in_edit_mode:
            # Enter edit mode: detach from DB and show setup bar
            self._in_edit_mode = True
            self._edit_btn.setText("Cancel Edit")
            self._hand_ids = []
            self._hand_index = 0
            self._hand_detail_fetcher = None
            self._get_conn_str = None
            self._setup_bar.show()
            self._update_hand_nav()
            self._rebuild_display()
        else:
            # Cancel edit: restore original hand data
            self._in_edit_mode = False
            self._edit_btn.setText("Edit Scenario")
            if self._edit_snapshot:
                snap = self._edit_snapshot
                self.load_hand_data(
                    snap['hand_data'],
                    snap['conn_getter'],
                    snap['hand_ids'],
                    snap['hand_index'],
                    snap['fetcher'],
                )

    def _go_to_hands(self):
        """Switch to the Hand Browser tab (index 0 in the QStackedWidget)."""
        from PySide6.QtWidgets import QStackedWidget
        parent = self.parent()
        while parent:
            if isinstance(parent, QStackedWidget):
                parent.setCurrentIndex(0)
                return
            parent = parent.parent()

    def _reset(self):
        self._table_widget.set_edit_card(None)
        self._table_widget.set_edit_board_card(None)
        self._card_assignments.clear()
        self._actions.clear()
        self._player_data.clear()
        self._action_index = -1
        self._locked_ranges.clear()
        self._range_actions.clear()
        self._current_ranges.clear()
        self._hero_info = {}
        self._opponent_info = {}
        self._opponent_engines = {}
        self._notes_text.clear()
        self._set_notes_visible(False)
        self._popup_restore = None      # a new hand: don't restore a card from the old one
        self._card_popup.close_popup()
        self._player_count_spin.setValue(6)
        self._sb_spin.setValue(0.25)
        self._bb_spin.setValue(0.50)
        self._button_combo.setCurrentIndex(0)
        self._hero_combo.setCurrentIndex(0)
        self._street_combo.setCurrentIndex(0)
        self._hero_panel.clear_range()
        self._opponent_panel.clear_range()
        # Remove all opponent mini grids and reset to Hero
        for name in list(self._mini_grids.keys()):
            if name != 'Hero':
                self._remove_mini_grid(name)
        self._select_active_range_player('Hero')
        self._on_player_count_changed()

