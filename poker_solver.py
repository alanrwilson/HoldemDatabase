#!/usr/bin/env python3
"""
Solver tree — standalone or embedded.

Classes:
  _SolverAction      — an action (fold/call/bet/raise/check) at a node
  _SolverNode        — a player decision point
  _build_solver_tree — build a linear node list from a hand action list
  _TreeCanvas        — QPainter canvas rendering the tree per street
  SolverTreeDialog   — QDialog wrapping the canvas + range editor

Run standalone:
  python poker_solver.py
"""

from PySide6.QtWidgets import (
    QWidget, QDialog, QScrollArea, QLabel, QPushButton,
    QHBoxLayout, QVBoxLayout, QDoubleSpinBox, QApplication,
    QSplitter, QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QStyledItemDelegate, QStyle,
    QTreeWidget, QTreeWidgetItem, QLineEdit, QSlider,
)
from PySide6.QtCore import Qt, Signal, QRectF, QPointF, QMimeData, QByteArray, QEvent, QPoint
from PySide6.QtGui import QPainter, QPen, QFont, QColor, QDrag, QFontMetrics

from typing import Dict, List, Optional, Set, Tuple

from poker_ranges import HAND_GRID, HAND_GRID_INDEX


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _range_dict_to_grid(rng: Dict[str, float]) -> List[List[float]]:
    """Convert {canonical_hand: weight} → 13×13 grid for RangeGridWidget."""
    grid = [[0.0] * 13 for _ in range(13)]
    for hand, w in rng.items():
        pos = HAND_GRID_INDEX.get(hand)
        if pos:
            grid[pos[0]][pos[1]] = float(w)
    return grid


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

class _SolverAction:
    """A possible action at a solver tree node."""
    def __init__(self, action_type: str, amount: float = 0.0,
                 is_actual: bool = False, all_in: bool = False):
        self.action_type = action_type   # fold|call|check|bet|raise
        self.amount      = amount
        self.is_actual   = is_actual
        self.all_in      = all_in
        self.frequency   = 1.0 if is_actual else 0.0
        # Hands assigned to this action (grid format, set by user).
        # Empty dict = "all hands that enter this node".
        self.range_weights: Dict[str, float] = {}
        self.child: Optional['_SolverNode'] = None
        self.parent_node: Optional['_SolverNode'] = None  # back-ref

    def label(self) -> str:
        _type_labels = {'post_sb': 'Post OP', 'post_bb': 'Post IP'}
        s = _type_labels.get(self.action_type, self.action_type.capitalize())
        if self.amount > 0:
            s += f'  ${self.amount:.2f}'
        if self.all_in:
            s += '  (All-in)'
        return s


class _SolverNode:
    """A player decision point in the solver game tree."""
    _seq = 0

    def __init__(self, player: str, player_idx: int,
                 street: str, pot: float, board: List[str]):
        _SolverNode._seq += 1
        self.node_id    = _SolverNode._seq
        self.player     = player
        self.player_idx = player_idx   # 1=hero, 2=villain
        self.position   = ''           # position abbreviation e.g. 'BTN', 'BB'
        self.street     = street
        self.pot        = pot
        self.board      = list(board)
        self.actions: List[_SolverAction] = []
        self.parent_action: Optional[_SolverAction] = None  # back-ref

    def actual_action(self) -> Optional[_SolverAction]:
        return next((a for a in self.actions if a.is_actual), None)

    def is_hero(self) -> bool:
        return self.player_idx == 1


def _build_solver_tree(
    actions: List[Dict],
    hero_name: str,
    initial_stacks: Dict[str, float] = None,
    positions: Dict[str, str] = None,
) -> List[_SolverNode]:
    """Build a linear node list from the hand's action sequence."""
    _SolverNode._seq = 0
    nodes: List[_SolverNode] = []
    pot = 0.0
    stacks: Dict[str, float] = dict(initial_stacks or {})
    positions = positions or {}

    # Count blind posts into pot and deduct from stacks
    for a in actions:
        at = a.get('action_type', '').lower()
        if at in ('post_sb', 'post_bb'):
            amount = float(a.get('amount', 0) or 0)
            pot += amount
            player = a.get('player_name', '')
            if player in stacks:
                stacks[player] = max(0.0, stacks[player] - amount)

    for a in actions:
        at     = a.get('action_type', '').lower()
        player = a.get('player_name', '')
        amount = float(a.get('amount', 0) or 0)
        street = a.get('street', 'preflop').lower()
        if at in ('post_sb', 'post_bb'):
            continue

        # Preflop folds are trivial — skip them to keep the tree clean
        if at == 'fold' and street == 'preflop':
            continue

        pidx = 1 if player.lower() == hero_name.lower() else 2
        node = _SolverNode(player, pidx, street, pot, [])
        node.position = positions.get(player, '')

        # Detect all-in: player commits all remaining chips
        stack_before = stacks.get(player, 0.0)
        all_in = (at in ('bet', 'raise', 'call') and amount > 0
                  and stack_before > 0
                  and round(stack_before - amount, 6) <= 0)

        actual = _SolverAction(at, amount, is_actual=True, all_in=all_in)
        actual.parent_node = node
        node.actions.append(actual)

        # Update stack
        if player in stacks and at not in ('fold', 'check'):
            stacks[player] = max(0.0, stacks[player] - amount)

        # Add default alternatives (0% frequency)
        alts: List[_SolverAction] = []
        if at == 'bet':
            alts = [_SolverAction('check')]           # first aggressor — could have checked
        elif at == 'raise':
            alts = [_SolverAction('call'), _SolverAction('fold')]  # facing a bet
        elif at == 'call':
            alts = [_SolverAction('fold'), _SolverAction('raise')]
        elif at == 'check':
            alts = [_SolverAction('bet')]
        elif at == 'fold':
            alts = [_SolverAction('call'), _SolverAction('raise')]
        for alt in alts:
            alt.parent_node = node
        node.actions += alts

        # Link previous actual action → this node
        if nodes:
            prev = nodes[-1].actual_action()
            if prev:
                prev.child = node
                node.parent_action = prev

        nodes.append(node)
        pot += amount

    # Normalize: if a call/fold directly follows a bet/raise but is tagged
    # to the next street (parser quirk), move it back to the same street.
    for i in range(1, len(nodes)):
        pa = nodes[i - 1].actual_action()
        ca = nodes[i].actual_action()
        if (pa and ca
                and pa.action_type in ('bet', 'raise')
                and ca.action_type in ('call', 'fold')
                and nodes[i].street != nodes[i - 1].street):
            nodes[i].street = nodes[i - 1].street

    return nodes


def _insert_response_nodes(
    nodes: List[_SolverNode],
    hero_name: str,
    positions: Dict[str, str],
) -> List[_SolverNode]:
    """Insert a synthetic call/fold/raise node after any unanswered bet/raise."""
    result: List[_SolverNode] = []
    for i, node in enumerate(nodes):
        result.append(node)
        actual = node.actual_action()
        if not actual or actual.action_type not in ('bet', 'raise'):
            continue

        next_node = nodes[i + 1] if i + 1 < len(nodes) else None
        # Response already present in same street — nothing to add
        if next_node is not None and next_node.street == node.street:
            continue

        # Determine who responds:
        # If a next street exists, use whoever acts first there (they called).
        # Otherwise fall back to hero vs non-hero heuristic.
        if next_node is not None:
            caller = next_node.player
        else:
            caller = hero_name if node.player.lower() != hero_name.lower() \
                     else (next((p for p in positions if p.lower() != hero_name.lower()), 'Villain'))

        pidx  = 1 if caller.lower() == hero_name.lower() else 2
        synth = _SolverNode(caller, pidx, node.street, node.pot + actual.amount, [])
        synth.position = positions.get(caller, '')

        # Always mark call as actual — it either happened (next street exists)
        # or is the expected response to an unanswered bet (pending decision).
        synth_call = _SolverAction('call', actual.amount, is_actual=True)
        synth_call.parent_node = synth
        synth.actions.append(synth_call)
        for alt in (_SolverAction('fold'), _SolverAction('raise')):
            alt.parent_node = synth
            synth.actions.append(alt)

        # Fix parent-child chain
        actual.child     = synth
        synth.parent_action = actual
        if next_node is not None:
            synth_call.child       = next_node
            next_node.parent_action = synth_call

        result.append(synth)

    return result


# ---------------------------------------------------------------------------
# Canvas
# ---------------------------------------------------------------------------

