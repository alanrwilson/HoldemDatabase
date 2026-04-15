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
)
from PySide6.QtCore import Qt, Signal, QRectF, QPointF
from PySide6.QtGui import QPainter, QPen, QFont, QColor

from typing import Dict, List, Optional, Tuple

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
        s = self.action_type.capitalize()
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
) -> List[_SolverNode]:
    """Build a linear node list from the hand's action sequence."""
    _SolverNode._seq = 0
    nodes: List[_SolverNode] = []
    pot = 0.0
    stacks: Dict[str, float] = dict(initial_stacks or {})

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

        pidx = 1 if player.lower() == hero_name.lower() else 2
        node = _SolverNode(player, pidx, street, pot, [])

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
        if at in ('bet', 'raise'):
            alts = [_SolverAction('fold'), _SolverAction('call')]
        elif at == 'call':
            alts = [_SolverAction('fold'), _SolverAction('raise')]
        elif at == 'check':
            alts = [_SolverAction('bet')]
        elif at == 'fold':
            alts = [_SolverAction('call')]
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

    return nodes


# ---------------------------------------------------------------------------
# Canvas
# ---------------------------------------------------------------------------

class _TreeCanvas(QWidget):
    """QPainter solver tree canvas — one horizontal band per street."""

    NODE_D       = 48     # node circle diameter
    EDGE_W       = 185    # action bar width
    ROW_H        = 38     # action bar height
    H_GAP        = 12     # gap between node edge and action bar
    V_GAP        = 5      # gap between stacked alternative bars
    MARGIN       = 24     # left/right margin
    BAND_PAD     = 10     # top/bottom padding inside each band
    HDR_H        = 26     # street header bar height
    BAND_SEP     = 8      # gap between bands

    STREET_ORDER = ['preflop', 'flop', 'turn', 'river']

    C_BG         = QColor(20,  20,  20)
    C_HERO       = QColor(25,  75, 200)
    C_OPP        = QColor(55,  55,  55)
    C_ACTUAL     = QColor(35, 130,  65)
    C_ALT        = QColor(65,  65,  65)
    C_FREQ       = QColor(90, 210, 130)
    C_SEL        = QColor(255, 200,   0)
    C_SPINE      = QColor(90,  90,  90)
    C_HDR_BG     = QColor(35,  35,  35)
    C_HDR_TXT    = QColor(200, 200, 200)

    nodeClicked   = Signal(object)          # _SolverNode
    actionClicked = Signal(object, object)  # _SolverNode, _SolverAction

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

    def _band_content_h(self, nodes_in_band: List[_SolverNode]) -> int:
        """Height of the node+action area (excluding header) for a band."""
        max_alts = max(
            (sum(1 for a in nd.actions if not a.is_actual) for nd in nodes_in_band),
            default=0
        )
        return (self.NODE_D
                + max_alts * (self.ROW_H + self.V_GAP)
                + self.BAND_PAD * 2)

    def _recompute_size(self):
        groups = self._group_by_street()
        self._bands = []
        col_w = self.NODE_D + self.H_GAP + self.EDGE_W + self.H_GAP
        max_cols = max((len(ns) for _, ns in groups), default=0)
        total_w = max(self.MARGIN * 2 + max_cols * col_w, 400)
        y = self.BAND_SEP
        for street, nodes in groups:
            content_h = self._band_content_h(nodes)
            band_h = self.HDR_H + content_h
            spine_y = y + self.HDR_H + self.BAND_PAD + self.NODE_D // 2
            self._bands.append({
                'street':  street,
                'nodes':   nodes,
                'y_top':   y,
                'band_h':  band_h,
                'spine_y': spine_y,
            })
            y += band_h + self.BAND_SEP
        total_h = max(y, 220)
        self.setMinimumSize(int(total_w), int(total_h))

    def _col_nx(self, col_idx: int) -> float:
        col_w = self.NODE_D + self.H_GAP + self.EDGE_W + self.H_GAP
        return self.MARGIN + self.NODE_D / 2 + col_idx * col_w

    def _street_board_label(self, street: str) -> str:
        """Return 'FLOP  Ah Kd 2c' style label for a street."""
        name = street.upper()
        if street == 'flop' and len(self._board) >= 3:
            cards = '  ' + '  '.join(self._board[:3])
        elif street == 'turn' and len(self._board) >= 4:
            cards = '  ' + self._board[3]
        elif street == 'river' and len(self._board) >= 5:
            cards = '  ' + self._board[4]
        else:
            cards = ''
        return name + cards

    # ── paint ─────────────────────────────────────────────────────────────

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self.C_BG)
        self._hit_nodes.clear()
        self._hit_actions.clear()
        for band in self._bands:
            self._draw_band(p, band)
        p.end()

    def _draw_band(self, p: QPainter, band: Dict):
        y_top   = band['y_top']
        band_h  = band['band_h']
        spine_y = band['spine_y']
        street  = band['street']
        nodes   = band['nodes']
        w       = self.width()

        # ── header bar ──────────────────────────────────────────────────
        hdr_rect = QRectF(0, y_top, w, self.HDR_H)
        p.fillRect(hdr_rect, self.C_HDR_BG)
        p.setPen(self.C_HDR_TXT)
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        p.drawText(QRectF(self.MARGIN, y_top, w - self.MARGIN * 2, self.HDR_H),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self._street_board_label(street))

        # ── spine ───────────────────────────────────────────────────────
        if len(nodes) >= 2:
            x0 = self._col_nx(0)
            x1 = self._col_nx(len(nodes) - 1)
            p.setPen(QPen(self.C_SPINE, 1.5))
            p.drawLine(QPointF(x0, spine_y), QPointF(x1, spine_y))

        # ── nodes ───────────────────────────────────────────────────────
        for ci, node in enumerate(nodes):
            nx = self._col_nx(ci)
            ax = nx + self.NODE_D / 2 + self.H_GAP
            act_y = spine_y - self.ROW_H / 2
            alt_y = spine_y + self.NODE_D / 2 + self.V_GAP + 2
            for action in node.actions:
                if action.is_actual:
                    self._draw_action_bar(p, ax, act_y, node, action)
                else:
                    self._draw_action_bar(p, ax, alt_y, node, action)
                    alt_y += self.ROW_H + self.V_GAP
            self._draw_node(p, nx, spine_y, node)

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
        # Player index number
        p.setPen(QColor(255, 255, 255))
        p.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(node.player_idx))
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
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        p.drawText(QRectF(x + 7, y + 2, w * 0.62, h - 4),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   action.label())
        # Frequency %
        p.setFont(QFont("Segoe UI", 8))
        p.drawText(QRectF(x + 4, y + 2, w - 8, h - 4),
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
        self.resize(1260, 700)
        self._actions        = actions
        self._current_ranges = current_ranges
        self._hero_name      = hero_name
        self._board          = board or []
        self._initial_stacks = initial_stacks or {}
        self._nodes: List[_SolverNode] = []
        self._sel_node:   Optional[_SolverNode]   = None
        self._sel_action: Optional[_SolverAction] = None
        self._build_ui()
        self._rebuild()

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):
        from poker_widgets import RangeGridWidget
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Left: tree canvas ──────────────────────────────────────────────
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
        tb.addStretch()
        lv.addLayout(tb)

        self._canvas = _TreeCanvas([], board=self._board)
        self._canvas.nodeClicked.connect(self._on_node)
        self._canvas.actionClicked.connect(self._on_action)

        scroll = QScrollArea()
        scroll.setWidget(self._canvas)
        scroll.setWidgetResizable(False)
        scroll.setStyleSheet("QScrollArea { border:1px solid #333; }")
        lv.addWidget(scroll, 1)

        root.addWidget(left, 7)

        # ── Right: detail panel ───────────────────────────────────────────
        right = QWidget()
        right.setFixedWidth(310)
        right.setStyleSheet("background:#1a1a1a;")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 10, 8, 8)
        rv.setSpacing(8)

        self._lbl_info = QLabel("Click a node or action")
        self._lbl_info.setStyleSheet("color:#aaa; font-size:9pt;")
        self._lbl_info.setWordWrap(True)
        rv.addWidget(self._lbl_info)

        # Frequency row
        freq_row = QHBoxLayout()
        freq_row.addWidget(QLabel("Frequency:"))
        self._spin_freq = QDoubleSpinBox()
        self._spin_freq.setRange(0.0, 100.0)
        self._spin_freq.setDecimals(1)
        self._spin_freq.setSuffix("  %")
        self._spin_freq.setEnabled(False)
        self._spin_freq.setStyleSheet("color:#eee; background:#2a2a2a;")
        self._spin_freq.valueChanged.connect(self._on_freq_changed)
        freq_row.addWidget(self._spin_freq)
        rv.addLayout(freq_row)

        # Range label
        self._lbl_range = QLabel("Hands reaching this node:")
        self._lbl_range.setStyleSheet("color:#888; font-size:8pt;")
        rv.addWidget(self._lbl_range)

        # Range grid — editable when an action is selected
        self._range_grid = RangeGridWidget()
        self._range_grid.setFixedSize(278, 278)
        self._range_grid.cellDirectlyChanged.connect(self._on_grid_changed)
        rv.addWidget(self._range_grid)

        rv.addStretch()

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        rv.addWidget(btn_close)

        root.addWidget(right)

    # ── Logic ─────────────────────────────────────────────────────────────

    def _rebuild(self):
        self._nodes = _build_solver_tree(
            self._actions, self._hero_name, self._initial_stacks)
        self._canvas.set_nodes(self._nodes, board=self._board)

    # -- Range propagation -------------------------------------------------

    def _entering_range_grid(self, node: _SolverNode) -> List[List[float]]:
        """
        Return the 13×13 grid of hands that *enter* this node for this player.
        Walk the parent_action chain collecting only actions made by the same
        player; the most recent one with user-assigned range_weights determines
        which hands carried through.  Falls back to the player's full range.
        """
        # Collect ancestor actual-actions from root → this node
        chain: List[_SolverAction] = []
        action = node.parent_action
        while action is not None:
            chain.append(action)
            pnode = action.parent_node
            if pnode is not None:
                action = pnode.parent_action
            else:
                break
        chain.reverse()   # root-first

        # Start with THIS player's full range
        base: Dict[str, float] = dict(self._current_ranges.get(node.player, {}))

        # Only apply range assignments made by the same player
        for a in chain:
            if a.range_weights and a.parent_node is not None \
                    and a.parent_node.player == node.player:
                base = dict(a.range_weights)

        return _range_dict_to_grid(base)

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
        self._lbl_range.setText("Hands reaching this node:")
        self._lbl_info.setText(
            f"<b style='color:#7af'>{node.player}</b> "
            f"({node.street.capitalize()})  "
            f"&nbsp;Pot: <b>${node.pot:.2f}</b>")
        self._range_grid.set_weights(self._entering_range_grid(node))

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
        self._lbl_range.setText("Hands playing this action (click to edit):")
        if action.range_weights:
            self._range_grid.set_weights(_range_dict_to_grid(action.range_weights))
        else:
            # Default: show entering range so user can deselect hands
            self._range_grid.set_weights(self._entering_range_grid(node))

    def _on_grid_changed(self, cells: list, weight: float):
        """User clicked/dragged cells in the grid — save to selected action."""
        if self._sel_action is None:
            return
        grid = self._range_grid._weights   # access internal weights
        self._sel_action.range_weights = self._grid_to_range_dict(grid)
        self._canvas.update()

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
        {'player_name': 'BTN',  'action_type': 'post_sb', 'amount': 0.25, 'street': 'preflop'},
        {'player_name': 'Hero', 'action_type': 'post_bb', 'amount': 0.50, 'street': 'preflop'},
        {'player_name': 'UTG',  'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'HJ',   'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'CO',   'action_type': 'fold',    'amount': 0,    'street': 'preflop'},
        {'player_name': 'BTN',  'action_type': 'raise',   'amount': 1.50, 'total_bet': 1.50, 'street': 'preflop'},
        {'player_name': 'Hero', 'action_type': 'call',    'amount': 1.00, 'street': 'preflop'},
        {'player_name': 'Hero', 'action_type': 'check',   'amount': 0,    'street': 'flop'},
        {'player_name': 'BTN',  'action_type': 'bet',     'amount': 1.25, 'street': 'flop'},
    ]

    _test_stacks = {'Hero': 100.0, 'BTN': 100.0}
    _test_board  = ['Ah', 'Kd', '7c']

    dlg = SolverTreeDialog(
        actions=_test_actions,
        current_ranges={},
        hero_name='Hero',
        board=_test_board,
        initial_stacks=_test_stacks,
    )
    dlg.show()
    sys.exit(app.exec())
