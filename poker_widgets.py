#!/usr/bin/env python3
"""
Custom GUI widgets and components for poker analyzer (PySide6)
"""

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout,
    QGroupBox, QLabel, QPushButton, QLineEdit, QDateEdit,
    QDoubleSpinBox, QTableWidget, QTableWidgetItem, QTextEdit,
    QWidget, QHeaderView, QProgressBar, QMessageBox, QFileDialog,
    QAbstractItemView, QTableView, QTreeWidget, QTreeWidgetItem
)
from PySide6.QtCore import Qt, QDate, QRectF, QPointF, Signal, QSortFilterProxyModel
from PySide6.QtGui import QStandardItemModel, QStandardItem, QColor, QPainter, QPen, QFont
from typing import Dict, Optional, List
from datetime import datetime
import csv
import math


class HandDetailDialog(QDialog):
    """Pop-up dialog to show detailed hand information."""

    def __init__(self, parent, hand_data: Dict, title: str = "Hand Details"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1100, 600)
        self.setModal(True)
        self.hand_data = hand_data

        # Replay state
        self._actions = self._build_action_list()
        self._action_index = -1  # -1 = initial deal (before any action)
        hand_info = hand_data.get('hand_info', {})
        board_str = hand_info.get('board_cards', '') or ''
        self._all_board_cards = PokerTableWidget._parse_cards(board_str)
        self._tree_action_items: List[tuple] = []  # (QTreeWidgetItem, action_index)

        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Horizontal layout: poker table on left, action tree sidebar on right
        h_layout = QHBoxLayout()

        self._table_widget = PokerTableWidget(self, hand_data=self.hand_data)
        h_layout.addWidget(self._table_widget, stretch=3)

        self._tree = self._build_action_tree()
        h_layout.addWidget(self._tree, stretch=2)

        layout.addLayout(h_layout)

        # Navigation controls
        nav_layout = QHBoxLayout()
        nav_layout.addStretch()

        self._btn_first = QPushButton("|< Start")
        self._btn_first.setFixedWidth(70)
        self._btn_first.clicked.connect(self._first_action)
        nav_layout.addWidget(self._btn_first)

        self._btn_prev = QPushButton("< Prev")
        self._btn_prev.setFixedWidth(70)
        self._btn_prev.clicked.connect(self._prev_action)
        nav_layout.addWidget(self._btn_prev)

        self._action_label = QLabel("Initial deal")
        self._action_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._action_label.setMinimumWidth(250)
        self._action_label.setStyleSheet("font-weight: bold; padding: 4px;")
        nav_layout.addWidget(self._action_label)

        self._btn_next = QPushButton("Next >")
        self._btn_next.setFixedWidth(70)
        self._btn_next.clicked.connect(self._next_action)
        nav_layout.addWidget(self._btn_next)

        self._btn_last = QPushButton("End >|")
        self._btn_last.setFixedWidth(70)
        self._btn_last.clicked.connect(self._last_action)
        nav_layout.addWidget(self._btn_last)

        nav_layout.addStretch()
        layout.addLayout(nav_layout)

        # Close button
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignCenter)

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

        # Root node
        root_text = f"Hand {hand_id}"
        if hero_cards_fmt:
            root_text += f" ({hero_cards_fmt})"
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

    # ---- replay navigation ----

    def _on_tree_clicked(self, item):
        """Handle click on a tree action item to jump to that action."""
        idx = item.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None:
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
            if winner_names:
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