class _TreeCanvas(QWidget):
    """QPainter solver tree canvas — single horizontal spine, streets separated by dividers."""

    NODE_D       = 28     # node circle diameter
    EDGE_W       = 112    # action bar width
    ROW_H        = 22     # action bar height
    H_GAP        = 6      # gap between node edge and action bar
    V_GAP        = 2      # gap between stacked alternative bars
    MARGIN       = 10     # left/right margin
    BAND_PAD     = 10     # top/bottom padding
    DIV_W        = 36     # street divider width

    STREET_ORDER = ['preflop', 'flop', 'turn', 'river']

    C_BG         = QColor(20,  20,  20)
    C_HERO       = QColor(25,  75, 200)
    C_OPP        = QColor(55,  55,  55)
    C_ACTUAL     = QColor(35, 130,  65)
    C_ALT        = QColor(65,  65,  65)
    C_FREQ       = QColor(90, 210, 130)
    C_SEL        = QColor(255, 200,   0)
    C_SPINE      = QColor(90,  90,  90)
    C_HDR_TXT    = QColor(200, 200, 200)

    nodeClicked          = Signal(object)          # _SolverNode
    actionClicked        = Signal(object, object)  # _SolverNode, _SolverAction
    actionDoubleClicked  = Signal(object, object)  # _SolverNode, _SolverAction

    def __init__(self, nodes: List[_SolverNode], board: List[str] = None, parent=None):
        super().__init__(parent)
        self._nodes = nodes
        self._board = board or []
        self._sel_node:   Optional[_SolverNode]   = None
        self._sel_action: Optional[_SolverAction] = None
        self._hit_nodes:   List[Tuple[QRectF, _SolverNode]] = []
        self._hit_actions: List[Tuple[QRectF, _SolverNode, _SolverAction]] = []
        self._bands: List[Dict] = []   # computed per street
        self._recompute_size()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    def set_nodes(self, nodes: List[_SolverNode], board: List[str] = None):
        self._nodes = nodes
        if board is not None:
            self._board = board
        self._sel_node = None
        self._sel_action = None
        self._recompute_size()
        self.update()

    # ── geometry ──────────────────────────────────────────────────────────

    def _group_by_street(self) -> List[tuple]:
        """Return [(street, [nodes...]), ...] preserving STREET_ORDER."""
        from collections import OrderedDict
        groups: OrderedDict = OrderedDict()
        for s in self.STREET_ORDER:
            groups[s] = []
        for node in self._nodes:
            s = node.street.lower()
            if s not in groups:
                groups[s] = []
            groups[s].append(node)
        return [(s, ns) for s, ns in groups.items() if ns]

    def _node_row_h(self, node: _SolverNode) -> float:
        """Height consumed by one node row: circle + any alt bars below it."""
        n_alts = sum(1 for a in node.actions if not a.is_actual)
        return self.NODE_D + n_alts * (self.ROW_H + self.V_GAP)

    def _street_stack_h(self, nodes: List[_SolverNode]) -> float:
        """Total height of all nodes stacked vertically for a street."""
        if not nodes:
            return self.NODE_D
        return sum(self._node_row_h(n) for n in nodes) + (len(nodes) - 1) * self.V_GAP

    def _recompute_size(self):
        groups = self._group_by_street()
        # Each street occupies exactly one column: circle + gap + action bar
        col_w = self.NODE_D + self.H_GAP + self.EDGE_W

        self._spine_y = self.BAND_PAD + self.NODE_D // 2   # first-node centre-y

        max_stack_h = max(
            (self._street_stack_h(ns) for _, ns in groups),
            default=self.NODE_D
        ) if groups else self.NODE_D

        total_h = max(self.BAND_PAD + max_stack_h + self.BAND_PAD, 80)

        self._bands = []
        x = self.MARGIN
        for i, (street, nodes) in enumerate(groups):
            div_x = None
            if i > 0:
                div_x = x
                x += self.DIV_W
            nodes_x = x
            self._bands.append({
                'street':  street,
                'nodes':   nodes,
                'div_x':   div_x,
                'nodes_x': nodes_x,
            })
            x += col_w

        self._content_w = max(x + self.MARGIN, 300)
        self._total_h   = total_h
        self.setMinimumSize(int(self._content_w), int(total_h))

    # ── paint ─────────────────────────────────────────────────────────────

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self.C_BG)
        self._hit_nodes.clear()
        self._hit_actions.clear()

        # Horizontal spine — connects the first node of each band at spine_y
        if len(self._bands) >= 2:
            x0 = self._bands[0]['nodes_x'] + self.NODE_D / 2
            x1 = self._bands[-1]['nodes_x'] + self.NODE_D / 2
            p.setPen(QPen(self.C_SPINE, 1.5))
            p.drawLine(QPointF(x0, self._spine_y), QPointF(x1, self._spine_y))

        for band in self._bands:
            self._draw_band(p, band)
        p.end()

    def _draw_band(self, p: QPainter, band: Dict):
        nodes   = band['nodes']
        nodes_x = band['nodes_x']
        div_x   = band['div_x']
        street  = band['street']
        spine_y = self._spine_y

        if div_x is not None:
            self._draw_street_divider(p, div_x, spine_y, street)

        # All nodes share the same x — stacked vertically
        nx = nodes_x + self.NODE_D / 2         # circle centre-x
        ax = nodes_x + self.NODE_D + self.H_GAP  # action bar left edge

        cy = spine_y   # centre-y of current node row
        for node in nodes:
            act_y = cy - self.ROW_H / 2
            alt_y = cy + self.NODE_D / 2 + self.V_GAP
            for action in node.actions:
                if action.is_actual:
                    self._draw_action_bar(p, ax, act_y, node, action)
                else:
                    self._draw_action_bar(p, ax, alt_y, node, action)
                    alt_y += self.ROW_H + self.V_GAP
            self._draw_node(p, nx, cy, node)

            # Advance cy: past this circle + any alt bars + gap to next circle top
            n_alts = sum(1 for a in node.actions if not a.is_actual)
            cy += self.NODE_D + n_alts * (self.ROW_H + self.V_GAP) + self.V_GAP

    def _draw_street_divider(self, p: QPainter, x: float, spine_y: float, street: str):
        """Draw a thin vertical divider with street letter and new card chip(s)."""
        cx = x + self.DIV_W / 2
        total_h = self._total_h

        # Faint vertical line
        p.setPen(QPen(QColor(60, 60, 60), 1))
        p.drawLine(QPointF(cx, 4), QPointF(cx, total_h - 4))

        # Street letter at top of divider
        letter = {'flop': 'F', 'turn': 'T', 'river': 'R'}.get(street, street[0].upper())
        p.setPen(self.C_HDR_TXT)
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        ltr_rect = QRectF(x, 4, self.DIV_W, 14)
        p.drawText(ltr_rect, Qt.AlignmentFlag.AlignCenter, letter)

        # New card chip(s) below the letter
        cards: List[str] = []
        if street == 'flop':
            cards = self._board[:3]
        elif street == 'turn' and len(self._board) >= 4:
            cards = [self._board[3]]
        elif street == 'river' and len(self._board) >= 5:
            cards = [self._board[4]]

        cy = 20
        for card in cards:
            self._draw_card_chip(p, cx, cy, card)
            cy += 18

    def _draw_card_chip(self, p: QPainter, cx: float, y: float, card: str):
        """Draw a small colored card chip (rank+suit symbol)."""
        SUIT_COLORS = {
            'h': QColor(190,  45,  45),
            'd': QColor( 50, 110, 200),
            'c': QColor( 40, 155,  75),
            's': QColor(180, 180, 180),
        }
        SUIT_SYM = {'h': '♥', 'd': '♦', 'c': '♣', 's': '♠'}
        suit  = card[-1].lower() if card else ''
        rank  = card[:-1] if len(card) > 1 else card
        color = SUIT_COLORS.get(suit, QColor(120, 120, 120))
        cw, ch = 26, 14
        rect = QRectF(cx - cw / 2, y, cw, ch)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(rect, 3, 3)
        p.setPen(QColor(255, 255, 255))
        p.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, rank + SUIT_SYM.get(suit, ''))

    def _draw_node(self, p: QPainter, cx: float, cy: float, node: _SolverNode):
        r = self.NODE_D / 2
        rect = QRectF(cx - r, cy - r, self.NODE_D, self.NODE_D)
        # Shadow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 100))
        p.drawEllipse(rect.adjusted(2, 3, 2, 3))
        # Fill
        fill = self.C_HERO if node.is_hero() else self.C_OPP
        p.setBrush(fill)
        border_pen = QPen(self.C_SEL, 2.5) if self._sel_node is node \
                     else QPen(QColor(160, 160, 160), 1)
        p.setPen(border_pen)
        p.drawEllipse(rect)
        # Position label (e.g. BTN, IP, OP) or hero/villain number fallback
        label = node.position if node.position else str(node.player_idx)
        font_size = 7 if node.position else 11
        p.setPen(QColor(255, 255, 255))
        p.setFont(QFont("Segoe UI", font_size, QFont.Weight.Bold))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        self._hit_nodes.append((rect, node))

    def _draw_action_bar(self, p: QPainter, x: float, y: float,
                         node: _SolverNode, action: _SolverAction):
        w, h = self.EDGE_W, self.ROW_H
        rect = QRectF(x, y, w, h)
        selected = (self._sel_action is action)
        # Background
        bg = self.C_ACTUAL if action.is_actual else self.C_ALT
        if selected:
            bg = bg.lighter(160)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(rect, 4, 4)
        # Frequency fill bar
        fw = w * max(0.0, min(1.0, action.frequency))
        if fw > 1:
            p.setBrush(self.C_FREQ if action.is_actual else QColor(100, 100, 200))
            p.drawRoundedRect(QRectF(x, y + h * 0.70, fw, h * 0.20), 2, 2)
        # Selection border
        if selected:
            p.setPen(QPen(self.C_SEL, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect, 4, 4)
        # Label
        p.setPen(QColor(240, 240, 240))
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        p.drawText(QRectF(x + 5, y + 1, w * 0.60, h - 2),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   action.label())
        # Frequency %
        p.setFont(QFont("Segoe UI", 7))
        p.drawText(QRectF(x + 4, y + 1, w - 6, h - 2),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                   f"{action.frequency * 100:.1f}%")
        self._hit_actions.append((rect, node, action))

    def mousePressEvent(self, event):
        pos = event.position()
        for rect, node, action in reversed(self._hit_actions):
            if rect.contains(pos.x(), pos.y()):
                self._sel_node   = node
                self._sel_action = action
                self.update()
                self.actionClicked.emit(node, action)
                return
        for rect, node in reversed(self._hit_nodes):
            if rect.contains(pos.x(), pos.y()):
                self._sel_node   = node
                self._sel_action = None
                self.update()
                self.nodeClicked.emit(node)
                return

    def mouseDoubleClickEvent(self, event):
        """Double-click an action bar to mark it as the actual (concluded) action."""
        pos = event.position()
        for rect, node, action in reversed(self._hit_actions):
            if rect.contains(pos.x(), pos.y()):
                # Transfer is_actual flag to the double-clicked action
                for a in node.actions:
                    a.is_actual = False
                action.is_actual = True
                # Give it 100% frequency if it had none
                if action.frequency == 0.0:
                    action.frequency = 1.0
                self._sel_node   = node
                self._sel_action = action
                self.update()
                self.actionClicked.emit(node, action)
                self.actionDoubleClicked.emit(node, action)
                return


# ---------------------------------------------------------------------------
# Combo panel
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Drag-and-drop combo tables
# ---------------------------------------------------------------------------

_COMBO_MIME = "application/x-combo-pair"

_TREE_STYLE = (
    "QTreeWidget { background:#1e1e1e; alternate-background-color:#222222;"
    "  color:#ccc; font-size:8pt; border:none; }"
    "QTreeWidget::item { padding:1px 2px; min-height:18px; }"
    "QTreeWidget::item:selected { background:#1e4080; }"
    "QTreeWidget::branch { background:#1e1e1e; }"
    "QHeaderView::section { background:#252525; color:#aaa; padding:2px 4px;"
    "  border:1px solid #333; font-size:8pt; }"
)

_DRAW_SHORT = {
    'flush_draw': 'FD', 'oesd': 'OESD', 'gutshot': 'GS',
    'backdoor_fd': 'BFD', 'overcards': 'OC',
    'bdfd': 'BFD', 'bdsd': 'BDSD',
}


class _CardPairDelegate(QStyledItemDelegate):
    """Paints coloured rank+suit glyphs for a 'c1,c2' pair stored in UserRole.
    Falls back to default text rendering for group header items.
    """
    _SC = {'h': QColor('#dd4444'), 'd': QColor('#5599ee'),
           'c': QColor('#44bb66'), 's': QColor('#bbbbbb')}
    _SS = {'h': '♥', 'd': '♦', 'c': '♣', 's': '♠'}

    def paint(self, painter, option, index):
        pair = index.data(Qt.ItemDataRole.UserRole)
        if pair and ',' in pair:
            painter.save()
            if option.state & QStyle.StateFlag.State_Selected:
                painter.fillRect(option.rect, option.palette.highlight())
            c1, c2 = pair.split(',', 1)
            fm = QFontMetrics(option.font)
            painter.setFont(option.font)
            x = option.rect.left() + 4
            r = option.rect
            for card in (c1, c2):
                if not card:
                    continue
                rank, suit = card[:-1], card[-1].lower()
                txt = f"{rank}{self._SS.get(suit, suit)} "
                painter.setPen(self._SC.get(suit, QColor('#ccc')))
                painter.drawText(x, r.top(), fm.horizontalAdvance(txt), r.height(),
                                 Qt.AlignmentFlag.AlignVCenter, txt)
                x += fm.horizontalAdvance(txt)
            painter.restore()
        else:
            # Group header — use default rendering so the text shows
            super().paint(painter, option, index)


_SORT_ROLE = Qt.ItemDataRole.UserRole + 10

_MADE_STRENGTH: List[str] = [
    'royal_flush', 'straight_flush', 'quads', 'full_house',
    'flush', 'straight', 'set', 'trips', 'two_pair',
    'overpair', 'top_pair', 'mid_pair', 'bottom_pair',
    'underpair', 'pair', 'ace_high', 'high_card', 'air', 'no_board', '',
]

def _made_rank(s: str) -> int:
    try:
        return _MADE_STRENGTH.index(s)
    except ValueError:
        return len(_MADE_STRENGTH)


class _SortableItem(QTreeWidgetItem):
    """QTreeWidgetItem that sorts by numeric key stored in _SORT_ROLE."""
    def __lt__(self, other: 'QTreeWidgetItem') -> bool:
        tw = self.treeWidget()
        col = tw.sortColumn() if tw else 0
        my_key   = self.data(col, _SORT_ROLE)
        oth_key  = other.data(col, _SORT_ROLE)
        if my_key is not None and oth_key is not None:
            return my_key < oth_key
        return super().__lt__(other)


class _ComboTree(QTreeWidget):
    """Shared base for the source and sink combo trees.

    Top-level items are hand-type group headers (collapsed by default).
    Children are individual card-pair combos.
    """

    HAND_LABELS: Dict[str, str] = {
        'straight_flush': 'Straight flush', 'quads': 'Four of a kind',
        'full_house': 'Full house',    'flush':       'Flush',
        'straight':   'Straight',      'trips':       'Three of a kind',
        'two_pair':   'Two pair',      'top_pair':    'Top pair',
        'mid_pair':   'Mid pair',      'bottom_pair': 'Bottom pair',
        'overpair':   'Overpair',      'underpair':   'Underpair',
        'air':        'High card',     'no_board':    '—',
    }
    _COLS   = ['Cards', 'Wt', 'Prob%', 'Made', 'Draw']
    _COL_W  = [96, 42, 56, 110, 0]   # 0 = stretch

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(len(self._COLS))
        self.setHeaderLabels(self._COLS)
        hdr = self.header()
        for ci, w in enumerate(self._COL_W):
            if w == 0:
                hdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Stretch)
            else:
                hdr.setSectionResizeMode(ci, QHeaderView.ResizeMode.Fixed)
                self.setColumnWidth(ci, w)
        self.setRootIsDecorated(True)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setStyleSheet(_TREE_STYLE)
        self.setItemDelegateForColumn(0, _CardPairDelegate(self))
        self.setSortingEnabled(True)
        self.header().setSectionsClickable(True)
        self.header().setSortIndicatorShown(True)

    # ── helpers ───────────────────────────────────────────────────────────

    def _hand_label(self, made: str) -> str:
        return self.HAND_LABELS.get(made, made.replace('_', ' ').title())

    @staticmethod
    def _draw_str(draws: List[str]) -> str:
        if not draws:
            return '—'
        return '+'.join(_DRAW_SHORT.get(d, d) for d in draws)

    def _make_group(self, hand: str, combos: List[Dict]) -> QTreeWidgetItem:
        total_w = sum(c['w'] for c in combos)
        total_p = sum(c['prob'] for c in combos)
        made_set  = {c['made'] for c in combos}
        made_txt = self._hand_label(list(made_set)[0]) if len(made_set) == 1 else '—'
        # Union of all draw types across combos in this group
        all_draws: list = []
        seen_draws: set = set()
        for c in combos:
            for d in c['draws']:
                if d not in seen_draws:
                    seen_draws.add(d)
                    all_draws.append(d)
        draw_txt = self._draw_str(all_draws) if all_draws else '—'
        label = hand if len(combos) == 1 else f"{hand} ({len(combos)})"
        it = _SortableItem([label, f"{total_w:.1f}", f"{total_p:.1f}%", made_txt, draw_txt])
        f = QFont(); f.setBold(True); f.setPointSize(8)
        it.setFont(0, f)
        for col in range(len(self._COLS)):
            it.setForeground(col, QColor('#9ab'))
        # Sort keys
        from poker_ranges import PREFLOP_HAND_RANK as _PHR
        hand_idx = _PHR.index(hand) if hand in _PHR else len(_PHR)
        it.setData(0, _SORT_ROLE, hand_idx)
        it.setData(1, _SORT_ROLE, total_w)
        it.setData(2, _SORT_ROLE, total_p)
        best_made = min((c['made'] for c in combos), key=_made_rank, default='')
        it.setData(3, _SORT_ROLE, _made_rank(best_made))
        it.setData(4, _SORT_ROLE, draw_txt)
        return it

    def _make_leaf(self, combo: Dict) -> _SortableItem:
        it = _SortableItem(['', f"{combo['w']:.2f}",
                             f"{combo['prob']:.1f}%",
                             self._hand_label(combo['made']),
                             self._draw_str(combo['draws'])])
        it.setData(0, Qt.ItemDataRole.UserRole, f"{combo['c1']},{combo['c2']}")
        it.setData(0, _SORT_ROLE, 0)   # leaves sort within their group
        it.setData(1, _SORT_ROLE, combo['w'])
        it.setData(2, _SORT_ROLE, combo['prob'])
        it.setData(3, _SORT_ROLE, _made_rank(combo['made']))
        it.setData(4, _SORT_ROLE, self._draw_str(combo['draws']))
        return it

    def populate(self, combos: List[Dict]):
        self.setSortingEnabled(False)
        self.clear()
        # Group by canonical hand name (AA, KK, AKs, AKo …)
        groups: Dict[str, List[Dict]] = {}
        order: List[str] = []
        for c in combos:
            hand = c['hand']
            if hand not in groups:
                groups[hand] = []
                order.append(hand)
            groups[hand].append(c)
        for hand in order:
            gcs = groups[hand]
            grp = self._make_group(hand, gcs)
            self.addTopLevelItem(grp)
            for c in gcs:
                grp.addChild(self._make_leaf(c))
            # Auto-expand single-combo hands (e.g. already fully specific)
            grp.setExpanded(len(gcs) == 1)
        # Default sort: Made hand strength (ascending = best hand first)
        self.setSortingEnabled(True)
        self.sortByColumn(3, Qt.SortOrder.AscendingOrder)

    @staticmethod
    def _pairs_from_items(items) -> List[str]:
        """Extract unique 'c1|c2' strings from a list of QTreeWidgetItems."""
        seen: set = set()
        pairs: List[str] = []
        for item in items:
            if item.parent() is None:
                # Group header — collect all children
                for i in range(item.childCount()):
                    child = item.child(i)
                    pair = child.data(0, Qt.ItemDataRole.UserRole)
                    if pair and ',' in pair and pair not in seen:
                        seen.add(pair)
                        c1, c2 = pair.split(',', 1)
                        pairs.append(f"{c1}|{c2}")
            else:
                pair = item.data(0, Qt.ItemDataRole.UserRole)
                if pair and ',' in pair and pair not in seen:
                    seen.add(pair)
                    c1, c2 = pair.split(',', 1)
                    pairs.append(f"{c1}|{c2}")
        return pairs


