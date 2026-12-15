#!/usr/bin/env python3
"""
Custom GUI widgets and components for poker analyzer (PySide6)
"""

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout,
    QGroupBox, QLabel, QPushButton, QLineEdit, QDateEdit,
    QDoubleSpinBox, QTableWidget, QTableWidgetItem, QTextEdit,
    QWidget, QHeaderView, QProgressBar, QMessageBox, QFileDialog,
    QAbstractItemView, QTableView, QTreeWidget, QTreeWidgetItem,
    QComboBox, QScrollArea, QSplitter, QCheckBox, QSlider, QSizePolicy, QCompleter,
    QFrame, QLayout
)
from PySide6.QtCore import (
    Qt, QDate, QRect, QRectF, QPoint, QPointF, QSize, Signal, QSortFilterProxyModel, QTimer, QThread
)
from PySide6.QtGui import (
    QStandardItemModel, QStandardItem, QColor, QPainter, QPen, QFont, QBrush,
    QLinearGradient, QRadialGradient, QPainterPath, QValidator
)
from typing import Dict, Optional, List, Callable, Set, Tuple
from datetime import datetime
import csv
import math

from poker_ranges import (
    HAND_GRID, HAND_COMBOS, RANKS, RANK_ORDER, SUITS, HAND_GRID_INDEX,
    cards_to_canonical, get_available_combos, classify_holding,
    TheoreticalRanges, RangeNarrower, HybridRangeEngine, calc_range_distribution,
    range_to_str, str_to_weights, preflop_facing,
)


class HandDetailDialog(QDialog):
    """Pop-up dialog to show detailed hand information."""

    def __init__(self, parent, hand_data: Dict, title: str = "Hand Details",
                 connection_string_getter: Optional[Callable] = None,
                 hand_ids: Optional[List[str]] = None,
                 hand_index: int = 0,
                 hand_detail_fetcher: Optional[Callable] = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1300, 800)
        self.setModal(True)
        self._get_conn_str = connection_string_getter

        # Hand list navigation state
        self._hand_ids = hand_ids or []
        self._hand_index = hand_index
        self._hand_detail_fetcher = hand_detail_fetcher  # callable(hand_id) -> Dict

        # Persistent top-level layout
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(4, 4, 4, 4)
        self._main_layout.setSpacing(2)

        # Build persistent hand nav bar (survives hand changes)
        if self._hand_ids and len(self._hand_ids) > 1:
            hand_nav = QHBoxLayout()
            hand_nav.setContentsMargins(0, 0, 0, 2)
            hand_nav.setSpacing(2)

            self._btn_first_hand = QPushButton("|<")
            self._btn_first_hand.setFixedSize(32, 24)
            self._btn_first_hand.clicked.connect(self._first_hand)
            hand_nav.addWidget(self._btn_first_hand)

            self._btn_prev_hand = QPushButton("<")
            self._btn_prev_hand.setFixedSize(32, 24)
            self._btn_prev_hand.clicked.connect(self._prev_hand)
            hand_nav.addWidget(self._btn_prev_hand)

            self._hand_nav_label = QLabel()
            self._hand_nav_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._hand_nav_label.setStyleSheet("font-weight: bold; font-size: 10px;")
            hand_nav.addWidget(self._hand_nav_label, stretch=1)

            self._btn_next_hand = QPushButton(">")
            self._btn_next_hand.setFixedSize(32, 24)
            self._btn_next_hand.clicked.connect(self._next_hand)
            hand_nav.addWidget(self._btn_next_hand)

            self._btn_last_hand = QPushButton(">|")
            self._btn_last_hand.setFixedSize(32, 24)
            self._btn_last_hand.clicked.connect(self._last_hand)
            hand_nav.addWidget(self._btn_last_hand)

            self._main_layout.addLayout(hand_nav)

        # Content widget placeholder (replaced on each hand change)
        self._content_widget = None

        self._load_hand_data(hand_data)

    def _load_hand_data(self, hand_data: Dict):
        """Initialize or reinitialize all state from hand data and build/rebuild UI."""
        is_rebuild = self._content_widget is not None
        self.hand_data = hand_data

        # Replay state
        self._actions = self._build_action_list()
        self._action_index = -1
        hand_info = hand_data.get('hand_info', {})
        board_str = hand_info.get('board_cards', '') or ''
        self._all_board_cards = PokerTableWidget._parse_cards(board_str)
        self._all_board_card_strs = [c.strip() for c in board_str.split(',') if c.strip()] if board_str else []
        self._tree_action_items = []

        # Range estimation state
        self._opponent_info = {}
        self._hero_info = {}
        self._opponent_engines = {}
        self._hero_engine = HybridRangeEngine(None)
        self._showdown_data_loaded = False
        self._locked_ranges = {}
        self._current_ranges: Dict[str, Dict[str, float]] = {}  # last computed range per player
        # Increment version to invalidate any in-flight showdown workers
        self._hand_version = getattr(self, '_hand_version', 0) + 1

        # Equity calculation state
        self._equity_version = getattr(self, '_equity_version', 0) + 1
        if not hasattr(self, '_equity_workers'):
            self._equity_workers = []
        if not hasattr(self, '_equity_timer'):
            self._equity_timer = QTimer(self)
            self._equity_timer.setSingleShot(True)
            self._equity_timer.setInterval(200)
            self._equity_timer.timeout.connect(self._run_equity_calc)

        self._compute_player_info()

        if is_rebuild:
            # Update existing widgets in place (no destroy/recreate)
            self._table_widget.set_hand_data(hand_data)
            self._rebuild_action_tree()
            self._hero_panel.clear_range()
            self._opponent_panel.clear_range()
            opponents = sorted(self._opponent_info.keys())
            self._opponent_panel.set_opponents(opponents)
            self._go_to_action(-1)
            self._update_hand_nav()
            self._initialize_ranges()
            if self._get_conn_str:
                self._load_showdown_data()
        else:
            self._build_ui()
            self._update_hand_nav()
            self._initialize_ranges()
            if self._get_conn_str:
                self._load_showdown_data()

    def _build_ui(self):
        # Build into a content widget (not directly on self)
        self._content_widget = QWidget()
        layout = QVBoxLayout(self._content_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        # Main vertical splitter: top (table+tree) / bottom (ranges)
        main_splitter = QSplitter(Qt.Orientation.Vertical)

        # --- Top widget: poker table (left) + nav+tree (right) ---
        top_widget = QWidget()
        top_layout = QHBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)

        self._table_widget = PokerTableWidget(self, hand_data=self.hand_data)
        top_layout.addWidget(self._table_widget, stretch=3)

        # Right column: navigation bar above tree
        right_widget = QWidget()
        right_column = QVBoxLayout(right_widget)
        right_column.setContentsMargins(0, 0, 0, 0)
        right_column.setSpacing(2)

        # Navigation controls
        nav_layout = QHBoxLayout()
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(2)

        self._btn_first = QPushButton("|<")
        self._btn_first.setFixedSize(32, 24)
        self._btn_first.clicked.connect(self._first_action)
        nav_layout.addWidget(self._btn_first)

        self._btn_prev = QPushButton("<")
        self._btn_prev.setFixedSize(32, 24)
        self._btn_prev.clicked.connect(self._prev_action)
        nav_layout.addWidget(self._btn_prev)

        self._action_label = QLabel("Initial deal")
        self._action_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._action_label.setStyleSheet("font-weight: bold; font-size: 9px; padding: 2px;")
        nav_layout.addWidget(self._action_label, stretch=1)

        self._btn_next = QPushButton(">")
        self._btn_next.setFixedSize(32, 24)
        self._btn_next.clicked.connect(self._next_action)
        nav_layout.addWidget(self._btn_next)

        self._btn_last = QPushButton(">|")
        self._btn_last.setFixedSize(32, 24)
        self._btn_last.clicked.connect(self._last_action)
        nav_layout.addWidget(self._btn_last)

        right_column.addLayout(nav_layout)

        self._tree = self._build_action_tree()
        right_column.addWidget(self._tree, stretch=1)

        top_layout.addWidget(right_widget, stretch=2)

        main_splitter.addWidget(top_widget)

        # --- Bottom widget: range panels ---
        bottom_widget = QWidget()
        range_layout = QHBoxLayout(bottom_widget)
        range_layout.setContentsMargins(0, 0, 0, 0)

        self._hero_panel = EditableRangePanel(mode='hero')
        self._hero_panel.cellWeightChanged.connect(
            lambda r, c, w: self._on_cell_weight_changed('Hero', r, c, w))
        self._hero_panel.streetLockChanged.connect(
            lambda st, locked: self._on_street_lock('Hero', st, locked))
        range_layout.addWidget(self._hero_panel)

        self._opponent_panel = EditableRangePanel(mode='opponent')
        self._opponent_panel.cellWeightChanged.connect(
            lambda r, c, w: self._on_cell_weight_changed(self._opponent_panel.current_opponent(), r, c, w))
        self._opponent_panel.streetLockChanged.connect(
            lambda st, locked: self._on_street_lock(self._opponent_panel.current_opponent(), st, locked))
        self._opponent_panel.playerChanged.connect(self._on_opponent_selected)
        range_layout.addWidget(self._opponent_panel)

        main_splitter.addWidget(bottom_widget)

        # Set initial proportions: 55% table, 45% ranges
        main_splitter.setStretchFactor(0, 55)
        main_splitter.setStretchFactor(1, 45)

        layout.addWidget(main_splitter, stretch=1)

        # Close button
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        # Add content widget to the persistent main layout
        self._main_layout.addWidget(self._content_widget, stretch=1)

        # Start at initial state
        self._go_to_action(-1)

    @staticmethod
    def _format_cards_with_suits(cards_str: str) -> str:
        """Convert comma-separated cards like 'Ad,8d,Ts' to 'A♦ 8♦ T♠'."""
        suit_map = {'h': '\u2665', 'd': '\u2666', 'c': '\u2663', 's': '\u2660'}
        if not cards_str or not cards_str.strip():
            return ''
        parts = []
        for c in cards_str.split(','):
            c = c.strip()
            if len(c) >= 2:
                rank = c[:-1]
                suit = c[-1]
                parts.append(rank + suit_map.get(suit, suit))
        return ' '.join(parts)

    def _build_action_list(self) -> list:
        """Build flat ordered list of all actions (blinds first, then street actions)."""
        actions = self.hand_data.get('actions', [])
        blind_actions = []
        street_actions = []
        for action in actions:
            action_type = action.get('action_type', '')
            if action_type in ('post_sb', 'post_bb'):
                blind_actions.append(action)
            else:
                street_actions.append(action)
        return blind_actions + street_actions

    @staticmethod
    def _format_action_text(action) -> str:
        """Format an action dict into display text."""
        player = action.get('player_name', '')
        action_type = action.get('action_type', '')
        amount = float(action.get('amount', 0) or 0)
        if action_type == 'post_sb':
            return f"{player} posts small blind ${amount:.2f}"
        elif action_type == 'post_bb':
            return f"{player} posts big blind ${amount:.2f}"
        elif action_type == 'fold':
            return f"{player} folds"
        elif action_type == 'check':
            return f"{player} checks"
        elif action_type == 'call':
            return f"{player} calls ${amount:.2f}"
        elif action_type == 'bet':
            return f"{player} bets ${amount:.2f}"
        elif action_type == 'raise':
            total_bet = float(action.get('total_bet', 0) or 0)
            return f"{player} raises to ${total_bet:.2f}"
        else:
            return f"{player} {action_type}s"

    def _build_action_tree(self) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setIndentation(20)

        hand_info = self.hand_data.get('hand_info', {})
        players = self.hand_data.get('players', [])
        actions = self.hand_data.get('actions', [])

        hand_id = hand_info.get('hand_id', 'N/A')
        sb = float(hand_info.get('small_blind', 0) or 0)
        bb = float(hand_info.get('big_blind', 0) or 0)
        board_str = hand_info.get('board_cards', '') or ''

        # Find hero cards
        hero_cards = ''
        for p in players:
            if p.get('player_name') == 'Hero' and p.get('hole_cards'):
                hero_cards = p['hole_cards']
                break

        hero_cards_fmt = self._format_cards_with_suits(hero_cards)

        # Format timestamp
        timestamp = hand_info.get('game_timestamp', '')
        if timestamp:
            if isinstance(timestamp, datetime):
                ts_str = timestamp.strftime('%m/%d/%Y %H:%M:%S')
            else:
                ts_str = str(timestamp)
        else:
            ts_str = ''

        # Root node
        root_text = f"Hand {hand_id}"
        if hero_cards_fmt:
            root_text += f" ({hero_cards_fmt})"
        if ts_str:
            root_text += f"  {ts_str}"
        root = QTreeWidgetItem(tree, [root_text])

        # Game info node
        game_node = QTreeWidgetItem(root, [f"Hold'em No Limit ${sb:.2f}/${bb:.2f}"])
        for p in players:
            seat = p.get('seat_number', '?')
            name = p.get('player_name', '?')
            stack = float(p.get('starting_stack', 0) or 0)
            QTreeWidgetItem(game_node, [f"Seat{seat}: {name} ${stack:.2f}"])

        # Parse board cards into per-street lists
        board_cards = [c.strip() for c in board_str.split(',') if c.strip()] if board_str else []

        # Separate actions by street and collect blinds
        blind_actions = []
        street_actions = {}  # street_name -> list of actions
        street_order = []
        for action in actions:
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            if action_type in ('post_sb', 'post_bb'):
                blind_actions.append(action)
            else:
                if street not in street_actions:
                    street_actions[street] = []
                    street_order.append(street)
                street_actions[street].append(action)

        # Track action index — matches self._actions ordering (blinds first, then street)
        action_idx = 0
        self._tree_action_items = []

        # Blinds node
        if blind_actions:
            blinds_node = QTreeWidgetItem(root, ["Blinds"])
            for action in blind_actions:
                text = self._format_action_text(action)
                item = QTreeWidgetItem(blinds_node, [text])
                item.setData(0, Qt.ItemDataRole.UserRole, action_idx)
                self._tree_action_items.append((item, action_idx))
                action_idx += 1

        # Street nodes
        last_street_node = None
        for street in street_order:
            # Build street header with board cards
            street_title = street.title()
            if street == 'flop' and len(board_cards) >= 3:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:3]))
                street_title = f"Flop ({cards_fmt})"
            elif street == 'turn' and len(board_cards) >= 4:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:4]))
                street_title = f"Turn ({cards_fmt})"
            elif street == 'river' and len(board_cards) >= 5:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:5]))
                street_title = f"River ({cards_fmt})"

            street_node = QTreeWidgetItem(root, [street_title])
            for action in street_actions[street]:
                text = self._format_action_text(action)
                item = QTreeWidgetItem(street_node, [text])
                item.setData(0, Qt.ItemDataRole.UserRole, action_idx)
                self._tree_action_items.append((item, action_idx))
                action_idx += 1
            last_street_node = street_node

        # Check for showdown
        showdown_players = [p for p in players if p.get('final_hand')]
        has_showdown = len(showdown_players) > 0

        # Win step index = total actions + 1 (after showdown step)
        win_step_idx = action_idx + 1

        # If no showdown, add "wins" line(s) to last street
        if not has_showdown and last_street_node is not None:
            winners = [p for p in players if float(p.get('net_result', 0) or 0) > 0]
            for w in winners:
                name = w.get('player_name', '')
                net = float(w.get('net_result', 0) or 0)
                item = QTreeWidgetItem(last_street_node, [f"{name} wins ${net:.2f}"])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))

        # Show down node
        if has_showdown:
            showdown_node = QTreeWidgetItem(root, ["Show down"])
            showdown_node.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
            for p in showdown_players:
                name = p.get('player_name', '')
                final_hand = p.get('final_hand', '')
                QTreeWidgetItem(showdown_node, [f"{name} shows {final_hand}."])
            # Add win lines under showdown
            winners = [p for p in players if float(p.get('net_result', 0) or 0) > 0]
            for w in winners:
                name = w.get('player_name', '')
                net = float(w.get('net_result', 0) or 0)
                item = QTreeWidgetItem(showdown_node, [f"{name} wins ${net:.2f}"])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))

        tree.expandAll()
        tree.itemClicked.connect(self._on_tree_clicked)
        return tree

    def _rebuild_action_tree(self):
        """Repopulate the existing tree widget with new hand data (no widget recreation)."""
        tree = self._tree
        tree.clear()
        self._tree_action_items = []

        hand_info = self.hand_data.get('hand_info', {})
        players = self.hand_data.get('players', [])
        actions = self.hand_data.get('actions', [])

        hand_id = hand_info.get('hand_id', 'N/A')
        sb = float(hand_info.get('small_blind', 0) or 0)
        bb = float(hand_info.get('big_blind', 0) or 0)
        board_str = hand_info.get('board_cards', '') or ''

        hero_cards = ''
        for p in players:
            if p.get('player_name') == 'Hero' and p.get('hole_cards'):
                hero_cards = p['hole_cards']
                break

        hero_cards_fmt = self._format_cards_with_suits(hero_cards)

        timestamp = hand_info.get('game_timestamp', '')
        if timestamp:
            if isinstance(timestamp, datetime):
                ts_str = timestamp.strftime('%m/%d/%Y %H:%M:%S')
            else:
                ts_str = str(timestamp)
        else:
            ts_str = ''

        root_text = f"Hand {hand_id}"
        if hero_cards_fmt:
            root_text += f" ({hero_cards_fmt})"
        if ts_str:
            root_text += f"  {ts_str}"
        root = QTreeWidgetItem(tree, [root_text])

        game_node = QTreeWidgetItem(root, [f"Hold'em No Limit ${sb:.2f}/${bb:.2f}"])
        for p in players:
            seat = p.get('seat_number', '?')
            name = p.get('player_name', '?')
            stack = float(p.get('starting_stack', 0) or 0)
            QTreeWidgetItem(game_node, [f"Seat{seat}: {name} ${stack:.2f}"])

        board_cards = [c.strip() for c in board_str.split(',') if c.strip()] if board_str else []

        blind_actions = []
        street_actions = {}
        street_order = []
        for action in actions:
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            if action_type in ('post_sb', 'post_bb'):
                blind_actions.append(action)
            else:
                if street not in street_actions:
                    street_actions[street] = []
                    street_order.append(street)
                street_actions[street].append(action)

        action_idx = 0

        if blind_actions:
            blinds_node = QTreeWidgetItem(root, ["Blinds"])
            for action in blind_actions:
                text = self._format_action_text(action)
                item = QTreeWidgetItem(blinds_node, [text])
                item.setData(0, Qt.ItemDataRole.UserRole, action_idx)
                self._tree_action_items.append((item, action_idx))
                action_idx += 1

        last_street_node = None
        for street in street_order:
            street_title = street.title()
            if street == 'flop' and len(board_cards) >= 3:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:3]))
                street_title = f"Flop ({cards_fmt})"
            elif street == 'turn' and len(board_cards) >= 4:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:4]))
                street_title = f"Turn ({cards_fmt})"
            elif street == 'river' and len(board_cards) >= 5:
                cards_fmt = self._format_cards_with_suits(','.join(board_cards[:5]))
                street_title = f"River ({cards_fmt})"

            street_node = QTreeWidgetItem(root, [street_title])
            for action in street_actions[street]:
                text = self._format_action_text(action)
                item = QTreeWidgetItem(street_node, [text])
                item.setData(0, Qt.ItemDataRole.UserRole, action_idx)
                self._tree_action_items.append((item, action_idx))
                action_idx += 1
            last_street_node = street_node

        showdown_players = [p for p in players if p.get('final_hand')]
        has_showdown = len(showdown_players) > 0
        win_step_idx = action_idx + 1

        if not has_showdown and last_street_node is not None:
            winners = [p for p in players if float(p.get('net_result', 0) or 0) > 0]
            for w in winners:
                name = w.get('player_name', '')
                net = float(w.get('net_result', 0) or 0)
                item = QTreeWidgetItem(last_street_node, [f"{name} wins ${net:.2f}"])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))

        if has_showdown:
            showdown_node = QTreeWidgetItem(root, ["Show down"])
            showdown_node.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
            for p in showdown_players:
                name = p.get('player_name', '')
                final_hand = p.get('final_hand', '')
                QTreeWidgetItem(showdown_node, [f"{name} shows {final_hand}."])
            winners = [p for p in players if float(p.get('net_result', 0) or 0) > 0]
            for w in winners:
                name = w.get('player_name', '')
                net = float(w.get('net_result', 0) or 0)
                item = QTreeWidgetItem(showdown_node, [f"{name} wins ${net:.2f}"])
                item.setData(0, Qt.ItemDataRole.UserRole, win_step_idx)
                self._tree_action_items.append((item, win_step_idx))

        tree.expandAll()

    # ---- replay navigation ----

    def _on_tree_clicked(self, item):
        """Handle click on a tree action item to jump to that action."""
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None:
            # Auto-select opponent if this action belongs to a non-Hero player
            if 0 <= idx < len(self._actions):
                player = self._actions[idx].get('player_name', '')
                if player and player != 'Hero' and player in self._opponent_info:
                    self._opponent_panel.select_opponent(player)
            self._go_to_action(idx)

    def _go_to_action(self, target_index: int):
        """Core replay: reset table then replay actions 0..target_index.

        Special indices:
          -1 = initial deal (before any action)
          len(self._actions)     = showdown (all bets swept to center)
          len(self._actions) + 1 = win (chips pushed toward winner)
        """
        self._action_index = target_index
        num_actions = len(self._actions)

        # Reset table to initial state
        self._table_widget.reset_players()

        # Initialize player stacks from starting stacks
        player_stacks: Dict[str, float] = {}
        for p in self.hand_data.get('players', []):
            name = p.get('player_name', '')
            player_stacks[name] = float(p.get('starting_stack', 0) or 0)

        if target_index < 0:
            # Initial deal — no actions applied
            self._action_label.setText("Initial deal")
            self._update_nav_buttons()
            self._highlight_tree_item()
            self._refresh_all_ranges()
            return

        main_pot = 0.0
        player_bets: Dict[str, float] = {}
        current_street = ''

        # Replay all real actions (cap at last real index)
        replay_end = min(target_index, num_actions - 1)

        for i in range(replay_end + 1):
            action = self._actions[i]
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            player = action.get('player_name', '')
            amount = float(action.get('amount', 0) or 0)

            # On street change, sweep current bets into main pot
            if street and street != current_street:
                main_pot += sum(player_bets.values())
                player_bets.clear()
                current_street = street
                if street == 'flop':
                    self._table_widget.set_board_cards(self._all_board_cards[:3])
                elif street == 'turn':
                    self._table_widget.set_board_cards(self._all_board_cards[:4])
                elif street == 'river':
                    self._table_widget.set_board_cards(self._all_board_cards[:5])

            # Process action effects
            if action_type == 'fold':
                self._table_widget.set_player_folded(player)
            elif action_type in ('bet', 'call', 'raise', 'post_sb', 'post_bb'):
                player_bets[player] = player_bets.get(player, 0) + amount
                player_stacks[player] = player_stacks.get(player, 0) - amount

        is_showdown = target_index >= num_actions
        is_win = target_index >= num_actions + 1

        # Showdown and win both sweep bets to center
        if is_showdown:
            main_pot += sum(player_bets.values())
            player_bets.clear()
            if self._all_board_cards:
                self._table_widget.set_board_cards(self._all_board_cards)

        # Push bet state to table widget
        self._table_widget.set_main_pot(main_pot)
        for name, bet in player_bets.items():
            self._table_widget.set_player_bet(name, bet)

        total_pot = main_pot + sum(player_bets.values())
        self._table_widget.set_pot_size(total_pot)

        # Win step: pot moves from center to winner
        if is_win:
            # Clear center pot — chips have moved to the winner
            self._table_widget.set_pot_size(0)
            self._table_widget.set_main_pot(0)

            players = self.hand_data.get('players', [])
            winner_names = [
                p.get('player_name', '')
                for p in players
                if float(p.get('net_result', 0) or 0) > 0
            ]
            # Fallback: find winner as highest net_result if none are positive
            if not winner_names:
                best = max(players, key=lambda p: float(p.get('net_result', 0) or 0), default=None)
                if best:
                    winner_names = [best.get('player_name', '')]
            if winner_names and total_pot > 0:
                share = total_pot / len(winner_names)
                for name in winner_names:
                    self._table_widget.set_player_winnings(name, share)
                    player_stacks[name] = player_stacks.get(name, 0) + share
                win_text = ", ".join(f"{n} wins ${share:.2f}" for n in winner_names)
            else:
                win_text = "Win"
            self._table_widget.set_active_player(None)
            self._action_label.setText(win_text)
        elif is_showdown:
            self._table_widget.set_active_player(None)
            self._action_label.setText("Showdown")
        else:
            last_action = self._actions[target_index]
            self._table_widget.set_active_player(last_action.get('player_name', ''))
            self._action_label.setText(
                f"({target_index + 1}/{num_actions}) "
                f"{self._format_action_text(last_action)}"
            )

        # Push updated stacks to table widget
        for name, stack in player_stacks.items():
            self._table_widget.set_player_stack(name, stack)

        self._update_nav_buttons()
        self._highlight_tree_item()
        self._refresh_all_ranges()

    def _next_action(self):
        # Allow stepping to showdown (len) and win (len+1)
        if self._action_index < len(self._actions) + 1:
            self._go_to_action(self._action_index + 1)

    def _prev_action(self):
        if self._action_index >= 0:
            self._go_to_action(self._action_index - 1)

    def _first_action(self):
        self._go_to_action(-1)

    def _last_action(self):
        if self._actions:
            # Jump to win step (two past last action)
            self._go_to_action(len(self._actions) + 1)

    # ---- hand-level navigation ----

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
        self._load_hand_data(details)

    def _update_hand_nav(self):
        """Update the hand navigation label and button states."""
        if not hasattr(self, '_hand_nav_label'):
            return
        total = len(self._hand_ids)
        current = self._hand_index + 1
        self._hand_nav_label.setText(f"Hand {current} of {total}")
        self._btn_first_hand.setEnabled(self._hand_index > 0)
        self._btn_prev_hand.setEnabled(self._hand_index > 0)
        self._btn_next_hand.setEnabled(self._hand_index < total - 1)
        self._btn_last_hand.setEnabled(self._hand_index < total - 1)

    def _update_nav_buttons(self):
        """Enable/disable navigation buttons based on current position."""
        at_start = self._action_index == -1
        at_end = self._action_index >= len(self._actions) + 1  # win step is the end
        self._btn_first.setEnabled(not at_start)
        self._btn_prev.setEnabled(not at_start)
        self._btn_next.setEnabled(not at_end)
        self._btn_last.setEnabled(not at_end)

    def _highlight_tree_item(self):
        """Bold + highlight the current action in the tree, reset others."""
        normal_font = QFont()
        bold_font = QFont()
        bold_font.setBold(True)

        for item, idx in self._tree_action_items:
            if idx == self._action_index:
                item.setFont(0, bold_font)
                item.setBackground(0, QColor(255, 215, 0, 80))
                # Ensure item is visible and selected
                self._tree.scrollToItem(item)
            else:
                item.setFont(0, normal_font)
                item.setBackground(0, QColor(0, 0, 0, 0))

    # ---- range estimation helpers ----

    def _compute_player_info(self):
        """Build info dicts for Hero and all opponents: position, seat, known hole cards."""
        hand_info = self.hand_data.get('hand_info', {})
        players = self.hand_data.get('players', [])
        button_seat = int(hand_info.get('button_seat', 0) or 0)
        occupied_seats = [int(p.get('seat_number', 0)) for p in players]

        for p in players:
            name = p.get('player_name', '')
            seat = int(p.get('seat_number', 0))
            position = TheoreticalRanges.get_position(seat, button_seat, occupied_seats)
            hole_cards = p.get('hole_cards', '') or ''
            info = {'seat': seat, 'position': position, 'hole_cards': hole_cards}
            if name == 'Hero':
                self._hero_info = info
            else:
                self._opponent_info[name] = info

    def _initialize_ranges(self):
        """Create initial HybridRangeEngine per player (theoretical only).
        Showdown data will be loaded asynchronously if DB available."""
        # Hero panel setup
        hero_pos = self._hero_info.get('position', '?')
        self._hero_panel.set_player_label(f"Hero ({hero_pos})")
        self._hero_engine = HybridRangeEngine(None)

        # Opponent panel setup
        opponent_names = list(self._opponent_info.keys())
        self._opponent_panel.set_opponents(opponent_names)
        for name in opponent_names:
            self._opponent_engines[name] = HybridRangeEngine(None)

        # Determine which streets exist in this hand
        available_streets = self._get_available_streets()
        self._hero_panel.set_lock_buttons_enabled(available_streets)
        self._opponent_panel.set_lock_buttons_enabled(available_streets)

        # Trigger initial range display
        if opponent_names:
            self._on_opponent_selected(opponent_names[0])

    def _load_showdown_data(self):
        """Fetch opponent showdown data from DB in a background thread."""
        conn_str = self._get_conn_str() if self._get_conn_str else None
        if not conn_str:
            return

        from poker_database import OpponentAnalysisQuery
        from PySide6.QtCore import QThread, Signal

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
                    # Convert to canonical hands with counts
                    canon_counts: Dict[str, int] = {}
                    for row in rows:
                        hc = row.get('hole_cards', '')
                        if hc and ',' in hc:
                            parts = hc.split(',')
                            if len(parts) == 2:
                                c = cards_to_canonical(parts[0].strip(), parts[1].strip())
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
            lambda results, v=version: self._on_showdown_data_loaded(results, v))
        # Keep reference so it isn't garbage collected while running
        if not hasattr(self, '_showdown_workers'):
            self._showdown_workers = []
        self._showdown_workers.append(worker)
        worker.start()

    def _on_showdown_data_loaded(self, results: Dict, version: int):
        """Replace engines with hybrid versions using real showdown data."""
        # Ignore stale results from a previous hand
        if version != self._hand_version:
            return
        for name, showdown_list in results.items():
            self._opponent_engines[name] = HybridRangeEngine(showdown_list if showdown_list else None)
        self._showdown_data_loaded = True
        self._update_range_for_player('Hero')
        opponent = self._opponent_panel.current_opponent()
        if opponent:
            self._update_range_for_player(opponent)

    def _on_opponent_selected(self, name: str):
        """Handle opponent change in the dropdown."""
        self._update_range_for_player(name)
        self._update_lock_button_states()
        self._trigger_equity_calc()

    def _refresh_all_ranges(self):
        """Update range displays for both Hero and current opponent."""
        self._update_range_for_player('Hero')
        opponent = self._opponent_panel.current_opponent()
        if opponent:
            self._update_range_for_player(opponent)
        self._update_lock_button_states()
        self._trigger_equity_calc()

    def _get_current_street(self) -> str:
        """Determine the current street from the action index."""
        current = 'preflop'
        num_actions = len(self._actions)
        replay_end = min(self._action_index, num_actions - 1)
        for i in range(replay_end + 1):
            street = self._actions[i].get('street', '').lower()
            if street:
                current = street
        return current

    def _get_available_streets(self) -> List[str]:
        """Return list of streets that have actions in this hand."""
        streets = {'preflop'}
        for action in self._actions:
            street = action.get('street', '').lower()
            if street:
                streets.add(street)
        return list(streets)

    def _get_hero_dead_cards(self) -> Set[str]:
        """Return Hero's hole cards as dead cards."""
        dead_cards: Set[str] = set()
        hc = self._hero_info.get('hole_cards', '')
        if hc:
            for c in hc.split(','):
                c = c.strip()
                if c:
                    dead_cards.add(c)
        return dead_cards

    def _on_street_lock(self, player_name: str, street: str, is_locked: bool):
        """Handle a lock button toggle for a player's street."""
        if is_locked:
            # Snapshot the current auto-computed range for this street
            snapshot = self._compute_range_at_street(player_name, street)
            self._locked_ranges.setdefault(player_name, {})[street] = snapshot
        else:
            # Unlock: remove the locked range
            if player_name in self._locked_ranges:
                self._locked_ranges[player_name].pop(street, None)
                if not self._locked_ranges[player_name]:
                    del self._locked_ranges[player_name]
        self._update_range_for_player(player_name)
        self._trigger_equity_calc()

    def _on_cell_weight_changed(self, player_name: str, row: int, col: int, weight: float):
        """Handle a weight change from the range grid slider."""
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

    def _compute_range_at_street(self, player_name: str, target_street: str) -> Dict[str, float]:
        """Compute the auto-narrowed range for a player at the END of a given street.

        Used to create snapshots when locking a street.
        """
        if player_name == 'Hero':
            info = self._hero_info
            engine = self._hero_engine
        else:
            info = self._opponent_info.get(player_name, {})
            engine = self._opponent_engines.get(player_name, HybridRangeEngine(None))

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

                # Check if this street (not the target) has a locked range to inject
                locked_for = self._locked_ranges.get(player_name, {})
                if current_street in locked_for and current_street != target_street:
                    narrower.set_range(locked_for[current_street])
                    street_locked = True
                else:
                    street_locked = False

            if street_locked:
                continue

            # Stop after target street
            if current_street == target_street:
                # Keep narrowing on this street
                pass
            elif self._street_order(current_street) > self._street_order(target_street):
                break

            if player != player_name:
                continue
            if action_type in ('post_sb', 'post_bb'):
                continue

            if current_street == 'preflop' or not current_street:
                narrower.apply_preflop_action(action_type, position, preflop_facing(self._actions, i))
            else:
                hand_info = self.hand_data.get('hand_info', {})
                pot_est = float(hand_info.get('pot_size', 0) or 0) * 0.5
                narrower.apply_postflop_action(
                    action_type, current_street, board_so_far,
                    pot_size=max(pot_est, 1.0), bet_amount=amount
                )

        return narrower.range

    @staticmethod
    def _street_order(street: str) -> int:
        return {'preflop': 0, 'flop': 1, 'turn': 2, 'river': 3}.get(street, -1)

    def _update_range_for_player(self, player_name: str):
        """Replay actions up to current index and update the appropriate range panel."""
        if player_name == 'Hero':
            info = self._hero_info
            engine = self._hero_engine
            panel = self._hero_panel
        else:
            info = self._opponent_info.get(player_name)
            if not info:
                self._opponent_panel.clear_range()
                return
            engine = self._opponent_engines.get(player_name, HybridRangeEngine(None))
            panel = self._opponent_panel

        position = info.get('position', 'UTG')
        dead_cards = self._get_hero_dead_cards()

        initial_range = engine.get_initial_range(position, 'open', 'none')
        narrower = RangeNarrower(initial_range, dead_cards)

        target_index = self._action_index
        num_actions = len(self._actions)
        replay_end = min(target_index, num_actions - 1)
        is_showdown = target_index >= num_actions

        current_street = ''
        board_so_far: List[str] = []
        street_locked = False

        for i in range(replay_end + 1):
            action = self._actions[i]
            action_type = action.get('action_type', '')
            street = action.get('street', '').lower()
            player = action.get('player_name', '')
            amount = float(action.get('amount', 0) or 0)

            # Track street transitions and add board cards as dead cards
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

                # Check if this new street has a locked range
                locked_for = self._locked_ranges.get(player_name, {})
                if current_street in locked_for:
                    narrower.set_range(locked_for[current_street])
                    street_locked = True
                else:
                    street_locked = False

            # Skip narrowing actions on locked streets
            if street_locked:
                continue

            # Only apply actions from the target player
            if player != player_name:
                continue
            if action_type in ('post_sb', 'post_bb'):
                continue

            if current_street == 'preflop' or not current_street:
                narrower.apply_preflop_action(action_type, position, preflop_facing(self._actions, i))
            else:
                hand_info = self.hand_data.get('hand_info', {})
                pot_est = float(hand_info.get('pot_size', 0) or 0) * 0.5
                narrower.apply_postflop_action(
                    action_type, current_street, board_so_far,
                    pot_size=max(pot_est, 1.0), bet_amount=amount
                )

        # Also check if the current (possibly preflop-only) street is locked
        # and we haven't transitioned yet (preflop lock case)
        locked_for = self._locked_ranges.get(player_name, {})
        effective_street = current_street or 'preflop'
        if effective_street in locked_for and not street_locked:
            narrower.set_range(locked_for[effective_street])

        # Store the current range for equity calculations
        self._current_ranges[player_name] = narrower.range

        grid_weights = narrower.get_grid_weights()
        stats = narrower.get_range_stats()
        top_hands = narrower.get_top_hands(15)
        source = engine.source_label()

        # Highlight actual hand at showdown if known
        highlight = None
        if is_showdown and info.get('hole_cards'):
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

        panel.update_range(grid_weights, stats, top_hands, source, highlight)

    # ---- Equity calculation ----

    def _get_current_board(self) -> List[str]:
        """Return board cards visible at the current action index."""
        current_street = ''
        num_actions = len(self._actions)
        replay_end = min(self._action_index, num_actions - 1)
        for i in range(replay_end + 1):
            street = self._actions[i].get('street', '').lower()
            if street:
                current_street = street
        # Showdown: show full board
        if self._action_index >= num_actions:
            return list(self._all_board_card_strs)
        if current_street == 'river':
            return self._all_board_card_strs[:5]
        elif current_street == 'turn':
            return self._all_board_card_strs[:4]
        elif current_street == 'flop':
            return self._all_board_card_strs[:3]
        return []

    def _trigger_equity_calc(self):
        """Start debounce timer for equity calculation; show '...' immediately."""
        self._equity_version += 1
        self._hero_panel.set_equity(None)
        self._opponent_panel.set_equity(None)
        # Show placeholder text
        self._hero_panel._equity_label.setText("Equity: calculating...")
        self._opponent_panel._equity_label.setText("Equity: calculating...")
        self._equity_timer.start()

    def _run_equity_calc(self):
        """Timer callback — launch equity worker with current state."""
        opponent = self._opponent_panel.current_opponent()
        if not opponent or opponent not in self._opponent_info:
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            return

        # Use the ranges already computed by _update_range_for_player
        hero_range = self._current_ranges.get('Hero', {})
        villain_range = self._current_ranges.get(opponent, {})

        if not hero_range or not villain_range:
            self._hero_panel.set_equity(None)
            self._opponent_panel.set_equity(None)
            return

        board = self._get_current_board()
        dead_cards = self._get_hero_dead_cards()

        # Check if hero's exact hole cards are known
        hero_hand = None
        hc = self._hero_info.get('hole_cards', '')
        if hc:
            parts = [c.strip() for c in hc.split(',') if c.strip()]
            if len(parts) == 2:
                hero_hand = (parts[0], parts[1])

        version = self._equity_version

        class _EquityWorker(QThread):
            resultReady = Signal(float, float, float, int)

            def __init__(self, h_range, v_range, brd, dead, h_hand, ver):
                super().__init__()
                self._h_range = h_range
                self._v_range = v_range
                self._board = brd
                self._dead = dead
                self._h_hand = h_hand
                self._version = ver

            def run(self):
                from poker_eval import calculate_equity
                h, v, t = calculate_equity(
                    self._h_range, self._v_range, self._board,
                    dead_cards=self._dead, hero_hand=self._h_hand,
                    num_trials=10000,
                )
                self.resultReady.emit(h, v, t, self._version)

        worker = _EquityWorker(hero_range, villain_range, board, dead_cards,
                               hero_hand, version)
        worker.resultReady.connect(self._on_equity_result)
        self._equity_workers.append(worker)
        worker.start()

    def _on_equity_result(self, hero_eq: float, villain_eq: float,
                          tie_pct: float, version: int):
        """Handle equity result from background worker."""
        if version != self._equity_version:
            return  # stale result
        self._hero_panel.set_equity(hero_eq * 100)
        self._opponent_panel.set_equity(villain_eq * 100)

    def _update_lock_button_states(self):
        """Sync lock button checked states with _locked_ranges for both panels."""
        for street in EditableRangePanel.STREET_NAMES:
            # Hero panel
            hero_locked = street in self._locked_ranges.get('Hero', {})
            self._hero_panel.set_street_lock_state(street, hero_locked)

            # Opponent panel
            opp = self._opponent_panel.current_opponent()
            opp_locked = street in self._locked_ranges.get(opp, {})
            self._opponent_panel.set_street_lock_state(street, opp_locked)