class FilterFrame(QGroupBox):
    """Reusable filter frame for date and criteria filtering."""

    filtersApplied = Signal(dict)

    def __init__(self, parent=None, title="Filters"):
        super().__init__(title, parent)
        self._build_ui()

    def _build_ui(self):
        grid = QGridLayout()
        self.setLayout(grid)

        # Date filters
        grid.addWidget(QLabel("Start Date:"), 0, 0)
        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_date_edit.setMinimumDate(QDate(2000, 1, 1))
        self.start_date_edit.setDate(QDate.currentDate().addDays(-1))
        grid.addWidget(self.start_date_edit, 0, 1)

        grid.addWidget(QLabel("End Date:"), 0, 2)
        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_date_edit.setMinimumDate(QDate(2000, 1, 1))
        self.end_date_edit.setDate(QDate.currentDate())
        grid.addWidget(self.end_date_edit, 0, 3)

        # Quick date range buttons
        quick_layout = QHBoxLayout()
        for label, days in [("Last 24h", 1), ("Last Week", 7), ("Last Month", 30)]:
            btn = QPushButton(label)
            btn.clicked.connect(lambda checked, d=days: self._set_quick_range(d))
            quick_layout.addWidget(btn)
        all_time_btn = QPushButton("All Time")
        all_time_btn.clicked.connect(self._set_all_time)
        quick_layout.addWidget(all_time_btn)
        quick_layout.addStretch()
        grid.addLayout(quick_layout, 0, 4)

        # Result filters
        grid.addWidget(QLabel("Min Result:"), 1, 0)
        self.min_result_spin = QDoubleSpinBox()
        self.min_result_spin.setRange(-99999.99, 99999.99)
        self.min_result_spin.setDecimals(2)
        self.min_result_spin.setSpecialValueText(" ")
        self.min_result_spin.setValue(self.min_result_spin.minimum())
        grid.addWidget(self.min_result_spin, 1, 1)

        grid.addWidget(QLabel("Max Result:"), 1, 2)
        self.max_result_spin = QDoubleSpinBox()
        self.max_result_spin.setRange(-99999.99, 99999.99)
        self.max_result_spin.setDecimals(2)
        self.max_result_spin.setSpecialValueText(" ")
        self.max_result_spin.setValue(self.max_result_spin.minimum())
        grid.addWidget(self.max_result_spin, 1, 3)

        # Buttons
        btn_layout = QHBoxLayout()
        apply_btn = QPushButton("Apply Filters")
        apply_btn.clicked.connect(self.apply_filters)
        btn_layout.addWidget(apply_btn)

        clear_btn = QPushButton("Clear Filters")
        clear_btn.clicked.connect(self.clear_filters)
        btn_layout.addWidget(clear_btn)

        grid.addLayout(btn_layout, 1, 4)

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

    def clear_filters(self):
        """Reset all filter fields to defaults."""
        self.start_date_edit.setDate(QDate.currentDate().addDays(-1))
        self.end_date_edit.setDate(QDate.currentDate())
        self.min_result_spin.setValue(self.min_result_spin.minimum())
        self.max_result_spin.setValue(self.max_result_spin.minimum())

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

        if self.min_result_spin.value() != self.min_result_spin.minimum():
            filters['min_result'] = self.min_result_spin.value()

        if self.max_result_spin.value() != self.max_result_spin.minimum():
            filters['max_result'] = self.max_result_spin.value()

        return filters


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

    def load_data(self, data: list, hand_ids: list = None):
        """Load a list of dicts into the table. Optionally store hand_id mapping."""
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