class _SourceComboTree(_ComboTree):
    """Left pane — draggable source; also accepts drops back from the sink."""

    pair_removed = Signal(str, str)   # emitted when a combo is dropped back here

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)

    def startDrag(self, supported_actions):
        pairs = self._pairs_from_items(self.selectedItems())
        if not pairs:
            return
        mime = QMimeData()
        mime.setData(_COMBO_MIME, QByteArray('\n'.join(pairs).encode()))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            raw = bytes(e.mimeData().data(_COMBO_MIME)).decode()
            for line in raw.strip().split('\n'):
                parts = line.split('|')
                if len(parts) == 2:
                    self.pair_removed.emit(parts[0], parts[1])
            e.acceptProposedAction()
        else:
            e.ignore()


class _SinkComboTree(_ComboTree):
    """Right pane — accepts drops; also draggable back to source."""

    pair_dropped = Signal(str, str)
    pair_removed = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        # expandsOnDoubleClick is True by default — Qt handles expand/collapse natively

    def startDrag(self, supported_actions):
        pairs = self._pairs_from_items(self.selectedItems())
        if not pairs:
            return
        mime = QMimeData()
        mime.setData(_COMBO_MIME, QByteArray('\n'.join(pairs).encode()))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        if e.mimeData().hasFormat(_COMBO_MIME):
            raw = bytes(e.mimeData().data(_COMBO_MIME)).decode()
            for line in raw.strip().split('\n'):
                parts = line.split('|')
                if len(parts) == 2:
                    self.pair_dropped.emit(parts[0], parts[1])
            e.acceptProposedAction()
        else:
            e.ignore()