class FlowLayout(QLayout):
    """Lays widgets out left to right, wrapping onto the next line when the width runs out
    (so a wide row of filter sections doesn't force the window to be wide)."""

    def __init__(self, parent=None, h_spacing: int = 8, v_spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._h, self._v = h_spacing, v_spacing

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        # Preferred: everything on one line
        m = self.contentsMargins()
        items = [i for i in self._items if not i.isEmpty()]
        w = sum(i.sizeHint().width() for i in items) + self._h * max(len(items) - 1, 0)
        h = max((i.sizeHint().height() for i in items), default=0)
        return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = r.x(), r.y(), 0
        line = []          # (item, x, hint) for the current line, placed once its height is known

        def flush():
            if not test_only:
                for it, ix, hint in line:
                    it.setGeometry(QRect(QPoint(ix, y), QSize(hint.width(), line_h)))

        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if line and x + hint.width() > r.right() + 1:
                flush()
                x, y, line_h, line = r.x(), y + line_h + self._v, 0, []
            line.append((item, x, hint))
            x += hint.width() + self._h
            line_h = max(line_h, hint.height())
        flush()
        return y + line_h - rect.y() + m.bottom()


class _HandPickGrid(QWidget):
    """13x13 starting-hand grid: click toggles a hand, drag paints the same way."""

    changed = Signal()
    ON = QColor(92, 154, 74)
    ON_EDGE = QColor(62, 120, 50)
    OFF = QColor(236, 236, 236)
    OFF_EDGE = QColor(205, 205, 205)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sel: Set[str] = set()
        self._paint_on: Optional[bool] = None
        self.setMinimumSize(13 * 38, 13 * 28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def selection(self) -> Set[str]:
        return set(self._sel)

    def set_selection(self, hands):
        self._sel = set(hands)
        self.update()
        self.changed.emit()

    def _hand_at(self, pos) -> Optional[str]:
        cw, ch = self.width() / 13.0, self.height() / 13.0
        c, r = int(pos.x() // cw), int(pos.y() // ch)
        return HAND_GRID[r][c] if 0 <= r < 13 and 0 <= c < 13 else None

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hand = self._hand_at(event.position())
        if hand:
            self._paint_on = hand not in self._sel
            self._paint(hand)

    def mouseMoveEvent(self, event):
        if self._paint_on is not None:
            hand = self._hand_at(event.position())
            if hand:
                self._paint(hand)

    def mouseReleaseEvent(self, event):
        self._paint_on = None

    def _paint(self, hand: str):
        if (hand in self._sel) != self._paint_on:
            if self._paint_on:
                self._sel.add(hand)
            else:
                self._sel.discard(hand)
            self.update()
            self.changed.emit()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cw, ch = self.width() / 13.0, self.height() / 13.0
        painter.setFont(QFont("Segoe UI", max(8, int(min(cw, ch) * 0.34)), QFont.Weight.Bold))
        for r in range(13):
            for c in range(13):
                hand = HAND_GRID[r][c]
                on = hand in self._sel
                rect = QRectF(c * cw + 1, r * ch + 1, cw - 2, ch - 2)
                painter.setPen(QPen(self.ON_EDGE if on else self.OFF_EDGE, 1))
                painter.setBrush(self.ON if on else self.OFF)
                painter.drawRoundedRect(rect, 3, 3)
                painter.setPen(QColor(255, 255, 255) if on else QColor(120, 120, 120))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, hand)
        painter.end()


class HandPickerDialog(QDialog):
    """Pick Hero's starting hands for the filter (none or all picked = no card filter)."""

    def __init__(self, selected=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pick Cards")
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        body = QHBoxLayout()
        body.setSpacing(16)

        left = QVBoxLayout()
        title = QLabel("PICK THE CARDS TO FILTER")
        title.setStyleSheet("font-size: 12px; font-weight: bold; color: #333;")
        left.addWidget(title)
        self._grid = _HandPickGrid()
        self._grid.set_selection(selected or [])
        self._grid.changed.connect(self._update_count)
        left.addWidget(self._grid, 1)
        body.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(6)
        multi = QLabel("MULTIPLE SELECTIONS")
        multi.setStyleSheet("font-size: 12px; font-weight: bold; color: #333;")
        right.addWidget(multi)
        btn_style = ("QPushButton { background: #222; color: white; font-weight: bold; padding: 7px 18px; "
                     "border-radius: 3px; } QPushButton:hover { background: #3a3a3a; }")
        groups = [("ALL", None), ("NONE", None), (None, None),
                  ("SUITED", lambda r, c: c > r), ("OFFSUIT", lambda r, c: c < r),
                  ("PAIRS", lambda r, c: r == c)]
        for label, test in groups:
            if label is None:
                right.addSpacing(18)
                continue
            b = QPushButton(label)
            b.setStyleSheet(btn_style)
            if label == "ALL":
                b.clicked.connect(lambda: self._grid.set_selection(
                    {HAND_GRID[r][c] for r in range(13) for c in range(13)}))
            elif label == "NONE":
                b.clicked.connect(lambda: self._grid.set_selection(set()))
            else:
                b.setToolTip(f"Add all {label.lower()} hands (click again to remove them)")
                b.clicked.connect(lambda _=False, t=test: self._toggle_group(t))
            right.addWidget(b)
        right.addStretch()
        self._count = QLabel("")
        self._count.setStyleSheet("font-size: 11px; color: #555;")
        self._count.setWordWrap(True)
        right.addWidget(self._count)
        body.addLayout(right)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        bottom.addStretch()
        clear = QPushButton("Clear card filter")
        clear.setFlat(True)
        clear.setStyleSheet("QPushButton { color: #2a5ab0; text-decoration: underline; border: none; }")
        clear.setToolTip("No card filter (any starting hand)")
        clear.clicked.connect(self._clear_and_accept)
        bottom.addWidget(clear)
        bottom.addSpacing(12)
        dark = ("QPushButton { background: #333; color: white; font-weight: bold; padding: 7px 26px; "
                "border-radius: 3px; } QPushButton:hover { background: #4a4a4a; }")
        cancel = QPushButton("Cancel")
        cancel.setStyleSheet(dark)
        cancel.clicked.connect(self.reject)
        ok = QPushButton("OK")
        ok.setStyleSheet(dark)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        bottom.addWidget(cancel)
        bottom.addWidget(ok)
        root.addLayout(bottom)
        self._update_count()
        self.resize(760, 520)

    def _clear_and_accept(self):
        self._grid.set_selection(set())
        self.accept()

    def _toggle_group(self, test):
        hands = {HAND_GRID[r][c] for r in range(13) for c in range(13) if test(r, c)}
        sel = self._grid.selection()
        self._grid.set_selection(sel - hands if hands <= sel else sel | hands)

    def _update_count(self):
        sel = self._grid.selection()
        combos = sum(6 if h[0] == h[1] else 4 if h.endswith('s') else 12 for h in sel)
        self._count.setText(f"{len(sel)} hands\n{combos} combos ({combos / 1326 * 100:.1f}%)"
                            if sel else "No cards picked\n(any hand)")

    def selected_hands(self) -> List[str]:
        """Picked hands in grid order; empty when nothing or everything is picked."""
        sel = self._grid.selection()
        if len(sel) == 169:
            return []
        return [HAND_GRID[r][c] for r in range(13) for c in range(13) if HAND_GRID[r][c] in sel]


class _BlankableSpinBox(QDoubleSpinBox):
    """Spin box whose minimum means 'not set' (shown blank via the special value text):
    deleting the number leaves it blank instead of putting the old value back."""

    def validate(self, text, pos):
        if not text.strip():
            return QValidator.State.Acceptable, text, pos
        return super().validate(text, pos)

    def valueFromText(self, text):
        if not text.strip():
            return self.minimum()
        return super().valueFromText(text)


class FilterFrame(QGroupBox):
    """Reusable filter frame for date and criteria filtering."""

    filtersApplied = Signal(dict)
    exportRequested = Signal()

    def __init__(self, parent=None, title="Filters"):
        super().__init__(parent)
        self._title = title
        self.setStyleSheet(
            "QGroupBox {"
            "  border: none;"
            "  margin-top: 0px;"
            "  padding: 4px;"
            "}"
        )
        self._build_ui()

    _BTN_STYLE = "QPushButton { padding: 0px 6px; min-height: 22px; max-height: 22px; }"

    _LAST_ACTIONS = [("Any", ""), ("Fold", "fold"), ("Check", "check"), ("Call", "call"),
                     ("Bet", "bet"), ("Raise", "raise"), ("No action", "none")]

    _LAST_ACTION_STREETS = [("Hand", ""), ("Preflop", "preflop"), ("Flop", "flop"),
                            ("Turn", "turn"), ("River", "river")]

    _MAX_BB_ACTIONS = [("Any action", ["call", "bet", "raise"]), ("Calls", ["call"]),
                       ("Bets", ["bet"]), ("Raises", ["raise"]),
                       ("Bets/Raises", ["bet", "raise"])]

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 2, 4, 2)
        outer.setSpacing(2)

        if self._title:
            title_lbl = QLabel(self._title)
            font = title_lbl.font()
            font.setBold(True)
            title_lbl.setFont(font)
            outer.addWidget(title_lbl)

        # Filters are grouped into labelled sections laid out side by side:
        #   Dates | Hero | Hand | Result | Show Only | buttons
        # wrapping onto a second line when the window is too narrow for them all
        row = FlowLayout(h_spacing=8, v_spacing=6)
        outer.addLayout(row)

        # ── Dates ────────────────────────────────────────────────────────────
        dates = self._add_section(row, "Dates")
        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_date_edit.setMinimumDate(QDate(2000, 1, 1))
        self.start_date_edit.setDate(QDate.currentDate().addDays(-30))
        self.start_date_edit.setFixedWidth(110)

        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_date_edit.setMinimumDate(QDate(2000, 1, 1))
        self.end_date_edit.setDate(QDate.currentDate())
        self.end_date_edit.setFixedWidth(110)

        # From / to on separate lines to keep the section narrow
        range_grid = QGridLayout()
        range_grid.setHorizontalSpacing(4)
        range_grid.setVerticalSpacing(3)
        range_grid.addWidget(QLabel("From"), 0, 0)
        range_grid.addWidget(self.start_date_edit, 0, 1)
        range_grid.addWidget(QLabel("to"), 1, 0)
        range_grid.addWidget(self.end_date_edit, 1, 1)
        range_grid.setColumnStretch(2, 1)
        dates.addLayout(range_grid)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(3)
        for label, days in [("24h", 1), ("Week", 7), ("Month", 30)]:
            btn = QPushButton(label)
            btn.setStyleSheet(self._BTN_STYLE)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda checked, d=days: self._set_quick_range(d))
            quick_row.addWidget(btn)
        all_time_btn = QPushButton("All Time")
        all_time_btn.setStyleSheet(self._BTN_STYLE)
        all_time_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        all_time_btn.clicked.connect(self._set_all_time)
        quick_row.addWidget(all_time_btn)
        quick_row.addStretch()
        dates.addLayout(quick_row)

        # Action line set from the Hero Actions tab, e.g. Flop Bet -> Turn Bet
        self._hero_line: Dict[str, str] = {}
        line_row = QHBoxLayout()
        line_row.setSpacing(4)
        self._line_label = QLabel()
        self._line_label.setStyleSheet(
            "background: #e3eefb; color: #1a5276; border-radius: 3px; padding: 1px 6px;")
        self._line_label.setToolTip("Hero took each of these actions (set from Overview → Hero Actions)")
        self._line_clear_btn = QPushButton("✕")
        self._line_clear_btn.setFixedSize(20, 20)
        self._line_clear_btn.setToolTip("Remove the action line filter")
        self._line_clear_btn.clicked.connect(lambda: (self.set_hero_line({}), self.apply_filters()))
        line_row.addWidget(self._line_label)
        line_row.addWidget(self._line_clear_btn)
        line_row.addStretch()
        dates.addLayout(line_row)
        self.set_hero_line({})
        dates.addStretch()

        # ── Hero ─────────────────────────────────────────────────────────────
        hero = self._add_form_section(row, "Hero")
        self._position_combo = QComboBox()
        self._position_combo.addItems(
            ["Any", "BTN", "SB", "BB", "UTG", "UTG+1", "LJ", "HJ", "CO"])
        self._position_combo.setFixedWidth(95)

        # In / out of position postflop
        self._ip_combo = QComboBox()
        for text, value in (("IP / OOP", ""), ("In position", "ip"), ("Out of position", "oop")):
            self._ip_combo.addItem(text, value)
        self._ip_combo.setToolTip(
            "In position = Hero acts last after the flop; out of position = someone acts after Hero.\n"
            "Only hands where Hero acted on the flop are included.")
        self._ip_combo.setFixedWidth(125)

        pos_row = QHBoxLayout()
        pos_row.setSpacing(4)
        pos_row.addWidget(self._position_combo)
        pos_row.addWidget(self._ip_combo)
        pos_row.addStretch()
        hero.addRow("Position:", pos_row)

        # Hero's last action in the hand (display text -> filter value)
        self._last_action_combo = QComboBox()
        for text, value in self._LAST_ACTIONS:
            self._last_action_combo.addItem(text, value)
        self._last_action_combo.setToolTip(
            "Hero's final action in the hand (blind posts ignored).\n"
            "'No action' = Hero never acted, e.g. everyone folded to the big blind.")
        self._last_action_combo.setFixedWidth(95)

        # Street the last action is on ('Hand' = Hero's final action overall)
        self._last_action_street_combo = QComboBox()
        for text, value in self._LAST_ACTION_STREETS:
            self._last_action_street_combo.addItem(text, value)
        self._last_action_street_combo.setToolTip(
            "Street for Last Action: Hero's final action on that street.\n"
            "'No action' = Hero didn't act on that street; 'Any' = Hero acted on it.")
        self._last_action_street_combo.setFixedWidth(80)

        # Last = Hero's final action (on the street); Took = Hero made it at any point
        self._last_action_mode_combo = QComboBox()
        self._last_action_mode_combo.addItem("Last", "last")
        self._last_action_mode_combo.addItem("Took", "took")
        self._last_action_mode_combo.setToolTip(
            "Last = Hero's final action in the hand (or on the chosen street).\n"
            "Took = Hero made that action at any point in the hand (or on the street).")
        self._last_action_mode_combo.setFixedWidth(72)

        last_row = QHBoxLayout()
        last_row.setSpacing(4)
        last_row.addWidget(self._last_action_mode_combo)
        last_row.addWidget(self._last_action_combo)
        last_row.addWidget(QLabel("on"))
        last_row.addWidget(self._last_action_street_combo)
        last_row.addStretch()
        hero.addRow("Action:", last_row)

        # Exclude hands where Hero puts in a big single call/bet/raise (0 = off)
        self._max_bb_spin = QDoubleSpinBox()
        self._max_bb_spin.setRange(0, 9999)
        self._max_bb_spin.setDecimals(0)
        self._max_bb_spin.setSingleStep(5)
        self._max_bb_spin.setSpecialValueText("Off")
        self._max_bb_spin.setSuffix(" BB")
        self._max_bb_spin.setToolTip(
            "Exclude hands where Hero calls, bets or raises to more than this\n"
            "many big blinds in a single action. Off = no limit.")
        self._max_bb_spin.setFixedWidth(95)

        # Which of Hero's actions the BB limit applies to
        self._max_bb_action_combo = QComboBox()
        for text, value in self._MAX_BB_ACTIONS:
            self._max_bb_action_combo.addItem(text, value)
        self._max_bb_action_combo.setToolTip("Which of Hero's actions the Excl. Over limit checks")
        self._max_bb_action_combo.setFixedWidth(100)

        # ...and on which street ('' = any street)
        self._max_bb_street_combo = QComboBox()
        self._max_bb_street_combo.addItem("Any street", "")
        for text, value in self._LAST_ACTION_STREETS[1:]:
            self._max_bb_street_combo.addItem(text, value)
        self._max_bb_street_combo.setToolTip("Which street the Excl. Over limit checks")
        self._max_bb_street_combo.setFixedWidth(95)

        max_row = QHBoxLayout()
        max_row.setSpacing(4)
        max_row.addWidget(self._max_bb_spin)
        max_row.addWidget(QLabel("on"))
        max_row.addWidget(self._max_bb_action_combo)
        max_row.addWidget(self._max_bb_street_combo)
        max_row.addStretch()
        hero.addRow("Excl. Over:", max_row)

        # ── Hand ─────────────────────────────────────────────────────────────
        hand = self._add_form_section(row, "Hand")
        self._hand_cat_combo = QComboBox()
        self._hand_cat_combo.addItems([
            "Any",
            "── Pairs ──",
            "Pocket Pairs", "Premium Pairs (AA-QQ)", "Medium Pairs (JJ-77)", "Small Pairs (66-22)",
            "── Suited ──",
            "Suited", "Suited Connectors", "Suited Aces", "Suited Kings", "Broadway Suited",
            "── Offsuit ──",
            "Offsuit", "Broadway Offsuit", "Ace-x Offsuit",
            "── Other ──",
            "Broadway",
        ])
        # Make separator items non-selectable
        _sep_flags = Qt.ItemFlag.NoItemFlags
        for i in range(self._hand_cat_combo.count()):
            if self._hand_cat_combo.itemText(i).startswith('──'):
                self._hand_cat_combo.model().item(i).setFlags(_sep_flags)
        # Narrow so the Pick button fits beside it; the drop-down list stays wide enough to read
        self._hand_cat_combo.setFixedWidth(97)
        self._hand_cat_combo.view().setMinimumWidth(170)
        self._hand_cat_combo.currentTextChanged.connect(self._hand_cat_combo.setToolTip)
        self._picked_hands: List[str] = []
        self._pick_btn = QPushButton("Pick\u2026")
        self._pick_btn.setFixedWidth(54)
        self._pick_btn.clicked.connect(self._open_hand_picker)
        self._update_pick_btn()
        cards_row = QHBoxLayout()
        cards_row.setSpacing(4)
        cards_row.addWidget(self._hand_cat_combo)
        cards_row.addWidget(self._pick_btn)
        cards_row.addStretch()
        hand.addRow("Cards:", cards_row)

        self._players_combo = QComboBox()
        self._players_combo.addItems(["Any", "2 (HU)", "6-max", "6+"])
        self._players_combo.setFixedWidth(95)
        hand.addRow("Players:", self._players_combo)

        # Opponent: type any name (autocompletes from set_opponent_names); blank = any
        self._opponent_edit = QLineEdit()
        self._opponent_edit.setPlaceholderText("Any")
        self._opponent_edit.setClearButtonEnabled(True)
        self._opponent_edit.setFixedWidth(155)
        self._opponent_edit.returnPressed.connect(self.apply_filters)
        hand.addRow("Opponent:", self._opponent_edit)

        # ── Result ───────────────────────────────────────────────────────────
        result = self._add_form_section(row, "Result")
        self._result_combo = QComboBox()
        self._result_combo.addItems(["Any", "Won", "Lost", "PFF"])
        self._result_combo.setToolTip("PFF = Hero folded preflop without putting money in")
        self._result_combo.setFixedWidth(90)
        result.addRow("Outcome:", self._result_combo)

        def amount_spin():
            sp = _BlankableSpinBox()
            sp.setRange(-99999.99, 99999.99)
            sp.setDecimals(2)
            sp.setSpecialValueText(" ")
            sp.setValue(sp.minimum())
            sp.setFixedWidth(80)
            return sp
        self.min_result_spin = amount_spin()
        self.max_result_spin = amount_spin()

        # Min / Max in dollars or big blinds
        self._result_unit_combo = QComboBox()
        self._result_unit_combo.addItem("$", "usd")
        self._result_unit_combo.addItem("BB", "bb")
        self._result_unit_combo.setToolTip("Min / Max in dollars or big blinds (each hand's own big blind)")
        # Sized to its text so 'BB' always fits whatever the display scaling
        self._result_unit_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._result_unit_combo.setMinimumContentsLength(3)   # a little spare room for 'BB'

        min_row = QHBoxLayout()
        min_row.setSpacing(4)
        min_row.addWidget(self.min_result_spin)
        min_row.addWidget(self._result_unit_combo)
        min_row.addStretch()
        result.addRow("Min:", min_row)
        result.addRow("Max:", self.max_result_spin)
        amount_tip = ("Size of the win or loss — no minus sign needed:\n"
                      "Lost + Min 5 / Max 20 = hands lost 5-20\n"
                      "Won + Min 5 / Max 20 = hands won 5-20\n"
                      "Any + Min 5 / Max 20 = hands won or lost 5-20\n"
                      "in $ or big blinds (the $ / BB selector)")
        for sp in (self.min_result_spin, self.max_result_spin):
            sp.setToolTip(amount_tip)

        # ── Show only ────────────────────────────────────────────────────────
        show = self._add_section(row, "Show Only")
        # Short labels; the full meaning is in each tooltip
        def short_cb(text, tip):
            cb = QCheckBox(text)
            cb.setToolTip(tip)
            return cb
        self._showdown_cb = short_cb("Showdown", "Showdown: hands that went to showdown")
        self._saw_flop_cb = short_cb("Saw Flop", "Saw Flop: hands where Hero saw the flop")
        self._folded_pf_cb = short_cb("Fold PF", "Folded Preflop: hands where Hero folded preflop")
        # Saw Flop and Folded Preflop can't both be true
        self._saw_flop_cb.toggled.connect(lambda on: on and self._folded_pf_cb.setChecked(False))
        self._folded_pf_cb.toggled.connect(lambda on: on and self._saw_flop_cb.setChecked(False))
        self._opp_cards_cb = short_cb("Opp Cards", "Opp Cards Known: an opponent's hole cards are known")
        self._final_hand_cb = short_cb("Final Hand", "Has Final Hand: Hero's final hand is recorded")
        self._ended_pf_cb = short_cb("End PF", "Ended Preflop: the hand ended preflop (no flop was dealt)")
        # Two rows so the pane stays three rows high
        cb_grid = QGridLayout()
        cb_grid.setHorizontalSpacing(8)
        cb_grid.setVerticalSpacing(4)
        for i, cb in enumerate((self._showdown_cb, self._saw_flop_cb, self._folded_pf_cb,
                                self._opp_cards_cb, self._final_hand_cb, self._ended_pf_cb)):
            cb_grid.addWidget(cb, i // 3, i % 3)
        show.addLayout(cb_grid)

        # Hands excluded via the Hand Browser's right-click menu
        self._excluded_combo = QComboBox()
        for text, value in (("Hidden", "hide"), ("Included", "include"), ("Only excluded", "only")):
            self._excluded_combo.addItem(text, value)
        self._excluded_combo.setToolTip(
            "Hands you've excluded (right-click hands in the Hand Browser).\n"
            "Hidden = left out of all results; Only excluded = review or restore them.")
        self._excluded_combo.setFixedWidth(110)
        excl_row = QHBoxLayout()
        excl_row.setSpacing(4)
        excl_lbl = QLabel("Excluded:")
        excl_lbl.setToolTip(self._excluded_combo.toolTip())
        excl_row.addWidget(excl_lbl)
        excl_row.addWidget(self._excluded_combo)
        excl_row.addStretch()
        show.addLayout(excl_row)
        show.addStretch()

        # ── Buttons ──────────────────────────────────────────────────────────
        btn_col = QHBoxLayout()
        btn_col.setSpacing(4)
        apply_btn = QPushButton("Apply")
        apply_btn.setStyleSheet(self._BTN_STYLE + " QPushButton { font-weight: bold; }")
        apply_btn.clicked.connect(self.apply_filters)
        btn_col.addWidget(apply_btn, 0, Qt.AlignmentFlag.AlignTop)

        clear_btn = QPushButton("Clear")
        clear_btn.setStyleSheet(self._BTN_STYLE)
        clear_btn.clicked.connect(self.clear_filters)
        btn_col.addWidget(clear_btn, 0, Qt.AlignmentFlag.AlignTop)

        self._export_btn = QPushButton("Export CSV")
        self._export_btn.setStyleSheet(self._BTN_STYLE)
        self._export_btn.setVisible(False)
        self._export_btn.clicked.connect(self.exportRequested)
        btn_col.addWidget(self._export_btn, 0, Qt.AlignmentFlag.AlignTop)
        btn_box = QWidget()
        btn_box.setLayout(btn_col)
        btn_col.setContentsMargins(8, 0, 0, 0)
        row.addWidget(btn_box)

    _SECTION_TITLE_STYLE = "color: #666; font-size: 10px; font-weight: bold;"

    def _add_section(self, row: 'FlowLayout', title: str) -> QVBoxLayout:
        """Append a titled section (with a divider before it) to row; return its layout."""
        box = QWidget()
        box_lay = QHBoxLayout(box)
        box_lay.setContentsMargins(0, 0, 0, 0)
        box_lay.setSpacing(8)
        if row.count():
            line = QFrame()
            line.setFrameShape(QFrame.Shape.VLine)
            line.setStyleSheet("color: #d0d0d0;")
            box_lay.addWidget(line)
        col = QVBoxLayout()
        col.setSpacing(3)
        lbl = QLabel(title.upper())
        lbl.setStyleSheet(self._SECTION_TITLE_STYLE)
        col.addWidget(lbl)
        box_lay.addLayout(col)
        row.addWidget(box)
        return col

    def _add_form_section(self, row: 'FlowLayout', title: str) -> QFormLayout:
        """A titled section holding right-aligned 'Label: control' rows."""
        col = self._add_section(row, title)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(4)
        form.setVerticalSpacing(3)
        form.setContentsMargins(0, 0, 0, 0)
        col.addLayout(form)
        col.addStretch()
        return form

    def show_export_button(self, visible: bool = True):
        self._export_btn.setVisible(visible)

    def set_opponent_names(self, names: List[str]):
        """Populate the Opponent field's autocomplete list."""
        completer = QCompleter(names, self._opponent_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._opponent_edit.setCompleter(completer)

    def _set_quick_range(self, days: int):
        """Set date range to last N days and auto-apply."""
        self.end_date_edit.setDate(QDate.currentDate())
        self.start_date_edit.setDate(QDate.currentDate().addDays(-days))
        self.apply_filters()

    def _set_all_time(self):
        """Set date range to all time and auto-apply."""
        self.start_date_edit.setDate(QDate(2000, 1, 1))
        self.end_date_edit.setDate(QDate.currentDate())
        self.apply_filters()

    def apply_filters(self):
        """Validate and emit current filters."""
        filters = self.get_filters()
        if filters is not None:
            self.filtersApplied.emit(filters)

    def _open_hand_picker(self):
        dlg = HandPickerDialog(self._picked_hands, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._picked_hands = dlg.selected_hands()
            self._update_pick_btn()

    def _update_pick_btn(self):
        n = len(self._picked_hands)
        self._pick_btn.setText(f"{n} hand{'s' if n != 1 else ''}" if n else "Pick\u2026")
        self._pick_btn.setStyleSheet("QPushButton { background: #5c9a4a; color: white; font-weight: bold; }"
                                     if n else "")
        self._pick_btn.setToolTip(("Hero's cards: " + ", ".join(self._picked_hands[:40])
                                   + (" \u2026" if n > 40 else "") + "\nClick to change")
                                  if n else "Pick Hero's starting hands from a grid")

    def clear_filters(self):
        """Reset all filter fields to defaults."""
        self.start_date_edit.setDate(QDate.currentDate().addDays(-1))
        self.end_date_edit.setDate(QDate.currentDate())
        self.min_result_spin.setValue(self.min_result_spin.minimum())
        self.max_result_spin.setValue(self.max_result_spin.minimum())
        self._showdown_cb.setChecked(False)
        self._opp_cards_cb.setChecked(False)
        self._final_hand_cb.setChecked(False)
        self._saw_flop_cb.setChecked(False)
        self._folded_pf_cb.setChecked(False)
        self._ended_pf_cb.setChecked(False)
        self._hand_cat_combo.setCurrentIndex(0)
        self._picked_hands = []
        self._update_pick_btn()
        self._position_combo.setCurrentIndex(0)
        self._ip_combo.setCurrentIndex(0)
        self._result_combo.setCurrentIndex(0)
        self._players_combo.setCurrentIndex(0)
        self._opponent_edit.clear()
        self._last_action_combo.setCurrentIndex(0)
        self._last_action_street_combo.setCurrentIndex(0)
        self._last_action_mode_combo.setCurrentIndex(0)
        self._max_bb_spin.setValue(0)
        self._max_bb_action_combo.setCurrentIndex(0)
        self._max_bb_street_combo.setCurrentIndex(0)
        self._excluded_combo.setCurrentIndex(0)
        self.set_hero_line({})

    def get_filters(self) -> Optional[Dict]:
        """Get current filter values. Returns None on validation error."""
        filters = {}

        start_q = self.start_date_edit.date()
        end_q = self.end_date_edit.date()

        # Validate date range
        if start_q > end_q:
            QMessageBox.warning(self, "Invalid Date Range",
                                "Start date must be on or before end date.")
            return None

        filters['start_date'] = datetime(start_q.year(), start_q.month(), start_q.day())
        filters['end_date'] = datetime(end_q.year(), end_q.month(), end_q.day(), 23, 59, 59)

        bb = self._result_unit_combo.currentData() == 'bb'
        if self.min_result_spin.value() != self.min_result_spin.minimum():
            filters['min_result_bb' if bb else 'min_result'] = self.min_result_spin.value()

        if self.max_result_spin.value() != self.max_result_spin.minimum():
            filters['max_result_bb' if bb else 'max_result'] = self.max_result_spin.value()

        if self._showdown_cb.isChecked():
            filters['showdown'] = True

        if self._opp_cards_cb.isChecked():
            filters['opp_cards_known'] = True

        if self._final_hand_cb.isChecked():
            filters['final_hand_populated'] = True

        if self._saw_flop_cb.isChecked():
            filters['hero_saw_flop'] = True

        if self._folded_pf_cb.isChecked():
            filters['hero_folded_preflop'] = True

        if self._ended_pf_cb.isChecked():
            filters['ended_preflop'] = True

        cat = self._hand_cat_combo.currentText()
        if cat and cat != 'Any':
            filters['hand_category'] = cat

        if self._picked_hands:
            filters['hero_hands'] = list(self._picked_hands)

        pos = self._position_combo.currentText()
        if pos and pos != 'Any':
            filters['hero_position'] = pos

        if self._ip_combo.currentData():
            filters['hero_ip'] = self._ip_combo.currentData()

        result = self._result_combo.currentText()
        if result and result != 'Any':
            filters['result'] = result

        players = self._players_combo.currentText()
        if players and players != 'Any':
            filters['num_players'] = players

        opponent = self._opponent_edit.text().strip()
        if opponent:
            filters['opponent'] = opponent

        last_action = self._last_action_combo.currentData()
        if last_action:
            filters['last_action'] = last_action

        street = self._last_action_street_combo.currentData()
        if street:
            filters['last_action_street'] = street

        if self._last_action_mode_combo.currentData() == 'took':
            filters['last_action_mode'] = 'took'

        filters['excluded'] = self._excluded_combo.currentData()

        if self._hero_line:
            filters['hero_line'] = dict(self._hero_line)

        if self._max_bb_spin.value() > 0:
            filters['max_action_bb'] = self._max_bb_spin.value()
            filters['max_action_bb_types'] = self._max_bb_action_combo.currentData()
            if self._max_bb_street_combo.currentData():
                filters['max_action_bb_street'] = self._max_bb_street_combo.currentData()

        return filters

    def apply_quick_filter(self, key: str, value: str):
        """Set one filter (keeping the others) and apply.

        key is 'last_action' (fold/check/call/bet/raise/none), 'hero_position'
        (e.g. 'BTN') or 'opponent' (player name).
        """
        if key == 'last_action':
            idx = self._last_action_combo.findData(value)
            self._last_action_combo.setCurrentIndex(max(idx, 0))
            # The Overview's last-action table is for the whole hand
            self._last_action_street_combo.setCurrentIndex(0)
            self._last_action_mode_combo.setCurrentIndex(0)
        elif key == 'hero_position':
            idx = self._position_combo.findText(value)
            self._position_combo.setCurrentIndex(max(idx, 0))
        elif key == 'opponent':
            self._opponent_edit.setText(value)
        self.apply_filters()

    _LINE_STREETS = ('preflop', 'flop', 'turn', 'river')

    def set_hero_line(self, line: Dict[str, str]):
        """Set the action line ({street: action}, Hero took each); {} clears it. Doesn't apply."""
        self._hero_line = {s: line[s] for s in self._LINE_STREETS if line.get(s)}
        names = {'ended': 'Ended', 'ended_won': 'Ended (Won)', 'ended_folded': 'Ended (Folded)',
                 'ended_noaction': 'Ended (No action)', 'fold_to_raise': 'Fold to Raise'}
        text = " → ".join(f"{s.title()} {names.get(a, a.title())}" for s, a in self._hero_line.items())
        if line.get('won') in self._LINE_STREETS:
            # Hero won on that street (everyone else folded) - the last step of the line
            self._hero_line['won'] = line['won']
            text = (text + " → " if text else "") + f"Won (last acted on the {line['won']})"
            if line.get('won_bet'):
                self._hero_line['won_bet'] = True
                text = text[:text.rindex("Won")] + f"Won on the {line['won']} (all folded to Hero's bet/raise)"
        self._line_label.setText(f"Line: {text}")
        self._line_label.setVisible(bool(self._hero_line))
        self._line_clear_btn.setVisible(bool(self._hero_line))

    def reset_action_filter(self):
        """Set the Action row back to Last / Any / Hand (doesn't apply)."""
        self._last_action_mode_combo.setCurrentIndex(0)
        self._last_action_combo.setCurrentIndex(0)
        self._last_action_street_combo.setCurrentIndex(0)

    def apply_street_action(self, street: str, action: str):
        """Filter to hands where Hero took `action` on `street` ('' action = acted on it)."""
        self._last_action_mode_combo.setCurrentIndex(1)       # Took
        idx = self._last_action_combo.findData(action)
        self._last_action_combo.setCurrentIndex(max(idx, 0))
        idx = self._last_action_street_combo.findData(street)
        self._last_action_street_combo.setCurrentIndex(max(idx, 0))
        self.apply_filters()


class NumericSortProxyModel(QSortFilterProxyModel):
    """Proxy model that sorts dollar amounts and date strings correctly."""

    @staticmethod
    def _parse_dollar(text: str):
        """Try to parse '$X.XX' or '$-X.XX' as a float."""
        if text and text.startswith('$'):
            try:
                return float(text[1:])
            except ValueError:
                pass
        return None

    def lessThan(self, left, right):
        left_text = left.data(Qt.ItemDataRole.DisplayRole)
        right_text = right.data(Qt.ItemDataRole.DisplayRole)

        left_val = self._parse_dollar(left_text)
        right_val = self._parse_dollar(right_text)

        if left_val is not None and right_val is not None:
            return left_val < right_val

        return super().lessThan(left, right)


class DataTable(QWidget):
    """Table widget with sorting, selection, and CSV export capabilities."""

    HAND_ID_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent=None, columns: list = None):
        super().__init__(parent)
        self.columns = columns or []
        self._hand_ids: List[str] = []

        self._model = QStandardItemModel()
        self._model.setHorizontalHeaderLabels(self.columns)

        self._proxy = NumericSortProxyModel()
        self._proxy.setSourceModel(self._model)

        self._view = QTableView()
        self._view.setModel(self._proxy)
        self._view.setSortingEnabled(True)
        self._view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._view.horizontalHeader().setStretchLastSection(True)
        self._view.setAlternatingRowColors(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._view)

        # Store raw data for export
        self._raw_data: list = []

    @property
    def view(self) -> QTableView:
        return self._view

    def load_data(self, data: list, hand_ids: list = None, row_offset: int = 0):
        """Load a list of dicts into the table. Optionally store hand_id mapping.
        row_offset shifts vertical header labels (e.g. 100 → rows labeled 101, 102, ...)."""
        self._model.removeRows(0, self._model.rowCount())
        self._raw_data = data
        self._hand_ids = hand_ids or []

        if not data:
            return

        self._model.setHorizontalHeaderLabels(self.columns)

        for row_idx, row in enumerate(data):
            items = []
            for col in self.columns:
                val = str(row.get(col, ''))
                item = QStandardItem(val)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                # Store hand_id in first column's user role
                if hand_ids and row_idx < len(hand_ids):
                    item.setData(str(hand_ids[row_idx]), self.HAND_ID_ROLE)
                items.append(item)
            self._model.appendRow(items)

        if row_offset > 0:
            labels = [str(row_offset + i + 1) for i in range(len(data))]
            self._model.setVerticalHeaderLabels(labels)

        self._view.resizeColumnsToContents()

    def get_selected_row(self) -> Optional[Dict]:
        """Get the selected row as a dict with all columns plus hand_id."""
        indexes = self._view.selectionModel().selectedRows()
        if not indexes:
            return None

        proxy_index = indexes[0]
        source_index = self._proxy.mapToSource(proxy_index)
        row_num = source_index.row()

        result = {}
        for col_idx, col_name in enumerate(self.columns):
            item = self._model.item(row_num, col_idx)
            result[col_name] = item.text() if item else ''

        # Also grab hand_id from the first column's user data
        first_item = self._model.item(row_num, 0)
        if first_item:
            hand_id = first_item.data(self.HAND_ID_ROLE)
            if hand_id:
                result['hand_id'] = hand_id

        return result

    def get_selected_hand_ids(self) -> List[str]:
        """hand_ids of all selected rows, in view order."""
        ids = []
        for proxy_index in sorted(self._view.selectionModel().selectedRows(), key=lambda i: i.row()):
            item = self._model.item(self._proxy.mapToSource(proxy_index).row(), 0)
            hand_id = item.data(self.HAND_ID_ROLE) if item else None
            if hand_id:
                ids.append(hand_id)
        return ids

    def get_selected_hand_id(self) -> Optional[str]:
        """Get the hand_id of the selected row."""
        row_data = self.get_selected_row()
        if row_data:
            return row_data.get('hand_id')
        return None

    def export_to_csv(self, filename: str):
        """Export current model data to CSV file."""
        if self._model.rowCount() == 0:
            QMessageBox.warning(self, "Warning", "No data to export.")
            return

        with open(filename, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(self.columns)
            for row in range(self._model.rowCount()):
                row_data = []
                for col in range(self._model.columnCount()):
                    item = self._model.item(row, col)
                    row_data.append(item.text() if item else '')
                writer.writerow(row_data)

        QMessageBox.information(self, "Success", f"Data exported to {filename}")


class SummaryCard(QGroupBox):
    """Card widget to display summary statistics."""

    def __init__(self, parent=None, title: str = "", stats: Dict = None):
        super().__init__(title, parent)
        self.stats = stats or {}
        self._labels: Dict[str, QLabel] = {}
        self._build_ui()

    def _build_ui(self):
        form = QFormLayout()
        self.setLayout(form)

        for key, value in self.stats.items():
            display_key = key.replace('_', ' ').title()
            value_label = QLabel(str(value))
            value_label.setStyleSheet("font-weight: bold; font-size: 11px;")
            form.addRow(display_key + ":", value_label)
            self._labels[key] = value_label

    def update_stats(self, new_stats: Dict):
        """Update the statistics displayed."""
        for key, value in new_stats.items():
            if key in self._labels:
                self._labels[key].setText(str(value))


class ProgressDialog(QDialog):
    """Simple progress dialog for long-running operations."""

    def __init__(self, parent=None, title: str = "Processing..."):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(350, 120)
        self.setModal(True)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowCloseButtonHint)
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)

        self._message_label = QLabel("Loading...")
        self._message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._message_label)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 0)  # indeterminate
        layout.addWidget(self._progress_bar)

    def update_message(self, message: str):
        """Update the progress message."""
        self._message_label.setText(message)

    def close_dialog(self):
        """Close the progress dialog."""
        self.accept()