class PokerTableWidget(QWidget):
    """Visual poker table widget drawn with QPainter."""

    CARD_W = 40
    CARD_H = 56
    CARD_R = 4
    CARD_GAP = 4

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
        self.setMinimumSize(650, 460)
        self.setFixedHeight(460)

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
        self._player_bets: Dict[str, float] = {}
        self._player_winnings: Dict[str, float] = {}
        self._display_stacks: Dict[str, float] = {}
        self._main_pot: float = 0.0
        self._big_blind: float = float(info.get('big_blind', 0) or 0) or 1.0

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
        for seat_data in self._seat_map.values():
            if seat_data.get('player_name') == player_name:
                seat_data['folded'] = True
                break
        self.update()

    def set_active_player(self, name: Optional[str]):
        """Set the highlighted active player (None to clear)."""
        self._active_player = name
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
        """Set winnings for a player (chips pushed from pot toward them)."""
        self._player_winnings[player_name] = amount
        self.update()

    def set_player_stack(self, player_name: str, amount: float):
        """Override the displayed stack for a player."""
        self._display_stacks[player_name] = amount
        self.update()

    def reset_players(self):
        """Reset all players to unfolded, clear active player, board, pot, and bets."""
        for seat_data in self._seat_map.values():
            seat_data['folded'] = False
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
        for p in self._players:
            if p.get('player_name') == 'Hero':
                return 'Hero'
            if p.get('hole_cards'):
                return p.get('player_name', '')
        return 'Hero'

    def _get_seat_positions(self, rect) -> Dict[int, tuple]:
        cx = rect.center().x()
        cy = rect.center().y()
        rx = rect.width() * 0.42
        ry = rect.height() * 0.42

        angles = self.SEAT_ANGLES_9 if self._max_players > 6 else self.SEAT_ANGLES_6
        positions = {}
        for seat, deg in angles.items():
            rad = math.radians(deg)
            x = cx + rx * math.cos(rad)
            y = cy - ry * math.sin(rad)
            positions[seat] = (x, y)
        return positions

    # ---- painting ----

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(10, 10, -10, -10)

        self._draw_background(painter, self.rect())
        self._draw_table(painter, rect)
        self._draw_pot(painter, rect)
        self._draw_community_cards(painter, rect)

        positions = self._get_seat_positions(rect)
        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                self._draw_player(painter, px, py, player, seat == self._button_seat)

        # Draw player bets (chips between player and center)
        table_cx = rect.center().x()
        table_cy = rect.center().y()
        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                name = player.get('player_name', '')
                bet = self._player_bets.get(name, 0)
                if bet > 0:
                    # Position chips 40% of the way from player toward center
                    chip_x = px + (table_cx - px) * 0.40
                    chip_y = py + (table_cy - py) * 0.40
                    self._draw_chip_stack(painter, chip_x, chip_y, bet)

        # Draw player winnings (chips near the winner, not overlapping box)
        for seat, (px, py) in positions.items():
            player = self._seat_map.get(seat)
            if player:
                name = player.get('player_name', '')
                winnings = self._player_winnings.get(name, 0)
                if winnings > 0:
                    # Position chips 35% from player toward center
                    chip_x = px + (table_cx - px) * 0.35
                    chip_y = py + (table_cy - py) * 0.35
                    self._draw_chip_stack(painter, chip_x, chip_y, winnings, large=True)

        painter.end()

    def _draw_background(self, painter: QPainter, rect):
        painter.fillRect(rect, QColor(50, 50, 50))

    def _draw_table(self, painter: QPainter, rect):
        table_rect = rect.adjusted(70, 55, -70, -55)

        # Rail
        rail = table_rect.adjusted(-8, -8, 8, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(60, 40, 20))
        painter.drawEllipse(QRectF(rail))

        # Felt
        painter.setBrush(QColor(39, 119, 60))
        painter.drawEllipse(QRectF(table_rect))

        # Inner line
        inner = table_rect.adjusted(4, 4, -4, -4)
        painter.setPen(QPen(QColor(50, 140, 70), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(inner))

    def _draw_chip_stack(self, painter: QPainter, cx, cy, amount, large=False):
        """Draw a small stack of colored chip ellipses with a dollar label."""
        if amount <= 0:
            return

        bb = self._big_blind
        ratio = amount / bb

        # Determine chip count and colors based on BB ratio
        chip_colors = []
        if ratio < 1:
            chip_colors = [QColor(220, 220, 220)]           # white
        elif ratio < 5:
            chip_colors = [QColor(200, 50, 50), QColor(220, 220, 220)]  # red, white
        elif ratio < 15:
            chip_colors = [QColor(40, 140, 40), QColor(200, 50, 50), QColor(220, 220, 220)]
        else:
            chip_colors = [QColor(30, 30, 30), QColor(40, 140, 40),
                           QColor(200, 50, 50), QColor(220, 220, 220)]

        chip_w = 14 if large else 12
        chip_h = 5
        v_offset = 3  # vertical overlap

        # Stack grows upward from cy
        stack_height = chip_h + (len(chip_colors) - 1) * v_offset
        base_y = cy - stack_height / 2

        for i, color in enumerate(chip_colors):
            ey = base_y + (len(chip_colors) - 1 - i) * v_offset
            chip_rect = QRectF(cx - chip_w / 2, ey, chip_w, chip_h)

            # Chip body
            painter.setPen(QPen(QColor(0, 0, 0), 1))
            painter.setBrush(color)
            painter.drawEllipse(chip_rect)

            # Edge highlight
            highlight = chip_rect.adjusted(2, 1, -2, -2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 60))
            painter.drawEllipse(highlight)

        # Dollar text below chips
        painter.setPen(QColor(255, 255, 180))
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        text_rect = QRectF(cx - 30, base_y + stack_height + 1, 60, 14)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                         f"${amount:.2f}")

    def _draw_pot(self, painter: QPainter, rect):
        if self._pot_size <= 0:
            return

        pot_cx = rect.center().x()

        # Pot text label above community cards
        text_y = rect.center().y() - self.CARD_H / 2 - 28
        painter.setPen(QColor(255, 255, 200))
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        text_rect = QRectF(pot_cx - 80, text_y, 160, 22)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, f"Pot: ${self._pot_size:.2f}")

        # Draw chip stack for the main pot below community cards
        if self._main_pot > 0:
            chips_y = rect.center().y() + self.CARD_H / 2 + 16
            self._draw_chip_stack(painter, pot_cx, chips_y, self._main_pot, large=True)

    def _draw_community_cards(self, painter: QPainter, rect):
        if not self._board_cards:
            return
        n = len(self._board_cards)
        total_w = n * self.CARD_W + (n - 1) * self.CARD_GAP
        sx = rect.center().x() - total_w / 2
        cy = rect.center().y() - self.CARD_H / 2 + 8

        for i, (rank, suit) in enumerate(self._board_cards):
            x = sx + i * (self.CARD_W + self.CARD_GAP)
            self._draw_card_face(painter, x, cy, rank, suit)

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

        # Rank
        rank_size = max(7, int(11 * scale))
        if len(rank) > 1:
            rank_size = max(6, int(9 * scale))
        painter.setFont(QFont("Segoe UI", rank_size, QFont.Weight.Bold))
        rank_rect = QRectF(x + 1, y + 1, w - 2, h * 0.45)
        painter.drawText(rank_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, rank)

        # Suit symbol
        suit_size = max(9, int(14 * scale))
        painter.setFont(QFont("Segoe UI", suit_size))
        sym = self.SUIT_SYM.get(suit, '?')
        suit_rect = QRectF(x + 1, y + h * 0.35, w - 2, h * 0.55)
        painter.drawText(suit_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, sym)

    def _draw_card_back(self, painter: QPainter, x, y, scale=1.0):
        w = self.CARD_W * scale
        h = self.CARD_H * scale
        r = self.CARD_R * scale
        card_rect = QRectF(x, y, w, h)

        painter.setPen(QPen(QColor(100, 100, 100), 1))
        painter.setBrush(QColor(140, 80, 60))
        painter.drawRoundedRect(card_rect, r, r)

        inner = card_rect.adjusted(3 * scale, 3 * scale, -3 * scale, -3 * scale)
        painter.setPen(QPen(QColor(180, 120, 80), 1))
        painter.setBrush(QColor(160, 100, 70))
        painter.drawRoundedRect(inner, 2, 2)

        # Cross-hatch
        painter.setPen(QPen(QColor(120, 70, 50), 1))
        painter.drawLine(
            QPointF(x + 6 * scale, y + 6 * scale),
            QPointF(x + w - 6 * scale, y + h - 6 * scale),
        )
        painter.drawLine(
            QPointF(x + w - 6 * scale, y + 6 * scale),
            QPointF(x + 6 * scale, y + h - 6 * scale),
        )

    def _draw_player(self, painter: QPainter, cx, cy, player: Dict, is_button: bool):
        name = player.get('player_name', '???')
        stack = self._display_stacks.get(name, float(player.get('starting_stack', 0) or 0))
        hole_str = player.get('hole_cards', '') or ''
        folded = bool(player.get('folded', False))
        participated = bool(player.get('participated', True))

        box_w, box_h = 114, 72
        box_x = cx - box_w / 2
        box_y = cy - box_h / 2
        box_rect = QRectF(box_x, box_y, box_w, box_h)

        hero_name = self._find_hero_name()

        if folded:
            bg = QColor(80, 80, 80, 180)
            fg = QColor(160, 160, 160)
        elif name == hero_name:
            bg = QColor(30, 60, 120, 220)
            fg = QColor(255, 255, 255)
        else:
            bg = QColor(40, 40, 40, 200)
            fg = QColor(230, 230, 230)

        # Active player gets gold highlight border
        if name == self._active_player:
            painter.setPen(QPen(QColor(255, 215, 0), 3))
        else:
            painter.setPen(QPen(QColor(180, 180, 180), 1))
        painter.setBrush(bg)
        painter.drawRoundedRect(box_rect, 6, 6)

        # Name
        painter.setPen(fg)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        display_name = name[:12] + '..' if len(name) > 14 else name
        name_rect = QRectF(box_x + 2, box_y + 2, box_w - 4, 16)
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignCenter, display_name)

        # Stack
        painter.setFont(QFont("Segoe UI", 7))
        stack_rect = QRectF(box_x + 2, box_y + 18, box_w - 4, 14)
        painter.drawText(stack_rect, Qt.AlignmentFlag.AlignCenter, f"${stack:.2f}")

        # Hole cards
        sc = 0.65
        sw = self.CARD_W * sc
        sh = self.CARD_H * sc
        hole_cards = self._parse_cards(hole_str)
        card_y = box_y + 34

        if hole_cards and len(hole_cards) == 2:
            total = 2 * sw + self.CARD_GAP
            card_x = cx - total / 2
            for i, (rank, suit) in enumerate(hole_cards):
                self._draw_card_face(painter, card_x + i * (sw + self.CARD_GAP), card_y, rank, suit, scale=sc)
        elif participated and not folded:
            total = 2 * sw + self.CARD_GAP
            card_x = cx - total / 2
            for i in range(2):
                self._draw_card_back(painter, card_x + i * (sw + self.CARD_GAP), card_y, scale=sc)

        # Dealer button
        if is_button:
            self._draw_dealer_button(painter, box_x + box_w - 2, box_y - 2)

    def _draw_dealer_button(self, painter: QPainter, x, y):
        radius = 11
        painter.setPen(QPen(QColor(0, 0, 0), 1))
        painter.setBrush(QColor(255, 255, 220))
        painter.drawEllipse(QPointF(x, y), radius, radius)

        painter.setPen(QColor(0, 0, 0))
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        painter.drawText(
            QRectF(x - radius, y - radius, radius * 2, radius * 2),
            Qt.AlignmentFlag.AlignCenter, "D",
        )