# ---------------------------------------------------------------------------
# Combo panel
# ---------------------------------------------------------------------------

class _ComboPanelWidget(QWidget):
    """Shows 2-card combos for the selected node's range.

    Left pane — all available combos (drag rows to the right pane).
    Right pane — selected combos (drop zone; double-click to remove).
    Selections are keyed by card pair so they survive node/street switches.
    """

    selectionChanged = Signal()   # emitted whenever the Selected set changes

    _STREET_ORDER = ['preflop', 'flop', 'turn', 'river']

    def __init__(self, parent=None):
        super().__init__(parent)
        self._combos: List[Dict] = []
        # Per-(player, street): the set of combos "kept" at that street.
        # First visit inherits from the previous street's kept set.
        # The left pane is dynamically restricted to the previous street's kept set,
        # so you can only select from what was carried forward.
        self._kept: Dict[Tuple[str, str, str], Set[Tuple[str, str]]] = {}
        # Effective reachable pool per (player, street) — the combos that actually
        # made it to this street (either from explicit prior selections or cascaded).
        self._reachable: Dict[Tuple[str, str], Set[Tuple[str, str]]] = {}
        self._current_player: str = ''
        self._current_street: str = 'preflop'
        self._current_action: str = ''
        self._prior_action: str = ''    # player's most-recent ancestor action type
        self._prior_street: str = ''    # street on which that action occurred
        # Ordered display list for the sink table (rebuilt in _populate_selected)
        self._sel_display: List[Dict] = []
        self._setup_ui()

    # ── UI ────────────────────────────────────────────────────────────────

    def _setup_ui(self):
        self.setStyleSheet("background:#1a1a1a; color:#ccc;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 4)
        lay.setSpacing(2)

        # Toolbar
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        self._lbl_count = QLabel("Click a node to see combos")
        self._lbl_count.setStyleSheet("color:#888; font-size:8pt;")
        bar.addWidget(self._lbl_count)
        bar.addStretch()
        btn_clear = QPushButton("Clear selection")
        btn_clear.setStyleSheet(
            "QPushButton { background:#2a2a2a; color:#aaa; border:1px solid #444;"
            " border-radius:3px; padding:2px 8px; font-size:8pt; }"
            "QPushButton:hover { background:#3a3a3a; }")
        btn_clear.clicked.connect(self._clear_selection)
        bar.addWidget(btn_clear)
        lay.addLayout(bar)

        # Three-column layout: left tree | buttons | right tree
        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(2)

        # Left pane
        left_w = QWidget()
        left_lay = QVBoxLayout(left_w)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(2)
        lbl_all = QLabel("Available combos — drag to select →")
        lbl_all.setStyleSheet("color:#666; font-size:7pt; padding:1px 2px;")
        left_lay.addWidget(lbl_all)
        self._all_tree = _SourceComboTree()
        self._all_tree.pair_removed.connect(self._on_pair_removed)
        left_lay.addWidget(self._all_tree)

        _btn_ss = (
            "QPushButton { background:#2a3a2a; color:#8c8; border:1px solid #484;"
            " border-radius:3px; padding:4px 6px; font-size:8pt; }"
            "QPushButton:hover { background:#3a4a3a; }"
            "QPushButton:pressed { background:#1a2a1a; }"
        )

        # Middle button column
        mid_w = QWidget()
        mid_w.setFixedWidth(44)
        mid_lay = QVBoxLayout(mid_w)
        mid_lay.setContentsMargins(2, 0, 2, 0)
        mid_lay.setSpacing(3)
        mid_lay.addStretch()
        for label, tip, slot in [
            ('>>', "Move all available → Selected",    self._move_all),
            ('>',  "Move highlighted → Selected",      self._move_highlighted),
            ('<',  "Move highlighted ← Selected",      self._remove_highlighted),
            ('<<', "Move all ← Selected (clear)",      self._clear_selection),
        ]:
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setStyleSheet(_btn_ss)
            b.clicked.connect(slot)
            b.setFixedWidth(38)
            mid_lay.addWidget(b)
        mid_lay.addStretch()

        # Right pane
        right_w = QWidget()
        right_lay = QVBoxLayout(right_w)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(2)
        self._lbl_sel = QLabel("Selected (0)")
        self._lbl_sel.setStyleSheet("color:#666; font-size:7pt; padding:1px 2px;")
        right_lay.addWidget(self._lbl_sel)
        self._sel_tree = _SinkComboTree()
        self._sel_tree.pair_dropped.connect(self._on_pair_dropped)
        self._sel_tree.pair_removed.connect(self._on_pair_removed)
        right_lay.addWidget(self._sel_tree)

        cols.addWidget(left_w, stretch=1)
        cols.addWidget(mid_w)
        cols.addWidget(right_w, stretch=1)
        lay.addLayout(cols)

    # ── data ──────────────────────────────────────────────────────────────

    def _cur_key(self) -> Tuple[str, str, str]:
        return (self._current_player, self._current_street, self._current_action)

    def _prev_kept(self) -> Optional[Set[Tuple[str, str]]]:
        """Return the pool of combos that can reach the current node for this player.

        Uses the player's most recent ancestor action (any street, including same
        street — e.g. IP bet then called on the same street).

        Priority:
        1. Explicit user selections for that prior action bucket
        2. Cached reachable pool for the prior street (cascade fallback)
        Returns None = no restriction.
        """
        if not self._prior_action or not self._prior_street:
            return None

        # 1. Explicit selection for the prior action on its street
        key = (self._current_player, self._prior_street, self._prior_action)
        kept = self._kept.get(key)
        if kept:
            return kept

        # 2. Cascade: fall back to whatever was reachable at that street
        reachable = self._reachable.get((self._current_player, self._prior_street))
        return reachable if reachable else None

    def _cur_kept(self) -> Set[Tuple[str, str]]:
        """Current action's kept set — starts empty; user drags combos in."""
        key = self._cur_key()
        if key not in self._kept:
            self._kept[key] = set()
        return self._kept[key]

    def set_range(self, weights_2d: Optional[List[List[float]]],
                  board_cards: List[str], street: str = 'preflop',
                  player: str = '', action_type: str = '',
                  prior_action: str = '', prior_street: str = ''):
        from poker_ranges import get_available_combos, classify_holding, HAND_GRID
        self._combos = []
        self._current_player = player
        self._current_street = street
        self._current_action = action_type
        self._prior_action  = prior_action
        self._prior_street  = prior_street

        if not weights_2d:
            self._all_tree.clear()
            self._populate_selected()
            return

        _street_board_len = {'preflop': 0, 'flop': 3, 'turn': 4, 'river': 5}
        street_board = (board_cards or [])[:_street_board_len.get(street, 5)]
        board_set = set(street_board)
        raw: List[Dict] = []
        total_w = 0.0

        for row in range(13):
            for col in range(13):
                w = weights_2d[row][col]
                if not w:
                    continue
                hand = HAND_GRID[row][col]
                for c1, c2 in get_available_combos(hand, board_set):
                    made, draws = classify_holding(c1, c2, street_board)
                    raw.append({'c1': c1, 'c2': c2, 'w': w, 'hand': hand,
                                'made': made, 'draws': draws})
                    total_w += w

        for d in raw:
            d['prob'] = d['w'] / total_w * 100 if total_w > 0 else 0

        self._combos = raw

        # Cache the effective reachable pool for this (player, street) so later
        # streets can cascade from it when no explicit selection exists.
        pool = self._prev_kept()
        all_pairs = {(c['c1'], c['c2']) for c in raw}
        reachable = {p for p in all_pairs if p in pool} if pool is not None else all_pairs
        self._reachable[(player, street)] = reachable

        self._populate_all()
        self._populate_selected()

    def _populate_all(self):
        pool = self._prev_kept()
        sel = self._cur_kept()
        base = ([c for c in self._combos if (c['c1'], c['c2']) in pool]
                if pool is not None else self._combos)
        display = [c for c in base if (c['c1'], c['c2']) not in sel]
        self._all_tree.populate(display)
        n = len(display)
        self._lbl_count.setText(f"{n} combo{'s' if n != 1 else ''} available")

    def _populate_selected(self):
        sel = self._cur_kept()
        self._sel_display = [c for c in self._combos if (c['c1'], c['c2']) in sel]
        self._sel_tree.populate(self._sel_display)
        n = len(sel)
        self._lbl_sel.setText(f"Selected ({n})")
        self.selectionChanged.emit()

    def _combos_to_grid(self, pair_set: Set[Tuple[str, str]]) -> Optional[List[List[float]]]:
        """Convert a set of (c1,c2) pairs to a 13×13 weight grid.

        Each cell = (pairs in set for that hand) / (total combos for that hand).
        Returns None if pair_set is empty.
        """
        if not pair_set:
            return None
        from poker_ranges import HAND_GRID_INDEX
        hand_in: Dict[str, int] = {}
        hand_tot: Dict[str, int] = {}
        for c in self._combos:
            h = c['hand']
            hand_tot[h] = hand_tot.get(h, 0) + 1
            if (c['c1'], c['c2']) in pair_set:
                hand_in[h] = hand_in.get(h, 0) + 1
        grid = [[0.0] * 13 for _ in range(13)]
        for h, cnt in hand_in.items():
            tot = hand_tot.get(h, 0)
            if tot and h in HAND_GRID_INDEX:
                r, col = HAND_GRID_INDEX[h]
                grid[r][col] = cnt / tot
        return grid

    def selected_grid(self) -> Optional[List[List[float]]]:
        """Grid for the currently Selected combos. None when nothing selected."""
        return self._combos_to_grid(self._cur_kept())

    def reachable_grid(self) -> Optional[List[List[float]]]:
        """Grid for the carry-forward reachable pool (what Available shows).

        Returns None when there is no restriction (all combos reachable),
        so the caller can fall back to the original entering-range grid.
        """
        pool = self._reachable.get((self._current_player, self._current_street))
        if pool is None:
            return None
        all_pairs = {(c['c1'], c['c2']) for c in self._combos}
        if pool >= all_pairs:          # no restriction — full range
            return None
        return self._combos_to_grid(pool)

    # ── helpers ───────────────────────────────────────────────────────────

    def _sync_reachable(self):
        """Update _reachable[(player, street)] to match the current kept set.

        Called after every modification to _kept so that downstream nodes
        get an accurate cascade pool even if the user skips re-visiting
        intermediate streets.

        Only updates for cross-street transitions.  When prior_street ==
        current_street (same-street carry-forward, e.g. IP bet → IP call),
        _reachable[(player, street)] is the cascade pool for the current node
        itself, so overwriting it would cause _prev_kept() to return the
        newly-selected set as the pool, making the Available pane empty.
        """
        if self._prior_street == self._current_street:
            return   # same-street: _reachable was set correctly by set_range; leave it
        player, street = self._current_player, self._current_street
        kept = self._cur_kept()
        if kept:
            self._reachable[(player, street)] = frozenset(kept)
        else:
            # No explicit selection — reachable = full available pool for this street
            pool = self._prev_kept()
            all_pairs = {(c['c1'], c['c2']) for c in self._combos}
            self._reachable[(player, street)] = (
                {p for p in all_pairs if p in pool} if pool is not None else all_pairs
            )

    # ── event handlers ────────────────────────────────────────────────────

    def _on_pair_dropped(self, c1: str, c2: str):
        self._cur_kept().add((c1, c2))
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()

    def _on_pair_removed(self, c1: str, c2: str):
        self._cur_kept().discard((c1, c2))
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()

    def _clear_selection(self):
        self._cur_kept().clear()
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()

    def _move_all(self):
        """Move every combo currently shown in Available → Selected."""
        pool = self._prev_kept()
        sel = self._cur_kept()
        base = ([c for c in self._combos if (c['c1'], c['c2']) in pool]
                if pool is not None else self._combos)
        for c in base:
            sel.add((c['c1'], c['c2']))
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()

    def _move_highlighted(self):
        """Move combos highlighted in the Available tree → Selected."""
        pairs = self._all_tree._pairs_from_items(self._all_tree.selectedItems())
        kept = self._cur_kept()
        for pair in pairs:
            c1, c2 = pair.split('|', 1)
            kept.add((c1, c2))
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()

    def _remove_highlighted(self):
        """Remove combos highlighted in the Selected tree → back to Available."""
        pairs = self._sel_tree._pairs_from_items(self._sel_tree.selectedItems())
        kept = self._cur_kept()
        for pair in pairs:
            c1, c2 = pair.split('|', 1)
            kept.discard((c1, c2))
        self._sync_reachable()
        self._populate_selected()
        self._populate_all()


# ---------------------------------------------------------------------------
# Solver range panel
# ---------------------------------------------------------------------------

class _SolverRangePanel(QWidget):
    """Self-contained range editor for the solver: grid + shortcuts + text + slider + dist."""

    rangeChanged = Signal(list)   # emits full 13×13 grid whenever range is edited

    _SHORTCUT_STYLE = (
        "QPushButton { background:#2d2d2d; color:#ccc; font-size:8pt; border:1px solid #444;"
        " border-radius:3px; padding:1px 6px; }"
        "QPushButton:hover { background:#3a3a3a; }"
        "QPushButton:pressed { background:#1e5c1e; color:#fff; }")

    def __init__(self, parent=None):
        super().__init__(parent)
        from poker_widgets import RangeGridWidget, HandDistWidget
        from poker_ranges import PREFLOP_HAND_RANK, str_to_weights, range_to_str

        self._RangeGridWidget = RangeGridWidget
        self._HandDistWidget  = HandDistWidget
        self._str_to_weights  = str_to_weights
        self._range_to_str    = range_to_str
        self._PREFLOP_HAND_RANK = PREFLOP_HAND_RANK
        self._board: List[str] = []

        self._build_ui()

    def _build_ui(self):
        from poker_widgets import RangeGridWidget, HandDistWidget

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # ── top row: shortcut buttons ────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        for label in ('All', 'Pairs', 'Broadway', 'Suited', 'Clear'):
            b = QPushButton(label)
            b.setFixedHeight(22)
            b.setStyleSheet(self._SHORTCUT_STYLE)
            b.clicked.connect(lambda _=False, lbl=label: self._apply_shortcut(lbl))
            btn_row.addWidget(b)
        btn_row.addStretch()
        root.addLayout(btn_row)

        # ── main row: grid | freq-slider | hand-dist ────────────────────
        main_row = QHBoxLayout()
        main_row.setSpacing(6)

        grid_col = QVBoxLayout()
        grid_col.setSpacing(4)

        self._grid = RangeGridWidget()
        self._grid.selectionChanged.connect(self._on_grid_changed)
        self._grid.cellDirectlyChanged.connect(self._on_grid_changed)
        grid_col.addWidget(self._grid)

        # range % slider row
        pct_row = QHBoxLayout()
        pct_row.setSpacing(4)
        pct_row.addWidget(QLabel("Top %"))
        self._pct_slider = QSlider(Qt.Orientation.Horizontal)
        self._pct_slider.setRange(0, 100)
        self._pct_slider.setValue(100)
        self._pct_slider.valueChanged.connect(self._on_pct_slider)
        pct_row.addWidget(self._pct_slider, 1)
        self._pct_label = QLabel("100%")
        self._pct_label.setFixedWidth(36)
        pct_row.addWidget(self._pct_label)
        grid_col.addLayout(pct_row)

        # range text field
        self._range_edit = QLineEdit()
        self._range_edit.setPlaceholderText("e.g. AA-TT,AKs,AQo+")
        self._range_edit.setStyleSheet(
            "font-family:Consolas,monospace; font-size:8pt; padding:1px 4px;"
            " background:#1e1e1e; color:#eee; border:1px solid #444;")
        self._range_edit.setFixedHeight(22)
        self._range_edit.editingFinished.connect(self._on_range_text)
        grid_col.addWidget(self._range_edit)

        # stats
        self._stats_lbl = QLabel("Range: 0% (0 hands)")
        self._stats_lbl.setStyleSheet("color:#888; font-size:8pt;")
        grid_col.addWidget(self._stats_lbl)

        main_row.addLayout(grid_col)

        # hand dist panel
        self._hand_dist = HandDistWidget()
        self._hand_dist.setFixedWidth(210)
        main_row.addWidget(self._hand_dist)

        root.addLayout(main_row, 1)

    # ── public API ────────────────────────────────────────────────────────

    def set_weights(self, grid: List[List[float]]):
        """Load a 13×13 weight grid (does NOT emit rangeChanged)."""
        self._grid.set_weights(grid)
        self._refresh_text()
        self._refresh_stats()
        self._refresh_dist(grid)

    def set_readonly(self, readonly: bool):
        """Disable all editing controls (postflop — range is inferred, not editable)."""
        self._grid.setEnabled(not readonly)
        self._pct_slider.setEnabled(not readonly)
        self._range_edit.setReadOnly(readonly)
        for btn in self.findChildren(QPushButton):
            btn.setEnabled(not readonly)
        alpha = 120 if readonly else 255
        self._grid.setStyleSheet(f"opacity: {alpha};")

    def set_board(self, cards: List[str]):
        self._board = list(cards)
        self._refresh_dist(self._grid._weights)

    def weights(self) -> List[List[float]]:
        return self._grid._weights

    # ── internal ─────────────────────────────────────────────────────────

    def _on_grid_changed(self, *_):
        self._refresh_text()
        self._refresh_stats()
        self._hand_dist.update_distribution(self._grid._weights, self._board)
        self.rangeChanged.emit(self._grid._weights)

    def _on_range_text(self):
        from poker_ranges import str_to_weights
        text = self._range_edit.text().strip()
        if not text:
            return
        try:
            w2d = str_to_weights(text)
            self._grid.set_weights(w2d)
            self._refresh_stats()
            self._hand_dist.update_distribution(w2d, self._board)
            self.rangeChanged.emit(w2d)
        except Exception:
            pass

    def _on_pct_slider(self, value: int):
        from poker_ranges import PREFLOP_HAND_RANK, HAND_GRID_INDEX
        self._pct_label.setText(f"{value}%")
        n_hands = max(0, int(round(169 * value / 100)))
        top = set(PREFLOP_HAND_RANK[:n_hands])
        grid = [[0.0] * 13 for _ in range(13)]
        for hand in top:
            rc = HAND_GRID_INDEX.get(hand)
            if rc:
                grid[rc[0]][rc[1]] = 1.0
        self._grid.set_weights(grid)
        self._refresh_text()
        self._refresh_stats()
        self._refresh_dist(grid)
        self.rangeChanged.emit(grid)

    def _apply_shortcut(self, label: str):
        from poker_ranges import HAND_GRID, HAND_GRID_INDEX
        grid = [row[:] for row in self._grid._weights]
        if label == 'Clear':
            grid = [[0.0] * 13 for _ in range(13)]
        elif label == 'All':
            grid = [[1.0] * 13 for _ in range(13)]
        elif label == 'Pairs':
            for i in range(13):
                grid[i][i] = 1.0
        elif label == 'Broadway':
            broadway = {'AA','KK','QQ','JJ','TT','AKs','AQs','AJs','ATs',
                        'KQs','KJs','KTs','QJs','QTs','JTs',
                        'AKo','AQo','AJo','ATo','KQo','KJo','KTo','QJo','QTo','JTo'}
            grid = [[0.0]*13 for _ in range(13)]
            for h in broadway:
                rc = HAND_GRID_INDEX.get(h)
                if rc:
                    grid[rc[0]][rc[1]] = 1.0
        elif label == 'Suited':
            grid = [[0.0]*13 for _ in range(13)]
            for r in range(13):
                for c in range(r+1, 13):   # above diagonal = suited
                    grid[r][c] = 1.0
        self._grid.set_weights(grid)
        self._refresh_text()
        self._refresh_stats()
        self._refresh_dist(grid)
        self.rangeChanged.emit(grid)

    def _refresh_dist(self, grid: List[List[float]]):
        from poker_ranges import calc_range_distribution
        has_board = bool(self._board)
        if has_board:
            dist = calc_range_distribution(grid, self._board)
        else:
            dist = {}
        self._hand_dist.update_distribution(dist, has_board)

    def _refresh_text(self):
        from poker_ranges import range_to_str
        try:
            self._range_edit.setText(range_to_str(self._grid._weights))
        except Exception:
            pass

    def _refresh_stats(self):
        grid = self._grid._weights
        n = sum(1 for r in range(13) for c in range(13) if grid[r][c] > 0)
        pct = round(n / 169 * 100, 1)
        self._stats_lbl.setText(f"Range: {pct}% ({n} hands)")


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------

class SolverTreeDialog(QDialog):
    """Solver tree — displays the game tree and lets you assign range frequencies
    to each action at each decision node."""

    def __init__(self, actions: List[Dict],
                 current_ranges: Dict[str, Dict[str, float]],
                 hero_name: str = 'Hero',
                 board: List[str] = None,
                 initial_stacks: Dict[str, float] = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Solver Tree")
        screen = QApplication.primaryScreen().availableGeometry()
        self.setGeometry(screen.adjusted(20, 20, -20, -20))
        self._actions          = actions
        self._current_ranges   = current_ranges
        self._hero_name        = hero_name
        self._board            = board or []
        self._initial_stacks   = initial_stacks or {}
        self._nodes: List[_SolverNode] = []
        self._sel_node:   Optional[_SolverNode]   = None
        self._sel_action: Optional[_SolverAction] = None
        self._swap_preflop:   bool                = False
        self._player_positions: Dict[str, str]    = {}
        self._build_ui()
        self._rebuild()

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── vertical splitter: tree on top, combo panel below ─────────────
        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.setStyleSheet("QSplitter::handle { background:#2a2a2a; height:4px; }")
        root.addWidget(vsplit)

        # ── top area: tree canvas + info panel ────────────────────────────
        top_widget = QWidget()
        top_lay = QHBoxLayout(top_widget)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(0)
        vsplit.addWidget(top_widget)

        # Left: tree canvas
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 4, 8)
        lv.setSpacing(6)

        tb = QHBoxLayout()
        btn_rebuild = QPushButton("↻  Rebuild from Hand")
        btn_rebuild.setStyleSheet(
            "QPushButton { background:#2a2a2a; color:#ccc; border:1px solid #555;"
            " border-radius:4px; padding:4px 10px; font-size:9pt; }"
            "QPushButton:hover { background:#3a3a3a; }")
        btn_rebuild.clicked.connect(self._rebuild)
        tb.addWidget(btn_rebuild)

        tb.addSpacing(16)
        tb.addWidget(QLabel("Board:"))
        self._board_edit = QLineEdit()
        self._board_edit.setPlaceholderText("e.g. AhKd7c2s Jh")
        self._board_edit.setMaximumWidth(160)
        self._board_edit.setStyleSheet(
            "QLineEdit { background:#1e1e1e; color:#eee; border:1px solid #555;"
            " border-radius:3px; padding:2px 6px; font-size:9pt; }")
        self._board_edit.setText(' '.join(self._board))
        self._board_edit.editingFinished.connect(self._on_board_edited)
        tb.addWidget(self._board_edit)

        tb.addSpacing(16)
        self._btn_swap = QPushButton("⇌  IP raises")
        self._btn_swap.setCheckable(True)
        self._btn_swap.setToolTip(
            "Toggle preflop aggressor: OFF = OP raises (default), ON = IP raises")
        self._btn_swap.setStyleSheet(
            "QPushButton { background:#2a2a2a; color:#aaa; border:1px solid #555;"
            " border-radius:4px; padding:4px 10px; font-size:9pt; }"
            "QPushButton:hover { background:#3a3a3a; }"
            "QPushButton:checked { background:#1e3a1e; color:#8f8; border-color:#484; }")
        self._btn_swap.toggled.connect(self._on_swap_toggled)
        tb.addWidget(self._btn_swap)

        tb.addStretch()
        lv.addLayout(tb)

        self._canvas = _TreeCanvas([], board=self._board)
        self._canvas.nodeClicked.connect(self._on_node)
        self._canvas.actionClicked.connect(self._on_action)
        self._canvas.actionDoubleClicked.connect(self._on_action_double_clicked)

        scroll = QScrollArea()
        scroll.setWidget(self._canvas)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            "QScrollArea { border:1px solid #333; background:#141414; }"
            "QScrollArea > QWidget > QWidget { background:#141414; }")
        lv.addWidget(scroll, 1)
        top_lay.addWidget(left, 1)

        # Right: info / frequency / range panel
        right = QWidget()
        right.setMinimumWidth(540)
        right.setStyleSheet("background:#1a1a1a;")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 10, 8, 8)
        rv.setSpacing(6)

        self._lbl_info = QLabel("Click a node or action")
        self._lbl_info.setStyleSheet("color:#aaa; font-size:9pt;")
        self._lbl_info.setWordWrap(True)
        rv.addWidget(self._lbl_info)

        # Frequency row
        freq_row = QHBoxLayout()
        freq_lbl = QLabel("Frequency:")
        freq_lbl.setStyleSheet("color:#ccc;")
        freq_row.addWidget(freq_lbl)
        self._spin_freq = QDoubleSpinBox()
        self._spin_freq.setRange(0.0, 100.0)
        self._spin_freq.setDecimals(1)
        self._spin_freq.setSuffix("  %")
        self._spin_freq.setEnabled(False)
        self._spin_freq.setStyleSheet("color:#eee; background:#2a2a2a;")
        self._spin_freq.valueChanged.connect(self._on_freq_changed)
        freq_row.addWidget(self._spin_freq)
        freq_row.addStretch()
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        freq_row.addWidget(btn_close)
        rv.addLayout(freq_row)

        # Full editable range panel
        self._range_panel = _SolverRangePanel()
        self._range_panel.rangeChanged.connect(self._on_range_changed)
        rv.addWidget(self._range_panel, 1)

        top_lay.addWidget(right)

        # ── bottom: combo panel ───────────────────────────────────────────
        self._combo_panel = _ComboPanelWidget()
        self._combo_panel.selectionChanged.connect(self._on_combo_selection_changed)
        vsplit.addWidget(self._combo_panel)
        vsplit.setSizes([460, 320])
        vsplit.setStretchFactor(0, 2)
        vsplit.setStretchFactor(1, 1)
        self._base_grid: Optional[List[List[float]]] = None   # grid before selection overlay

    # ── Logic ─────────────────────────────────────────────────────────────

    def _on_board_edited(self):
        """Parse the board text field and update the board."""
        _RANKS = 'AaKkQqJjTt98765432'
        _SUITS = 'sShHdDcC'
        text = self._board_edit.text().replace(' ', '').replace(',', '')
        cards = []
        i = 0
        while i < len(text) - 1:
            r, s = text[i], text[i + 1]
            if r.upper() in 'AKQJT98765432' and s.lower() in 'shdc':
                cards.append(r.upper() + s.lower())
                i += 2
            else:
                i += 1
        cards = cards[:5]  # max 5 board cards
        self._board = cards
        self._board_edit.setText(' '.join(cards))
        self._canvas.set_nodes(self._nodes, board=self._board)
        # Refresh combo panel if a node is selected
        if self._sel_node:
            self._on_node(self._sel_node)

    def _on_swap_toggled(self, checked: bool):
        self._swap_preflop = checked
        self._rebuild()

    def _effective_actions(self) -> List[Dict]:
        """Return actions with preflop raiser/caller swapped if _swap_preflop is set."""
        if not self._swap_preflop:
            return self._actions
        # Identify the two players from blind posts
        sb_player = bb_player = ''
        for a in self._actions:
            if a.get('action_type', '').lower() == 'post_sb':
                sb_player = a.get('player_name', '')
            elif a.get('action_type', '').lower() == 'post_bb':
                bb_player = a.get('player_name', '')
        if not sb_player or not bb_player:
            return self._actions
        # Swap player names on non-blind preflop actions only
        swapped = []
        for a in self._actions:
            street = a.get('street', 'preflop').lower()
            atype  = a.get('action_type', '').lower()
            if street == 'preflop' and atype not in ('post_sb', 'post_bb'):
                p = a.get('player_name', '')
                new_p = bb_player if p == sb_player else (sb_player if p == bb_player else p)
                a = dict(a, player_name=new_p)
            swapped.append(a)
        return swapped

    def _rebuild(self):
        self._player_positions = self._infer_positions()
        self._nodes = _build_solver_tree(
            self._effective_actions(), self._hero_name, self._initial_stacks,
            self._player_positions)
        self._canvas.set_nodes(self._nodes, board=self._board)

    def _infer_positions(self) -> Dict[str, str]:
        """Detect OP/IP from blind posts; tag opener as BTN, rest as UTG."""
        positions: Dict[str, str] = {}
        folder_order: List[str] = []
        for a in self._actions:
            player = a.get('player_name', '')
            atype  = a.get('action_type', '').lower()
            if atype == 'post_sb':
                positions[player] = 'OP'
            elif atype == 'post_bb':
                positions[player] = 'IP'
            elif atype == 'fold' and player not in positions:
                folder_order.append(player)
        # First folder who isn't SB/BB → UTG; everyone else → MP/CO/BTN
        pos_labels = ['UTG', 'MP', 'CO', 'BTN']
        for i, p in enumerate(folder_order):
            if p not in positions:
                positions[p] = pos_labels[min(i, len(pos_labels) - 1)]
        # Remaining unknown players → BTN (opener)
        for a in self._actions:
            p = a.get('player_name', '')
            if p and p not in positions:
                positions[p] = 'BTN'
        return positions

    # -- Range propagation -------------------------------------------------

    def _entering_range_grid(self, node: _SolverNode) -> List[List[float]]:
        """Return the 13×13 grid of hands that enter this node for this player.
        Uses RangeNarrower to progressively narrow the range through actual
        actions in the hand; user-assigned range_weights override at any point.
        """
        from poker_ranges import TheoreticalRanges, RangeNarrower, preflop_facing

        # Seed: use provided range, or fall back to theoretical opening range
        base: Dict[str, float] = dict(self._current_ranges.get(node.player, {}))
        if not base:
            # When IP raises preflop, IP uses a BTN open range and OP uses a BB defend range
            if self._swap_preflop:
                _pos_map = {'IP': 'BTN', 'OP': 'BB'}
            else:
                _pos_map = {'OP': 'SB', 'IP': 'BB'}
            pos = self._player_positions.get(node.player, 'BTN')
            pos = _pos_map.get(pos, pos)
            base = TheoreticalRanges.get_preflop_range(pos, 'open')

        narrower = RangeNarrower(base)

        # Collect ancestor actions root-first
        chain: List[_SolverAction] = []
        act = node.parent_action
        while act is not None:
            chain.append(act)
            pnode = act.parent_node
            act = pnode.parent_action if pnode is not None else None
        chain.reverse()

        chain_info = [{'action_type': c.action_type,
                       'street': c.parent_node.street if c.parent_node is not None else 'preflop'}
                      for c in chain]
        for ci, a in enumerate(chain):
            if a.parent_node is None or a.parent_node.player != node.player:
                continue
            pnode = a.parent_node
            if a.range_weights:
                # User manually assigned — override
                narrower.set_range(dict(a.range_weights))
            elif a.is_actual:
                _pos_map = ({'IP': 'BTN', 'OP': 'BB'} if self._swap_preflop
                            else {'OP': 'SB', 'IP': 'BB'})
                pos = self._player_positions.get(pnode.player, 'BTN')
                pos = _pos_map.get(pos, pos)
                if pnode.street == 'preflop' and node.street == 'preflop':
                    narrower.apply_preflop_action(a.action_type, pos, preflop_facing(chain_info, ci))
                elif pnode.street != 'preflop':
                    narrower.apply_postflop_action(
                        a.action_type, pnode.street,
                        pnode.board, pnode.pot, a.amount)

        return _range_dict_to_grid(narrower.range)

    def _grid_to_range_dict(self, grid: List[List[float]]) -> Dict[str, float]:
        """Convert 13×13 grid back to {hand: weight}."""
        result: Dict[str, float] = {}
        for r in range(13):
            for c in range(13):
                w = grid[r][c]
                if w > 0:
                    hand = HAND_GRID[r][c]
                    result[hand] = float(w)
        return result

    # -- Handlers ----------------------------------------------------------

    def _on_node(self, node: _SolverNode):
        self._sel_node   = node
        self._sel_action = None
        self._spin_freq.setEnabled(False)
        self._lbl_info.setText(
            f"<b style='color:#7af'>{node.player}</b> "
            f"({node.street.capitalize()})  "
            f"&nbsp;Pot: <b>${node.pot:.2f}</b>")
        grid = self._entering_range_grid(node)
        self._base_grid = grid
        self._update_range_panel(grid, node.street)
        _pat, _pst = self._player_prior_action(node)
        self._combo_panel.set_range(grid, self._board, node.street, node.player, '',
                                    _pat, _pst)

    def _on_action(self, node: _SolverNode, action: _SolverAction):
        self._sel_node   = node
        self._sel_action = action
        self._spin_freq.setEnabled(True)
        self._spin_freq.blockSignals(True)
        self._spin_freq.setValue(action.frequency * 100.0)
        self._spin_freq.blockSignals(False)
        self._lbl_info.setText(
            f"<b style='color:#7af'>{node.player}</b> — "
            f"<b>{action.label()}</b><br>"
            f"{node.street.capitalize()}  •  Pot: ${node.pot:.2f}")
        if action.range_weights:
            grid = _range_dict_to_grid(action.range_weights)
        else:
            grid = self._entering_range_grid(node)
        self._base_grid = grid
        self._range_panel.set_weights(grid)
        self._range_panel.set_board(self._board)
        self._range_panel.set_readonly(node.street != 'preflop')
        _pat, _pst = self._player_prior_action(node)
        self._combo_panel.set_range(grid, self._board, node.street, node.player,
                                    action.action_type, _pat, _pst)

    def _update_range_panel(self, grid: List[List[float]], street: str):
        """Push a new weight grid into the range panel (node entering-range view)."""
        self._range_panel.set_weights(grid)
        self._range_panel.set_board(self._board)
        # Entering-range view: read-only after preflop (reflects what came in)
        self._range_panel.set_readonly(street != 'preflop')

    def _on_combo_selection_changed(self):
        """Update the range grid to reflect selection or carry-forward pool."""
        sel_grid = self._combo_panel.selected_grid()
        if sel_grid is not None:
            self._range_panel.set_weights(sel_grid)
            return
        pool_grid = self._combo_panel.reachable_grid()
        if pool_grid is not None:
            self._range_panel.set_weights(pool_grid)
        elif self._base_grid is not None:
            self._range_panel.set_weights(self._base_grid)

    def _player_prior_action(self, node: _SolverNode) -> Tuple[str, str]:
        """Return (action_type, street) of this player's most recent ancestor action.

        Walks the parent_action chain upward, skipping other players' nodes,
        until it finds the first node belonging to this player — then returns
        the action taken there and the street it was on.

        Works both within a street (IP bet → OP raise → IP call: prior = 'bet', 'flop')
        and across streets (flop-IP-call → turn-IP-check: prior = 'call', 'flop').
        """
        act = node.parent_action
        while act is not None:
            pnode = act.parent_node
            if pnode is None:
                break
            if pnode.player == node.player:
                return (act.action_type, pnode.street)
            act = pnode.parent_action
        return ('', '')

    def _on_range_changed(self, grid: list):
        """Range edited by user — save to selected action."""
        if self._sel_action is None:
            return
        self._sel_action.range_weights = self._grid_to_range_dict(grid)
        self._canvas.update()

    # ── legal-action helpers ──────────────────────────────────────────────

    @staticmethod
    def _legal_alts(actual_type: str) -> List[str]:
        """Return legal alternative action types given what the player actually did."""
        return {
            'bet':   ['check'],           # first aggressor — could have checked
            'check': ['bet'],             # passive — could have bet
            'call':  ['fold', 'raise'],   # facing aggression
            'raise': ['call', 'fold'],    # facing aggression (re-raise)
            'fold':  ['call', 'raise'],   # facing aggression
        }.get(actual_type, [])

    def _rebuild_node_alts(self, node: _SolverNode, actual_type: str):
        """Replace non-actual actions with legal alternatives for actual_type."""
        actual_action = node.actual_action()
        if actual_action is None:
            return
        alts = []
        for at in self._legal_alts(actual_type):
            alt = _SolverAction(at, 0, is_actual=False)
            alt.parent_node = node
            alts.append(alt)
        node.actions = [actual_action] + alts

    def _update_next_node_legal(self, node: _SolverNode, action_type: str):
        """After node acts with action_type, fix the immediate next same-street node."""
        idx = next((i for i, n in enumerate(self._nodes) if n is node), -1)
        if idx < 0:
            return
        for nxt in self._nodes[idx + 1:]:
            if nxt.street != node.street:
                break
            # Determine what the next player can legally do
            if action_type in ('bet', 'raise'):
                # Facing aggression → call/fold/raise
                actual_type = 'call'
            else:
                # No bet facing → check/bet
                actual_type = 'check'
            # Preserve existing actual if still legal
            existing = nxt.actual_action()
            if existing and existing.action_type in self._legal_alts_facing(action_type):
                actual_type = existing.action_type
            # Rebuild
            new_actual = _SolverAction(actual_type, 0, is_actual=True)
            new_actual.parent_node = nxt
            alts = [_SolverAction(t, 0) for t in self._legal_alts(actual_type)]
            for a in alts:
                a.parent_node = nxt
            nxt.actions = [new_actual] + alts
            break  # only immediate next

    @staticmethod
    def _legal_alts_facing(aggressor_type: str) -> List[str]:
        """What actions are legal when facing aggressor_type."""
        if aggressor_type in ('bet', 'raise'):
            return ['call', 'fold', 'raise']
        return ['check', 'bet']

    def _on_action_double_clicked(self, node: _SolverNode, action: _SolverAction):
        """After marking an action as actual, fix legal actions and extend if needed."""
        at = action.action_type
        self._rebuild_node_alts(node, at)
        self._update_next_node_legal(node, at)
        self._canvas.update()

        node_idx = next((i for i, n in enumerate(self._nodes) if n is node), -1)
        same_street_after = [n for n in self._nodes[node_idx + 1:] if n.street == node.street]

        if at in ('bet', 'raise'):
            # Need a response node in the same street if not already there
            if not same_street_after:
                self._insert_response_node(node, action)
            return

        if at == 'fold':
            # Hand ends here — remove every node that follows this one
            if node_idx >= 0:
                del self._nodes[node_idx + 1:]
                action.child = None
            self._canvas.set_nodes(self._nodes, board=self._board)
            return

        # check or call
        street_closes = (at == 'call') or (at == 'check' and node.position == 'IP')

        if street_closes:
            # IP acted last — remove any stale same-street nodes after this one
            keep_idx = node_idx + 1
            while keep_idx < len(self._nodes) and self._nodes[keep_idx].street == node.street:
                del self._nodes[keep_idx]
            action.child = None
            # Also remove next-street nodes that were built off the old tree
            if keep_idx < len(self._nodes):
                del self._nodes[keep_idx:]
                action.child = None
            self._extend_next_street(node, action)
        else:
            # OP checked — add IP response if no other player already has a node this street
            other_has_node = any(
                n.street == node.street and n.player != node.player
                for n in self._nodes
            )
            if not other_has_node:
                self._insert_check_response_node(node, action)

    def _insert_response_node(self, bet_node: _SolverNode, bet_action: _SolverAction):
        """Add a call/fold/raise response node after a bet/raise in the same street."""
        POS_ORDER = ['OP', 'IP', 'UTG', 'MP', 'CO', 'BTN']
        active = list({n.player for n in self._nodes})

        def pos_rank(p):
            pos = self._player_positions.get(p, 'BTN')
            return POS_ORDER.index(pos) if pos in POS_ORDER else 99

        # Responder is the active player who is NOT the bettor
        responder = next(
            (p for p in sorted(active, key=pos_rank) if p != bet_node.player),
            None
        )
        if responder is None:
            return

        pidx  = 1 if responder.lower() == self._hero_name.lower() else 2
        pot   = bet_node.pot + bet_action.amount
        synth = _SolverNode(responder, pidx, bet_node.street, pot, [])
        synth.position = self._player_positions.get(responder, '')

        call  = _SolverAction('call', bet_action.amount, is_actual=True)
        call.parent_node = synth
        synth.actions.append(call)
        for at in ('fold', 'raise'):
            alt = _SolverAction(at, 0, is_actual=False)
            alt.parent_node = synth
            synth.actions.append(alt)

        # Link chain: bet_action → synth → (next node that was already linked)
        old_child = bet_action.child
        bet_action.child     = synth
        synth.parent_action  = bet_action
        call.child           = old_child
        if old_child is not None:
            old_child.parent_action = call

        # Insert into self._nodes right after bet_node
        bet_idx = next((i for i, n in enumerate(self._nodes) if n is bet_node), -1)
        self._nodes.insert(bet_idx + 1, synth)

        self._canvas.set_nodes(self._nodes, board=self._board)

    def _insert_check_response_node(self, check_node: _SolverNode, check_action: _SolverAction):
        """After a check with no response yet, add a check/bet response for the other player."""
        POS_ORDER = ['OP', 'IP', 'UTG', 'MP', 'CO', 'BTN']
        active = list({n.player for n in self._nodes})

        def pos_rank(p):
            pos = self._player_positions.get(p, 'BTN')
            return POS_ORDER.index(pos) if pos in POS_ORDER else 99

        responder = next(
            (p for p in sorted(active, key=pos_rank) if p != check_node.player),
            None
        )
        if responder is None:
            return

        pidx  = 1 if responder.lower() == self._hero_name.lower() else 2
        synth = _SolverNode(responder, pidx, check_node.street, check_node.pot, [])
        synth.position = self._player_positions.get(responder, '')

        resp_check = _SolverAction('check', 0, is_actual=True)
        resp_check.parent_node = synth
        synth.actions.append(resp_check)
        bet_alt = _SolverAction('bet', 0, is_actual=False)
        bet_alt.parent_node = synth
        synth.actions.append(bet_alt)

        old_child = check_action.child
        check_action.child   = synth
        synth.parent_action  = check_action
        resp_check.child     = old_child
        if old_child is not None:
            old_child.parent_action = resp_check

        check_idx = next((i for i, n in enumerate(self._nodes) if n is check_node), -1)
        self._nodes.insert(check_idx + 1, synth)

        self._canvas.set_nodes(self._nodes, board=self._board)

    def _extend_next_street(self, after_node: _SolverNode, after_action: _SolverAction):
        """Add check/bet skeleton nodes for the ONE next street only."""
        STREET_SEQ = ['preflop', 'flop', 'turn', 'river']
        POS_ORDER  = ['OP', 'IP', 'UTG', 'MP', 'CO', 'BTN']

        current_street = after_node.street
        if current_street not in STREET_SEQ:
            return
        si = STREET_SEQ.index(current_street)
        if si >= len(STREET_SEQ) - 1:
            return  # already at river
        next_street = STREET_SEQ[si + 1]

        # Active players = only those already in the tree (preflop folders excluded)
        active = list({n.player for n in self._nodes})

        def pos_rank(p):
            pos = self._player_positions.get(p, 'BTN')
            return POS_ORDER.index(pos) if pos in POS_ORDER else 99

        players = sorted(active, key=pos_rank)   # OOP first
        if not players:
            players = [self._hero_name, 'Villain']

        pot = after_node.pot + after_action.amount
        prev_actual = after_action
        prev_action_type: Optional[str] = None   # what the previous player did this street

        for player in players:
            pidx = 1 if player.lower() == self._hero_name.lower() else 2
            node = _SolverNode(player, pidx, next_street, pot, [])
            node.position = self._player_positions.get(player, '')

            # First player: check or bet.  Facing a bet: call/fold/raise.
            if prev_action_type in ('bet', 'raise'):
                actual_type, alt_types = 'call', ['fold', 'raise']
            else:
                actual_type, alt_types = 'check', ['bet']

            actual = _SolverAction(actual_type, 0, is_actual=True)
            actual.parent_node = node
            node.actions.append(actual)
            for at in alt_types:
                alt = _SolverAction(at, 0, is_actual=False)
                alt.parent_node = node
                node.actions.append(alt)

            prev_actual.child = node
            node.parent_action = prev_actual
            prev_actual = actual
            prev_action_type = actual_type
            self._nodes.append(node)

        self._canvas.set_nodes(self._nodes, board=self._board)

    def _on_freq_changed(self, value: float):
        if self._sel_action:
            self._sel_action.frequency = value / 100.0
            self._canvas.update()