class RangeGridWidget(QWidget):
    """QPainter-based 13x13 hand range grid with drag multi-select."""

    selectionChanged = Signal(list)            # list of (row, col) — slider sync
    cellDirectlyChanged = Signal(list, float)  # (cells, weight) — click/drag toggle

    MIN_CELL = 18
    PREF_CELL = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self._weights: List[List[float]] = [[0.0] * 13 for _ in range(13)]
        self._highlight_cell: Optional[Tuple[int, int]] = None
        self._selected_cells: Set[Tuple[int, int]] = set()
        self._drag_start: Optional[Tuple[int, int]] = None
        self._drag_mode: float = 1.0   # weight to apply during this drag
        min_sz = self.MIN_CELL * 13 + 2
        pref_sz = self.PREF_CELL * 13 + 2
        self.setMinimumSize(min_sz, min_sz)
        self.resize(pref_sz, pref_sz)

    def _cell_size(self) -> float:
        side = min(self.width(), self.height()) - 2
        return side / 13.0

    def _cell_at(self, pos) -> Optional[Tuple[int, int]]:
        cs = self._cell_size()
        col = int((pos.x() - 1) / cs)
        row = int((pos.y() - 1) / cs)
        if 0 <= row < 13 and 0 <= col < 13:
            return (row, col)
        return None

    def _rect_cells(self, a: Tuple[int, int], b: Tuple[int, int]) -> Set[Tuple[int, int]]:
        r1, c1 = a; r2, c2 = b
        return {(r, c) for r in range(min(r1, r2), max(r1, r2) + 1)
                for c in range(min(c1, c2), max(c1, c2) + 1)}

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            cell = self._cell_at(event.position())
            if cell:
                row, col = cell
                # Toggle: exclude if already in range, include if not
                self._drag_mode = 0.0 if self._weights[row][col] > 0.5 else 1.0
                self._drag_start = cell
                self._selected_cells = {cell}
                # Apply immediately for live visual feedback
                self._weights[row][col] = self._drag_mode
                self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start and (event.buttons() & Qt.MouseButton.LeftButton):
            cell = self._cell_at(event.position())
            if cell:
                new_sel = self._rect_cells(self._drag_start, cell)
                if new_sel != self._selected_cells:
                    # Apply weight to newly entered cells immediately for live feedback
                    new_cells = new_sel - self._selected_cells
                    if new_cells:
                        for r, c in new_cells:
                            self._weights[r][c] = self._drag_mode
                        self.cellDirectlyChanged.emit(list(new_cells), self._drag_mode)
                    self._selected_cells = new_sel
                    self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start:
            start = self._drag_start
            self._drag_start = None
            cells = list(self._selected_cells)
            # The start cell was never emitted during mouseMoveEvent (only newly entered
            # cells are emitted there), so emit it now.
            r0, c0 = start
            self._weights[r0][c0] = self._drag_mode
            self.cellDirectlyChanged.emit([start], self._drag_mode)
            self.selectionChanged.emit(cells)
            self.update()
        super().mouseReleaseEvent(event)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return w

    def set_weights(self, weights: List[List[float]]):
        self._weights = weights
        self.update()

    def update_cell_weight(self, row: int, col: int, weight: float):
        """Update a single cell's weight and repaint."""
        self._weights[row][col] = weight
        self.update()

    def set_highlight(self, row: int, col: int):
        self._highlight_cell = (row, col)
        self.update()

    def clear_highlight(self):
        self._highlight_cell = None
        self.update()

    def get_selected_cells(self) -> List[Tuple[int, int]]:
        return list(self._selected_cells)

    @staticmethod
    def _weight_to_color(weight: float, row: int, col: int) -> QColor:
        """Smooth HSV gradient: red (0%) → yellow (50%) → green (100%)."""
        if weight <= 0.01:
            return QColor(38, 38, 38)
        # Hue 0=red, 60=yellow, 120=green — map weight linearly
        hue = int(weight * 118)
        sat = 210
        val = 160 + int(weight * 70)
        if row == col:       # pairs — slightly brighter, less saturated
            val = min(255, val + 20)
            sat = max(150, sat - 25)
        elif row < col:      # suited — shift toward teal
            hue = min(165, hue + 14)
        return QColor.fromHsv(hue, sat, min(255, val))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        painter.fillRect(self.rect(), QColor(28, 28, 28))

        cs = self._cell_size()
        font_pt = max(5, int(cs * 0.28))
        label_font = QFont("Segoe UI", font_pt)
        label_font.setBold(True)

        for i in range(13):
            for j in range(13):
                x = j * cs + 1
                y = i * cs + 1
                w = self._weights[i][j]
                color = self._weight_to_color(w, i, j)

                painter.setPen(QPen(QColor(20, 20, 20), 1))
                painter.setBrush(color)
                painter.drawRect(QRectF(x, y, cs - 1, cs - 1))

                painter.setPen(QColor(240, 240, 240) if w > 0.01 else QColor(100, 100, 100))
                painter.setFont(label_font)
                painter.drawText(QRectF(x, y, cs - 1, cs - 1),
                                 Qt.AlignmentFlag.AlignCenter, HAND_GRID[i][j])

        # Blue selection border
        for (si, sj) in self._selected_cells:
            sx = sj * cs + 1
            sy = si * cs + 1
            painter.setPen(QPen(QColor(80, 160, 255), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(sx + 1, sy + 1, cs - 3, cs - 3))

        # Gold highlight for showdown hand
        if self._highlight_cell is not None:
            hi, hj = self._highlight_cell
            hx = hj * cs + 1
            hy = hi * cs + 1
            painter.setPen(QPen(QColor(255, 215, 0), 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(hx, hy, cs - 1, cs - 1))

        painter.end()


class MiniRangeGrid(QWidget):
    """Small clickable range grid thumbnail for player selection."""

    clicked = Signal()
    CELL = 6  # 6px per cell → 78px grid

    def __init__(self, player_name: str, parent=None):
        super().__init__(parent)
        self._player_name = player_name
        self._weights: List[List[float]] = [[0.0] * 13 for _ in range(13)]
        self._selected = False
        self._equity: Optional[float] = None  # 0–100
        self._folded = False
        grid_sz = self.CELL * 13 + 2   # 80px
        self.setFixedSize(grid_sz + 4, grid_sz + 18)  # 84 × 98px (grid + name label)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(player_name)

    def set_weights(self, weights: List[List[float]]):
        self._weights = [row[:] for row in weights]
        self.update()

    def set_equity(self, equity: Optional[float]):
        self._equity = equity
        self.update()

    def set_selected(self, selected: bool):
        self._selected = selected
        self.update()

    def set_folded(self, folded: bool):
        self._folded = folded
        if folded:
            self._equity = None
            self._weights = [[0.0] * 13 for _ in range(13)]
        self.update()

    def set_player_name(self, name: str):
        self._player_name = name
        self.setToolTip(name)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        w = self.width()
        label_h = 16
        cs = (w - 4) / 13.0   # cell size within grid area (2px padding each side)

        # Dark background
        painter.fillRect(self.rect(), QColor(28, 28, 28))

        # Player name label at top
        name_font = QFont("Segoe UI", 7)
        name_font.setBold(self._selected)
        painter.setFont(name_font)
        if self._folded:
            painter.setPen(QColor(90, 90, 90))
        else:
            painter.setPen(QColor(80, 160, 255) if self._selected else QColor(180, 180, 180))
        painter.drawText(QRectF(2, 1, w - 4, label_h - 1),
                         Qt.AlignmentFlag.AlignCenter,
                         self._player_name[:10])

        # Mini grid cells
        for i in range(13):
            for j in range(13):
                x = j * cs + 2
                y = i * cs + label_h
                if self._folded:
                    cell_color = QColor(38, 38, 38)
                else:
                    cell_color = RangeGridWidget._weight_to_color(self._weights[i][j], i, j)
                painter.setPen(QPen(QColor(15, 15, 15), 0.5))
                painter.setBrush(cell_color)
                painter.drawRect(QRectF(x, y, cs - 0.5, cs - 0.5))

        if self._folded:
            # "Folded" label centred on the grid area
            grid_rect = QRectF(2, label_h, w - 4, w - 4)
            fold_font = QFont("Segoe UI", 8)
            fold_font.setBold(True)
            painter.setFont(fold_font)
            painter.setPen(QColor(120, 120, 120))
            painter.drawText(grid_rect, Qt.AlignmentFlag.AlignCenter, "Folded")
        elif self._equity is not None:
            # Equity overlay — bold yellow text centered on the grid
            grid_rect = QRectF(2, label_h, w - 4, w - 4)
            eq_text = f"{self._equity:.1f}%"
            eq_font = QFont("Segoe UI", 10)
            eq_font.setBold(True)
            painter.setFont(eq_font)
            painter.setPen(QColor(0, 0, 0, 180))
            painter.drawText(grid_rect.translated(1, 1), Qt.AlignmentFlag.AlignCenter, eq_text)
            painter.setPen(QColor(255, 220, 0))
            painter.drawText(grid_rect, Qt.AlignmentFlag.AlignCenter, eq_text)

        # Selection border (blue)
        if self._selected:
            painter.setPen(QPen(QColor(80, 160, 255), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(1, 1, self.width() - 2, self.height() - 2)

        painter.end()


class StreetMiniGrid(MiniRangeGrid):
    """Larger MiniRangeGrid labelled with a street; shows that street's range, with hands
    the player bets in green, raises in orange, calls in blue and checks in yellow."""
    CELL = 10   # 10px per cell → 130px grid
    _ACT_COLOR = {'bet': QColor(90, 200, 90), 'raise': QColor(235, 140, 40),
                  'call': QColor(70, 140, 230), 'check': QColor(235, 200, 60)}

    def __init__(self, label: str, parent=None):
        super().__init__(label, parent)
        self._actions: Dict[Tuple[int, int], str] = {}

    def set_actions(self, actions: Dict[Tuple[int, int], str]):
        self._actions = dict(actions)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._actions or self._folded:
            return
        painter = QPainter(self)
        cs = (self.width() - 4) / 13.0
        for (i, j), act in self._actions.items():
            if self._weights[i][j] <= 0 or act not in self._ACT_COLOR:
                continue
            painter.setPen(QPen(QColor(15, 15, 15), 0.5))
            painter.setBrush(self._ACT_COLOR[act])
            painter.drawRect(QRectF(j * cs + 2, i * cs + 16, cs - 0.5, cs - 0.5))
        painter.end()


class _BarLabel(QWidget):
    """Thin horizontal bar whose fill is proportional to a percentage value."""

    def __init__(self, color: QColor, parent=None):
        super().__init__(parent)
        self._color = color
        self._pct   = 0.0
        self.setFixedSize(80, 12)

    def set_pct(self, pct: float):
        self._pct = max(0.0, min(100.0, pct))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        r = self.rect()
        painter.fillRect(r, QColor(40, 40, 40))
        fill_w = int(r.width() * self._pct / 100.0)
        if fill_w > 0:
            painter.fillRect(0, 0, fill_w, r.height(), self._color)
        painter.end()


class _RangeSlider(QWidget):
    """Horizontal slider with two draggable handles (lo and hi), range 0–100."""

    valueChanged = Signal(int, int)   # lo, hi

    _HANDLE_R = 6
    _TRACK_H  = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lo = 0
        self._hi = 100
        self._dragging: Optional[str] = None   # 'lo' | 'hi' | None
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def lo(self) -> int:   return self._lo
    def hi(self) -> int:   return self._hi

    def setValues(self, lo: int, hi: int):
        self._lo = max(0, min(lo, 100))
        self._hi = max(self._lo, min(hi, 100))
        self.update()

    def setLo(self, v: int):
        self.setValues(v, self._hi)

    def setHi(self, v: int):
        self.setValues(self._lo, v)

    def _track_x_range(self):
        r = self._HANDLE_R
        return r, self.width() - r

    def _val_to_x(self, val: int) -> int:
        x_min, x_max = self._track_x_range()
        return x_min + int(val / 100.0 * (x_max - x_min))

    def _x_to_val(self, x: float) -> int:
        x_min, x_max = self._track_x_range()
        span = x_max - x_min
        if span <= 0:
            return 0
        return max(0, min(100, round((x - x_min) / span * 100)))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() // 2
        x_min, x_max = self._track_x_range()

        # Background track
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#444'))
        track_top = cy - self._TRACK_H // 2
        p.drawRoundedRect(x_min, track_top, x_max - x_min, self._TRACK_H, 2, 2)

        # Active fill
        x_lo = self._val_to_x(self._lo)
        x_hi = self._val_to_x(self._hi)
        p.setBrush(QColor('#2d7a2d'))
        p.drawRect(x_lo, track_top, x_hi - x_lo, self._TRACK_H)

        # Handles
        p.setPen(QPen(QColor('#888'), 1))
        p.setBrush(QColor('#ddd'))
        for x in (x_lo, x_hi):
            p.drawEllipse(QPointF(x, cy), self._HANDLE_R, self._HANDLE_R)

        p.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        dist_lo = abs(x - self._val_to_x(self._lo))
        dist_hi = abs(x - self._val_to_x(self._hi))
        self._dragging = 'lo' if dist_lo <= dist_hi else 'hi'
        self._move_handle(x)

    def mouseMoveEvent(self, event):
        if self._dragging:
            self._move_handle(event.position().x())

    def mouseReleaseEvent(self, event):
        self._dragging = None

    def _move_handle(self, x: float):
        val = self._x_to_val(x)
        changed = False
        if self._dragging == 'lo':
            new_lo = min(val, self._hi)
            if new_lo != self._lo:
                self._lo = new_lo
                changed = True
        elif self._dragging == 'hi':
            new_hi = max(val, self._lo)
            if new_hi != self._hi:
                self._hi = new_hi
                changed = True
        if changed:
            self.update()
            self.valueChanged.emit(self._lo, self._hi)


class HandDistWidget(QWidget):
    """Scrollable panel displaying hand-type distribution as percentage bars."""

    MADE_CATS = [
        ('straight',    'Straight'),
        ('flush',       'Flush'),
        ('trips',       'Trips/Set'),
        ('two_pair',    'Two Pair'),
        ('overpair',    'Overpair'),
        ('top_pair',    'Top Pair'),
        ('mid_pair',    'Mid Pair'),
        ('bottom_pair', 'Bot Pair'),
        ('underpair',   'Underpair'),
        ('no_pair',     'No Pair'),
    ]
    DRAW_CATS = [
        ('flush_draw',  'Flush Draw'),
        ('oesd',        'OESD'),
        ('gutshot',     'Gutshot'),
        ('backdoor_fd', 'Bckdr FD'),
        ('overcards',   'Overcards'),
    ]
    COMBO_CATS = [
        ('fd_pair',      'FD + Pair'),
        ('fd_oesd',      'FD + OESD'),
        ('fd_gutshot',   'FD + Gutshot'),
        ('oesd_pair',    'OESD + Pair'),
        ('gutshot_pair', 'Gutshot + Pair'),
    ]

    _COLOR_MADE  = QColor(60,  120, 200)
    _COLOR_DRAW  = QColor(60,  180,  80)
    _COLOR_COMBO = QColor(160,  80, 200)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: Dict[str, Tuple['_BarLabel', QLabel]] = {}
        self._no_board_label: Optional[QLabel] = None
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameStyle(0)
        outer.addWidget(scroll)

        content_widget = QWidget()
        cl = QVBoxLayout(content_widget)
        cl.setContentsMargins(2, 0, 2, 4)
        cl.setSpacing(1)
        scroll.setWidget(content_widget)

        self._no_board_label = QLabel("No board")
        self._no_board_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._no_board_label.setStyleSheet(
            "font-size: 9px; color: #888; font-style: italic;"
        )
        cl.addWidget(self._no_board_label)

        for i, (section_name, color, cats) in enumerate([
            ('Made Hands', self._COLOR_MADE,  self.MADE_CATS),
            ('Draws',      self._COLOR_DRAW,  self.DRAW_CATS),
            ('Combos',     self._COLOR_COMBO, self.COMBO_CATS),
        ]):
            hex_c = f"#{color.red():02x}{color.green():02x}{color.blue():02x}"
            if section_name != 'Made Hands':
                hdr = QLabel(section_name)
                hdr.setStyleSheet(
                    f"font-weight: bold; font-size: 9px; color: {hex_c}; margin-top: 3px;"
                )
                cl.addWidget(hdr)

            for key, label_text in cats:
                row_w = QWidget()
                row_l = QHBoxLayout(row_w)
                row_l.setContentsMargins(0, 0, 0, 0)
                row_l.setSpacing(3)

                name_lbl = QLabel(label_text)
                name_lbl.setFixedWidth(72)
                name_lbl.setStyleSheet("font-size: 9px;")
                row_l.addWidget(name_lbl)

                bar = _BarLabel(color)
                row_l.addWidget(bar)

                pct_lbl = QLabel("0%")
                pct_lbl.setFixedWidth(36)
                pct_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                pct_lbl.setStyleSheet("font-size: 9px;")
                row_l.addWidget(pct_lbl)

                cl.addWidget(row_w)
                self._rows[key] = (bar, pct_lbl)

        cl.addStretch()

    def update_distribution(self, dist: Dict[str, float], has_board: bool):
        """Update the bar display.  dist maps hand-type key → % (0–100)."""
        if not has_board:
            self._no_board_label.setVisible(True)
            for bar, pct_lbl in self._rows.values():
                bar.set_pct(0.0)
                pct_lbl.setText("0%")
            return
        self._no_board_label.setVisible(False)
        for key, (bar, pct_lbl) in self._rows.items():
            pct = dist.get(key, 0.0)
            bar.set_pct(pct)
            pct_lbl.setText(f"{pct:.1f}%")


def _eval_hand_value(hole1: str, hole2: str, board: List[str]) -> tuple:
    """Return a comparable tuple representing the best 5-card hand value.
    Higher tuple = stronger hand.
    Rank: 8=SF, 7=Quads, 6=FH, 5=Flush, 4=Straight, 3=Trips, 2=TwoPair, 1=Pair, 0=HighCard
    """
    from itertools import combinations as _combs
    _RI = {r: i for i, r in enumerate(['2','3','4','5','6','7','8','9','T','J','Q','K','A'])}

    def _eval5(cards):
        rs = sorted((_RI[c[:-1]] for c in cards), reverse=True)
        ss = [c[-1] for c in cards]
        is_flush = len(set(ss)) == 1
        uniq = sorted(set(rs), reverse=True)
        is_str, str_hi = False, 0
        for i in range(len(uniq) - 4):
            if uniq[i] - uniq[i+4] == 4 and len(uniq) >= 5:
                is_str, str_hi = True, uniq[i]; break
        if {12,0,1,2,3}.issubset(set(rs)):   # wheel A-2-3-4-5
            is_str, str_hi = True, 3
        from collections import Counter
        rc = Counter(rs)
        cnts = sorted(rc.values(), reverse=True)
        if is_flush and is_str:
            return (8, str_hi)
        if cnts[0] == 4:
            q = max(r for r,c in rc.items() if c==4)
            k = max(r for r,c in rc.items() if c!=4)
            return (7, q, k)
        if cnts[0] == 3 and cnts[1] >= 2:
            t = max(r for r,c in rc.items() if c==3)
            p = max(r for r,c in rc.items() if c==2)
            return (6, t, p)
        if is_flush:
            return (5,) + tuple(rs[:5])
        if is_str:
            return (4, str_hi)
        if cnts[0] == 3:
            t = max(r for r,c in rc.items() if c==3)
            ks = sorted((r for r,c in rc.items() if c!=3), reverse=True)[:2]
            return (3, t) + tuple(ks)
        if cnts[0] == 2 and cnts[1] == 2:
            ps = sorted((r for r,c in rc.items() if c==2), reverse=True)[:2]
            k = max((r for r,c in rc.items() if c==1), default=0)
            return (2,) + tuple(ps) + (k,)
        if cnts[0] == 2:
            p = max(r for r,c in rc.items() if c==2)
            ks = sorted((r for r,c in rc.items() if c!=2), reverse=True)[:3]
            return (1, p) + tuple(ks)
        return (0,) + tuple(rs[:5])

    all7 = [hole1, hole2] + list(board)
    return max(_eval5(list(five)) for five in _combs(all7, 5))


class RiverBreakdownDialog(QDialog):
    """Board-first river hand breakdown.

    For each hand type that is achievable on this board (flush, straight, set, etc.)
    shows the opponent hole cards (from their range) that make that hand.
    Hands are grouped by canonical name (e.g. AKs) with combo count.
    """

    CATEGORY_ORDER = [
        'flush', 'straight', 'trips', 'two_pair',
        'overpair', 'top_pair', 'mid_pair', 'bottom_pair', 'underpair', 'no_pair',
    ]
    CATEGORY_LABELS = {
        'flush':       'Flush',
        'straight':    'Straight',
        'trips':       'Three of a Kind / Set',
        'two_pair':    'Two Pair',
        'overpair':    'Overpair',
        'top_pair':    'Top Pair',
        'mid_pair':    'Middle Pair',
        'bottom_pair': 'Bottom Pair',
        'underpair':   'Underpair',
        'no_pair':     'No Pair / Air',
    }
    CATEGORY_COLORS = {
        'flush':       '#7b1fa2',
        'straight':    '#1565c0',
        'trips':       '#2e7d32',
        'two_pair':    '#00695c',
        'overpair':    '#e65100',
        'top_pair':    '#4e342e',
        'mid_pair':    '#37474f',
        'bottom_pair': '#37474f',
        'underpair':   '#616161',
        'no_pair':     '#9e9e9e',
    }
    SUIT_SYM = {'h': '♥', 'd': '♦', 'c': '♣', 's': '♠'}
    SUIT_CLR = {'h': '#cc2222', 'd': '#cc2222', 'c': '#111', 's': '#111'}

    def __init__(self, weights: List[List[float]], board_cards: List[str],
                 player_name: str = "Opponent", hero_cards: Optional[List[str]] = None,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"River Possible Hands — {player_name}")
        self.resize(660, 620)
        self._weights = weights
        self._board = board_cards
        self._hero_cards = hero_cards or []
        self._build_ui()
        self._enumerate_hands()

    def _fmt_card(self, card: str) -> str:
        if not card or len(card) < 2:
            return card
        return f"{card[:-1]}{self.SUIT_SYM.get(card[-1], card[-1])}"

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(12, 12, 12, 12)

        # Board row
        board_row = QHBoxLayout()
        lbl = QLabel("Board:")
        lbl.setStyleSheet("font-weight: bold; font-size: 11px;")
        board_row.addWidget(lbl)
        if self._board:
            for card in self._board:
                cl = QLabel(self._fmt_card(card))
                color = self.SUIT_CLR.get(card[-1], '#111')
                cl.setStyleSheet(
                    f"font-size: 16px; font-weight: bold; color: {color}; padding: 0 5px;")
                board_row.addWidget(cl)
        else:
            board_row.addWidget(QLabel("(no board)"))
        board_row.addStretch()
        layout.addLayout(board_row)

        # Hero hand row (if known)
        if self._hero_cards and len(self._hero_cards) == 2:
            hero_row = QHBoxLayout()
            hlbl = QLabel("Hero:")
            hlbl.setStyleSheet("font-weight: bold; font-size: 11px;")
            hero_row.addWidget(hlbl)
            for card in self._hero_cards:
                cl = QLabel(self._fmt_card(card))
                color = self.SUIT_CLR.get(card[-1], '#111')
                cl.setStyleSheet(
                    f"font-size: 16px; font-weight: bold; color: {color}; padding: 0 5px;")
                hero_row.addWidget(cl)
            self._hero_hand_lbl = QLabel("")
            self._hero_hand_lbl.setStyleSheet("font-size: 11px; color: #555; padding-left: 6px;")
            hero_row.addWidget(self._hero_hand_lbl)
            hero_row.addStretch()
            layout.addLayout(hero_row)

            # Equity summary bar
            self._equity_bar = QLabel("")
            self._equity_bar.setStyleSheet(
                "font-size: 12px; font-weight: bold; padding: 4px 6px; "
                "background: #f0f0f0; border-radius: 4px; border: 1px solid #ccc;")
            layout.addWidget(self._equity_bar)
        else:
            self._hero_hand_lbl = None
            self._equity_bar = None

        if len(self._board) < 5:
            warn = QLabel("⚠  A full 5-card river board is needed.")
            warn.setStyleSheet("color: #aa6600; font-weight: bold; padding: 6px 0;")
            layout.addWidget(warn)

        # Tree: category → canonical hands
        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Possible Hand / Hole Cards", "Combos", "% of Range"])
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(True)
        self._tree.setIndentation(18)
        hdr = self._tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self._tree)

        close_btn = QPushButton("Close")
        close_btn.setFixedWidth(80)
        close_btn.clicked.connect(self.accept)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _enumerate_hands(self):
        if len(self._board) < 5:
            return

        # If the range is empty/unknown, fall back to all hands (full range)
        range_has_hands = any(
            self._weights[r][c] > 0
            for r in range(13) for c in range(13)
        )
        weights = self._weights if range_has_hands else [[1.0] * 13 for _ in range(13)]
        range_label = "" if range_has_hands else "  (full range — opponent range unknown)"

        board_set = set(self._board)
        all_cards = [f"{r}{s}" for r in RANKS for s in SUITS]

        # category → { canonical → combo_count }
        from collections import defaultdict
        cat_canon: Dict[str, Dict[str, int]] = {c: defaultdict(int) for c in self.CATEGORY_ORDER}
        total_combos = 0

        # Compute Hero's hand value if cards are known
        hero_val = None
        hero_cat = None
        hero_card_set = set(self._hero_cards)
        if len(self._hero_cards) == 2:
            hero_val = _eval_hand_value(self._hero_cards[0], self._hero_cards[1], self._board)
            hero_cat, _ = classify_holding(self._hero_cards[0], self._hero_cards[1], self._board)
            hero_label = self.CATEGORY_LABELS.get(hero_cat, hero_cat).replace('/', ' / ')
            if self._hero_hand_lbl:
                self._hero_hand_lbl.setText(f"→  {hero_label}")

        beats = ties = loses = 0

        for i, c1 in enumerate(all_cards):
            if c1 in board_set or c1 in hero_card_set:
                continue
            for c2 in all_cards[i + 1:]:
                if c2 in board_set or c2 in hero_card_set:
                    continue
                canon = cards_to_canonical(c1, c2)
                grid_pos = HAND_GRID_INDEX.get(canon)
                if grid_pos is None:
                    continue
                row, col = grid_pos
                if weights[row][col] <= 0:
                    continue

                made, _ = classify_holding(c1, c2, self._board)
                cat = made if made in cat_canon else 'no_pair'
                cat_canon[cat][canon] += 1
                total_combos += 1

                if hero_val is not None:
                    opp_val = _eval_hand_value(c1, c2, self._board)
                    if opp_val > hero_val:
                        beats += 1
                    elif opp_val == hero_val:
                        ties += 1
                    else:
                        loses += 1

        # Equity summary
        if hero_val is not None and total_combos > 0 and self._equity_bar:
            b_pct = beats / total_combos * 100
            t_pct = ties  / total_combos * 100
            l_pct = loses / total_combos * 100
            self._equity_bar.setText(
                f"Opponent beats Hero: {b_pct:.1f}%   |   "
                f"Tie: {t_pct:.1f}%   |   "
                f"Hero wins: {l_pct:.1f}%"
            )
            bar_color = '#cc2222' if b_pct > 50 else '#2a9d2a' if l_pct > 50 else '#888'
            self._equity_bar.setStyleSheet(
                f"font-size: 12px; font-weight: bold; padding: 4px 8px; "
                f"background: #f0f0f0; border-radius: 4px; border: 1px solid {bar_color}; "
                f"color: {bar_color};")

        if not range_has_hands:
            note = QLabel("ℹ  Opponent range unknown — showing all possible hands")
            note.setStyleSheet("color: #1565c0; font-style: italic; padding: 2px 0;")
            self.layout().insertWidget(2, note)

        bold_font = QFont("Segoe UI", 9)
        bold_font.setBold(True)

        for cat in self.CATEGORY_ORDER:
            canon_counts = cat_canon[cat]
            if not canon_counts:
                continue

            cat_total = sum(canon_counts.values())
            pct = cat_total / total_combos * 100 if total_combos else 0
            label = self.CATEGORY_LABELS[cat]
            color = self.CATEGORY_COLORS.get(cat, '#333')

            parent_item = QTreeWidgetItem(self._tree)
            parent_item.setText(0, label)
            parent_item.setText(1, str(cat_total))
            parent_item.setText(2, f"{pct:.1f}%")
            parent_item.setFont(0, bold_font)
            for col_idx in range(3):
                parent_item.setForeground(col_idx, QColor(color))

            # Child rows: one per canonical hand, sorted by combo count desc
            for canon, count in sorted(canon_counts.items(), key=lambda x: -x[1]):
                child = QTreeWidgetItem(parent_item)
                child.setText(0, f"  {canon}")
                child.setText(1, str(count))
                child.setFont(0, QFont("Consolas", 9))
                child.setForeground(0, QColor('#333'))
                child.setForeground(1, QColor('#555'))

        self._tree.expandAll()


class EditableRangePanel(QWidget):
    """Panel showing a hand range with street lock buttons and click-to-edit.

    mode='hero': fixed label (no dropdown)
    mode='opponent': dropdown for opponent selection
    """

    STREET_NAMES = ['preflop', 'flop', 'turn', 'river']
    STREET_LABELS = {'preflop': 'PF', 'flop': 'F', 'turn': 'T', 'river': 'R'}

    _BROADWAY_RANKS = frozenset({'A', 'K', 'Q', 'J', 'T'})

    playerChanged = Signal(str)
    cellWeightChanged = Signal(int, int, float)   # row, col, weight 0-1
    rangePercentChanged = Signal(float, float)    # lo, hi  (0.0–1.0) hand-strength band
    rangeWeightsSet = Signal(list)               # full 13×13 weight grid (bulk set)
    streetLockChanged = Signal(str, bool)
    useRangeChanged = Signal(bool)
    streetRangeClicked = Signal(str)             # a per-street mini grid was clicked

    def __init__(self, parent=None, mode='opponent'):
        super().__init__(parent)
        self._mode = mode
        self._lock_buttons: Dict[str, QPushButton] = {}
        self._current_weights: List[List[float]] = [[0.0] * 13 for _ in range(13)]
        self._board_cards: List[str] = []
        self._known_hand: Optional[Tuple[str, str]] = None  # exact hero cards when known
        # EV inputs: pot share (win + half of ties, 0-1), pot before the decision,
        # amount to call, and which player faces that call
        self._eq_share: Optional[float] = None
        self._ev_pot = 0.0
        self._ev_call = 0.0
        self._ev_actor = ''
        self._ev_bb = 0.0
        self._build_ui()

    # Fixed column widths (px) — shared between hero and opponent modes so items align
    _COL_PLAYER = 130   # player label / opponent label+combo
    _COL_LOCK_BTN   = 32  # each individual lock button (PF / F / T / R)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # ── Header row — QGridLayout so columns stay the same width in both modes ──
        header_widget = QWidget()
        header_widget.setFixedHeight(22)   # same height hero vs villain (combo drives height)
        self._header_grid = QGridLayout(header_widget)
        header_grid = self._header_grid
        header_grid.setContentsMargins(0, 0, 0, 0)
        header_grid.setSpacing(0)

        # Col 0 – player identity (hero label  OR  "Opponent:" + combo)
        id_container = QWidget()
        id_container.setFixedWidth(self._COL_PLAYER)
        id_layout = QHBoxLayout(id_container)
        id_layout.setContentsMargins(0, 0, 4, 0)
        id_layout.setSpacing(4)

        if self._mode == 'hero':
            self._title_label = QLabel("Hero")
            self._title_label.setStyleSheet("font-weight: bold; font-size: 11px;")
            id_layout.addWidget(self._title_label)
            id_layout.addStretch()
            self._combo = None
        else:
            self._combo = QComboBox()
            self._combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            self._combo.currentTextChanged.connect(self._on_player_changed)
            id_layout.addWidget(self._combo, 1)
            self._title_label = None

        header_grid.addWidget(id_container, 0, 0)

        # Col 1 – equity label (content-sized, no fixed width)
        self._equity_label = QLabel("Equity: --")
        self._equity_label.setStyleSheet(
            "font-weight: bold; font-size: 11px; color: #999; padding-right: 8px;"
        )
        self._equity_label.setMinimumWidth(90)
        header_grid.addWidget(self._equity_label, 0, 1)

        # Col 2 – pot-odds label (content-sized, no fixed width)
        self._pot_odds_label = QLabel("")
        self._pot_odds_label.setStyleSheet(
            "font-weight: bold; font-size: 11px; color: #222222; padding-right: 6px;"
        )
        header_grid.addWidget(self._pot_odds_label, 0, 2)

        # Col 3 – EV label (stretch column)
        self._ev_label = QLabel("")
        self._ev_label.setStyleSheet("font-weight: bold; font-size: 11px; color: #222222;")
        header_grid.addWidget(self._ev_label, 0, 3, Qt.AlignmentFlag.AlignLeft)
        header_grid.setColumnStretch(3, 1)

        # "Use range" toggle + "Lock Range" buttons live in their own widget so the parent
        # can place them elsewhere (the scenario puts them in the shared Breakdown bar)
        self.range_controls = QWidget()
        rc_lay = QHBoxLayout(self.range_controls)
        rc_lay.setContentsMargins(0, 0, 0, 0)
        rc_lay.setSpacing(0)

        # "Use range" toggle (retains space when hidden so layout stays stable)
        self._use_range_cb = QPushButton("Use range")
        self._use_range_cb.setCheckable(True)
        self._use_range_cb.setFixedSize(68, 18)
        self._use_range_cb.setStyleSheet(
            "QPushButton { font-size: 10px; background: #e0e0e0; color: #333; "
            "border: 1px solid #aaa; border-radius: 3px; padding: 0px 6px; }"
            "QPushButton:checked { background: #3a7abf; color: #fff; border-color: #2a5a9f; }"
            "QPushButton:hover { background: #d0d0d0; }"
            "QPushButton:checked:hover { background: #4a8acf; }"
        )
        self._use_range_cb.setToolTip("Use estimated range instead of known hole cards")
        self._use_range_cb.toggled.connect(self._on_use_range_toggled)
        self._use_range_cb.setVisible(False)
        sp = self._use_range_cb.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        self._use_range_cb.setSizePolicy(sp)
        rc_lay.addWidget(self._use_range_cb)

        lock_label = QLabel("Lock Range:")
        lock_label.setStyleSheet("font-size: 10px; color: #aaa; padding-left: 10px; padding-right: 2px;")
        rc_lay.addWidget(lock_label)

        # Individual lock buttons (PF / F / T / R)
        for street in self.STREET_NAMES:
            btn = QPushButton(self.STREET_LABELS[street])
            btn.setCheckable(True)
            btn.setFixedWidth(self._COL_LOCK_BTN)
            btn.setFixedHeight(18)
            btn.setProperty('street', street)
            btn.setStyleSheet(self._lock_button_style(False))
            btn.toggled.connect(lambda checked, s=street: self._on_lock_toggled(s, checked))
            self._lock_buttons[street] = btn
            rc_lay.addWidget(btn)

        # Player / Equity / pot odds / EV line: the parent places it (the scenario puts it in
        # the shared bar above the range pane)
        self.header_controls = header_widget

        # Main content: [grid / range% slider] | freq slider | hand dist
        content = QHBoxLayout()
        content.setSpacing(8)
        content.setContentsMargins(0, 0, 0, 0)

        # Left sub-column: grid with horizontal Range % slider underneath
        grid_col = QVBoxLayout()
        grid_col.setSpacing(4)
        grid_col.setContentsMargins(0, 0, 0, 0)

        self._grid = RangeGridWidget()
        self._grid.selectionChanged.connect(self._on_selection_changed)
        self._grid.cellDirectlyChanged.connect(self._on_direct_change)
        grid_col.addWidget(self._grid)

        # Shortcut buttons
        _btn_style = (
            "QPushButton { background-color: #2d7a2d; color: #fff; font-size: 9px; "
            "font-weight: bold; border: 1px solid #1e5c1e; border-radius: 3px; padding: 1px 4px; }"
            "QPushButton:hover { background-color: #3a9a3a; }"
            "QPushButton:pressed { background-color: #1e5c1e; }"
        )
        shortcut_row = QHBoxLayout()
        shortcut_row.setSpacing(3)
        shortcut_row.setContentsMargins(0, 0, 0, 0)
        for label in ('All', 'Pocket', 'Broadway', 'Suited', 'Clear'):
            sb = QPushButton(label)
            sb.setFixedHeight(20)
            sb.setStyleSheet(_btn_style)
            sb.clicked.connect(lambda _=False, lbl=label: self._apply_shortcut(lbl))
            shortcut_row.addWidget(sb)
        shortcut_row.addStretch()
        grid_col.addLayout(shortcut_row)

        # Range text edit
        self._range_edit = QLineEdit()
        self._range_edit.setPlaceholderText("Range (e.g. AA-TT,AKs,AQo+)")
        self._range_edit.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 9px; padding: 1px 3px;"
        )
        self._range_edit.setFixedHeight(20)
        self._range_edit.editingFinished.connect(self._on_range_edit_committed)
        grid_col.addWidget(self._range_edit)

        range_row = QHBoxLayout()
        range_row.setSpacing(4)
        range_row.setContentsMargins(0, 0, 0, 0)

        range_lbl = QLabel("Range %")
        range_lbl.setStyleSheet("font-size: 9px; font-weight: bold;")
        range_row.addWidget(range_lbl)

        self._range_pct_label = QLabel("0-100%")
        self._range_pct_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._range_pct_label.setStyleSheet("font-size: 9px; min-width: 44px;")
        range_row.addWidget(self._range_pct_label)

        self._range_pct_slider = _RangeSlider()
        self._range_pct_slider.valueChanged.connect(self._on_range_pct_changed)
        range_row.addWidget(self._range_pct_slider)

        grid_col.addLayout(range_row)

        # Stats label (Range % and combo count) — directly under the range slider
        self._stats_label = QLabel("Range: -- (-- combos)")
        self._stats_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._stats_label.setFixedHeight(16)
        self._stats_label.setStyleSheet("font-size: 10px; padding: 1px;")
        grid_col.addWidget(self._stats_label)

        content.addLayout(grid_col)

        # Freq slider column (vertical, right of grid, height tracks grid)
        freq_col = QVBoxLayout()
        freq_col.setSpacing(2)
        freq_col.setContentsMargins(0, 0, 0, 0)

        freq_lbl = QLabel("Freq")
        freq_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        freq_lbl.setStyleSheet("font-size: 9px; font-weight: bold;")
        freq_col.addWidget(freq_lbl)

        self._freq_pct_label = QLabel("100%")
        self._freq_pct_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._freq_pct_label.setStyleSheet("font-size: 9px; min-width: 28px;")
        freq_col.addWidget(self._freq_pct_label)

        self._freq_slider = QSlider(Qt.Orientation.Vertical)
        self._freq_slider.setRange(0, 100)
        self._freq_slider.setValue(100)
        self._freq_slider.setTickInterval(25)
        self._freq_slider.setTickPosition(QSlider.TickPosition.TicksRight)
        self._freq_slider.setMinimumWidth(28)
        self._freq_slider.setMinimumHeight(80)
        self._freq_slider.valueChanged.connect(self._on_freq_changed)
        freq_col.addWidget(self._freq_slider)

        freq_col.addStretch()

        content.addLayout(freq_col)

        self._hand_dist = HandDistWidget()
        self._hand_dist.setFixedWidth(210)
        content.addWidget(self._hand_dist)

        # Per-street range thumbnails (2x2); clicking one opens the range selector there
        streets_box = QWidget()
        sg = QGridLayout(streets_box)
        sg.setContentsMargins(8, 0, 0, 0)
        sg.setSpacing(6)
        self._street_minis: Dict[str, 'StreetMiniGrid'] = {}
        names = {'preflop': 'Preflop', 'flop': 'Flop', 'turn': 'Turn', 'river': 'River'}
        for i, street in enumerate(self.STREET_NAMES):
            mini = StreetMiniGrid(names[street])
            mini.setToolTip(f"{names[street]} range — click to edit")
            mini.clicked.connect(lambda s=street: self.streetRangeClicked.emit(s))
            self._street_minis[street] = mini
            sg.addWidget(mini, i // 2, i % 2, Qt.AlignmentFlag.AlignTop)
        content.addWidget(streets_box, 0, Qt.AlignmentFlag.AlignTop)

        content.addStretch()

        layout.addLayout(content, stretch=1)

        # (Equity label is in header row above; stats label is under range slider in grid_col)

        # Top hands list
        self._top_hands_label = QLabel("")
        self._top_hands_label.setWordWrap(True)
        self._top_hands_label.setFixedHeight(28)
        self._top_hands_label.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 9px; padding: 1px;"
        )
        layout.addWidget(self._top_hands_label)

        # Source label
        self._source_label = QLabel("Theoretical")
        self._source_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._source_label.setFixedHeight(14)
        self._source_label.setStyleSheet(
            "font-style: italic; font-size: 9px; color: #999; padding: 1px;"
        )
        layout.addWidget(self._source_label)

        layout.addStretch()

    @staticmethod
    def _lock_button_style(locked: bool) -> str:
        if locked:
            return (
                "QPushButton { background-color: #DAA520; color: #000; "
                "font-weight: bold; font-size: 10px; border: 1px solid #B8860B; "
                "border-radius: 3px; }"
            )
        return (
            "QPushButton { background-color: #555; color: #CCC; "
            "font-size: 10px; border: 1px solid #666; border-radius: 3px; }"
            "QPushButton:hover { background-color: #666; }"
        )

    def _on_lock_toggled(self, street: str, checked: bool):
        btn = self._lock_buttons[street]
        btn.setStyleSheet(self._lock_button_style(checked))
        self.streetLockChanged.emit(street, checked)

    def _on_selection_changed(self, cells: list):
        """When selection changes, update slider to show average weight."""
        if not cells:
            return
        weights = [self._current_weights[r][c] for r, c in cells]
        avg = sum(weights) / len(weights)
        self._freq_slider.blockSignals(True)
        self._freq_slider.setValue(int(round(avg * 100)))
        self._freq_pct_label.setText(f"{int(round(avg * 100))}%")
        self._freq_slider.blockSignals(False)

    def _on_direct_change(self, cells: list, weight: float):
        """Handle direct click/drag weight toggle from the grid."""
        for row, col in cells:
            self._current_weights[row][col] = weight
            self.cellWeightChanged.emit(row, col, weight)
        # Sync slider to reflect new state of selection
        self._on_selection_changed(list(self._grid.get_selected_cells()))
        self._refresh_range_edit()
        self._update_dist()

    def _on_range_pct_changed(self, lo: int, hi: int):
        """Update label and emit signal so parent can apply hand-strength band selection."""
        self._range_pct_label.setText(f"{lo}-{hi}%")
        self.rangePercentChanged.emit(lo / 100.0, hi / 100.0)

    def _on_freq_changed(self, value: int):
        """Emit weight change for every currently selected cell."""
        self._freq_pct_label.setText(f"{value}%")
        weight = value / 100.0
        for row, col in self._grid.get_selected_cells():
            self.cellWeightChanged.emit(row, col, weight)

    def _on_player_changed(self, name: str):
        self._update_ev()   # EV call applies only if the new player faces the bet
        if name:
            self.playerChanged.emit(name)

    def set_hero_cards(self, cards: List[str]):
        """Called by the parent tab to keep Hero's hole cards in sync."""
        self._hero_cards_known = [c for c in cards if c]

    def _open_breakdown(self):
        """Open the RiverBreakdownDialog for the current range and board."""
        name = self._combo.currentText() if self._combo else "Hero"
        hero = getattr(self, '_hero_cards_known', [])
        dlg = RiverBreakdownDialog(
            weights=self._current_weights,
            board_cards=self._board_cards,
            player_name=name,
            hero_cards=hero if len(hero) == 2 else None,
            parent=self,
        )
        dlg.exec()

    def _apply_shortcut(self, label: str):
        """Fill the grid based on a named shortcut."""
        w = [[0.0] * 13 for _ in range(13)]
        if label == 'All':
            for i in range(13):
                for j in range(13):
                    w[i][j] = 1.0
        elif label == 'Pocket':
            for i in range(13):
                w[i][i] = 1.0
        elif label == 'Broadway':
            for i in range(13):
                if RANKS[i] not in self._BROADWAY_RANKS:
                    continue
                for j in range(13):
                    if RANKS[j] in self._BROADWAY_RANKS:
                        w[i][j] = 1.0
        elif label == 'Suited':
            for i in range(13):
                for j in range(i + 1, 13):
                    w[i][j] = 1.0
        # 'Clear' leaves w as all zeros
        self._current_weights = w
        self._grid.set_weights(w)
        self._refresh_range_edit()
        self._update_dist()
        self.rangeWeightsSet.emit(self._current_weights)

    def _refresh_range_edit(self):
        """Sync the range text box to the current grid weights."""
        self._range_edit.blockSignals(True)
        self._range_edit.setText(range_to_str(self._current_weights))
        self._range_edit.blockSignals(False)

    def _on_range_edit_committed(self):
        """Parse the range text box and apply to grid."""
        text = self._range_edit.text()
        w = str_to_weights(text)
        self._current_weights = w
        self._grid.set_weights(w)
        self._refresh_range_edit()   # re-normalise display
        self._update_dist()
        self.rangeWeightsSet.emit(self._current_weights)

    def _on_use_range_toggled(self, checked: bool):
        self._use_range_cb.setText("Use hand" if checked else "Use range")
        if checked:
            filled = sum(1 for row in self._current_weights for w in row if w > 0)
            if filled <= 1:
                self._range_pct_slider.setValues(0, 25)
        self.useRangeChanged.emit(checked)

    # ---- Public API ----

    def set_has_known_cards(self, has_cards: bool):
        """Show/hide the 'Use range' checkbox based on whether player has known cards."""
        self._use_range_cb.setVisible(has_cards)

    def use_range(self) -> bool:
        """Return True if user wants estimated range instead of known cards."""
        return self._use_range_cb.isChecked()

    def set_use_range(self, value: bool):
        """Programmatically set the use-range toggle without emitting useRangeChanged."""
        self._use_range_cb.blockSignals(True)
        self._use_range_cb.setChecked(value)
        self._use_range_cb.setText("Use hand" if value else "Use range")
        self._use_range_cb.blockSignals(False)

    def set_player_label(self, text: str):
        """For hero mode: update the title label text."""
        if self._title_label:
            self._title_label.setText(text)

    def set_opponents(self, names: List[str]):
        """Populate the opponent dropdown (opponent mode only)."""
        if not self._combo:
            return
        self._combo.blockSignals(True)
        self._combo.clear()
        for name in names:
            self._combo.addItem(name)
        self._combo.blockSignals(False)
        if names:
            self._combo.setCurrentIndex(0)

    def current_opponent(self) -> str:
        if self._combo:
            return self._combo.currentText()
        return ''

    def select_opponent(self, name: str):
        """Switch the dropdown to the given opponent name."""
        if self._combo:
            idx = self._combo.findText(name)
            if idx >= 0:
                self._combo.setCurrentIndex(idx)

    def set_street_ranges(self, grids: Dict[str, List[List[float]]], saved: Set[str],
                          current: str, actions: Optional[Dict[str, Dict[str, str]]] = None):
        """Fill the per-street thumbnails: 13x13 weights per street, which streets have a
        saved (locked) range (marked ✓), the street the hand is on (highlighted), and the
        bet / check chosen per hand ({street: {hand: action}})."""
        names = {'preflop': 'Preflop', 'flop': 'Flop', 'turn': 'Turn', 'river': 'River'}
        for street, mini in self._street_minis.items():
            weights = [row[:] for row in (grids.get(street) or [[0.0] * 13 for _ in range(13)])]
            acts = {HAND_GRID_INDEX[h]: a for h, a in ((actions or {}).get(street) or {}).items()
                    if h in HAND_GRID_INDEX and a}
            if acts:
                # Only hands with an action (what goes on to the next street) — hands that are
                # just in the range aren't shown
                weights = [[weights[r][c] if (r, c) in acts else 0.0 for c in range(13)]
                           for r in range(13)]
            mini.set_weights(weights)
            mini.set_actions(acts)
            mini.set_player_name(names[street] + (" ✓" if street in saved else ""))
            mini.setToolTip(f"{names[street]} range"
                            f"{' (saved)' if street in saved else ' (automatic)'} — click to edit")
            mini.set_selected(street == current)

    def set_street_lock_state(self, street: str, locked: bool):
        """Programmatically set a lock button's state without emitting signal."""
        btn = self._lock_buttons.get(street)
        if btn:
            btn.blockSignals(True)
            btn.setChecked(locked)
            btn.setStyleSheet(self._lock_button_style(locked))
            btn.blockSignals(False)

    def is_street_locked(self, street: str) -> bool:
        btn = self._lock_buttons.get(street)
        return btn.isChecked() if btn else False

    def get_locked_streets(self) -> Set[str]:
        return {s for s, btn in self._lock_buttons.items() if btn.isChecked()}

    def set_lock_buttons_enabled(self, streets: List[str]):
        """Enable only buttons for streets that exist in this hand."""
        for street, btn in self._lock_buttons.items():
            btn.setEnabled(street in streets)

    def update_range(self, grid_weights: List[List[float]],
                     stats: Dict, top_hands: List[Tuple[str, float]],
                     source_label: str,
                     highlight_cell: Optional[Tuple[int, int]] = None):
        """Update the entire panel with new range data."""
        self._current_weights = [row[:] for row in grid_weights]
        self._grid.set_weights(grid_weights)

        if highlight_cell is not None:
            self._grid.set_highlight(*highlight_cell)
        else:
            self._grid.clear_highlight()

        combo_count = stats.get('combo_count', 0)
        pct = stats.get('percentage', 0.0)
        self._stats_label.setText(f"Range: {pct}% ({combo_count} combos)")

        lines = []
        for hand, weight in top_hands:
            lines.append(f"{hand}: {weight * 100:.0f}%")
        self._top_hands_label.setText("  ".join(lines))

        self._source_label.setText(source_label)
        self._refresh_range_edit()
        self._update_dist()

    def set_board_cards(self, cards: List[str]):
        """Push new board cards and refresh the distribution panel."""
        self._board_cards = list(cards)
        self._update_dist()

    def set_known_hand(self, cards: List[str]):
        """Set the exact known hole cards (hero mode) so distribution uses only that combo."""
        self._known_hand = (cards[0], cards[1]) if len(cards) == 2 else None
        self._update_dist()

    def _update_dist(self):
        dist = calc_range_distribution(
            self._current_weights, self._board_cards,
            known_hand=self._known_hand if not self.use_range() else None,
        )
        self._hand_dist.update_distribution(dist, bool(self._board_cards))

    def set_equity(self, pct: Optional[float], tie_pct: float = 0.0):
        """Set the equity label. None or negative → '--', else show percentage.

        tie_pct (0-100) isn't shown but counts as half a win in the EV figure.
        """
        self._eq_share = None if pct is None or pct < 0 else (pct + tie_pct / 2) / 100
        self._update_ev()
        if pct is None or pct < 0:
            self._equity_label.setText("Equity: --")
            self._equity_label.setStyleSheet(
                "font-weight: bold; font-size: 11px; color: #999; padding: 1px;"
            )
        else:
            self._equity_label.setText(f"Equity: {pct:.1f}%")
            if pct > 50:
                color = "#4CAF50"  # green
            elif pct < 50:
                color = "#F44336"  # red
            else:
                color = "#999"
            self._equity_label.setStyleSheet(
                f"font-weight: bold; font-size: 11px; color: {color}; padding: 1px;"
            )

    def set_pot_odds(self, call_amount: float, pot: float):
        """Show pot odds next to equity. call_amount=0 hides the label."""
        if call_amount <= 0:
            self._pot_odds_label.setText("")
        else:
            total = pot + call_amount
            pct = 100.0 * call_amount / total if total > 0 else 0
            ratio = pot / call_amount if call_amount > 0 else 0
            self._pot_odds_label.setText(f"PO: {ratio:.1f}:1 ({pct:.0f}%)")

    def set_ev_context(self, pot: float, call_amount: float, actor: str,
                       big_blind: float = 0.0):
        """Pot before the current decision, the amount to call, who faces it,
        and the big blind (for the EV in BBs; 0 hides it)."""
        self._ev_pot = pot
        self._ev_call = call_amount
        self._ev_actor = actor
        self._ev_bb = big_blind
        self._update_ev()

    def _fmt_bb(self, amount: float, signed: bool = False) -> str:
        """' (+2.4 BB)' style suffix for a dollar amount, or '' when the BB is unknown."""
        if self._ev_bb <= 0:
            return ''
        bbs = amount / self._ev_bb
        return f" ({bbs:+.1f} BB)" if signed else f" ({bbs:.1f} BB)"

    def _player_name(self) -> str:
        return 'Hero' if self._mode == 'hero' else self.current_opponent()

    def _update_ev(self):
        """Show EV of calling when this panel's player faces a bet, else their pot share."""
        eq, pot = self._eq_share, self._ev_pot
        if eq is None or pot <= 0:
            self._ev_label.setText("")
            self._ev_label.setToolTip("")
            return
        call = self._ev_call
        if call > 0 and self._ev_actor == self._player_name():
            ev = eq * (pot + call) - call
            sign = '+' if ev >= 0 else '-'
            color = "#4CAF50" if ev >= 0 else "#F44336"
            self._ev_label.setText(f"EV call: {sign}${abs(ev):.2f}{self._fmt_bb(ev, signed=True)}")
            self._ev_label.setToolTip(
                f"Equity × (pot + call) − call = {eq:.1%} × ${pot + call:.2f} − ${call:.2f}\n"
                "Assumes the hand is checked down after calling (no further betting).")
        else:
            ev = eq * pot
            color = "#222222"
            self._ev_label.setText(f"EV: ${ev:.2f}{self._fmt_bb(ev)}")
            self._ev_label.setToolTip(
                f"Pot share = equity × pot = {eq:.1%} × ${pot:.2f}\n"
                "Expected amount won from the current pot if the hand is checked down.")
        self._ev_label.setStyleSheet(f"font-weight: bold; font-size: 11px; color: {color};")

    def clear_range(self):
        """Clear all range display."""
        empty = [[0.0] * 13 for _ in range(13)]
        self._grid.set_weights(empty)
        self._grid.clear_highlight()
        self._stats_label.setText("Range: -- (-- combos)")
        self._equity_label.setText("Equity: --")
        self._equity_label.setStyleSheet(
            "font-weight: bold; font-size: 11px; color: #999; padding: 1px;"
        )
        self._eq_share = None
        self._update_ev()
        self._top_hands_label.setText("")
        self._source_label.setText("")


class PokerTableWidget(QWidget):
    """Visual poker table widget drawn with QPainter."""

    playerCardClicked = Signal(int, int)   # emits (seat_number, card_index 0 or 1)
    boardCardClicked = Signal(str, int)  # emits (board_key, card_idx_within_street)
    playerBoxClicked = Signal(int)         # emits seat_number (bottom bar clicked)

    CARD_W = 44
    CARD_H = 58
    CARD_R = 5
    CARD_GAP = 5
    BOARD_SCALE = 1.15   # community cards drawn larger than hole cards
    HOLE_SCALE  = 0.85   # player hole cards drawn smaller than community cards

    SUIT_SYM = {'h': '\u2665', 'd': '\u2666', 'c': '\u2663', 's': '\u2660'}
    SUIT_CLR = {
        'h': QColor(220, 40, 40), 'd': QColor(220, 40, 40),
        'c': QColor(30, 30, 30), 's': QColor(30, 30, 30),
    }

    SEAT_ANGLES_6 = {1: 270, 2: 210, 3: 150, 4: 90, 5: 30, 6: 330}
    SEAT_ANGLES_9 = {
        1: 270, 2: 230, 3: 190, 4: 150, 5: 110,
        6: 70, 7: 30, 8: 350, 9: 310,
    }

    def __init__(self, parent=None, hand_data: Dict = None):
        super().__init__(parent)
        self.hand_data = hand_data or {}
        self._card_hit_areas: Dict[Tuple[int, int], QRectF] = {}  # (seat, card_idx) -> rect
        self._board_hit_areas: Dict[Tuple[str, int], QRectF] = {}  # (board_key, card_idx) -> rect
        self._player_box_hit_areas: Dict[int, QRectF] = {}         # seat -> bottom bar rect
        self.setMinimumSize(200, 120)
        from PySide6.QtWidgets import QSizePolicy
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        sp.setRetainSizeWhenHidden(True)
        self.setSizePolicy(sp)

        info = self.hand_data.get('hand_info', {})
        self._players = self.hand_data.get('players', [])
        self._max_players = int(info.get('max_players', 6) or 6)
        self._button_seat = int(info.get('button_seat', 0) or 0)
        self._board_cards = self._parse_cards(info.get('board_cards', ''))
        self._pot_size = float(info.get('pot_size', 0) or 0)

        self._seat_map: Dict[int, Dict] = {}
        for p in self._players:
            self._seat_map[int(p.get('seat_number', 0))] = p

        self._active_player: Optional[str] = None
        self._edit_card: Optional[Tuple[int, int]] = None  # (seat, card_idx) with red border
        self._edit_board_card: Optional[Tuple[str, int]] = None  # (board_key, card_idx) with red border
        self._show_bet_guide = False   # yellow bet ring guide line
        self._show_box_guide = False   # cyan player-box guide line

        # Chip-slide animation state
        self._anim_progress: float = 1.0   # 0.0 → 1.0; 1.0 = finished
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)   # ~60fps
        self._anim_timer.timeout.connect(self._anim_tick)

        # Guide-line checkboxes overlaid on the top-right of the widget, stacked
        from PySide6.QtWidgets import QCheckBox as _QCB
        self._chk_bet = _QCB("Bet line", self)
        self._chk_bet.setChecked(False)
        self._chk_bet.setStyleSheet("font-size: 8px; color: #c8a800; background: transparent;")
        self._chk_bet.stateChanged.connect(lambda s: self.set_show_bet_guide(bool(s)))

        self._chk_box = _QCB("Box line", self)
        self._chk_box.setChecked(False)
        self._chk_box.setStyleSheet("font-size: 8px; color: #00bcd4; background: transparent;")
        self._chk_box.stateChanged.connect(lambda s: self.set_show_box_guide(bool(s)))

        self._player_bets: Dict[str, float] = {}
        self._player_winnings: Dict[str, float] = {}
        self._display_stacks: Dict[str, float] = {}
        self._folded_players: set = set()
        self._main_pot: float = 0.0
        self._big_blind: float = float(info.get('big_blind', 0) or 0) or 1.0

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(500, 350)

    def _anim_tick(self):
        self._anim_progress = min(self._anim_progress + 0.033, 1.0)  # ~500ms total
        if self._anim_progress >= 1.0:
            self._anim_timer.stop()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_guide_checkboxes()

    def _position_guide_checkboxes(self):
        w = max(self._chk_bet.sizeHint().width(), self._chk_box.sizeHint().width())
        ch = self._chk_bet.sizeHint().height()
        x = self.width() - w - 6
        self._chk_bet.setGeometry(x, 4, w, ch)
        self._chk_box.setGeometry(x, 4 + ch, w, ch)

    def set_show_bet_guide(self, visible: bool):
        self._show_bet_guide = visible
        self.update()

    def set_show_box_guide(self, visible: bool):
        self._show_box_guide = visible
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        for (seat, card_idx), hit_rect in self._card_hit_areas.items():
            if hit_rect.contains(pos.x(), pos.y()):
                self.playerCardClicked.emit(seat, card_idx)
                return
        for (board_key, card_idx), hit_rect in self._board_hit_areas.items():
            if hit_rect.contains(pos.x(), pos.y()):
                self.boardCardClicked.emit(board_key, card_idx)
                return
        for seat, hit_rect in self._player_box_hit_areas.items():
            if hit_rect.contains(pos.x(), pos.y()):
                self.playerBoxClicked.emit(seat)
                return

    def set_hand_data(self, hand_data: Dict):
        """Replace hand data and reset all display state."""
        self.hand_data = hand_data or {}
        info = self.hand_data.get('hand_info', {})
        self._players = self.hand_data.get('players', [])
        self._max_players = int(info.get('max_players', 6) or 6)
        self._button_seat = int(info.get('button_seat', 0) or 0)
        self._board_cards = self._parse_cards(info.get('board_cards', ''))
        self._pot_size = float(info.get('pot_size', 0) or 0)
        self._seat_map = {}
        for p in self._players:
            self._seat_map[int(p.get('seat_number', 0))] = p
        self._active_player = None
        self._player_bets = {}
        self._player_winnings = {}
        self._display_stacks = {}
        self._main_pot = 0.0
        self._big_blind = float(info.get('big_blind', 0) or 0) or 1.0
        self.update()

    # ---- animation control ----

    def set_board_cards(self, cards: list):
        """Update displayed board cards. cards is a list of (rank, suit) tuples."""
        self._board_cards = cards
        self.update()

    def set_pot_size(self, pot: float):
        """Update displayed pot size."""
        self._pot_size = pot
        self.update()

    def set_player_folded(self, player_name: str):
        """Mark a player as folded on the table."""
        self._folded_players.add(player_name)
        self.update()

    def set_active_player(self, name: Optional[str]):
        """Set the highlighted active player (None to clear)."""
        self._active_player = name
        self.update()

    def set_edit_card(self, seat: Optional[int], card_idx: int = 0):
        """Set which card slot has a red edit border (None to clear)."""
        if seat is None:
            self._edit_card = None
        else:
            self._edit_card = (seat, card_idx)
        self.update()

    def set_edit_board_card(self, board_key: Optional[str], card_idx: int = 0):
        """Set which community card slot has a red edit border (None to clear)."""
        self._edit_board_card = (board_key, card_idx) if board_key else None
        self.update()

    def set_player_bet(self, player_name: str, amount: float):
        """Set the current-street bet for a player."""
        self._player_bets[player_name] = amount
        self.update()

    def set_main_pot(self, amount: float):
        """Set the main pot (bets collected from previous streets)."""
        self._main_pot = amount
        self.update()

    def set_player_winnings(self, player_name: str, amount: float):
        """Set winnings for a player — shown instantly at their seat."""
        self._player_winnings[player_name] = amount
        self._anim_progress = 1.0   # skip animation
        self.update()

    def set_player_stack(self, player_name: str, amount: float):
        """Override the displayed stack for a player."""
        self._display_stacks[player_name] = max(0.0, amount)
        self.update()

    def reset_players(self):
        """Reset all players to unfolded, clear active player, board, pot, and bets."""
        self._folded_players.clear()
        self._active_player = None
        self._board_cards = []
        self._pot_size = 0.0
        self._player_bets.clear()
        self._player_winnings.clear()
        self._display_stacks.clear()
        self._main_pot = 0.0
        self.update()

    # ---- helpers ----

    @staticmethod
    def _parse_cards(cards_str: str) -> list:
        if not cards_str or not cards_str.strip():
            return []
        result = []
        for c in cards_str.split(','):
            c = c.strip()
            if len(c) >= 2:
                result.append((c[:-1], c[-1]))
        return result

    def _find_hero_name(self) -> str:
        # First pass: explicit 'Hero' player
        for p in self._players:
            if p.get('player_name') == 'Hero':
                return 'Hero'
        # Second pass: player with known hole cards (likely the user's seat)
        for p in self._players:
            if p.get('hole_cards'):
                return p.get('player_name', '')
        return 'Hero'

    def _get_seat_positions(self, rect) -> Dict[int, tuple]:
        cx = rect.center().x()
        cy = rect.center().y()

        # Mirror _draw_table geometry exactly so seats sit just outside the rail.
        table_rect = rect.adjusted(35, 25, -35, -25)
        r = table_rect.height() * 0.45          # corner radius (pill shape)
        hw = table_rect.width()  / 2 + 12       # rail half-width
        hh = table_rect.height() / 2 + 12       # rail half-height
        rr = r + 12                              # rail corner radius
        seat_pad = 38                            # pixels beyond rail to seat box center

        base_angles = self.SEAT_ANGLES_9 if self._max_players > 6 else self.SEAT_ANGLES_6

        # Seats in clockwise order starting from seat 1.
        all_seats = sorted(base_angles.keys())

        # Seat ring: geometrically consistent pill shape.
        # Arc radius = hh + h_pad so arcs connect the top/bottom straights correctly.
        h_pad = 24                  # vertical distance from rail to seat box centre
        sr = hh + h_pad             # arc radius — matches top/bottom straight y exactly
        sx = hw - rr                # half-extent of the top/bottom straight portions

        # Full perimeter = 2 long straights + 2 semicircles
        perim = 4.0 * sx + 2.0 * math.pi * sr

        def _ring_point(t):
            """Screen (x, y) on the seat ring at clockwise arc distance t
            starting from the top centre."""
            t %= perim
            # ① top-right straight  → right
            if t < sx:
                return cx + t, cy - (hh + h_pad)
            t -= sx
            # ② right semicircle (top → bottom, clockwise)
            arc = math.pi * sr
            if t < arc:
                a = math.pi / 2.0 - t / sr
                return cx + sx + sr * math.cos(a), cy - sr * math.sin(a)
            t -= arc
            # ③ bottom-right straight  → left
            if t < sx:
                return cx + sx - t, cy + (hh + h_pad)
            t -= sx
            # ④ bottom-left straight  → left
            if t < sx:
                return cx - t, cy + (hh + h_pad)
            t -= sx
            # ⑤ left semicircle (bottom → top, clockwise)
            if t < arc:
                a = -math.pi / 2.0 - t / sr
                return cx - sx + sr * math.cos(a), cy - sr * math.sin(a)
            t -= arc
            # ⑥ top-left straight  → right (back to centre)
            return cx - sx + t, cy - (hh + h_pad)

        n = len(all_seats)

        # Heads-up (2 occupied seats): Hero on right (3 o'clock), villain on left (9 o'clock)
        occupied_seats = [s for s in all_seats if s in self._seat_map]
        if len(occupied_seats) == 2:
            hero_seat = next(
                (s for s, p in self._seat_map.items()
                 if p.get('player_name') == 'Hero'),
                occupied_seats[0]
            )
            positions = {}
            for seat in all_seats:
                if seat == hero_seat:
                    positions[seat] = _ring_point(perim / 4)       # right (3 o'clock)
                elif seat in occupied_seats:
                    positions[seat] = _ring_point(3 * perim / 4)   # left (9 o'clock)
                else:
                    positions[seat] = _ring_point(0)               # unused seat
            return positions

        # Find Hero's seat for rotation (used by both 6-max and 9-max paths).
        hero_seat = next(
            (s for s, p in self._seat_map.items()
             if p.get('player_name') == 'Hero'),
            all_seats[0]
        )
        hero_idx = all_seats.index(hero_seat) if hero_seat in all_seats else 0

        if n > 6:
            # 9-max: non-uniform layout matching standard poker site style.
            # 3 seats near top (~11-2 o'clock), 2 on sides, 4 near bottom (~4:30-7:30).
            # Gaps at 12 o'clock (pot text) and 6 o'clock (board area).
            # Index 0 = Hero position; sequence goes clockwise.
            # Top 3 seats match bottom 4 span (0.32 of perim) with a dummy slot at
            # ~0.94 (just left of 12 o'clock), keeping 12 o'clock clear.
            fracs = [0.16, 0.25, 0.34, 0.44, 0.56, 0.66, 0.75, 0.84, 0.06]
            positions = {}
            for i, seat in enumerate(all_seats):
                rotated_i = (i - hero_idx) % n
                t = fracs[rotated_i % len(fracs)] * perim
                x, y = _ring_point(t)
                positions[seat] = (x, y)
            return positions

        # 6-max: equal spacing, Hero at perim/12 (~1 o'clock).
        hero_t = perim / 12

        positions = {}
        for i, seat in enumerate(all_seats):
            rotated_i = (i - hero_idx) % n
            t = hero_t + rotated_i * perim / n
            x, y = _ring_point(t)
            positions[seat] = (x, y)
        return positions

    # ---- painting ----

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(62, 62, -62, -62)

        self._draw_background(painter, self.rect())
        self._draw_table(painter, rect)
        self._draw_pot(painter, rect)
        self._draw_community_cards(painter, rect)

        self._card_hit_areas.clear()
        self._player_box_hit_areas.clear()
        positions = self._get_seat_positions(rect)
        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                self._draw_player(painter, px, py, player, seat == self._button_seat, seat=seat)

        # Draw player bets (chips between player box edge and center)
        table_cx = rect.center().x()
        table_cy = rect.center().y()
        _hs = self.HOLE_SCALE
        box_w = 2 * int(self.CARD_W * _hs) + 1
        box_h = int(self.CARD_H * _hs) + 15 + 14 + 2
        box_shift = 6

        # Bet ring geometry (matches the reference line drawn in _draw_table)
        _bet_inset = 48
        t_rect = rect.adjusted(35, 25, -35, -25)   # table_rect
        bet_hw = t_rect.width()  / 2 - _bet_inset          # bet ring half-width
        bet_hh = t_rect.height() / 2 - _bet_inset          # bet ring half-height
        bet_r  = max(t_rect.height() * 0.45 - _bet_inset, 0)  # bet ring corner radius
        bet_sx = max(bet_hw - bet_r, 0)            # straight x extent
        bet_sy = max(bet_hh - bet_r, 0)            # straight y extent

        def _chip_pos(px, py, gap=0):
            """Return (cx, cy, ndx, ndy) — chip on bet ring.
            Straight edges: preserve the player's axis (x for top/bottom, y for sides).
            Corner arcs: project from the corner centre toward the player onto the arc."""
            dx, dy = px - table_cx, py - table_cy
            dist = math.hypot(dx, dy)
            if dist < 1:
                return table_cx, table_cy, 0.0, -1.0
            udx, udy = dx / dist, dy / dist
            ndx, ndy = -udx, -udy

            side_threshold = box_h * 0.5
            sign_x = 1 if px > table_cx else -1
            sign_y = 1 if py > table_cy else -1
            rel_x = abs(px - table_cx)
            rel_y = abs(py - table_cy)

            in_corner = rel_x > bet_sx and rel_y > bet_sy

            if in_corner:
                # Corner arc: snap to ring in direction from corner-centre toward player
                ccx = table_cx + sign_x * bet_sx
                ccy = table_cy + sign_y * bet_sy
                ddx, ddy = px - ccx, py - ccy
                dd = math.hypot(ddx, ddy)
                if dd > 0:
                    chip_cx = ccx + bet_r * ddx / dd
                    chip_cy = ccy + bet_r * ddy / dd
                else:
                    chip_cx, chip_cy = ccx + bet_r * sign_x, ccy + bet_r * sign_y
            elif abs(py - table_cy) > side_threshold:
                # Straight top/bottom edge: preserve player x, snap y
                chip_cx = max(table_cx - bet_sx, min(table_cx + bet_sx, px))
                chip_cy = table_cy + sign_y * bet_hh
            else:
                # Straight left/right edge: preserve player y, snap x
                chip_cx = table_cx + sign_x * bet_hw
                chip_cy = max(table_cy - bet_sy, min(table_cy + bet_sy, py))

            return chip_cx, chip_cy, ndx, ndy

        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                name = player.get('player_name', '')
                bet = self._player_bets.get(name, 0)
                if bet > 0:
                    cx, cy, ndx, ndy = _chip_pos(px, py, 16)
                    self._draw_chip_stack(painter, cx, cy, bet, ndx=ndx, ndy=ndy)

        # Draw player winnings — animated slide from pot centre when progress < 1
        pot_cx = rect.center().x()
        pot_chips_y = rect.center().y() + self.CARD_H * self.BOARD_SCALE / 2 + 16
        t = self._anim_progress
        # Ease out cubic: decelerate into final position
        ease = 1.0 - (1.0 - t) ** 3

        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                name = player.get('player_name', '')
                winnings = self._player_winnings.get(name, 0)
                if winnings > 0:
                    wx, wy, ndx, ndy = _chip_pos(px, py, 16)
                    draw_x = pot_cx + (wx - pot_cx) * ease
                    draw_y = pot_chips_y + (wy - pot_chips_y) * ease
                    self._draw_chip_stack(painter, draw_x, draw_y, winnings, large=True, ndx=ndx, ndy=ndy)

        painter.end()

    def _draw_background(self, painter: QPainter, rect):
        grad = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
        grad.setColorAt(0.0, QColor(8, 8, 8))      # black at top
        grad.setColorAt(1.0, QColor(200, 200, 200)) # light grey at bottom
        painter.fillRect(rect, grad)

    def _draw_table(self, painter: QPainter, rect):
        table_rect = rect.adjusted(35, 25, -35, -25)
        corner_r = table_rect.height() * 0.45  # large radius gives pill/stadium shape
        tcx = table_rect.center().x()
        tcy = table_rect.center().y()

        # ── Rail (wood/leather) ──
        rail = table_rect.adjusted(-12, -12, 12, 12)
        rail_r = corner_r + 12

        # Outer shadow ring
        shadow = rail.adjusted(-3, -3, 3, 3)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 120))
        painter.drawRoundedRect(QRectF(shadow), rail_r + 3, rail_r + 3)

        # Rail gradient — dark grey to near-black
        rail_grad = QLinearGradient(rail.left(), rail.top(), rail.left(), rail.bottom())
        rail_grad.setColorAt(0.0,  QColor(40,  40,  40))
        rail_grad.setColorAt(0.4,  QColor(30,  30,  30))
        rail_grad.setColorAt(0.7,  QColor(80,  80,  80))
        rail_grad.setColorAt(1.0,  QColor(145, 145, 145))
        painter.setBrush(rail_grad)
        painter.setPen(QPen(QColor(10, 10, 10), 1))
        painter.drawRoundedRect(QRectF(rail), rail_r, rail_r)

        # Thin bright rim on rail top edge
        painter.setPen(QPen(QColor(110, 110, 110, 160), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(rail.adjusted(1, 1, -1, -1)), rail_r - 1, rail_r - 1)

        # ── Felt with radial gradient ──
        felt_path = QPainterPath()
        felt_path.addRoundedRect(QRectF(table_rect), corner_r, corner_r)

        radius = max(table_rect.width(), table_rect.height()) * 0.6
        felt_grad = QRadialGradient(tcx, tcy - table_rect.height() * 0.1, radius)
        felt_grad.setColorAt(0.0, QColor(62, 150, 82))   # bright centre
        felt_grad.setColorAt(0.5, QColor(42, 122, 62))   # mid green
        felt_grad.setColorAt(1.0, QColor(20,  75, 38))   # dark edge

        painter.save()
        painter.setClipPath(felt_path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(felt_grad)
        painter.drawRoundedRect(QRectF(table_rect), corner_r, corner_r)
        painter.restore()

        # ── Decorative inner line ──
        inner = table_rect.adjusted(10, 10, -10, -10)
        inner_r = max(corner_r - 10, 0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(80, 185, 100, 150), 1))
        painter.drawRoundedRect(QRectF(inner), inner_r, inner_r)

        # ── Bet positioning reference line (yellow) ──
        if self._show_bet_guide:
            _bi = 48
            bet_ring = table_rect.adjusted(_bi, _bi, -_bi, -_bi)
            bet_ring_r = max(corner_r - _bi, 0)
            painter.setPen(QPen(QColor(255, 220, 0), 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(bet_ring), bet_ring_r, bet_ring_r)

        # ── Player box alignment reference line (cyan) ──
        if self._show_box_guide:
            box_ring = table_rect.adjusted(-12 - 44, -12 - 44, 12 + 44, 12 + 44)
            box_ring_r = corner_r + 12 + 44
            painter.setPen(QPen(QColor(0, 220, 255), 2, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(box_ring), box_ring_r, box_ring_r)

    def _draw_chip_stack(self, painter: QPainter, cx, cy, amount, large=False,
                         ndx=0.0, ndy=-1.0):
        """Draw chip ellipses (toward center) with dollar label (toward player box).

        ndx, ndy: unit vector pointing from player toward table center.
        """
        if amount <= 0:
            return

        bb = self._big_blind
        ratio = amount / bb

        # Determine chip count and colors based on BB ratio
        chip_colors = []
        if ratio < 1:
            chip_colors = [QColor(220, 220, 220)]
        elif ratio < 5:
            chip_colors = [QColor(200, 50, 50), QColor(220, 220, 220)]
        elif ratio < 15:
            chip_colors = [QColor(40, 140, 40), QColor(200, 50, 50), QColor(220, 220, 220)]
        else:
            chip_colors = [QColor(30, 30, 30), QColor(40, 140, 40),
                           QColor(200, 50, 50), QColor(220, 220, 220)]

        chip_w = 14 if large else 12
        chip_h = 5
        v_offset = 3

        # Stack grows upward from cy
        stack_height = chip_h + (len(chip_colors) - 1) * v_offset
        base_y = cy - stack_height / 2

        for i, color in enumerate(chip_colors):
            ey = base_y + (len(chip_colors) - 1 - i) * v_offset
            chip_rect = QRectF(cx - chip_w / 2, ey, chip_w, chip_h)

            painter.setPen(QPen(QColor(0, 0, 0), 1))
            painter.setBrush(color)
            painter.drawEllipse(chip_rect)

            highlight = chip_rect.adjusted(2, 1, -2, -2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 60))
            painter.drawEllipse(highlight)

        # Dollar text always directly below chip stack
        painter.setPen(QColor(255, 255, 180))
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        text_y = base_y + stack_height + 1
        text_rect = QRectF(cx - 22, text_y, 44, 14)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, f"${amount:.2f}")

    def _draw_pot(self, painter: QPainter, rect):
        if self._pot_size <= 0:
            return

        pot_cx = rect.center().x()

        bch = self.CARD_H * self.BOARD_SCALE

        # Pot text label just above community cards
        text_y = rect.center().y() - bch / 2 - 12
        painter.setPen(QColor(255, 255, 200))
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        text_rect = QRectF(pot_cx - 80, text_y, 160, 22)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, f"Pot: ${self._pot_size:.2f}")

        # Draw chip stack for the main pot (hidden once chips start sliding to winner)
        if self._main_pot > 0 and not self._player_winnings:
            chips_y = rect.center().y() + bch / 2 + 16
            self._draw_chip_stack(painter, pot_cx, chips_y, self._main_pot, large=True)

    def _draw_community_cards(self, painter: QPainter, rect):
        self._board_hit_areas.clear()

        # Map absolute board position → (street_key, card_idx_within_street)
        _POS_TO_KEY = [
            ('board_flop', 0), ('board_flop', 1), ('board_flop', 2),
            ('board_turn', 0), ('board_river', 0),
        ]

        bs = self.BOARD_SCALE
        bcw = self.CARD_W * bs
        bch = self.CARD_H * bs
        bcgap = self.CARD_GAP * bs

        board_cx = rect.center().x()
        board_cy = rect.center().y() - bch / 2 + 8
        edit = self._edit_board_card  # Optional[Tuple[str, int]]

        # Determine absolute position of the edit slot (if any)
        edit_abs = -1
        if edit:
            ek, ei = edit
            if ek == 'board_flop':
                edit_abs = ei
            elif ek == 'board_turn':
                edit_abs = 3
            elif ek == 'board_river':
                edit_abs = 4

        n = len(self._board_cards)
        num_slots = max(n, edit_abs + 1 if edit_abs >= 0 else 0)

        if num_slots == 0:
            # Empty board — show a clickable empty flop area
            empty_w = 3 * bcw + 2 * bcgap
            self._board_hit_areas[('board_flop', 0)] = QRectF(
                board_cx - empty_w / 2, board_cy, empty_w, bch)
            return

        total_w = num_slots * bcw + (num_slots - 1) * bcgap
        sx = board_cx - total_w / 2

        for i in range(num_slots):
            if i >= len(_POS_TO_KEY):
                break
            slot_key = _POS_TO_KEY[i]
            x = sx + i * (bcw + bcgap)
            hit_rect = QRectF(x, board_cy, bcw, bch)
            self._board_hit_areas[slot_key] = hit_rect

            card = self._board_cards[i] if i < n else None
            if card is None:
                self._draw_empty_card_slot(painter, x, board_cy, bcw, bch)
            else:
                rank, suit = card
                self._draw_card_face(painter, x, board_cy, rank, suit, scale=bs)

            # Red border on the active edit slot
            if edit and slot_key == edit:
                r = self.CARD_R * bs
                painter.setPen(QPen(QColor(220, 30, 30), 2.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(x, board_cy, bcw, bch), r, r)

    def _draw_card_face(self, painter: QPainter, x, y, rank, suit, scale=1.0):
        w = self.CARD_W * scale
        h = self.CARD_H * scale
        r = self.CARD_R * scale
        card_rect = QRectF(x, y, w, h)

        painter.setPen(QPen(QColor(120, 120, 120), 1))
        painter.setBrush(QColor(255, 255, 255))
        painter.drawRoundedRect(card_rect, r, r)

        color = self.SUIT_CLR.get(suit, QColor(0, 0, 0))
        painter.setPen(color)

        # Rank — centred in top third
        rank_size = max(9, int(16 * scale))
        if len(rank) > 1:
            rank_size = max(8, int(13 * scale))
        painter.setFont(QFont("Segoe UI", rank_size, QFont.Weight.Bold))
        rank_rect = QRectF(x + 1, y + h * 0.02, w - 2, h * 0.38)
        painter.drawText(rank_rect,
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                         | Qt.TextFlag.TextDontClip, rank)

        # Suit symbol — centred in lower two-thirds
        suit_size = max(12, int(23 * scale))
        painter.setFont(QFont("Segoe UI", suit_size, QFont.Weight.Bold))
        sym = self.SUIT_SYM.get(suit, '?')
        suit_rect = QRectF(x + 1, y + h * 0.37, w - 2, h * 0.61)
        painter.drawText(suit_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, sym)

    def _draw_card_back(self, painter: QPainter, x, y, scale=1.0):
        w = self.CARD_W * scale
        h = self.CARD_H * scale
        r = self.CARD_R * scale
        card_rect = QRectF(x, y, w, h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(40, 40, 40))
        painter.drawRoundedRect(card_rect, r, r)

        inner = card_rect.adjusted(2 * scale, 2 * scale, -2 * scale, -2 * scale)
        painter.setBrush(QColor(72, 72, 72))
        painter.drawRoundedRect(inner, 2, 2)

        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(inner.adjusted(scale, scale, -scale, -scale), 1, 1)
        painter.setClipPath(clip)
        painter.setPen(QPen(QColor(130, 130, 130), 0.8))
        step = max(4, int(5 * scale))
        x0f, y0f = inner.left(), inner.top()
        x1f, y1f = inner.right(), inner.bottom()
        dh = y1f - y0f
        span = int(x1f - x0f) + int(dh) + step
        for offset in range(-int(dh), span, step):
            painter.drawLine(QPointF(x0f + offset, y0f), QPointF(x0f + offset + dh, y1f))
            painter.drawLine(QPointF(x0f + offset, y1f), QPointF(x0f + offset + dh, y0f))
        painter.restore()

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(140, 140, 140, 200), 1.0))
        painter.drawRoundedRect(card_rect.adjusted(scale, scale, -scale, -scale), r, r)


    def _draw_empty_card_slot(self, painter: QPainter, x, y, w, h):
        """Draw a hatched empty card slot indicating a removable/editable card."""
        r = self.CARD_R * (w / self.CARD_W)
        card_rect = QRectF(x, y, w, h)

        painter.setPen(QPen(QColor(100, 100, 100), 1))
        painter.setBrush(QColor(140, 80, 60, 160))
        painter.drawRoundedRect(card_rect, r, r)

        # Diagonal hatching lines
        painter.setPen(QPen(QColor(180, 140, 100), 1))
        step = 5
        for offset in range(0, int(w + h), step):
            x1 = x + min(offset, w)
            y1 = y + max(0, offset - w)
            x2 = x + max(0, offset - h)
            y2 = y + min(offset, h)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def _draw_player(self, painter: QPainter, cx, cy, player: Dict, is_button: bool, seat: int = 0):
        name = player.get('player_name', '???')
        stack = self._display_stacks.get(name, float(player.get('starting_stack', 0) or 0))
        hole_str = player.get('hole_cards', '') or ''
        folded = name in self._folded_players
        participated = bool(player.get('participated', True))

        # Layout: two wide cards (top) | name bar | stack bar (bottom)
        name_h  = 15   # middle bar height
        stack_h = 14   # bottom bar height
        cgap = 1       # gap between the two cards
        pad  = 0       # outer horizontal padding
        hs = self.HOLE_SCALE
        cw = int(self.CARD_W * hs)
        ch = int(self.CARD_H * hs)
        box_w = 2 * cw + cgap + 2 * pad
        box_h = ch + name_h + stack_h + 2         # 2px total vertical gap

        box_x = cx - box_w / 2
        box_y = cy - box_h / 2

        # Shift box toward table centre so it grows inward
        wrect = self.rect().adjusted(4, 4, -4, -4)
        tcx, tcy = wrect.center().x(), wrect.center().y()
        dx, dy = tcx - cx, tcy - cy
        dist = math.hypot(dx, dy)
        if dist > 1:
            shift = 6
            box_x += dx / dist * shift
            box_y += dy / dist * shift
        box_rect = QRectF(box_x, box_y, box_w, box_h)

        cards_y  = box_y + 1
        card_x0  = box_x + pad
        card_x1  = card_x0 + cw + cgap

        # Card hit areas for mouse picking
        if seat > 0:
            self._card_hit_areas[(seat, 0)] = QRectF(card_x0, cards_y, cw, ch)
            self._card_hit_areas[(seat, 1)] = QRectF(card_x1, cards_y, cw, ch)
            # Name + stack bars (everything below the cards)
            self._player_box_hit_areas[seat] = QRectF(box_x, box_y + ch + 1, box_w, box_h - ch - 1)

        hero_name = self._find_hero_name()

        # Colour scheme
        if folded:
            box_bg   = QColor(55, 55, 55, 110)
            bar_bg   = QColor(30, 30, 30, 130)
            fg       = QColor(100, 100, 100)
        elif name == hero_name:
            box_bg   = QColor(20, 50, 115, 235)
            bar_bg   = QColor(10, 28, 75, 250)
            fg       = QColor(255, 255, 255)
        else:
            box_bg   = QColor(38, 38, 38, 225)
            bar_bg   = QColor(18, 18, 18, 245)
            fg       = QColor(215, 215, 215)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(box_rect, 7, 7)

        # ── Main box ──
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(box_bg)
        painter.drawRoundedRect(box_rect, 7, 7)

        # ── Name + stack bar (single merged bar below cards) ──
        name_y = box_y + ch + 1
        bar_total_h = box_h - ch - 1
        painter.save()
        painter.setClipPath(clip_path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_bg)
        painter.drawRect(QRectF(box_x, name_y, box_w, bar_total_h))
        painter.restore()

        painter.setPen(QPen(QColor(55, 55, 55), 1))
        painter.drawLine(QPointF(box_x + 4, name_y),
                         QPointF(box_x + box_w - 4, name_y))

        display_name = name[:13] + '..' if len(name) > 15 else name
        if name == hero_name:
            display_name = f"{display_name} (H)"
        painter.setPen(fg)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        painter.drawText(QRectF(box_x + 2, name_y + 1, box_w - 4, name_h - 1),
                         Qt.AlignmentFlag.AlignCenter, display_name)

        stack_y = name_y + name_h
        stack_disp = max(0.0, stack)   # prevent -0.0 or tiny negatives
        painter.drawText(QRectF(box_x + 2, stack_y, box_w - 4, stack_h),
                         Qt.AlignmentFlag.AlignCenter, f"${stack_disp:.2f}")

        # ── Hole cards ──
        hole_cards = self._parse_cards(hole_str)
        is_positional = ',' in hole_str
        parts = hole_str.split(',', 1) if is_positional else []

        for slot in range(2):
            px = card_x0 if slot == 0 else card_x1

            card_str = ''
            if is_positional:
                card_str = parts[slot].strip() if slot < len(parts) else ''
            elif len(hole_cards) == 2:
                r, s = hole_cards[slot]
                card_str = r + s
            elif len(hole_cards) == 1 and slot == 0:
                r, s = hole_cards[0]
                card_str = r + s

            if len(card_str) >= 2:
                if folded:
                    painter.setOpacity(0.50)
                self._draw_card_face(painter, px, cards_y, card_str[:-1], card_str[-1], scale=hs)
                if folded:
                    painter.setOpacity(1.0)
                    cw_ = int(self.CARD_W * hs)
                    ch_ = int(self.CARD_H * hs)
                    painter.setBrush(QColor(60, 60, 60, 175))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(QRectF(px, cards_y, cw_, ch_), self.CARD_R * hs, self.CARD_R * hs)
            elif is_positional:
                if not folded or self._edit_card == (seat, slot):
                    self._draw_empty_card_slot(painter, px, cards_y, cw, ch)
            elif len(hole_cards) == 1 and slot == 1:
                if not folded:
                    self._draw_empty_card_slot(painter, px, cards_y, cw, ch)
            elif participated and not folded:
                self._draw_card_back(painter, px, cards_y, scale=hs)

        # Red border on active edit slot
        if self._edit_card and seat > 0:
            edit_seat, edit_idx = self._edit_card
            if edit_seat == seat:
                ex = card_x0 if edit_idx == 0 else card_x1
                painter.setPen(QPen(QColor(220, 30, 30), 2.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(QRectF(ex, cards_y, cw, ch), 3, 3)

        # ── Box border (drawn last so it overlays all fills) ──
        if name == self._active_player:
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box_rect, 7, 7)

        # Dealer button — placed at the box corner closest to the table center,
        # then pushed outward (away from center) to avoid overlapping bet chips.
        if is_button:
            corners = [
                (box_x,         box_y),
                (box_x + box_w, box_y),
                (box_x,         box_y + box_h),
                (box_x + box_w, box_y + box_h),
            ]
            cx_btn, cy_btn = min(corners, key=lambda c: math.hypot(c[0] - tcx, c[1] - tcy))
            self._draw_dealer_button(painter, cx_btn, cy_btn)

    def _draw_dealer_button(self, painter: QPainter, x, y):
        radius = 11
        painter.setPen(QPen(QColor(0, 0, 0), 1))
        painter.setBrush(QColor(255, 255, 220))
        painter.drawEllipse(QPointF(x, y), radius, radius)

        painter.setPen(QColor(0, 0, 0))
        font = QFont("Segoe UI", 13, QFont.Weight.Bold)
        painter.setFont(font)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(font)
        tb = fm.tightBoundingRect("D")
        text_x = x - tb.x() - tb.width() / 2 + 1
        text_y = y - tb.y() - tb.height() / 2
        painter.drawText(QPointF(text_x, text_y), "D")