# ---------------------------------------------------------------------------
# Standalone dev launcher
# ---------------------------------------------------------------------------
if __name__ == '__main__':
    import sys
    app = QApplication.instance() or QApplication(sys.argv)

    # Sample 6-max hand: BTN opens, Hero (BB) calls; flop action
    _test_actions = [
        {'player_name': 'OP',  'action_type': 'post_sb', 'amount': 0.25, 'street': 'preflop'},
        {'player_name': 'Hero', 'action_type': 'post_bb', 'amount': 0.50, 'street': 'preflop'},
        {'player_name': 'UTG',  'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'HJ',   'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'CO',   'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'OP',  'action_type': 'raise',   'amount': 1.50, 'total_bet': 1.50, 'street': 'preflop'},
        {'player_name': 'Hero', 'action_type': 'call',    'amount': 1.00, 'street': 'preflop'},
        {'player_name': 'OP',  'action_type': 'check',   'amount': 0,    'street': 'flop'},
        {'player_name': 'Hero', 'action_type': 'bet',     'amount': 1.25, 'street': 'flop'},
    ]

    _test_stacks = {'Hero': 100.0, 'OP': 100.0}
    _test_board  = ['Ah', 'Kd', '7c', '2s', 'Jh']  # full board for turn/river labels

    dlg = SolverTreeDialog(
        actions=_test_actions,
        current_ranges={},
        hero_name='Hero',
        board=_test_board,
        initial_stacks=_test_stacks,
    )
    dlg.show()
    sys.exit(app.exec())
