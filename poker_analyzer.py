
#!/usr/bin/env python3
"""
Poker Hand Analyzer GUI
Comprehensive poker statistics and analysis tool (PySide6)
"""

import os
import sys
import json
import logging
from typing import Dict, List, Optional
from datetime import datetime

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QGridLayout, QGroupBox, QLabel, QPushButton,
    QLineEdit, QRadioButton, QButtonGroup, QStackedWidget, QTabWidget,
    QTableWidget, QTableWidgetItem, QMessageBox, QFileDialog,
    QAbstractItemView, QAbstractScrollArea, QTableView, QFrame, QStatusBar, QCheckBox, QDialog, QHeaderView,
    QTextEdit, QStyledItemDelegate, QListWidget, QPlainTextEdit, QProgressBar, QScrollArea,
    QMenu, QComboBox
)
from PySide6.QtCore import Qt, QThread, Signal, QSettings, QTimer
from PySide6.QtGui import QFont, QColor, QPen, QKeySequence, QShortcut

from poker_database import (
    PokerDatabase, PokerStatsQuery, HeroAnalysisQuery,
    HandBrowserQuery, RiverAnalysisQuery, OpponentAnalysisQuery, ExcludedHandsQuery
)
from poker_widgets import (
    FilterFrame, DataTable, ProgressDialog, FlowLayout
)
from poker_importer import ImportWorker

try:
    import matplotlib
    matplotlib.use('QtAgg')
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
    from matplotlib.figure import Figure
    MATPLOTLIB_AVAILABLE = True
except ImportError:
    MATPLOTLIB_AVAILABLE = False


# ---------------------------------------------------------------------------
# Worker threads
# ---------------------------------------------------------------------------

class DataLoadWorker(QThread):
    """Loads all tab data in one background pass."""

    dataLoaded = Signal(dict)
    error = Signal(str)

    def __init__(self, connection_string: str):
        super().__init__()
        self.connection_string = connection_string

    def run(self):
        try:
            # Only what the filters need: the summary tabs are filled by the Hand Browser's
            # filtered load, which runs as soon as its filters are applied below. (Loading
            # every tab over all hands first took ~25s and was then overwritten anyway.)
            hero_q = HeroAnalysisQuery(self.connection_string)
            data = {'opponent_names': hero_q.get_opponent_names()}
            self.dataLoaded.emit(data)
        except Exception as e:
            self.error.emit(f"Failed to load data: {e}")


class QueryWorker(QThread):
    """Runs a single query in the background and returns its result."""

    resultReady = Signal(object)
    error = Signal(str)

    def __init__(self, func, *args, **kwargs):
        super().__init__()
        self._func = func
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            result = self._func(*self._args, **self._kwargs)
            self.resultReady.emit(result)
        except Exception as e:
            self.error.emit(str(e))


# ---------------------------------------------------------------------------
# Individual tab widgets
# ---------------------------------------------------------------------------

class OverviewTab(QWidget):
    """Overview statistics tab."""

    # (filter key, value) — a breakdown row was clicked; show those hands in the browser
    filterRequested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._labels: Dict[str, QLabel] = {}
        self._street_table: Optional[QTableWidget] = None
        self._build_ui()

    def _build_ui(self):
        # Tables are sized to fit their rows; the tab scrolls when the window is short
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 10, 2, 6)

        # Overall statistics
        stats_group = QGroupBox("Overall Statistics")
        # Label/value pairs laid out across, PER_ROW pairs per line
        grid = QGridLayout(stats_group)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        PER_ROW = 3

        for i, (key, label_text) in enumerate([
            ("total_hands", "Total Hands:"),
            ("total_profit", "Total Profit:"),
            ("avg_profit_per_hand", "Avg Profit/Hand:"),
            ("avg_pot_size", "Average Pot Size:"),
            ("tables_played", "Tables Played:"),
            ("date_range", "Date Range:"),
            ("rake_paid", "Rake Paid:"),
            ("profit_before_rake", "Profit Before Rake:"),
        ]):
            row, col = divmod(i, PER_ROW)
            val = QLabel("--")
            val.setStyleSheet("font-weight: bold; font-size: 11px;")
            grid.addWidget(QLabel(label_text), row, col * 2)
            grid.addWidget(val, row, col * 2 + 1)
            self._labels[key] = val
        # Value columns share the spare width so the pairs spread evenly
        for col in range(PER_ROW):
            grid.setColumnStretch(col * 2 + 1, 1)

        layout.addWidget(stats_group)

        # Street statistics
        street_group = QGroupBox("Performance by Street")
        street_layout = QVBoxLayout()
        street_group.setLayout(street_layout)

        columns = ["Street", "Hands", "Wins", "Losses", "Total Result", "Rake", "Avg Result"]
        self._street_table = QTableWidget(0, len(columns))
        self._street_table.setHorizontalHeaderLabels(columns)
        self._street_table.horizontalHeader().setStretchLastSection(True)
        self._street_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._street_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        street_layout.addWidget(self._street_table)

        layout.addWidget(street_group)

        # Win/loss by position and by Hero's last action in the hand
        wl_group = QGroupBox("Win/Loss Breakdown")
        wl_layout = QHBoxLayout(wl_group)
        self._position_wl_table = self._make_win_loss_table("Position")
        self._last_action_table = self._make_win_loss_table("Last Action")
        self._last_action_table.setToolTip(
            "Hero's final action in each hand (blind posts ignored).\n"
            "'No action' = Hero never acted, e.g. everyone folded to the big blind.")
        self._make_clickable(self._position_wl_table, 'hero_position')
        self._make_clickable(self._last_action_table, 'last_action')
        for title, table in (("By Position", self._position_wl_table),
                             ("By Hero's Last Action", self._last_action_table)):
            col = QVBoxLayout()
            hdr = QLabel(title)
            hdr.setStyleSheet("font-weight: bold;")
            col.addWidget(hdr)
            col.addWidget(table)
            col.addStretch()   # keep the shorter table top-aligned
            wl_layout.addLayout(col)

        layout.addWidget(wl_group)

        layout.addStretch()

    def _make_clickable(self, table: QTableWidget, filter_key: str):
        """Clicking a row requests the Hand Browser filtered to that row.

        The filter value is stored in UserRole on each row's first cell.
        """
        table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        hint = "Click a row to show those hands in the Hand Browser."
        tip = table.toolTip()
        table.setToolTip(f"{tip}\n\n{hint}" if tip else hint)

        def on_click(row, _col):
            item = table.item(row, 0)
            value = item.data(Qt.ItemDataRole.UserRole) if item else None
            if value:
                self.filterRequested.emit(filter_key, str(value))
        table.cellClicked.connect(on_click)

    @staticmethod
    def _make_opp_table() -> QTableWidget:
        columns = ["Opponent", "Hands", "Amount"]
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        return table

    @staticmethod
    def _make_win_loss_table(first_col: str) -> QTableWidget:
        columns = [first_col, "Hands", "Won", "Lost", "Win %", "Net", "Rake", "Avg"]
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        return table

    _LAST_ACTION_LABELS = {'fold': 'Fold', 'check': 'Check', 'call': 'Call',
                           'bet': 'Bet', 'raise': 'Raise', 'none': 'No action'}

    @staticmethod
    def _fill_win_loss_table(table: QTableWidget, rows: list, key: str, labels: Dict = None):
        table.setRowCount(0)
        for row in rows:
            r = table.rowCount()
            table.insertRow(r)
            name = str(row.get(key, ''))
            profit = float(row.get('total_profit') or 0)
            avg = float(row.get('avg_profit') or 0)
            vals = [
                (labels or {}).get(name, name),
                str(row.get('hands', '')),
                str(row.get('wins', '')),
                str(row.get('losses', '')),
                f"{float(row.get('win_rate') or 0):.1f}%",
                f"${profit:+.2f}",
                f"${float(row.get('rake_paid') or 0):.2f}",
                f"${avg:+.2f}",
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, name)
                if c == 5:
                    item.setForeground(QColor('#2a9d2a') if profit >= 0 else QColor('#cc2222'))
                elif c == 7:
                    item.setForeground(QColor('#2a9d2a') if avg >= 0 else QColor('#cc2222'))
                table.setItem(r, c, item)
        OverviewTab._fit_height(table)

    def update_win_loss(self, position_rows: list, last_action_rows: list):
        self._fill_win_loss_table(self._position_wl_table, position_rows, 'position')
        self._fill_win_loss_table(self._last_action_table, last_action_rows, 'last_action',
                                  self._LAST_ACTION_LABELS)

    def update_data(self, stats: Dict, street_data: list):
        # Update stat labels
        for key, label in self._labels.items():
            if key == 'date_range':
                first = stats.get('first_hand')
                last = stats.get('last_hand')
                if first and last:
                    f_str = first.strftime('%Y-%m-%d') if hasattr(first, 'strftime') else str(first)
                    l_str = last.strftime('%Y-%m-%d') if hasattr(last, 'strftime') else str(last)
                    label.setText(f"{f_str} to {l_str}")
                else:
                    label.setText("N/A")
            elif key in ('total_profit', 'avg_profit_per_hand', 'avg_pot_size',
                         'rake_paid', 'profit_before_rake'):
                label.setText(f"${stats.get(key, 0):,.2f}")
            elif key in stats:
                label.setText(str(stats[key]))

        # Update street table
        self._street_table.setRowCount(0)
        for row in street_data:
            r = self._street_table.rowCount()
            self._street_table.insertRow(r)
            vals = [
                str(row['street']),
                str(row['hands']),
                str(row['wins']),
                str(row['losses']),
                f"${float(row['total_result']):.2f}",
                f"${float(row.get('rake_paid') or 0):.2f}",
                f"${float(row['avg_result']):.2f}",
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._street_table.setItem(r, c, item)

        self._fit_height(self._street_table)

    @staticmethod
    def _fit_height(table: QTableWidget):
        """Size a table to show all its rows without an inner scrollbar."""
        table.setFixedHeight(table.horizontalHeader().height() + 2 * table.frameWidth()
                             + sum(table.rowHeight(i) for i in range(table.rowCount())))


class HeroAnalysisTab(QWidget):
    """Hero analysis tab with summary and profit chart."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._labels: Dict[str, QLabel] = {}
        self._chart_layout: Optional[QVBoxLayout] = None
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        # Hero summary
        summary_group = QGroupBox("Hero Summary")
        grid = QGridLayout()
        summary_group.setLayout(grid)

        hero_fields = [
            ("total_hands", "Total Hands:"),
            ("winning_hands", "Winning Hands:"),
            ("losing_hands", "Losing Hands:"),
            ("win_rate", "Win Rate:"),
            ("total_profit", "Total Profit:"),
            ("avg_profit_per_hand", "Avg Profit/Hand:"),
            ("biggest_win", "Biggest Win:"),
            ("biggest_loss", "Biggest Loss:"),
            ("rake_paid", "Rake Paid:"),
            ("profit_before_rake", "Profit Before Rake:"),
            ("vpip", "VPIP:"),
            ("pfr", "PFR:"),
            ("pfr_won", "Raise Won Preflop:"),
        ]
        for i, (key, text) in enumerate(hero_fields):
            row = i // 2
            col = (i % 2) * 2
            grid.addWidget(QLabel(text), row, col)
            val = QLabel("--")
            val.setStyleSheet("font-weight: bold;")
            grid.addWidget(val, row, col + 1)
            self._labels[key] = val

        layout.addWidget(summary_group)

        # Street tendencies
        tend_group = QGroupBox("Street Tendencies")
        tend_layout = QVBoxLayout(tend_group)
        tend_cols = ["Street", "Fold to Bet", "Bet When Checked To", "Won When Bet",
                     "Net When Bet", "All Folded to Bet"]
        self._tend_table = QTableWidget(0, len(tend_cols))
        self._tend_table.setHorizontalHeaderLabels(tend_cols)
        self._tend_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._tend_table.verticalHeader().setVisible(False)
        self._tend_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tend_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._tend_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for col, tip in enumerate(self._TEND_TIPS):
            self._tend_table.horizontalHeaderItem(col).setToolTip(tip)
        tend_layout.addWidget(self._tend_table)
        layout.addWidget(tend_group)

        # Profit chart
        if MATPLOTLIB_AVAILABLE:
            chart_group = QGroupBox("Profit Over Time")
            self._chart_layout = QVBoxLayout()
            chart_group.setLayout(self._chart_layout)
            layout.addWidget(chart_group, 1)
        else:
            layout.addStretch(1)

    _TEND_TIPS = [
        "",
        "Hero's decisions facing a bet or raise on the street: % that were folds.",
        "Hero's first decision with no bet yet after an opponent checked: % that were a bet or raise.\n"
        "Preflop: Hero's first decision with no raise yet (folded or limped to): % that were raises.",
        "Hands where Hero bet or raised on the street: % that Hero won.",
        "Hands where Hero bet or raised on the street: Hero's total net result.",
        "Hands where Hero bet or raised on the street: % where everyone else folded there,\n"
        "so Hero won and the hand ended (preflop: the raise took the pot, no flop).",
    ]

    def update_tendencies(self, rows: list):
        by_street = {r['street']: r for r in rows or []}
        self._tend_table.setRowCount(0)
        for street in ('preflop', 'flop', 'turn', 'river'):
            r = self._tend_table.rowCount()
            self._tend_table.insertRow(r)
            row = by_street.get(street) or {}

            def ratio(num_key, den_key):
                num, den = int(row.get(num_key) or 0), int(row.get(den_key) or 0)
                return f"{100.0 * num / den:.1f}%  ({num:,}/{den:,})" if den else "—"

            net = float(row.get('bet_net') or 0)
            vals = [street.title(),
                    ratio('folds', 'fold_opps'),
                    ratio('checked_bets', 'checked_opps'),
                    ratio('bet_wins', 'bet_hands'),
                    f"${net:+,.2f}" if row.get('bet_hands') else "—",
                    ratio('bet_won_here', 'bet_hands')]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 0:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                elif c == 4 and v != "—":
                    item.setForeground(QColor('#2a9d2a') if net >= 0 else QColor('#cc2222'))
                if c:
                    item.setToolTip(self._TEND_TIPS[c])
                self._tend_table.setItem(r, c, item)
        OverviewTab._fit_height(self._tend_table)

    def update_data(self, summary: Dict):
        for key, label in self._labels.items():
            val = summary.get(key, 0)
            if key in ('vpip', 'pfr'):
                n, total = summary.get(f'{key}_hands', 0), summary.get('total_hands', 0)
                label.setText(f"{100.0 * n / total:.1f}%  ({n:,}/{total:,})" if total else "--")
            elif key == 'pfr_won':
                # Of the hands Hero raised preflop: everyone else folded, no flop
                n, total = summary.get('pfr_won_hands', 0), summary.get('pfr_hands', 0)
                label.setText(f"{100.0 * n / total:.1f}%  ({n:,}/{total:,} raised hands)" if total else "--")
                label.setToolTip("Hands where Hero raised preflop and every opponent folded preflop:\n"
                                 "Hero won the pot with no flop. Share of the hands Hero raised preflop.")
            elif key == 'win_rate':
                label.setText(f"{val:.1f}%")
            elif key in ('total_profit', 'avg_profit_per_hand', 'biggest_win', 'biggest_loss',
                         'rake_paid', 'profit_before_rake'):
                label.setText(f"${val:,.2f}")
            else:
                label.setText(str(val))

    def update_profit_chart(self, profit_data: list):
        """Create / replace the profit-over-time chart."""
        if not MATPLOTLIB_AVAILABLE or self._chart_layout is None or not profit_data:
            return

        # Clear previous chart
        while self._chart_layout.count():
            child = self._chart_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        periods = [r['period'] for r in profit_data]
        cumulative = [float(r['cumulative_profit']) for r in profit_data]

        fig = Figure(figsize=(10, 4), dpi=100)
        ax = fig.add_subplot(111)
        ax.plot(periods, cumulative,
                marker='o', linewidth=2, markersize=4)
        ax.set_title('Cumulative Profit Over Time')
        ax.set_xlabel('Date')
        ax.set_ylabel('Profit ($)')
        ax.grid(True, alpha=0.3)
        fig.autofmt_xdate()

        canvas = FigureCanvas(fig)
        self._chart_layout.addWidget(canvas)
        canvas.draw()


class HeroSummaryTab(QWidget):
    """Hero's P&L by position, top starting hands and session summary."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        # Position breakdown
        pos_group = QGroupBox("P&L by Position")
        pos_layout = QVBoxLayout()
        pos_group.setLayout(pos_layout)
        pos_cols = ["Position", "Hands", "Wins", "Win Rate", "Total Profit", "Rake", "Avg Profit"]
        self._position_table = QTableWidget(0, len(pos_cols))
        self._position_table.setHorizontalHeaderLabels(pos_cols)
        self._position_table.horizontalHeader().setStretchLastSection(True)
        self._position_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._position_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._position_table.setShowGrid(False)
        self._position_table.setAlternatingRowColors(True)
        pos_layout.addWidget(self._position_table)
        layout.addWidget(pos_group)

        # Starting hands
        hands_group = QGroupBox("Top Starting Hands Performance")
        hands_layout = QVBoxLayout(hands_group)
        cols = ["Hole Cards", "Hands", "Wins", "Total Profit", "Rake", "Avg Profit", "Win Rate"]
        self._hands_table = QTableWidget(0, len(cols))
        self._hands_table.setHorizontalHeaderLabels(cols)
        self._hands_table.horizontalHeader().setStretchLastSection(True)
        self._hands_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._hands_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hands_layout.addWidget(self._hands_table)
        layout.addWidget(hands_group, 1)

        # Session summary
        sess_group = QGroupBox("Session Summary")
        sess_layout = QVBoxLayout(sess_group)
        sess_cols = ["Session Start", "Session End", "Hands", "Wins", "Total Profit", "Rake", "Avg Profit"]
        self._session_table = QTableWidget(0, len(sess_cols))
        self._session_table.setHorizontalHeaderLabels(sess_cols)
        self._session_table.horizontalHeader().setStretchLastSection(True)
        self._session_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._session_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._session_table.setShowGrid(False)
        self._session_table.setAlternatingRowColors(True)
        sess_layout.addWidget(self._session_table)
        layout.addWidget(sess_group, 1)

    def update_position_data(self, pos_data: list):
        self._position_table.setRowCount(0)
        for row in pos_data:
            r = self._position_table.rowCount()
            self._position_table.insertRow(r)
            profit = float(row.get('total_profit') or 0)
            avg = float(row.get('avg_profit') or 0)
            vals = [
                str(row.get('position', '')),
                str(row.get('hands', '')),
                str(row.get('wins', '')),
                f"{float(row.get('win_rate') or 0):.1f}%",
                f"${profit:+.2f}",
                f"${float(row.get('rake_paid') or 0):.2f}",
                f"${avg:+.2f}",
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c in (4, 6):
                    item.setForeground(QColor('#2a9d2a') if float(v.replace('$','').replace('+','')) >= 0 else QColor('#cc2222'))
                self._position_table.setItem(r, c, item)
        OverviewTab._fit_height(self._position_table)

    def update_starting_hands(self, hands_data: list):
        self._hands_table.setRowCount(0)
        for row in hands_data:
            r = self._hands_table.rowCount()
            self._hands_table.insertRow(r)
            vals = [
                str(row['hole_cards']),
                str(row['hands_played']),
                str(row['wins']),
                f"${float(row['total_profit']):.2f}",
                f"${float(row.get('rake_paid') or 0):.2f}",
                f"${float(row['avg_profit']):.2f}",
                f"{float(row['win_rate']):.1f}%",
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._hands_table.setItem(r, c, item)

    def update_session_data(self, sessions: list):
        self._session_table.setRowCount(0)
        for row in sessions:
            r = self._session_table.rowCount()
            self._session_table.insertRow(r)
            profit = float(row.get('total_profit') or 0)
            avg = float(row.get('avg_profit') or 0)
            start = row.get('session_start')
            end = row.get('session_end')
            start_str = start.strftime('%Y-%m-%d %H:%M') if start else ''
            end_str = end.strftime('%H:%M') if end else ''
            vals = [
                start_str, end_str,
                str(row.get('hands', '')),
                str(row.get('wins', '')),
                f"${profit:+.2f}",
                f"${float(row.get('rake_paid') or 0):.2f}",
                f"${avg:+.2f}",
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c in (4, 6):
                    item.setForeground(QColor('#2a9d2a') if float(v.replace('$','').replace('+','')) >= 0 else QColor('#cc2222'))
                self._session_table.setItem(r, c, item)


class OpponentsTab(QWidget):
    """Hero's results against each opponent."""

    # (filter key, value) - an opponent row was clicked; show those hands in the browser
    filterRequested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        # Top opponents by Hero's profit/loss against them
        top_group = QGroupBox("Top Opponents")
        top_layout = QHBoxLayout(top_group)
        self._top_win_table = OverviewTab._make_opp_table()
        self._top_loss_table = OverviewTab._make_opp_table()
        self._make_clickable(self._top_win_table, 'opponent')
        self._make_clickable(self._top_loss_table, 'opponent')
        for title, table in (("Most Won From", self._top_win_table),
                             ("Most Lost To", self._top_loss_table)):
            col = QVBoxLayout()
            hdr = QLabel(title)
            hdr.setStyleSheet("font-weight: bold;")
            col.addWidget(hdr)
            col.addWidget(table)
            top_layout.addLayout(col)

        layout.addWidget(top_group)

        # All opponents
        opp_group = QGroupBox("Opponent Stats (5+ hands together)")
        opp_layout = QVBoxLayout(opp_group)
        opp_cols = ["Opponent", "Hands Together", "Hero Wins", "Win Rate", "Hero P&L", "Hero Rake", "Avg P&L",
                    "VPIP", "PFR", "Fold to Bet", "Bet Flop", "Bet Turn", "Bet River"]
        self._opp_table = QTableWidget(0, len(opp_cols))
        self._opp_table.setHorizontalHeaderLabels(opp_cols)
        self._opp_table.horizontalHeader().setStretchLastSection(True)
        self._opp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._opp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._opp_table.setShowGrid(False)
        self._opp_table.setAlternatingRowColors(True)
        self._opp_table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self._opp_table.setToolTip("Click a row to show the hands against that opponent in the Hand Browser.")
        self._opp_table.cellClicked.connect(self._on_row_clicked)
        for col, tip in self._OPP_TIPS.items():
            self._opp_table.horizontalHeaderItem(col).setToolTip(tip)
        opp_layout.addWidget(self._opp_table)
        layout.addWidget(opp_group, 1)

    # Same row-click behaviour as the Overview tables (emits filterRequested)
    _make_clickable = OverviewTab._make_clickable

    def update_top_opponents(self, top: Dict):
        for table, rows in ((self._top_win_table, top.get('winners', [])),
                            (self._top_loss_table, top.get('losers', []))):
            table.setRowCount(0)
            for row in rows:
                r = table.rowCount()
                table.insertRow(r)
                amount = float(row.get('hero_profit_vs') or 0)
                vals = [str(row.get('opponent', '')),
                        str(row.get('hands_together', '')),
                        f"${amount:+.2f}"]
                for c, v in enumerate(vals):
                    item = QTableWidgetItem(v)
                    if c == 0:
                        item.setData(Qt.ItemDataRole.UserRole, row.get('opponent', ''))
                    else:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c == 2:
                        item.setForeground(QColor('#2a9d2a') if amount >= 0 else QColor('#cc2222'))
                    table.setItem(r, c, item)
            OverviewTab._fit_height(table)

    # Opponent tendencies, in the hands they played with Hero
    _OPP_TIPS = {
        7: "VPIP: % of hands where they called, bet or raised preflop (blind posts don't count).",
        8: "PFR: % of hands where they raised preflop.",
        9: "Their flop/turn/river decisions facing a bet or raise: % that were folds.",
        10: "Hands where they acted on the flop: % where they bet or raised.",
        11: "Hands where they acted on the turn: % where they bet or raised.",
        12: "Hands where they acted on the river: % where they bet or raised.",
    }

    def _on_row_clicked(self, row: int, _col: int):
        item = self._opp_table.item(row, 0)
        if item and item.text():
            self.filterRequested.emit('opponent', item.text())

    def update_opponent_data(self, opp_data: list):
        self._opp_table.setRowCount(0)
        for row in opp_data:
            r = self._opp_table.rowCount()
            self._opp_table.insertRow(r)
            profit = float(row.get('hero_profit_vs') or 0)
            avg = float(row.get('hero_avg_vs') or 0)
            vals = [
                str(row.get('opponent', '')),
                str(row.get('hands_together', '')),
                str(row.get('hero_wins', '')),
                f"{float(row.get('hero_win_rate') or 0):.1f}%",
                f"${profit:+.2f}",
                f"${float(row.get('hero_rake_vs') or 0):.2f}",
                f"${avg:+.2f}",
            ]

            def pct(num_key, den_key):
                num, den = int(row.get(num_key) or 0), int(row.get(den_key) or 0)
                return (f"{100.0 * num / den:.0f}%  ({num}/{den})" if den else "—"), den

            stats = [pct('vpip_hands', 'hands_together'), pct('pfr_hands', 'hands_together'),
                     pct('folds', 'fold_opps'),
                     pct('flop_bets', 'flop_hands'), pct('turn_bets', 'turn_hands'),
                     pct('river_bets', 'river_hands')]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c in (4, 6):
                    item.setForeground(QColor('#2a9d2a') if float(v.replace('$','').replace('+','')) >= 0 else QColor('#cc2222'))
                self._opp_table.setItem(r, c, item)
            for c, (text, den) in enumerate(stats, start=len(vals)):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if den < 10:
                    item.setForeground(QColor('#999999'))      # small sample
                    item.setToolTip(f"Only {den} opportunities - small sample")
                self._opp_table.setItem(r, c, item)


class _HRule(QWidget):
    """1-physical-pixel horizontal rule using a cosmetic pen — DPI-safe."""
    def __init__(self, color='#bbbbbb', parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedHeight(1)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter, QPen
        p = QPainter(self)
        pen = QPen(self._color)
        pen.setCosmetic(True)
        pen.setWidth(1)
        p.setPen(pen)
        p.drawLine(0, 0, self.width() - 1, 0)


class _TopBorderDelegate(QStyledItemDelegate):
    """Draws a 1px top border on every cell in the row it's installed on."""
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        painter.save()
        painter.setPen(QPen(QColor('#bbbbbb'), 1))
        painter.drawLine(option.rect.topLeft(), option.rect.topRight())
        painter.restore()


class RawDataDialog(QDialog):
    """Shows raw database rows for a single hand: hand info, players, actions."""

    def __init__(self, hand_details: Dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Raw Data — Hand {hand_details.get('hand_info', {}).get('hand_id', '')}")
        self.resize(900, 600)
        self.setModal(True)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        info = hand_details.get('hand_info', {})
        players = hand_details.get('players', [])
        actions = hand_details.get('actions', [])

        tabs.addTab(self._make_kv_table(info), "Hand Info")
        tabs.addTab(self._make_row_table(players), "Players")
        tabs.addTab(self._make_row_table(actions), "Actions")
        tabs.addTab(self._make_raw_text(hand_details), "Raw Text")

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn)

    def _make_kv_table(self, data: Dict) -> QWidget:
        """Two-column table: Field | Value."""
        w = QTableWidget(len(data), 2)
        w.setHorizontalHeaderLabels(["Field", "Value"])
        w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        w.verticalHeader().setVisible(False)
        for row, (k, v) in enumerate(data.items()):
            w.setItem(row, 0, QTableWidgetItem(str(k)))
            w.setItem(row, 1, QTableWidgetItem(str(v) if v is not None else ''))
        w.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        w.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return w

    def _make_raw_text(self, hand_details: Dict) -> QWidget:
        """Plain text dump of the full hand_details dict."""
        text = json.dumps(hand_details, indent=2, default=str)
        w = QTextEdit()
        w.setReadOnly(True)
        w.setFont(QFont("Courier New", 9))
        w.setPlainText(text)
        return w

    def _make_row_table(self, rows: List[Dict]) -> QWidget:
        """Multi-column table: one row per record."""
        if not rows:
            lbl = QLabel("No data")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return lbl
        cols = list(rows[0].keys())
        w = QTableWidget(len(rows), len(cols))
        w.setHorizontalHeaderLabels(cols)
        w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        w.verticalHeader().setVisible(False)
        for row_idx, row in enumerate(rows):
            for col_idx, col in enumerate(cols):
                val = row.get(col)
                w.setItem(row_idx, col_idx, QTableWidgetItem(str(val) if val is not None else ''))
        w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        return w


class HandBrowserTab(QWidget):
    """Hand browser tab with filters and data table."""

    SORT_KEYS = {
        0: 'date', 1: 'blinds', 2: 'hole_cards', 3: 'board',
        4: 'result', 5: 'pot_size', 6: 'rake', 7: 'players', 8: 'type',
        9: 'position', 10: 'notes',
    }

    def __init__(self, connection_string_getter, parent=None):
        super().__init__(parent)
        self._get_conn_str = connection_string_getter
        self._worker: Optional[QueryWorker] = None
        self._detail_worker: Optional[QueryWorker] = None
        self._retiring_workers: List[QueryWorker] = []
        self._page = 0
        self._page_size = 50
        self._total_hands = 0
        self._current_filters: dict = {}
        self._sort_key = 'date'
        self._sort_order = 'DESC'
        self._build_ui()

    def _build_ui(self):
        _panel_style = "QWidget#{name} {{ border: 1px solid #bbb; border-radius: 4px; }}"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)
        layout.setSpacing(6)

        # ── Filters panel ──
        filter_panel = QGroupBox("Hand Filters")
        fp_layout = QVBoxLayout(filter_panel)
        fp_layout.setContentsMargins(4, 8, 4, 4)
        fp_layout.setSpacing(0)
        self._filter_frame = FilterFrame(title="")
        self._filter_frame.filtersApplied.connect(self._apply_filters)
        self._filter_frame.show_export_button(True)
        self._filter_frame.exportRequested.connect(self._export_csv)
        fp_layout.addWidget(self._filter_frame)
        layout.addWidget(filter_panel)

        _nav_style = (
            "QPushButton {"
            "  background-color: #2e2e2e; color: #e0e0e0;"
            "  border: 1px solid #555; border-radius: 4px;"
            "  padding: 4px 10px; font-family: 'Segoe UI'; font-weight: bold;"
            "}"
            "QPushButton:hover { background-color: #484848; border-color: #888; color: #fff; }"
            "QPushButton:pressed { background-color: #1a1a1a; border-color: #666; color: #ccc; }"
            "QPushButton:disabled { background-color: #1e1e1e; border-color: #3a3a3a; color: #555; }"
        )

        # ── Table panel (pagination + table + summary) ──
        table_panel = QWidget()
        table_panel.setObjectName("tablePanel")
        table_panel.setStyleSheet(_panel_style.format(name="tablePanel"))
        tp_layout = QVBoxLayout(table_panel)
        tp_layout.setContentsMargins(4, 4, 4, 4)
        tp_layout.setSpacing(4)

        # Pagination row
        page_bar = QWidget()
        page_bar.setStyleSheet("background-color: #e8e8e8; border-radius: 3px;")
        page_row = QHBoxLayout(page_bar)
        page_row.setContentsMargins(4, 2, 4, 2)

        self._first_btn = QPushButton("|<")
        self._first_btn.clicked.connect(self._first_page)
        self._first_btn.setEnabled(False)
        self._first_btn.setStyleSheet(_nav_style)
        page_row.addWidget(self._first_btn)

        self._prev_btn = QPushButton("<<")
        self._prev_btn.clicked.connect(self._prev_page)
        self._prev_btn.setEnabled(False)
        self._prev_btn.setStyleSheet(_nav_style)
        page_row.addWidget(self._prev_btn)

        page_row.addStretch()

        self._page_label = QLabel("Page 1")
        self._page_label.setStyleSheet("font-weight: bold; margin: 0 10px;")
        page_row.addWidget(self._page_label)

        page_row.addStretch()

        self._next_btn = QPushButton(">>")
        self._next_btn.clicked.connect(self._next_page)
        self._next_btn.setEnabled(False)
        self._next_btn.setStyleSheet(_nav_style)
        page_row.addWidget(self._next_btn)

        self._last_btn = QPushButton(">|")
        self._last_btn.clicked.connect(self._last_page)
        self._last_btn.setEnabled(False)
        self._last_btn.setStyleSheet(_nav_style)
        page_row.addWidget(self._last_btn)

        tp_layout.addWidget(page_bar)

        # Data table
        cols = ["Date", "Blinds", "Hole Cards", "Board", "Result", "Pot Size", "Rake", "Players", "Type", "Position", "Notes", "Final Hand", "Raw Data"]
        self._table = DataTable(columns=cols)
        self._table.view.setSortingEnabled(False)
        self._table._proxy.sort(-1)  # Use natural (source) order — server handles sorting
        hdr = self._table.view.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        players_col = cols.index("Players")
        hdr.setSectionResizeMode(players_col, QHeaderView.ResizeMode.Fixed)
        self._table.view.setColumnWidth(players_col, 55)
        notes_col = cols.index("Notes")
        hdr.setSectionResizeMode(notes_col, QHeaderView.ResizeMode.Fixed)
        self._table.view.setColumnWidth(notes_col, 46)
        self._table.view.setShowGrid(False)
        self._table.view.setAlternatingRowColors(True)
        self._table.view.setStyleSheet(
            "QTableView { background-color: #ebebeb; alternate-background-color: #ffffff; }"
        )
        self._table.view.horizontalHeader().setStyleSheet(
            "QHeaderView::section { background-color: #ffffff; border: none; border-bottom: 1px solid #bbb; }"
        )
        self._table.view.horizontalHeader().setSectionsClickable(True)
        self._table.view.horizontalHeader().sectionClicked.connect(self._on_sort_clicked)
        self._table.view.doubleClicked.connect(self._show_details)
        # Multi-select rows; right-click (or Delete) to exclude them from all results
        self._table.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.view.customContextMenuRequested.connect(self._show_table_menu)
        QShortcut(QKeySequence.StandardKey.Delete, self._table.view,
                  activated=lambda: self._set_selected_excluded(True))
        tp_layout.addWidget(self._table, stretch=1)

        # Summary bar — simple label row below the table
        summary_container = QWidget()
        summary_container.setObjectName("summaryContainer")
        summary_container.setFixedHeight(26)
        summary_container.setStyleSheet(
            "#summaryContainer { border-top: 1px solid #bbb; background-color: palette(button); }"
        )
        sc_layout = QHBoxLayout(summary_container)
        sc_layout.setContentsMargins(8, 0, 8, 0)
        sc_layout.setSpacing(20)

        self._lbl_hands   = QLabel("—")
        self._lbl_net     = QLabel("—")
        self._lbl_avg     = QLabel("—")
        self._lbl_rake    = QLabel("—")
        self._lbl_rake.setToolTip("Rake Hero paid (taken from pots Hero won). Net is after rake.")
        self._lbl_wl      = QLabel("—")

        bold = QFont(); bold.setBold(True)
        for lbl in (self._lbl_hands, self._lbl_net, self._lbl_avg, self._lbl_rake, self._lbl_wl):
            lbl.setFont(bold)
            sc_layout.addWidget(lbl)
        sc_layout.addStretch()

        self._lbl_excluded = QLabel("")
        self._lbl_excluded.setStyleSheet("color: #888;")
        self._lbl_excluded.setToolTip("Hands left out of all results. "
                                      "Set 'Excluded hands' in the filters to view or restore them.")
        sc_layout.addWidget(self._lbl_excluded)

        tp_layout.addWidget(summary_container)

        layout.addWidget(table_panel, stretch=1)

        self._summary_data: dict = {}

    # -- public API --

    def load_hands(self, hands_data: list):
        """Populate the table from a list of hand dicts."""
        if not hands_data:
            self._table.load_data([])
            self._append_summary_row()
            self._update_pagination_buttons(0)
            return

        hand_ids = [str(row['hand_id']) for row in hands_data]

        # Fetch which hands have saved notes
        noted_ids: set = set()
        try:
            from poker_database import HandNotesQuery
            q = HandNotesQuery(self._get_conn_str())
            q.ensure_table()
            noted_ids = q.get_noted_hand_ids(hand_ids)
        except Exception:
            pass

        display_rows = []
        for row in hands_data:
            hid = str(row['hand_id'])
            ts = row.get('game_timestamp')
            date_str = ts.strftime('%Y-%m-%d %H:%M') if ts else 'N/A'
            sb = row.get('small_blind')
            bb = row.get('big_blind')
            if sb is not None and bb is not None:
                blinds_str = f"${float(sb):.2f}/${float(bb):.2f}"
            else:
                blinds_str = ''
            display_rows.append({
                'Date': date_str,
                'Blinds': blinds_str,
                'Hole Cards': row.get('hole_cards') or '',
                'Board': row.get('board_cards') or '',
                'Result': f"${float(row.get('net_result') or 0):.2f}",
                'Pot Size': f"${float(row.get('pot_size') or 0):.2f}",
                'Rake': f"${float(row.get('hero_rake') or 0):.2f}",
                'Players': str(row.get('max_players', '') or row.get('total_players', '')),
                'Type': row.get('result_type', ''),
                'Position': row.get('hero_position') or '',
                'Notes': '✎' if hid in noted_ids else '',
                'Final Hand': row.get('final_hand') or '',
            })
        row_offset = self._page * self._page_size
        self._table.load_data(display_rows, hand_ids=hand_ids, row_offset=row_offset)
        # Grey out excluded hands (only listed when the Excluded filter shows them)
        model = self._table._model
        for r, row in enumerate(hands_data):
            if row.get('is_excluded'):
                for c in range(model.columnCount()):
                    item = model.item(r, c)
                    if item:
                        item.setForeground(QColor('#a0a0a0'))
                        item.setToolTip("Excluded from results")
        self._add_raw_data_buttons(hand_ids)
        self._update_pagination_buttons(len(hands_data))

    def _add_raw_data_buttons(self, hand_ids: List[str]):
        """Inject a Raw Data button widget into the last column for every visible row."""
        col_idx = self._table.columns.index("Raw Data")
        self._raw_buttons = []  # keep Python refs so PySide6 won't GC click connections
        for row_idx in range(self._table._proxy.rowCount()):
            hand_id = hand_ids[row_idx] if row_idx < len(hand_ids) else None
            if not hand_id:
                continue
            btn = QPushButton("Raw Data")
            btn.setFixedHeight(26)
            btn.setStyleSheet("""
                QPushButton {
                    background-color: transparent;
                    border: 1px solid #aaaaaa;
                    border-radius: 4px;
                    font-size: 11px;
                    padding: 0 6px;
                }
                QPushButton:hover {
                    background-color: rgba(0, 0, 0, 20);
                    border-color: #666666;
                }
                QPushButton:pressed {
                    background-color: rgba(0, 0, 0, 40);
                }
            """)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, h=hand_id: self._show_raw_data(h))
            self._raw_buttons.append(btn)
            container = QWidget()
            cl = QHBoxLayout(container)
            cl.setContentsMargins(4, 2, 4, 2)
            cl.addWidget(btn)
            proxy_idx = self._table._proxy.index(row_idx, col_idx)
            self._table.view.setIndexWidget(proxy_idx, container)
        self._table.view.setColumnWidth(col_idx, 90)

    def _show_table_menu(self, pos):
        hand_ids = self._table.get_selected_hand_ids()
        if not hand_ids:
            return
        n = len(hand_ids)
        noun = "hand" if n == 1 else f"{n} hands"
        menu = QMenu(self)
        menu.addAction(f"Exclude {noun} from results",
                       lambda: self._set_selected_excluded(True))
        menu.addAction(f"Restore {noun} to results",
                       lambda: self._set_selected_excluded(False))
        menu.exec(self._table.view.viewport().mapToGlobal(pos))

    def _set_selected_excluded(self, excluded: bool):
        """Exclude/restore the selected hands, then re-apply filters so every tab updates."""
        hand_ids = self._table.get_selected_hand_ids()
        conn = self._get_conn_str()
        if not hand_ids or not conn:
            return
        try:
            ExcludedHandsQuery(conn).set_excluded(hand_ids, excluded)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not update excluded hands:\n{e}")
            return
        self._keep_view = True                 # stay on this page / sort order
        self._filter_frame.apply_filters()     # refreshes this table and all summary tabs
        self._keep_view = False

    def _show_raw_data(self, hand_id: str):
        """Fetch and display raw DB data for hand_id in RawDataDialog."""
        conn = self._get_conn_str()
        if not conn:
            return
        bq = HandBrowserQuery(conn)
        details = bq.get_hand_details(hand_id)
        dlg = RawDataDialog(details, parent=self)
        dlg.exec()

    # -- private slots --

    def _apply_filters(self, filters: dict):
        if not getattr(self, '_keep_view', False):
            self._page = 0
            self._sort_key = 'date'
            self._sort_order = 'DESC'
            header = self._table.view.horizontalHeader()
            header.blockSignals(True)
            header.setSortIndicator(-1, Qt.SortOrder.DescendingOrder)
            header.blockSignals(False)
        self._current_filters = filters
        self._load_page()

    def _on_sort_clicked(self, logical_index: int):
        key = self.SORT_KEYS.get(logical_index)
        if key is None:
            return
        if key == self._sort_key:
            self._sort_order = 'ASC' if self._sort_order == 'DESC' else 'DESC'
        else:
            self._sort_key = key
            self._sort_order = 'DESC'
        self._page = 0
        qt_order = Qt.SortOrder.AscendingOrder if self._sort_order == 'ASC' else Qt.SortOrder.DescendingOrder
        header = self._table.view.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(logical_index, qt_order)
        header.blockSignals(False)
        self._load_page()

    def _refresh(self):
        self._page = 0
        self._filter_frame.clear_filters()
        filters = self._filter_frame.get_filters()
        if filters is None:
            return
        self._current_filters = filters
        self._load_page()

    def _prev_page(self):
        if self._page > 0:
            self._page -= 1
            self._load_page()

    def _next_page(self):
        self._page += 1
        self._load_page()

    def _first_page(self):
        self._page = 0
        self._load_page()

    def _last_page(self):
        total_pages = max(1, (self._total_hands + self._page_size - 1) // self._page_size)
        self._page = total_pages - 1
        self._load_page()

    def _load_page(self):
        conn = self._get_conn_str()
        if not conn:
            QMessageBox.warning(self, "Warning", "Please connect to database first.")
            return

        progress = ProgressDialog(self, "Loading Hands...")
        progress.show()

        bq = HandBrowserQuery(conn)
        offset = self._page * self._page_size
        filters = self._current_filters
        sort_key = self._sort_key
        sort_order = self._sort_order

        def fetch():
            hands = bq.get_hands_list(limit=self._page_size, offset=offset, filters=filters,
                                      sort_key=sort_key, sort_order=sort_order)
            total = bq.get_hands_count(filters=filters)
            summary = bq.get_hands_summary(filters=filters)
            excluded = ExcludedHandsQuery(conn).get_excluded_count()
            return {'hands': hands, 'total': total, 'summary': summary, 'excluded': excluded}

        self._worker = QueryWorker(fetch)
        self._page_gen = getattr(self, '_page_gen', 0) + 1
        gen = self._page_gen

        def on_result(result):
            progress.close_dialog()
            if gen != self._page_gen:
                return              # superseded by a newer load
            self._total_hands = result['total']
            self.load_hands(result['hands'])
            self._update_summary(result['summary'])
            if getattr(self, '_open_first_on_load', False):
                self._open_first_on_load = False
                if result['hands']:
                    self._table.view.selectRow(0)
                    self._open_in_scenario(str(result['hands'][0]['hand_id']))
                else:
                    QMessageBox.information(self, "No Hands", "No hands match these filters.")
            n_excl = result.get('excluded', 0)
            self._lbl_excluded.setText(f"{n_excl:,} hand{'s' if n_excl != 1 else ''} excluded"
                                       if n_excl else "")

        def on_error(msg):
            progress.close_dialog()
            QMessageBox.critical(self, "Error", msg)

        if not hasattr(self, '_pending_queries'):
            self._pending_queries = []
        self._pending_queries.append((self._worker, on_result, on_error))
        self._worker.resultReady.connect(on_result)
        self._worker.error.connect(on_error)
        self._worker.start()

    def _update_pagination_buttons(self, result_count: int):
        total_pages = max(1, (self._total_hands + self._page_size - 1) // self._page_size)
        self._page_label.setText(f"Page {self._page + 1} of {total_pages}")
        self._first_btn.setEnabled(self._page > 0)
        self._prev_btn.setEnabled(self._page > 0)
        self._next_btn.setEnabled(result_count >= self._page_size)
        self._last_btn.setEnabled(result_count >= self._page_size)

    def _update_summary(self, summary: dict):
        self._summary_data = summary
        self._append_summary_row()

    def _append_summary_row(self):
        """Populate the summary label bar below the table."""
        if not self._summary_data:
            return
        s = self._summary_data
        total  = s.get('total_hands', 0)
        net    = s.get('total_net', 0.0)
        avg    = s.get('avg_net', 0.0)
        wins   = s.get('winning_hands', 0)
        losses = s.get('losing_hands', 0)

        net_css = 'color: #2a9d2a;' if net >= 0 else 'color: #cc2222;'
        avg_css = 'color: #2a9d2a;' if avg >= 0 else 'color: #cc2222;'

        self._lbl_hands.setText(f"Hands: {total:,}")
        self._lbl_hands.setStyleSheet("color: #333333;")
        self._lbl_net.setText(f"Net: ${net:+,.2f}")
        self._lbl_net.setStyleSheet(net_css)
        self._lbl_avg.setText(f"Avg: ${avg:+,.2f}")
        self._lbl_avg.setStyleSheet(avg_css)
        rake = s.get('total_rake', 0.0)
        self._lbl_rake.setText(f"Rake: ${rake:,.2f}  (before rake ${net + rake:+,.2f})")
        self._lbl_rake.setStyleSheet("color: #555555;")
        self._lbl_wl.setText(f"Won: {wins:,}   Lost: {losses:,}")
        self._lbl_wl.setStyleSheet("color: #333333;")

    def _export_csv(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export CSV", "", "CSV files (*.csv);;All files (*.*)")
        if filename:
            self._table.export_to_csv(filename)

    def _get_all_hand_ids(self) -> List[str]:
        """Get all hand IDs matching current filters/sort from DB."""
        conn = self._get_conn_str()
        if not conn:
            return []
        bq = HandBrowserQuery(conn)
        return bq.get_all_hand_ids(
            filters=self._current_filters,
            sort_key=self._sort_key,
            sort_order=self._sort_order)

    def _fetch_hand_details(self, hand_id: str) -> Dict:
        """Synchronously fetch hand details for hand navigation."""
        conn = self._get_conn_str()
        if not conn:
            return {}
        bq = HandBrowserQuery(conn)
        return bq.get_hand_details(hand_id)

    def open_first_hand_after_load(self):
        """After the next page load, open its first hand in the Scenario Builder."""
        self._open_first_on_load = True

    def _show_details(self):
        hand_id = self._table.get_selected_hand_id()
        if not hand_id:
            QMessageBox.warning(self, "Warning", "Please select a hand first.")
            return
        self._open_in_scenario(hand_id)

    def _open_in_scenario(self, hand_id: str):
        conn = self._get_conn_str()
        if not conn:
            return

        progress = ProgressDialog(self, "Loading Hand Details...")
        progress.show()

        bq = HandBrowserQuery(conn)
        self._detail_worker = QueryWorker(bq.get_hand_details, hand_id)

        def on_result(details):
            progress.close_dialog()
            all_ids = self._get_all_hand_ids()
            current_idx = all_ids.index(str(hand_id)) if str(hand_id) in all_ids else 0
            self._scenario_tab.load_hand_data(
                details, self._get_conn_str, all_ids, current_idx,
                self._fetch_hand_details)
            self._parent_tabs.setCurrentWidget(self._scenario_tab)

        def on_error(msg):
            progress.close_dialog()
            QMessageBox.critical(self, "Error", msg)

        if not hasattr(self, '_pending_details'):
            self._pending_details = []
        self._pending_details.append((self._detail_worker, on_result, on_error))
        self._detail_worker.resultReady.connect(on_result)
        self._detail_worker.error.connect(on_error)
        self._detail_worker.start()


class _ActionMixBars(QWidget):
    """One horizontal 100% stacked bar per street showing Hero's action mix."""

    BAR_H = 34
    GAP = 14
    LABEL_W = 70

    segmentClicked = Signal(int, str)    # row index, action key

    def __init__(self, actions, colors, parent=None, clickable=None, tooltips=None):
        super().__init__(parent)
        self._actions = actions          # [(key, label)]
        self._colors = colors            # {key: QColor}
        self._clickable = set(clickable) if clickable is not None else {k for k, _ in actions}
        self._tooltips = tooltips or {}  # {key: text} for non-clickable segments
        self._rows = []                  # [(street_label, {key: pct})]
        self._hidden = set()             # keys left out of the bars and legend
        self._hit = []                   # [(QRect, row, action)] from the last paint
        self.setMinimumHeight(4 * (self.BAR_H + self.GAP) + 30)
        self.setMouseTracking(True)

    def set_hidden(self, keys):
        self._hidden = set(keys)
        self.update()

    def _segment_at(self, pos):
        for rect, row, key in self._hit:
            if rect.contains(pos):
                return row, key
        return None

    def mouseMoveEvent(self, event):
        seg = self._segment_at(event.position().toPoint())
        clickable = bool(seg) and seg[1] in self._clickable
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)
        if seg:
            street = self._rows[seg[0]][0]
            label = dict(self._actions)[seg[1]]
            pct = self._rows[seg[0]][1].get(seg[1], 0.0)
            if clickable:
                self.setToolTip(f"{label} {pct:.1f}% of hands — show hands where Hero "
                                f"took '{label}' on the {street.lower()}")
            else:
                self.setToolTip(f"{label} {pct:.1f}% of hands: {self._tooltips.get(seg[1], '')}")
        else:
            self.setToolTip("")

    def mousePressEvent(self, event):
        seg = self._segment_at(event.position().toPoint())
        if seg and seg[1] in self._clickable and event.button() == Qt.MouseButton.LeftButton:
            self.segmentClicked.emit(*seg)

    def set_rows(self, rows):
        self._rows = rows
        self.setMinimumHeight(max(1, len(rows)) * (self.BAR_H + self.GAP) + 30)
        self.update()

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar_x = self.LABEL_W
        bar_w = max(10, self.width() - bar_x - 10)
        from PySide6.QtCore import QRect
        self._hit = []
        y = 4
        for row_idx, (street, pcts) in enumerate(self._rows):
            p.setPen(QColor('#333333'))
            p.drawText(0, y, self.LABEL_W - 8, self.BAR_H,
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, street)
            x = float(bar_x)
            for key, label in self._actions:
                pct = pcts.get(key, 0.0)
                if pct <= 0 or key in self._hidden:
                    continue
                w = bar_w * pct / 100.0
                p.fillRect(int(x), y, int(round(w)) + 1, self.BAR_H, self._colors[key])
                self._hit.append((QRect(int(x), y, max(3, int(round(w)) + 1), self.BAR_H), row_idx, key))
                text = f"{label} {pct:.0f}%"
                if w >= p.fontMetrics().horizontalAdvance(text) + 8:   # label it when there's room
                    light = self._colors[key].lightness() > 160
                    p.setPen(QColor('#333333') if light else QColor('#ffffff'))
                    p.drawText(int(x), y, int(w), self.BAR_H, Qt.AlignmentFlag.AlignCenter, text)
                x += w
            y += self.BAR_H + self.GAP
        # Legend
        x = bar_x
        for key, label in self._actions:
            if key in self._hidden:
                continue
            p.fillRect(x, y + 4, 12, 12, self._colors[key])
            p.setPen(QColor('#333333'))
            tw = p.fontMetrics().horizontalAdvance(label)
            p.drawText(x + 16, y, tw + 4, 20, Qt.AlignmentFlag.AlignVCenter, label)
            x += 16 + tw + 28
        p.end()


class HeroActionsTab(QWidget):
    """Hero's action mix (bet/raise/call/check/fold %) on each street.

    An action line (e.g. Flop Bet -> Turn Bet) narrows the stats to hands where Hero
    took those actions, so later streets show what Hero did next.
    Clicking a cell or bar segment emits actionClicked(street, action, line);
    action '' (Street / Decisions / Hands columns) means any action on that street.
    """

    actionClicked = Signal(str, str, object)
    lineChanged = Signal(object)        # user changed the line {street: action}

    _STREETS = [('preflop', 'Preflop'), ('flop', 'Flop'), ('turn', 'Turn'), ('river', 'River')]
    _ACTIONS = [('bet', 'Bet'), ('raise', 'Raise'), ('call', 'Call'), ('check', 'Check'), ('fold', 'Fold')]
    # Same palette as the Action Patterns tab
    _BG = {'bet': '#d0e8f8', 'raise': '#fde8cc', 'call': '#d0ecd0', 'check': '#eeeeee', 'fold': '#fad8d8'}
    _FG = {'bet': '#1a5276', 'raise': '#b34700', 'call': '#1e6b1e', 'check': '#444444', 'fold': '#b71c1c'}
    _BAR = {'bet': '#2e86c1', 'raise': '#e67e22', 'call': '#3c9a3c', 'check': '#8c8c8c', 'fold': '#c0392b'}
    _FIRST_ACTION_COL = 3
    _WON_HERE_COL = _FIRST_ACTION_COL + 5          # after Bet..Fold
    _OPP_FOLDED_COL = _WON_HERE_COL + 1
    _FOLD_TO_RAISE_COL = _OPP_FOLDED_COL + 1
    _FIRST_ENDED_COL = _FOLD_TO_RAISE_COL + 1
    # Why hands in the set never reached a street (for Hero)
    _ENDED = [('opp_folded', 'Won Earlier'), ('hero_folded', 'Folded Earlier'), ('no_action', 'No Action')]
    _ENDED_BAR = {'opp_folded': '#a9dfbf', 'hero_folded': '#f5b7b1', 'no_action': '#d5d8dc'}
    # 'ended earlier' column key -> line value
    _ENDED_LINE = {'opp_folded': 'ended_won', 'hero_folded': 'ended_folded', 'no_action': 'ended_noaction'}
    _LINE_LABELS = {'bet': 'Bet', 'raise': 'Raise', 'call': 'Call', 'check': 'Check', 'fold': 'Fold',
                    'fold_to_raise': 'Fold to Raise',
                    'ended': 'Ended', 'ended_won': 'Ended – Won', 'ended_folded': 'Ended – Folded',
                    'ended_noaction': 'Ended – No action'}
    _ENDED_TIPS = {
        'opp_folded': "everyone else folded on an earlier street, so Hero won before this street",
        'hero_folded': "Hero folded on an earlier street",
        'no_action': "the street was dealt but Hero didn't act on it (all-in earlier, or a walk preflop)",
    }

    def __init__(self, connection_string_getter=None, parent=None):
        super().__init__(parent)
        self._get_conn_str = connection_string_getter
        self._base_rows: list = []          # mix for the browser filters alone
        self._filters: Optional[Dict] = None
        self._line_gen = 0
        self._syncing = False               # True while mirroring the browser's line
        self._line_worker: Optional[QueryWorker] = None
        self._old_workers: List[QueryWorker] = []
        self._last_freq: list = []
        self._last_reach: list = []
        self._last_tend: list = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        group = QGroupBox("Hero's Action Mix by Street")
        g_layout = QVBoxLayout(group)
        note = QLabel("Bet…Fold = share of Hero's decisions on that street (blind posts not counted), "
                      "count in brackets. Hands = hands Hero acted on that street; Won Here = of those, hands Hero "
                      "won with this as Hero's last street (everyone folded or Hero won the showdown); "
                      "Opp Folded = of Hero's bets/raises there, everyone folded; Fold to Raise = of the "
                      "times Hero bet/raised there and was raised, Hero folded; Won / Folded Earlier "
                      "and No Action = hands that had already ended for Hero — these add up to all hands "
                      "in the set, and the bars show the same split. Pick a line to see what Hero does "
                      "next (or right-click a cell → Follow). Click a cell or bar to open those hands.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #666; font-weight: normal;")
        g_layout.addWidget(note)

        # ── Action line selectors ── (wrap onto a second line when the window is narrow)
        line_row = FlowLayout(h_spacing=6, v_spacing=4)

        def keep_together(*widgets):
            """Keep a label with its control when the row wraps."""
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)
            for wdg in widgets:
                lay.addWidget(wdg)
            return box

        lbl = QLabel("Line:")
        lbl.setStyleSheet("font-weight: bold;")
        line_row.addWidget(lbl)
        self._line_combos: Dict[str, QComboBox] = {}
        for i, (street, street_label) in enumerate(self._STREETS):
            combo = QComboBox()
            combo.addItem("Any", "")
            for key, label in self._ACTIONS:
                if key == 'bet' and street == 'preflop':
                    continue            # preflop opens are recorded as raises
                combo.addItem(label, key)
            combo.addItem(self._LINE_LABELS['fold_to_raise'], 'fold_to_raise')
            if street != 'preflop':
                combo.insertSeparator(combo.count())
                for value in ('ended_won', 'ended_folded', 'ended_noaction', 'ended'):
                    combo.addItem(self._LINE_LABELS[value] if value != 'ended' else "Ended (any)", value)
                combo.setToolTip("Ended – Won: everyone else folded before this street\n"
                                 "Ended – Folded: Hero folded on an earlier street\n"
                                 "Ended – No action: street dealt but Hero didn't act (all-in earlier)")
            combo.setFixedWidth(120)
            combo.currentIndexChanged.connect(self._on_line_changed)
            self._line_combos[street] = combo
            line_row.addWidget(keep_together(*([QLabel("→")] if i else []), QLabel(f"{street_label}:"), combo))
        reset_btn = QPushButton("Reset")
        reset_btn.clicked.connect(self._reset_line)
        line_row.addWidget(reset_btn)
        # Leave 'ended earlier' groups out of the hand-share percentages
        settings = QSettings("PokerAnalyzer", "HoldemDatabase")
        self._excl_chks: Dict[str, QCheckBox] = {}
        for key, text, setting, why in (
                ('opp_folded', "Exclude Won Earlier", "exclude_won",
                 "already won (everyone else folded) before each street"),
                ('hero_folded', "Exclude Folded Earlier", "exclude_folded",
                 "Hero had already folded before each street")):
            chk = QCheckBox(text)
            chk.setToolTip(f"Leave out hands Hero {why}" if key == 'hero_folded' else f"Leave out hands {why}")
            chk.setToolTip(chk.toolTip() + ",\nso the Hands / Earlier / No Action percentages and the bars only "
                           "count the remaining hands.\nThe Bet…Fold mix doesn't change.")
            chk.setChecked(settings.value(f"hero_actions/{setting}", False, type=bool))
            chk.toggled.connect(lambda checked, s=setting: self._on_excl_toggled(s, checked))
            self._excl_chks[key] = chk
        line_row.addWidget(keep_together(*self._excl_chks.values()))
        self._line_summary = QLabel("")
        self._line_summary.setStyleSheet("color: #333;")
        line_row.addWidget(self._line_summary)
        g_layout.addLayout(line_row)

        cols = (["Street", "Hands", "Decisions"] + [label for _, label in self._ACTIONS]
                + ["Won Here", "Opp Folded", "Fold to Raise"] + [label for _, label in self._ENDED])
        self._table = QTableWidget(0, len(cols))
        self._table.setHorizontalHeaderLabels(cols)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self._table.cellClicked.connect(self._on_cell_clicked)
        self._table.horizontalHeaderItem(self._WON_HERE_COL).setToolTip(
            "Hands Hero won where this was the last street Hero acted on: everyone else folded\n"
            "(e.g. a preflop raise that took the pot) or Hero won the showdown (e.g. checked or\n"
            "bet the river and won). Share of the hands Hero acted on the street.")
        self._table.horizontalHeaderItem(self._OPP_FOLDED_COL).setToolTip(
            "Of the hands where Hero bet or raised on the street: % where every opponent folded,\n"
            "so Hero won and the hand ended there (preflop: the raise took the pot).")
        self._table.horizontalHeaderItem(self._FOLD_TO_RAISE_COL).setToolTip(
            "Of the times Hero bet or raised on the street and was then raised:\n"
            "% Hero folded (preflop: e.g. Hero opened and folded to a 3-bet).")
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_cell_menu)
        g_layout.addWidget(self._table)

        bar_colors = {k: QColor(c) for k, c in list(self._BAR.items()) + list(self._ENDED_BAR.items())}
        self._bars = _ActionMixBars(self._ACTIONS + self._ENDED, bar_colors,
                                    clickable=[k for k, _ in self._ACTIONS + self._ENDED],
                                    tooltips=self._ENDED_TIPS)
        self._bars.segmentClicked.connect(self._on_segment_clicked)
        g_layout.addWidget(self._bars)
        layout.addWidget(group)
        layout.addStretch()

    # ── line ──

    def line(self) -> Dict[str, str]:
        """Current action line {street: action}, Any streets left out."""
        return {s: c.currentData() for s, c in self._line_combos.items() if c.currentData()}

    def _reset_line(self):
        for c in self._line_combos.values():
            c.blockSignals(True)
            c.setCurrentIndex(0)
            c.blockSignals(False)
        self._on_line_changed()

    def _follow(self, street: str, action: str):
        combo = self._line_combos.get(street)
        idx = combo.findData(action) if combo else -1
        if idx >= 0:
            combo.setCurrentIndex(idx)       # triggers _on_line_changed

    # Hand Browser action filters (usually set by clicking this tab) — this tab's
    # own line replaces them, otherwise the two combine into contradictory lines
    _ACTION_FILTER_KEYS = ('last_action', 'last_action_street', 'last_action_mode', 'hero_line')

    def _browser_has_action_filter(self) -> bool:
        """The browser's Action row is set (its Line tag is mirrored here, so doesn't count)."""
        return any((self._filters or {}).get(k) for k in self._ACTION_FILTER_KEYS if k != 'hero_line')

    def _on_line_changed(self, *_):
        line = self.line()
        if not self._syncing:
            self.lineChanged.emit(line)      # feed the line back to the Hand Browser
        conn = self._get_conn_str() if self._get_conn_str else ''
        if not conn:
            return
        filters = {k: v for k, v in (self._filters or {}).items() if k not in self._ACTION_FILTER_KEYS}
        if line:
            filters['hero_line'] = dict(line)

        def run():
            hq = HeroAnalysisQuery(conn)
            return {'freq': hq.get_action_frequencies_by_street(filters=filters),
                    'reach': hq.get_street_reach(filters=filters),
                    'tend': hq.get_street_tendencies(filters=filters),
                    'stats': PokerStatsQuery(conn).get_overall_stats(filters=filters)}

        self._line_gen += 1
        gen = self._line_gen
        if self._line_worker is not None and self._line_worker.isRunning():
            self._old_workers = [w for w in self._old_workers if w.isRunning()]
            self._old_workers.append(self._line_worker)    # keep alive until it finishes
        if line:
            self._line_summary.setText("Loading…")
        self._line_worker = QueryWorker(run)
        self._line_worker.resultReady.connect(
            lambda res, g=gen: self._on_line_result(res) if g == self._line_gen else None)
        self._line_worker.error.connect(
            lambda msg, g=gen: self._line_summary.setText(f"Error: {msg}") if g == self._line_gen else None)
        self._line_worker.start()

    def _on_line_result(self, res: dict):
        st = res.get('stats') or {}
        hands, net = st.get('hero_hands', 0), st.get('total_profit', 0.0)
        color = '#2a9d2a' if net >= 0 else '#cc2222'
        text = (f"{hands:,} hands{' in this line' if self.line() else ''}  ·  Net "
                f"<span style='color:{color}; font-weight:bold;'>${net:+,.2f}</span>")
        if self._browser_has_action_filter():
            text += ("  <span style='color:#888;'>(the Hand Browser's Action filter "
                     "isn't applied here)</span>")
        self._line_summary.setText(text)
        self._last_tend = res.get('tend') or []
        self._show(res.get('freq') or [], res.get('reach') or [])

    def _on_excl_toggled(self, setting: str, checked: bool):
        QSettings("PokerAnalyzer", "HoldemDatabase").setValue(f"hero_actions/{setting}", checked)
        self._show(self._last_freq, self._last_reach)

    # ── clicks ──

    def _cell_target(self, row: int, col: int):
        """(street, action) for a table cell, or None if it has nothing to show."""
        if not 0 <= row < len(self._STREETS):
            return None
        item = self._table.item(row, col)
        if col >= self._FIRST_ACTION_COL and (item is None or item.text() == "—"):
            return None
        if col == self._WON_HERE_COL:
            return self._STREETS[row][0], 'won_here'
        if col == self._OPP_FOLDED_COL:
            return self._STREETS[row][0], 'won_after_bet'
        if col == self._FOLD_TO_RAISE_COL:
            return self._STREETS[row][0], 'fold_to_raise'
        first_ended = self._FIRST_ENDED_COL
        if col >= first_ended:
            if row == 0:
                return None                 # preflop has no 'ended earlier' line step
            action = self._ENDED_LINE[self._ENDED[col - first_ended][0]]
        else:
            action = self._ACTIONS[col - self._FIRST_ACTION_COL][0] if col >= self._FIRST_ACTION_COL else ''
        return self._STREETS[row][0], action

    def _on_segment_clicked(self, row: int, key: str):
        if key in self._ENDED_LINE:
            if row == 0:
                return
            key = self._ENDED_LINE[key]
        self.actionClicked.emit(self._STREETS[row][0], key, self.line())

    def _on_cell_clicked(self, row: int, col: int):
        target = self._cell_target(row, col)
        if target:
            self.actionClicked.emit(target[0], target[1], self.line())

    def _show_cell_menu(self, pos):
        idx = self._table.indexAt(pos)
        target = self._cell_target(idx.row(), idx.column()) if idx.isValid() else None
        if not target:
            return
        street, action = target
        menu = QMenu(self)
        label = self._LINE_LABELS.get(action, '')
        combo = self._line_combos.get(street)
        follow = menu.addAction(f"Follow: {street.title()} {label} → what next?")
        follow.setEnabled(bool(action) and combo is not None and combo.findData(action) >= 0)
        follow.triggered.connect(lambda: self._follow(street, action))
        menu.addAction("Show these hands", lambda: self.actionClicked.emit(street, action, self.line()))
        menu.exec(self._table.viewport().mapToGlobal(pos))

    # ── data ──

    def update_data(self, freq_rows: list, filters: Optional[Dict] = None):
        """freq_rows: get_action_frequencies_by_street() rows for the browser filters."""
        self._base_rows = freq_rows or []
        self._filters = filters
        # Mirror the Hand Browser's line (e.g. after its Line tag was removed)
        browser_line = (filters or {}).get('hero_line') or {}
        self._syncing = True
        try:
            if browser_line != self.line():
                for street, combo in self._line_combos.items():
                    combo.blockSignals(True)
                    combo.setCurrentIndex(max(combo.findData(browser_line.get(street, '')), 0))
                    combo.blockSignals(False)
            self._on_line_changed()          # re-runs the line / drops browser action filters
        finally:
            self._syncing = False

    def _show(self, freq_rows: list, reach_rows: Optional[list] = None):
        self._last_freq, self._last_reach = freq_rows or [], reach_rows or []
        tend = {r['street']: r for r in self._last_tend}
        excluded = {k for k, chk in self._excl_chks.items() if chk.isChecked()}
        for i, (key, _) in enumerate(self._ENDED):
            self._table.setColumnHidden(self._FIRST_ENDED_COL + i, key in excluded)
        self._bars.set_hidden(excluded)
        excl_names = " or ".join(dict(self._ENDED)[k].lower() for k, _ in self._ENDED if k in excluded)
        freq = {}      # {street: {action: (count, pct)}}
        totals, hands = {}, {}
        for row in freq_rows or []:
            freq.setdefault(row['street'], {})[row['action_type']] = (
                int(row['action_count'] or 0), float(row['pct'] or 0))
            totals[row['street']] = int(row['street_total'] or 0)
            hands[row['street']] = int(row.get('street_hands') or 0)
        reach = {r['street']: r for r in (reach_rows or [])}

        line = self.line()
        bold = QFont()
        bold.setBold(True)
        self._table.setRowCount(0)
        bar_rows = []
        for street, street_label in self._STREETS:
            r = self._table.rowCount()
            self._table.insertRow(r)
            in_line = street in line
            name = QTableWidgetItem(f"{street_label}  ({self._LINE_LABELS.get(line[street], line[street])})"
                                    if in_line else street_label)
            name.setFont(bold)
            name.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if in_line:
                name.setBackground(QColor('#e3eefb'))
                name.setToolTip("Part of the selected line")
            self._table.setItem(r, 0, name)
            total = totals.get(street, 0)
            rc = reach.get(street) or {}
            set_total = int(rc.get('total') or 0)
            set_total -= sum(int(rc.get(k) or 0) for k in excluded)     # drop the excluded groups
            share = (lambda n: f"  ({100.0 * n / set_total:.1f}%)") if set_total else (lambda n: "")
            n_hands = hands.get(street, 0)
            for c, text in ((1, f"{n_hands:,}{share(n_hands)}"), (2, f"{total:,}")):
                it = QTableWidgetItem(text)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(r, c, it)
            pcts = {}
            for c, (key, _) in enumerate(self._ACTIONS, start=self._FIRST_ACTION_COL):
                count, pct = freq.get(street, {}).get(key, (0, 0.0))
                if total and count:
                    item = QTableWidgetItem(f"{pct:.1f}%  ({count:,})")
                    item.setBackground(QColor(self._BG[key]))
                    item.setForeground(QColor(self._FG[key]))
                    item.setFont(bold)
                else:
                    item = QTableWidgetItem("—")
                    item.setForeground(QColor('#bbbbbb'))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(r, c, item)
                # Bars are shares of all hands in the set: acted share split by the decision mix
                acted_share = 100.0 * n_hands / set_total if set_total else 100.0
                pcts[key] = pct * acted_share / 100.0 if total else 0.0
            # Won Here: Hero won, and this was Hero's last street - share of the hands Hero acted on
            n = int(rc.get('won_here') or 0)
            n_fold = int(rc.get('won_here_fold') or 0)
            item = QTableWidgetItem(f"{100.0 * n / n_hands:.1f}%  ({n:,})" if n and n_hands else "—")
            if n and n_hands:
                item.setBackground(QColor('#dff3e4'))
                item.setForeground(QColor('#1e6b1e'))
                item.setFont(bold)
            else:
                item.setForeground(QColor('#bbbbbb'))
            item.setToolTip(f"Hands Hero won where the {street} was Hero's last street: {n:,}\n"
                            f"  everyone else folded: {n_fold:,}\n"
                            f"  won at showdown (or all-in run-out): {n - n_fold:,}\n"
                            f"Share of the hands Hero acted on this street ({n_hands:,}).")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(r, self._WON_HERE_COL, item)
            # Opp Folded: of the hands Hero bet/raised on this street, everyone else folded
            td = tend.get(street) or {}
            n, d = int(td.get('bet_won_here') or 0), int(td.get('bet_hands') or 0)
            item = QTableWidgetItem(f"{100.0 * n / d:.1f}%  ({n:,}/{d:,})" if d else "—")
            if d:
                item.setBackground(QColor('#dff3e4'))
                item.setForeground(QColor('#1e6b1e'))
                item.setFont(bold)
            else:
                item.setForeground(QColor('#bbbbbb'))
            item.setToolTip(f"Hero bet or raised on the {street} in {d:,} hands; every opponent "
                            f"folded in {n:,}\n(Hero won and the hand ended there).")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(r, self._OPP_FOLDED_COL, item)
            # Fold to Raise: of the times Hero bet/raised here and was raised, Hero folded
            n, d = int(td.get('raise_folds') or 0), int(td.get('raise_opps') or 0)
            item = QTableWidgetItem(f"{100.0 * n / d:.1f}%  ({n:,}/{d:,})" if d else "—")
            if d:
                item.setBackground(QColor(self._BG['fold']))
                item.setForeground(QColor(self._FG['fold']))
                item.setFont(bold)
            else:
                item.setForeground(QColor('#bbbbbb'))
            item.setToolTip(f"Hero bet or raised on the {street} and was raised {d:,} times; "
                            f"Hero folded {n:,} of them.")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._table.setItem(r, self._FOLD_TO_RAISE_COL, item)
            for c, (key, label) in enumerate(self._ENDED, start=self._FIRST_ENDED_COL):
                n = int(rc.get(key) or 0)
                item = QTableWidgetItem(f"{100.0 * n / set_total:.1f}%  ({n:,})" if n and set_total else "—")
                item.setForeground(QColor('#555555') if n else QColor('#bbbbbb'))
                item.setToolTip(f"{label}: {self._ENDED_TIPS[key]}.\n"
                                + (f"Share of hands left after excluding {excl_names}." if excluded
                                   else "Share of all hands in the set."))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(r, c, item)
                pcts[key] = 100.0 * n / set_total if set_total else 0.0
            bar_rows.append((street_label, pcts))
        OverviewTab._fit_height(self._table)
        self._bars.set_rows(bar_rows)


class RiverAnalysisTab(QWidget):
    """River analysis tab."""

    def __init__(self, connection_string_getter, parent=None):
        super().__init__(parent)
        self._get_conn_str = connection_string_getter
        self._labels: Dict[str, QLabel] = {}
        self._river_data: list = []
        self._sort_ascending = True
        self._worker: Optional[QueryWorker] = None
        self._detail_worker: Optional[QueryWorker] = None
        self._retiring_workers: List[QueryWorker] = []
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        # Summary
        summary_group = QGroupBox("River Performance Summary")
        grid = QGridLayout()
        summary_group.setLayout(grid)

        fields = [
            ("total_river_hands", "Total River Hands:"),
            ("showdown_hands", "Showdown Hands:"),
            ("folded_hands", "Folded on River:"),
            ("showdown_wins", "Showdown Wins:"),
            ("showdown_losses", "Showdown Losses:"),
            ("showdown_profit", "Showdown Profit:"),
            ("fold_losses", "Fold Losses:"),
        ]
        for i, (key, text) in enumerate(fields):
            row = i // 2
            col = (i % 2) * 2
            grid.addWidget(QLabel(text), row, col)
            val = QLabel("--")
            val.setStyleSheet("font-weight: bold;")
            grid.addWidget(val, row, col + 1)
            self._labels[key] = val

        layout.addWidget(summary_group)

        # Filter buttons
        btn_row = QHBoxLayout()
        for label, rtype in [("All Hands", "all"), ("Wins Only", "wins"), ("Losses Only", "losses")]:
            btn = QPushButton(label)
            btn.clicked.connect(lambda checked, rt=rtype: self._load_river_hands(rt))
            btn_row.addWidget(btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        # River hands table
        cols = ["Date", "Hole Cards", "Board", "Result", "Pot Size", "Hand Description", "Type"]
        self._table = QTableWidget(0, len(cols))
        self._table.setHorizontalHeaderLabels(cols)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSortingEnabled(False)  # We handle sorting ourselves for Result col
        self._table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self._table.doubleClicked.connect(self._show_details)
        layout.addWidget(self._table)

    def update_summary(self, summary: Dict):
        for key, label in self._labels.items():
            val = summary.get(key, 0)
            if key in ('showdown_profit', 'fold_losses'):
                label.setText(f"${val:.2f}")
            else:
                label.setText(str(val))

    def set_filters(self, filters: Optional[Dict]):
        """Use the Hand Browser's filters for the hand list and reload it."""
        self._filters = filters
        self._load_river_hands(getattr(self, '_result_type', 'all'))

    def _load_river_hands(self, result_type: str):
        conn = self._get_conn_str()
        if not conn:
            return
        self._result_type = result_type
        rq = RiverAnalysisQuery(conn)
        self._load_gen = getattr(self, '_load_gen', 0) + 1
        gen = self._load_gen
        if self._worker is not None and self._worker.isRunning():
            self._old_workers = [w for w in getattr(self, '_old_workers', []) if w.isRunning()]
            self._old_workers.append(self._worker)   # keep alive until it finishes
        self._worker = QueryWorker(rq.get_river_hands, result_type, getattr(self, '_filters', None))
        self._worker.resultReady.connect(
            lambda data, g=gen: self._populate_table(data) if g == self._load_gen else None)
        self._worker.error.connect(lambda msg: QMessageBox.critical(self, "Error", msg))
        self._worker.start()

    def load_initial(self):
        """Load all river hands (called after summary is set)."""
        self._load_river_hands('all')

    def _populate_table(self, data: list):
        self._river_data = data
        self._fill_table(data)

    def _fill_table(self, data: list):
        self._table.setRowCount(0)
        for row in data:
            r = self._table.rowCount()
            self._table.insertRow(r)

            ts = row.get('game_timestamp')
            date_str = ts.strftime('%Y-%m-%d %H:%M') if ts else 'N/A'
            final = str(row.get('final_hand') or '')
            if len(final) > 50:
                final = final[:50] + '...'

            vals = [
                date_str,
                str(row.get('hole_cards') or ''),
                str(row.get('board_cards') or ''),
                f"${float(row.get('net_result') or 0):.2f}",
                f"${float(row.get('pot_size') or 0):.2f}",
                final,
                str(row.get('result_type', '')),
            ]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                # Store hand_id in UserRole of first column
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, str(row['hand_id']))
                self._table.setItem(r, c, item)

    def _on_header_clicked(self, logical_index: int):
        """Sort by Result column (index 3) when clicked."""
        if logical_index != 3 or not self._river_data:
            return
        self._sort_ascending = not self._sort_ascending
        sorted_data = sorted(self._river_data,
                             key=lambda r: float(r.get('net_result') or 0),
                             reverse=not self._sort_ascending)
        self._fill_table(sorted_data)

    def _get_all_hand_ids(self) -> list:
        """Get the list of hand_ids currently in the river table."""
        ids = []
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item:
                hid = item.data(Qt.ItemDataRole.UserRole)
                if hid:
                    ids.append(str(hid))
        return ids

    def _fetch_hand_details(self, hand_id: str) -> dict:
        """Synchronously fetch hand details for hand navigation."""
        conn = self._get_conn_str()
        if not conn:
            return {}
        bq = HandBrowserQuery(conn)
        return bq.get_hand_details(hand_id)

    def _show_details(self):
        rows = self._table.selectionModel().selectedRows()
        if not rows:
            return

        row_idx = rows[0].row()
        first_item = self._table.item(row_idx, 0)
        if not first_item:
            return
        hand_id = first_item.data(Qt.ItemDataRole.UserRole)
        if not hand_id:
            return

        conn = self._get_conn_str()
        if not conn:
            return

        progress = ProgressDialog(self, "Loading Hand Details...")
        progress.show()

        bq = HandBrowserQuery(conn)
        self._detail_worker = QueryWorker(bq.get_hand_details, hand_id)

        def on_result(details):
            progress.close_dialog()
            all_ids = self._get_all_hand_ids()
            current_idx = all_ids.index(str(hand_id)) if str(hand_id) in all_ids else 0
            self._scenario_tab.load_hand_data(
                details, self._get_conn_str, all_ids, current_idx,
                self._fetch_hand_details)
            self._parent_tabs.setCurrentWidget(self._scenario_tab)

        def on_error(msg):
            progress.close_dialog()
            QMessageBox.critical(self, "Error", msg)

        if not hasattr(self, '_pending_details'):
            self._pending_details = []
        self._pending_details.append((self._detail_worker, on_result, on_error))
        self._detail_worker.resultReady.connect(on_result)
        self._detail_worker.error.connect(on_error)
        self._detail_worker.start()


class ActionPatternsTab(QWidget):
    """Action patterns analysis tab."""

    _ACTIONS   = ['bet', 'check', 'call', 'raise', 'fold']
    _STREETS   = ['preflop', 'flop', 'turn', 'river']

    def __init__(self, parent=None):
        super().__init__(parent)
        self._data: list = []
        self._freq_data: list = []
        self._bwct_data: list = []
        self._cbet_data: list = []
        self._barrel_data: list = []
        self._call_cont_data: list = []
        self._opp_fold_data: list = []
        self._build_ui()

    def _build_ui(self):
        from PySide6.QtGui import QColor, QFont
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 8, 6, 6)
        layout.setSpacing(8)

        # ── Action frequency summary grid ────────────────────────────────
        freq_box = QGroupBox("Action Frequency by Street")
        freq_lay = QVBoxLayout(freq_box)
        freq_lay.setSpacing(4)

        actions_shown = self._ACTIONS
        cols = ['Street'] + [a.title() for a in actions_shown] + ['Bet%\n(checked to)', 'C-Bet%\n(PF raiser)', 'Barrel%\n(prev bet)', 'Call%\n(prev call)']
        self._freq_table = QTableWidget(0, len(cols))
        self._freq_table.setHorizontalHeaderLabels(cols)
        hdr = self._freq_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        self._freq_table.verticalHeader().setVisible(False)
        self._freq_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._freq_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._freq_table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustToContents)
        self._freq_table.setAlternatingRowColors(True)
        freq_lay.addWidget(self._freq_table)
        layout.addWidget(freq_box)

        # ── Opponent fold to bet ─────────────────────────────────────────
        opp_fold_box = QGroupBox("Opponent Fold % When Hero Bets")
        opp_fold_lay = QVBoxLayout(opp_fold_box)
        opp_fold_lay.setSpacing(4)
        opp_fold_cols = ['Street', 'Bets', 'Opp Folds', 'Fold %']
        self._opp_fold_table = QTableWidget(0, len(opp_fold_cols))
        self._opp_fold_table.setHorizontalHeaderLabels(opp_fold_cols)
        self._opp_fold_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._opp_fold_table.verticalHeader().setVisible(False)
        self._opp_fold_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._opp_fold_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._opp_fold_table.setMaximumHeight(130)
        self._opp_fold_table.setAlternatingRowColors(False)
        opp_fold_lay.addWidget(self._opp_fold_table)
        layout.addWidget(opp_fold_box)

        # ── Win/loss detail table ────────────────────────────────────────
        detail_box = QGroupBox("Win / Loss Breakdown by Action")
        detail_lay = QVBoxLayout(detail_box)
        detail_lay.setSpacing(4)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Street:"))
        self._street_group = QButtonGroup(self)
        for idx, street in enumerate(["All", "preflop", "flop", "turn", "river"]):
            rb = QRadioButton(street.title())
            if idx == 0:
                rb.setChecked(True)
            self._street_group.addButton(rb, idx)
            filter_row.addWidget(rb)
        filter_row.addStretch()
        self._street_group.idClicked.connect(self._on_filter_changed)
        detail_lay.addLayout(filter_row)

        detail_cols = ["Street", "Action", "Result", "Count", "Avg Result", "Total Result"]
        self._table = QTableWidget(0, len(detail_cols))
        self._table.setHorizontalHeaderLabels(detail_cols)
        self._table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(False)
        detail_lay.addWidget(self._table)
        layout.addWidget(detail_box, 1)

    def update_data(self, patterns_data: list, freq_data: list = None,
                    bwct_data: list = None, cbet_data: list = None,
                    barrel_data: list = None, call_cont_data: list = None,
                    opp_fold_data: list = None):
        self._data = patterns_data
        self._freq_data = freq_data or []
        self._bwct_data = bwct_data or []
        self._cbet_data = cbet_data or []
        self._barrel_data = barrel_data or []
        self._call_cont_data = call_cont_data or []
        self._opp_fold_data = opp_fold_data or []
        self._display_freq()
        self._display_opp_fold()
        self._display(patterns_data)

    def _display_freq(self):
        from PySide6.QtGui import QColor, QFont
        self._freq_table.setUpdatesEnabled(False)
        self._freq_table.setRowCount(0)
        if not self._freq_data:
            self._freq_table.setUpdatesEnabled(True)
            return

        # Build lookup: {street: {action: (count, pct)}}
        freq_map: dict = {}
        for row in self._freq_data:
            s = row['street']
            a = row['action_type']
            freq_map.setdefault(s, {})[a] = (int(row['action_count'] or 0), float(row['pct'] or 0))

        # Percentage lookups {street: pct}. A pct is NULL when no hands qualified
        # (e.g. a narrow filter); leaving it out shows that street as "—".
        def pct_map(rows, key):
            return {row['street']: float(row[key]) for row in rows if row.get(key) is not None}

        bwct_map: dict = pct_map(self._bwct_data, 'bet_pct')
        cbet_map: dict = pct_map(self._cbet_data, 'cbet_pct')
        # Barrel: turn = flop→turn, river = turn→river
        barrel_map: dict = pct_map(self._barrel_data, 'barrel_pct')
        call_cont_map: dict = pct_map(self._call_cont_data, 'call_pct')

        bold = QFont()
        bold.setBold(True)
        act_bg = {
            'bet':   QColor('#d0e8f8'),
            'check': QColor('#eeeeee'),
            'call':  QColor('#d0ecd0'),
            'raise': QColor('#fde8cc'),
            'fold':  QColor('#fad8d8'),
        }
        act_fg = {
            'bet':   QColor('#1a5276'),
            'check': QColor('#444444'),
            'call':  QColor('#1e6b1e'),
            'raise': QColor('#b34700'),
            'fold':  QColor('#b71c1c'),
        }
        bwct_col     = 1 + len(self._ACTIONS)     # index of the BWCT% column
        cbet_col     = bwct_col + 1               # index of the C-Bet% column
        barrel_col   = cbet_col + 1               # index of the Barrel% column
        call_cont_col = barrel_col + 1            # index of the Call% (prev call) column

        for street in self._STREETS:
            if street not in freq_map:
                continue
            r = self._freq_table.rowCount()
            self._freq_table.insertRow(r)

            lbl = QTableWidgetItem(street.title())
            lbl.setFont(bold)
            lbl.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setForeground(QColor('#222222'))
            lbl.setBackground(QColor('#e8e8e8'))
            self._freq_table.setItem(r, 0, lbl)

            street_data = freq_map[street]
            for col_idx, action in enumerate(self._ACTIONS, start=1):
                count, pct = street_data.get(action, (0, 0.0))
                cell_text = f"{pct:.1f}%  ({count:,})" if count else "—"
                item = QTableWidgetItem(cell_text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if count:
                    item.setBackground(act_bg.get(action, QColor('#f5f5f5')))
                    item.setForeground(act_fg.get(action, QColor('#333333')))
                else:
                    item.setBackground(QColor('#f5f5f5'))
                    item.setForeground(QColor('#bbbbbb'))
                self._freq_table.setItem(r, col_idx, item)

            # BWCT% column — only for postflop streets
            if street in bwct_map:
                bwct_pct = bwct_map[street]
                bwct_item = QTableWidgetItem(f"{bwct_pct:.1f}%")
                bwct_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                bwct_item.setBackground(QColor('#e8d8f0'))
                bwct_item.setForeground(QColor('#6a0dad'))
            else:
                bwct_item = QTableWidgetItem("—")
                bwct_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                bwct_item.setBackground(QColor('#f5f5f5'))
                bwct_item.setForeground(QColor('#bbbbbb'))
            self._freq_table.setItem(r, bwct_col, bwct_item)

            # C-Bet% column — only for postflop streets
            if street in cbet_map:
                cbet_item = QTableWidgetItem(f"{cbet_map[street]:.1f}%")
                cbet_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cbet_item.setBackground(QColor('#fef0d0'))
                cbet_item.setForeground(QColor('#7a4800'))
            else:
                cbet_item = QTableWidgetItem("—")
                cbet_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cbet_item.setBackground(QColor('#f5f5f5'))
                cbet_item.setForeground(QColor('#bbbbbb'))
            self._freq_table.setItem(r, cbet_col, cbet_item)

            # Barrel% column — turn (flop→turn) and river (turn→river) only
            if street in barrel_map:
                barrel_item = QTableWidgetItem(f"{barrel_map[street]:.1f}%")
                barrel_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                barrel_item.setBackground(QColor('#d0f0f0'))
                barrel_item.setForeground(QColor('#006060'))
            else:
                barrel_item = QTableWidgetItem("—")
                barrel_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                barrel_item.setBackground(QColor('#f5f5f5'))
                barrel_item.setForeground(QColor('#bbbbbb'))
            self._freq_table.setItem(r, barrel_col, barrel_item)

            # Call% (prev call) column — turn and river only
            if street in call_cont_map:
                cc_item = QTableWidgetItem(f"{call_cont_map[street]:.1f}%")
                cc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cc_item.setBackground(QColor('#ddeeff'))
                cc_item.setForeground(QColor('#003880'))
            else:
                cc_item = QTableWidgetItem("—")
                cc_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cc_item.setBackground(QColor('#f5f5f5'))
                cc_item.setForeground(QColor('#bbbbbb'))
            self._freq_table.setItem(r, call_cont_col, cc_item)

        self._freq_table.setUpdatesEnabled(True)
        self._freq_table.resizeRowsToContents()
        # Set sensible column widths once after populate (avoids per-resize recalc)
        hdr = self._freq_table.horizontalHeader()
        hdr.resizeSection(0, 70)   # Street
        for c in range(1, len(self._ACTIONS) + 1):
            hdr.resizeSection(c, 100)  # action columns
        for c in range(len(self._ACTIONS) + 1, self._freq_table.columnCount() - 1):
            hdr.resizeSection(c, 110)  # derived stat columns

    def _display_opp_fold(self):
        from PySide6.QtGui import QColor
        t = self._opp_fold_table
        t.setUpdatesEnabled(False)
        t.setRowCount(0)

        street_colors = {
            'preflop': ('#e8d5f5', '#5a1a8a'),
            'flop':    ('#d5e8f5', '#1a4a8a'),
            'turn':    ('#d5f5e8', '#1a6a3a'),
            'river':   ('#f5e8d5', '#8a4a1a'),
        }

        fold_map = {row['street']: row for row in (self._opp_fold_data or [])}

        for street in ('preflop', 'flop', 'turn', 'river'):
            r = t.rowCount()
            t.insertRow(r)
            bg, fg = street_colors[street]

            street_item = QTableWidgetItem(street.title())
            street_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            street_item.setBackground(QColor(bg))
            street_item.setForeground(QColor(fg))
            t.setItem(r, 0, street_item)

            if street in fold_map:
                row = fold_map[street]
                bets = row.get('bets', 0) or 0
                folds = row.get('folds', 0) or 0
                fold_pct = float(row.get('fold_pct', 0) or 0)

                # Color fold% cell: green tint for high fold%, red tint for low
                if fold_pct >= 60:
                    pct_bg, pct_fg = '#c8f0c8', '#1a6a1a'
                elif fold_pct >= 40:
                    pct_bg, pct_fg = '#e8f5e8', '#2a7a2a'
                elif fold_pct >= 20:
                    pct_bg, pct_fg = '#fff8e1', '#7a5800'
                else:
                    pct_bg, pct_fg = '#fad8d8', '#b71c1c'

                for col, val in enumerate([str(bets), str(folds), f"{fold_pct:.1f}%"]):
                    item = QTableWidgetItem(val)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if col == 2:
                        item.setBackground(QColor(pct_bg))
                        item.setForeground(QColor(pct_fg))
                    else:
                        item.setBackground(QColor(bg))
                        item.setForeground(QColor(fg))
                    t.setItem(r, col + 1, item)
            else:
                for col in range(1, 4):
                    item = QTableWidgetItem("—")
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setBackground(QColor('#f5f5f5'))
                    item.setForeground(QColor('#bbbbbb'))
                    t.setItem(r, col, item)

        t.setUpdatesEnabled(True)
        t.resizeRowsToContents()

    def _on_filter_changed(self, btn_id: int):
        if not self._data:
            return
        streets = ["All", "preflop", "flop", "turn", "river"]
        street = streets[btn_id]
        if street == "All":
            self._display(self._data)
        else:
            self._display([r for r in self._data if r['street'] == street])

    def _display(self, data: list):
        from PySide6.QtGui import QColor
        self._table.setRowCount(0)
        if not data:
            return

        for row in data:
            r = self._table.rowCount()
            self._table.insertRow(r)

            vals = [
                row['street'].title(),
                row['action_type'].replace('_', ' ').title(),
                str(row['result_category']),
                str(row['action_count']),
                f"${float(row['avg_result']):.2f}",
                f"${float(row['total_result']):.2f}",
            ]

            if row['result_category'] == 'Win':
                bg = QColor('#d4edda')
                fg = QColor('#1e6b1e')
            elif row['result_category'] == 'Loss':
                bg = QColor('#fad8d8')
                fg = QColor('#b71c1c')
            else:
                bg = QColor('#fff8e1')
                fg = QColor('#7a5800')

            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setBackground(bg)
                item.setForeground(fg)
                self._table.setItem(r, c, item)


# ---------------------------------------------------------------------------
# Import tab
# ---------------------------------------------------------------------------

class ImportTab(QWidget):
    """Import hand history files into the connected database."""

    importCompleted = Signal()

    def __init__(self, connection_string_getter, parent=None):
        super().__init__(parent)
        self._get_conn_str = connection_string_getter
        self._selected_files: List[str] = []
        self._worker: Optional[ImportWorker] = None
        self._build_ui()
        self._load_settings()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 10, 2, 6)

        source_group = QGroupBox("Source Selection")
        source_layout = QVBoxLayout(source_group)

        radio_row = QHBoxLayout()
        self._radio_group = QButtonGroup(self)
        self._radio_dir = QRadioButton("Import Directory")
        self._radio_file = QRadioButton("Import Single File")
        self._radio_multi = QRadioButton("Import Multiple Files")
        self._radio_dir.setChecked(True)
        for i, rb in enumerate((self._radio_dir, self._radio_file, self._radio_multi)):
            self._radio_group.addButton(rb, i)
            radio_row.addWidget(rb)
        radio_row.addStretch()
        source_layout.addLayout(radio_row)

        path_row = QHBoxLayout()
        self._path_label = QLabel("Directory:")
        self._path_edit = QLineEdit()
        self._browse_btn = QPushButton("Browse")
        self._browse_btn.clicked.connect(self._browse_path)
        path_row.addWidget(self._path_label)
        path_row.addWidget(self._path_edit, 1)
        path_row.addWidget(self._browse_btn)
        source_layout.addLayout(path_row)

        self._files_list = QListWidget()
        self._files_list.setMaximumHeight(120)
        self._files_list.setVisible(False)
        source_layout.addWidget(self._files_list)

        files_btn_row = QHBoxLayout()
        self._clear_files_btn = QPushButton("Clear All")
        self._clear_files_btn.clicked.connect(self._clear_selected_files)
        self._remove_file_btn = QPushButton("Remove Selected")
        self._remove_file_btn.clicked.connect(self._remove_selected_file)
        for b in (self._clear_files_btn, self._remove_file_btn):
            b.setVisible(False)
            files_btn_row.addWidget(b)
        files_btn_row.addStretch()
        source_layout.addLayout(files_btn_row)

        self._radio_group.idClicked.connect(self._on_selection_type_change)
        layout.addWidget(source_group)

        btn_row = QHBoxLayout()
        self._import_btn = QPushButton("Start Import")
        self._import_btn.clicked.connect(self._start_import)
        btn_row.addWidget(self._import_btn)
        self._progress_label = QLabel("Ready")
        btn_row.addWidget(self._progress_label, 1)
        layout.addLayout(btn_row)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(False)
        layout.addWidget(self._progress_bar)

        layout.addWidget(QLabel("Log:"))
        self._log_text = QPlainTextEdit()
        self._log_text.setReadOnly(True)
        layout.addWidget(self._log_text, 1)

    # --- Settings ---

    def _load_settings(self):
        settings = QSettings("PokerAnalyzer", "HoldemDatabase")
        self._path_edit.setText(settings.value("import_dir", ""))

    def _save_settings(self):
        if self._radio_group.checkedId() == 0:
            settings = QSettings("PokerAnalyzer", "HoldemDatabase")
            settings.setValue("import_dir", self._path_edit.text().strip())

    def _last_folder(self) -> str:
        """Folder the Browse dialogs open in: the last one picked from (any import mode)."""
        settings = QSettings("PokerAnalyzer", "HoldemDatabase")
        folder = settings.value("import_last_folder", "") or settings.value("import_dir", "")
        return folder if folder and os.path.isdir(folder) else ""

    def _remember_folder(self, path: str):
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        if folder:
            QSettings("PokerAnalyzer", "HoldemDatabase").setValue("import_last_folder", folder)

    # --- Source selection ---

    def _on_selection_type_change(self, button_id: int):
        is_multi = button_id == 2
        self._path_label.setVisible(not is_multi)
        self._path_edit.setVisible(not is_multi)
        for w in (self._files_list, self._clear_files_btn, self._remove_file_btn):
            w.setVisible(is_multi)
        if button_id == 0:
            self._path_label.setText("Directory:")
        elif button_id == 1:
            self._path_label.setText("File:")

    def _browse_path(self):
        btn_id = self._radio_group.checkedId()
        typed = self._path_edit.text().strip() if btn_id != 2 else ""
        start = typed if typed and os.path.exists(typed) else self._last_folder()
        if btn_id == 0:
            path = QFileDialog.getExistingDirectory(self, "Select Directory", start)
            if path:
                self._path_edit.setText(path)
                self._remember_folder(path)
                self._save_settings()
        elif btn_id == 1:
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Poker Hand History File", start,
                "Text files (*.txt);;All files (*.*)")
            if path:
                self._path_edit.setText(path)
                self._remember_folder(path)
        else:
            files, _ = QFileDialog.getOpenFileNames(
                self, "Select Multiple Poker Hand History Files", start,
                "Text files (*.txt);;All files (*.*)")
            if files:
                self._remember_folder(files[0])
            for f in files:
                if f not in self._selected_files:
                    self._selected_files.append(f)
            self._update_files_display()

    def _update_files_display(self):
        self._files_list.clear()
        for fp in self._selected_files:
            self._files_list.addItem(os.path.basename(fp))

    def _clear_selected_files(self):
        self._selected_files.clear()
        self._update_files_display()

    def _remove_selected_file(self):
        row = self._files_list.currentRow()
        if row >= 0:
            del self._selected_files[row]
            self._update_files_display()

    # --- Import ---

    def _validate_inputs(self) -> bool:
        if not self._get_conn_str():
            QMessageBox.warning(self, "Not Connected",
                                "Please connect to the database on the Connection tab first.")
            return False

        btn_id = self._radio_group.checkedId()
        if btn_id == 2:
            if not self._selected_files:
                QMessageBox.critical(self, "Error", "Please select one or more poker files.")
                return False
            for fp in self._selected_files:
                if not os.path.exists(fp):
                    QMessageBox.critical(self, "Error", f"File does not exist: {os.path.basename(fp)}")
                    return False
        else:
            path = self._path_edit.text().strip()
            kind = "file" if btn_id == 1 else "directory"
            if not path:
                QMessageBox.critical(self, "Error", f"Please select a {kind} containing poker data.")
                return False
            if not os.path.exists(path):
                QMessageBox.critical(self, "Error", f"Selected {kind} does not exist.")
                return False
        return True

    def _start_import(self):
        if self._worker and self._worker.isRunning():
            return
        if not self._validate_inputs():
            return

        self._save_settings()
        if self._radio_group.checkedId() == 2:
            self._remember_folder(self._selected_files[0])
        else:
            self._remember_folder(self._path_edit.text().strip())
        self._import_btn.setEnabled(False)
        self._progress_bar.setVisible(True)
        self._progress_label.setText("Starting import...")
        self._log_text.clear()

        sel_type = {0: "directory", 1: "file", 2: "multiple_files"}[self._radio_group.checkedId()]
        self._worker = ImportWorker(
            connection_string=self._get_conn_str(),
            selection_type=sel_type,
            path=self._path_edit.text().strip(),
            file_list=list(self._selected_files),
        )
        self._worker.progress.connect(self._progress_label.setText)
        self._worker.log.connect(self._append_log)
        self._worker.finished_import.connect(self._on_finished)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _append_log(self, message: str):
        timestamp = datetime.now().strftime('%H:%M:%S')
        self._log_text.appendPlainText(f"{timestamp} - {message}")

    def _on_finished(self, message: str):
        self._progress_bar.setVisible(False)
        self._progress_label.setText("Complete")
        self._import_btn.setEnabled(True)
        self._append_log(message)
        self.importCompleted.emit()

    def _on_error(self, message: str):
        self._progress_bar.setVisible(False)
        self._progress_label.setText("Error")
        self._import_btn.setEnabled(True)
        self._append_log(f"ERROR: {message}")
        QMessageBox.critical(self, "Import Error", message)


# ---------------------------------------------------------------------------
# Navigation bar
# ---------------------------------------------------------------------------

class _NavBar(QWidget):
    """Dark horizontal navigation bar replacing QTabWidget header."""

    _BG = '#0a0a0a'
    _BTN_STYLE = """
        QPushButton {
            color: #aaaaaa;
            font-weight: bold;
            font-size: 13px;
            padding: 0px 20px;
            border: none;
            border-bottom: 3px solid transparent;
            background: transparent;
            height: 40px;
        }
        QPushButton:hover {
            color: #ffffff;
            background: rgba(255,255,255,18);
        }
        QPushButton:checked {
            color: #ffffff;
        }
    """

    def __init__(self, labels: list, parent=None):
        super().__init__(parent)
        self.setFixedHeight(40)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor(self._BG))
        self.setPalette(pal)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(0)

        self._buttons: List[QPushButton] = []
        for label in labels:
            btn = QPushButton(label)
            btn.setFlat(True)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(self._BTN_STYLE)
            layout.addWidget(btn)
            self._buttons.append(btn)

        layout.addStretch()

        self._status_label = QLabel("Not connected")
        self._status_label.setStyleSheet("color: #e05555; font-weight: bold; font-size: 12px; padding: 0 12px;")
        layout.addWidget(self._status_label)

        if self._buttons:
            self._buttons[0].setChecked(True)

    def set_status(self, text: str, ok: bool):
        color = "#55dd55" if ok else "#e05555"
        self._status_label.setStyleSheet(
            f"color: {color}; font-weight: bold; font-size: 12px; padding: 0 12px;")
        self._status_label.setText(text)

    def set_active(self, index: int):
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)

    def connect_stack(self, stack: QStackedWidget):
        for i, btn in enumerate(self._buttons):
            btn.clicked.connect(lambda _, idx=i: stack.setCurrentIndex(idx))
        stack.currentChanged.connect(self.set_active)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class PokerAnalyzerGUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("My Database")
        self._restore_window_geometry()

        self._connection_string = ""
        self._db: Optional[PokerDatabase] = None
        self._load_worker: Optional[DataLoadWorker] = None
        self._filter_worker: Optional[QueryWorker] = None
        self._retiring_workers: List[QueryWorker] = []   # keep GC-unsafe running workers alive
        self._progress: Optional[ProgressDialog] = None

        logging.basicConfig(level=logging.INFO,
                            format='%(asctime)s - %(levelname)s - %(message)s')
        self.logger = logging.getLogger(__name__)

        self._build_ui()
        self._load_connection_settings()
        self._auto_connect()

    def _auto_connect(self):
        """Try to connect using cached settings if a password is saved."""
        if self._password_edit.text():
            try:
                conn_str = self._build_connection_string()
                db = PokerDatabase(conn_str)
                success, _ = db.test_connection()
                if success:
                    self._connection_string = conn_str
                    self._db = db
                    self._nav_bar.set_status("Connected", True)
                    self._refresh_data()
            except Exception:
                pass  # silent fail — user can connect manually

    def _get_connection_string(self) -> str:
        return self._connection_string

    def _restore_window_geometry(self):
        """Last session's size/position, or a size that fits the screen's work area
        (a fixed 1200x850 is taller than a 1536x816 scaled laptop/4K desktop)."""
        geo = QSettings("PokerAnalyzer", "HoldemDatabase").value("window/geometry")
        if geo is not None and self.restoreGeometry(geo):
            return
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        if avail is None:
            self.resize(1200, 800)
            return
        w, h = min(1400, int(avail.width() * 0.9)), min(900, int(avail.height() * 0.9))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)

    def closeEvent(self, event):
        QSettings("PokerAnalyzer", "HoldemDatabase").setValue("window/geometry", self.saveGeometry())
        super().closeEvent(event)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(2, 0, 2, 2)
        main_layout.setSpacing(0)

        # ── Connection tab ──
        conn_tab = QWidget()
        conn_outer = QVBoxLayout(conn_tab)
        conn_outer.setContentsMargins(2, 10, 2, 6)

        conn_group = QGroupBox("Database Connection")
        conn_form = QVBoxLayout(conn_group)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Host:"))
        self._host_edit = QLineEdit("localhost")
        self._host_edit.setMaximumWidth(160)
        row1.addWidget(self._host_edit)

        row1.addWidget(QLabel("Port:"))
        self._port_edit = QLineEdit("5432")
        self._port_edit.setMaximumWidth(70)
        row1.addWidget(self._port_edit)

        row1.addWidget(QLabel("Database:"))
        self._dbname_edit = QLineEdit("postgres")
        self._dbname_edit.setMaximumWidth(160)
        row1.addWidget(self._dbname_edit)

        row1.addWidget(QLabel("User:"))
        self._user_edit = QLineEdit("postgres")
        self._user_edit.setMaximumWidth(160)
        row1.addWidget(self._user_edit)

        row1.addWidget(QLabel("Password:"))
        self._password_edit = QLineEdit()
        self._password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._password_edit.setMaximumWidth(160)
        self._password_edit.returnPressed.connect(self._connect_database)
        row1.addWidget(self._password_edit)

        self._save_password_cb = QCheckBox("Save Password")
        row1.addWidget(self._save_password_cb)

        self._conn_btn = QPushButton("Connect")
        self._conn_btn.clicked.connect(self._connect_database)
        row1.addWidget(self._conn_btn)

        self._refresh_btn = QPushButton("Refresh Data")
        self._refresh_btn.clicked.connect(self._refresh_data)
        row1.addWidget(self._refresh_btn)

        row1.addStretch()
        conn_form.addLayout(row1)

        conn_outer.addWidget(conn_group)

        # ── Scenario settings ──
        scenario_group = QGroupBox("Scenario Settings")
        scenario_form = QVBoxLayout(scenario_group)

        hero_row = QHBoxLayout()
        hero_row.addWidget(QLabel("Hero player name:"))
        self._hero_name_edit = QLineEdit("Hero")
        self._hero_name_edit.setMaximumWidth(200)
        self._hero_name_edit.setToolTip(
            "When loading a JSON scenario, this player will be treated as Hero.")
        self._hero_name_edit.textChanged.connect(self._on_hero_name_changed)
        hero_row.addWidget(self._hero_name_edit)
        hero_row.addStretch()
        scenario_form.addLayout(hero_row)

        api_row = QHBoxLayout()
        api_row.addWidget(QLabel("Claude API key:"))
        self._api_key_edit = QLineEdit()
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key_edit.setMaximumWidth(400)
        self._api_key_edit.setToolTip("Anthropic API key for AI-generated scenario notes.")
        self._api_key_edit.textChanged.connect(self._on_api_key_changed)
        api_row.addWidget(self._api_key_edit)
        self._api_key_status = QLabel()
        api_row.addWidget(self._api_key_status)
        api_row.addStretch()
        scenario_form.addLayout(api_row)

        conn_outer.addWidget(scenario_group)

        conn_outer.addStretch()

        # ── Content pages ──
        self._browser_tab = HandBrowserTab(self._get_connection_string)
        self._overview_tab = OverviewTab()
        self._hero_tab = HeroAnalysisTab()
        self._hero_summary_tab = HeroSummaryTab()
        self._opponents_tab = OpponentsTab()
        self._opponents_tab.filterRequested.connect(self._on_overview_filter_requested)
        self._hero_actions_tab = HeroActionsTab(self._get_connection_string)
        self._river_tab = RiverAnalysisTab(self._get_connection_string)
        self._patterns_tab = ActionPatternsTab()
        self._import_tab = ImportTab(self._get_connection_string)
        self._import_tab.importCompleted.connect(self._refresh_data)
        self._overview_tab.filterRequested.connect(self._on_overview_filter_requested)
        self._hero_actions_tab.actionClicked.connect(self._on_hero_action_clicked)
        self._hero_actions_tab.lineChanged.connect(self._on_hero_line_changed)

        from poker_scenario import ScenarioTab
        self._scenario_tab = ScenarioTab()

        # Overview and Hero Analysis share one nav page, as sub-tabs
        self._overview_page = QTabWidget()
        self._overview_page.setDocumentMode(True)
        self._overview_page.addTab(self._overview_tab, "Overview")
        self._overview_page.addTab(self._hero_summary_tab, "Hero Summary")
        self._overview_page.addTab(self._hero_tab, "Hero Analysis")
        self._overview_page.addTab(self._hero_actions_tab, "Hero Actions")

        # ── Nav bar + stacked widget ──
        nav_labels = ["Hand Browser", "Overview", "Opponents",
                      "River Analysis", "Action Patterns", "Scenario Builder", "Import", "Connection"]
        self._nav_bar = _NavBar(nav_labels)

        self._stack = QStackedWidget()
        self._stack.addWidget(self._browser_tab)
        self._stack.addWidget(self._overview_page)
        self._stack.addWidget(self._opponents_tab)
        self._stack.addWidget(self._river_tab)
        self._stack.addWidget(self._patterns_tab)
        self._stack.addWidget(self._scenario_tab)
        self._stack.addWidget(self._import_tab)
        self._stack.addWidget(conn_tab)

        self._nav_bar.connect_stack(self._stack)

        # Alias so scenario tab's setCurrentWidget calls still work
        self._tabs = self._stack

        # Give browser and river tabs access to scenario tab for unified hand viewing
        self._browser_tab._scenario_tab = self._scenario_tab
        self._browser_tab._parent_tabs = self._stack
        self._river_tab._scenario_tab = self._scenario_tab
        self._river_tab._parent_tabs = self._stack

        # When browser filters change, refresh the patterns tab too
        self._browser_tab._filter_frame.filtersApplied.connect(self._on_browser_filters_changed)

        main_layout.addWidget(self._nav_bar)
        main_layout.addWidget(self._stack)

        # Alias status label to nav bar's built-in label
        self._status_label = self._nav_bar._status_label

    # --- Connection settings persistence ---

    def _save_connection_settings(self):
        settings = QSettings("PokerAnalyzer", "HoldemDatabase")
        settings.setValue("host", self._host_edit.text())
        settings.setValue("port", self._port_edit.text())
        settings.setValue("dbname", self._dbname_edit.text())
        settings.setValue("user", self._user_edit.text())
        settings.setValue("save_password", self._save_password_cb.isChecked())
        if self._save_password_cb.isChecked():
            settings.setValue("password", self._password_edit.text())
        else:
            settings.remove("password")
        settings.setValue("hero_name", self._hero_name_edit.text())
        settings.setValue("claude_api_key", self._api_key_edit.text())
        settings.sync()

    def _load_connection_settings(self):
        settings = QSettings("PokerAnalyzer", "HoldemDatabase")
        # Block signals so intermediate setText calls don't trigger premature saves
        for w in (self._hero_name_edit, self._api_key_edit):
            w.blockSignals(True)
        try:
            host = settings.value("host")
            if host is not None:
                self._host_edit.setText(host)
            port = settings.value("port")
            if port is not None:
                self._port_edit.setText(port)
            dbname = settings.value("dbname")
            if dbname is not None:
                self._dbname_edit.setText(dbname)
            user = settings.value("user")
            if user is not None:
                self._user_edit.setText(user)
            save_pw = settings.value("save_password", False, type=bool)
            self._save_password_cb.setChecked(save_pw)
            if save_pw:
                password = settings.value("password", "")
                self._password_edit.setText(password)
            hero_name = settings.value("hero_name", "Hero")
            self._hero_name_edit.setText(hero_name)
            self._scenario_tab.set_hero_player_name(hero_name)
            api_key = settings.value("claude_api_key", "")
            self._api_key_edit.setText(api_key)
            self._scenario_tab.set_api_key(api_key)
            if api_key:
                self._api_key_status.setText("✓ Saved")
                self._api_key_status.setStyleSheet("color: green; font-weight: bold;")
            else:
                self._api_key_status.setText("No key set")
                self._api_key_status.setStyleSheet("color: #999;")
        finally:
            for w in (self._hero_name_edit, self._api_key_edit):
                w.blockSignals(False)

    def _on_hero_name_changed(self, name: str):
        self._scenario_tab.set_hero_player_name(name)
        self._save_connection_settings()

    def _on_api_key_changed(self, key: str):
        self._scenario_tab.set_api_key(key)
        self._save_connection_settings()
        if key.strip():
            self._api_key_status.setText("✓ Saved")
            self._api_key_status.setStyleSheet("color: green; font-weight: bold;")
        else:
            self._api_key_status.setText("No key set")
            self._api_key_status.setStyleSheet("color: #999;")

    # --- Connection & data loading ---

    def _build_connection_string(self) -> str:
        return (f"host={self._host_edit.text()} port={self._port_edit.text()} "
                f"dbname={self._dbname_edit.text()} user={self._user_edit.text()} "
                f"password={self._password_edit.text()}")

    def _connect_database(self):
        try:
            conn_str = self._build_connection_string()
            db = PokerDatabase(conn_str)
            success, message = db.test_connection()

            if success:
                self._connection_string = conn_str
                self._db = db
                self._nav_bar.set_status("Connected", True)
                self._save_connection_settings()
                self._refresh_data()
            else:
                self._nav_bar.set_status("Connection failed", False)
                QMessageBox.critical(self, "Connection Error", message)

        except Exception as e:
            self._nav_bar.set_status("Connection failed", False)
            QMessageBox.critical(self, "Error", f"Failed to connect: {e}")

    def _refresh_data(self):
        if not self._db:
            QMessageBox.warning(self, "Warning", "Please connect to database first.")
            return

        if self._load_worker and self._load_worker.isRunning():
            return

        # Show progress
        self._progress = ProgressDialog(self, "Loading Data...")
        self._progress.show()
        self._progress.raise_()
        self._progress.activateWindow()

        self._load_worker = DataLoadWorker(self._connection_string)
        self._load_worker.dataLoaded.connect(self._on_data_loaded)
        self._load_worker.error.connect(self._on_load_error)
        self._load_worker.start()

    def _close_progress(self):
        if self._progress:
            self._progress.close_dialog()
            self._progress = None

    def _on_data_loaded(self, data: dict):
        import logging
        log = logging.getLogger(__name__)

        steps = [
            ('opp_names',  lambda: self._browser_tab._filter_frame.set_opponent_names(data['opponent_names'])),
            # applying the browser filters loads every summary tab, the hand list and the river tab
            ('browser',    lambda: self._browser_tab._filter_frame.apply_filters()),
        ]
        for name, fn in steps:
            try:
                fn()
            except Exception as e:
                log.error(f"_on_data_loaded [{name}] failed: {e}", exc_info=True)
                QMessageBox.warning(self, "Load Warning", f"Error loading '{name}' data:\n{e}")
        # Keep the progress dialog up until the filtered load has filled the tabs
        if not (self._filter_worker and self._filter_worker.isRunning()):
            self._close_progress()

    def _on_overview_filter_requested(self, key: str, value: str):
        """Overview row clicked: apply that filter (keeping the others); stay on the Overview."""
        self._browser_tab._filter_frame.apply_quick_filter(key, value)

    def _on_hero_line_changed(self, line: dict):
        """Hero Actions line changed: show it in the Hand Browser filters and re-apply them."""
        ff = self._browser_tab._filter_frame
        ff.reset_action_filter()     # a leftover Action filter would contradict the line
        ff.set_hero_line(line or {})
        ff.apply_filters()

    def _on_hero_action_clicked(self, street: str, action: str, line: dict):
        """Hero Actions cell clicked: filter the browser (incl. the action line),
        then open its first hand in the Scenario Builder."""
        self._browser_tab.open_first_hand_after_load()
        ff = self._browser_tab._filter_frame
        if action in ('won_here', 'won_after_bet'):
            # Hero won on this street: keep the line up to it, then the 'won' step
            # ('won_after_bet': everyone folded to Hero's bet or raise there)
            streets = [s for s, _ in HeroActionsTab._STREETS]
            upto = streets[:streets.index(street) + 1]
            new_line = dict({s: a for s, a in (line or {}).items() if s in upto}, won=street)
            if action == 'won_after_bet':
                new_line['won_bet'] = True
            ff.reset_action_filter()
            ff.set_hero_line(new_line)
            ff.apply_filters()
            return
        if action.startswith('ended') or action == 'fold_to_raise':
            # 'Hand ended before this street' is a line step, not a Hero action
            ff.reset_action_filter()
            ff.set_hero_line(dict(line or {}, **{street: action}))
            ff.apply_filters()
            return
        ff.set_hero_line(line or {})
        ff.apply_street_action(street, action)

    def _on_browser_filters_changed(self, filters: dict):
        """Re-query all summary data using the browser's current filters."""
        conn_str = self._get_connection_string()
        if not conn_str:
            return

        _filters = dict(filters)   # snapshot; closure must not capture a mutable ref

        def run_all_filtered():
            from poker_database import PokerStatsQuery, HeroAnalysisQuery, RiverAnalysisQuery
            stats_q = PokerStatsQuery(conn_str)
            hero_q  = HeroAnalysisQuery(conn_str)
            river_q = RiverAnalysisQuery(conn_str)
            return {
                'overview_stats':     stats_q.get_overall_stats(filters=_filters),
                'street_stats':       stats_q.get_street_statistics(filters=_filters),
                'hero_summary':       hero_q.get_hero_summary(filters=_filters),
                'starting_hands':     hero_q.get_starting_hands_performance(filters=_filters),
                'position_breakdown': hero_q.get_position_breakdown(filters=_filters),
                'sessions':           hero_q.get_session_summary(filters=_filters),
                'opponent_stats':     hero_q.get_opponent_stats(filters=_filters),
                'top_opponents':      hero_q.get_top_opponents(filters=_filters),
                'last_action_stats':  hero_q.get_last_action_stats(filters=_filters),
                'action_patterns':    hero_q.get_action_patterns_by_street(filters=_filters),
                'action_frequencies': hero_q.get_action_frequencies_by_street(filters=_filters),
                'bet_when_checked':   hero_q.get_bet_when_checked_to(filters=_filters),
                'cbet_stats':         hero_q.get_cbet_stats(filters=_filters),
                'barrel_stats':       hero_q.get_barrel_stats(filters=_filters),
                'call_continuation':  hero_q.get_call_continuation_stats(filters=_filters),
                'opp_fold_to_bet':    hero_q.get_opponent_fold_to_bet(filters=_filters),
                'street_tendencies':  hero_q.get_street_tendencies(filters=_filters),
                'river_summary':      river_q.get_river_summary(filters=_filters),
                '_filters':           _filters,
                'profit_over_time':   hero_q.get_profit_over_time(filters=_filters),
            }

        # If a previous filter worker is still running, move it to the retire list
        # so it isn't GC'd mid-thread (PySide6 segfaults if a running QThread is deleted).
        if self._filter_worker and self._filter_worker.isRunning():
            old = self._filter_worker
            self._retiring_workers.append(old)
            old.finished.connect(lambda w=old: self._retiring_workers.remove(w)
                                 if w in self._retiring_workers else None)

        # Only the newest request may update the tabs: an older worker finishing
        # late would otherwise overwrite the figures with stale results.
        self._filter_gen = getattr(self, '_filter_gen', 0) + 1
        gen = self._filter_gen
        self._filter_worker = QueryWorker(run_all_filtered)
        self._filter_worker.resultReady.connect(
            lambda data, g=gen: self._on_filtered_data_loaded(data) if g == self._filter_gen else None)
        self._filter_worker.error.connect(lambda _: self._close_progress())
        self._filter_worker.start()

        self._river_tab.set_filters(_filters)

    def _on_filtered_data_loaded(self, data: dict):
        """Apply filtered query results to all summary tabs."""
        self._close_progress()
        import logging
        log = logging.getLogger(__name__)
        steps = [
            ('overview',   lambda: self._overview_tab.update_data(
                               data['overview_stats'], data['street_stats'])),
            ('top_opps',   lambda: self._opponents_tab.update_top_opponents(data['top_opponents'])),
            ('win_loss',   lambda: self._overview_tab.update_win_loss(data['position_breakdown'],
                                                                      data['last_action_stats'])),
            ('hero',       lambda: self._hero_tab.update_data(data['hero_summary'])),
            ('tendencies', lambda: self._hero_tab.update_tendencies(data['street_tendencies'])),
            ('hands',      lambda: self._hero_summary_tab.update_starting_hands(data['starting_hands'])),
            ('chart',      lambda: self._hero_tab.update_profit_chart(data['profit_over_time'])),
            ('position',   lambda: self._hero_summary_tab.update_position_data(data['position_breakdown'])),
            ('sessions',   lambda: self._hero_summary_tab.update_session_data(data['sessions'])),
            ('opponents',  lambda: self._opponents_tab.update_opponent_data(data['opponent_stats'])),
            ('hero_acts',  lambda: self._hero_actions_tab.update_data(data['action_frequencies'],
                                                                     data.get('_filters'))),
            ('patterns',   lambda: self._patterns_tab.update_data(
                               data['action_patterns'], data['action_frequencies'],
                               data.get('bet_when_checked'), data.get('cbet_stats'),
                               data.get('barrel_stats'), data.get('call_continuation'),
                               data.get('opp_fold_to_bet'))),
            ('river',      lambda: self._river_tab.update_summary(data['river_summary'])),
        ]
        for name, fn in steps:
            try:
                fn()
            except Exception as e:
                log.error(f"_on_filtered_data_loaded [{name}] failed: {e}", exc_info=True)

    def _on_load_error(self, message: str):
        self._close_progress()
        QMessageBox.critical(self, "Error", message)


def main():
    """Main function to start the analyzer."""
    logging.basicConfig(level=logging.ERROR, format='%(asctime)s - %(levelname)s - %(message)s')
    app = QApplication(sys.argv)
    app.setStyleSheet(
        "QGroupBox {"
        "  border: 1px solid #bbb;"
        "  border-radius: 4px;"
        "  margin-top: 8px;"
        "  padding-top: 8px;"
        "  font-weight: bold;"
        "  color: #333;"
        "}"
        "QGroupBox::title {"
        "  subcontrol-origin: margin;"
        "  subcontrol-position: top left;"
        "  left: 8px;"
        "  padding: 0 4px;"
        "  background-color: palette(window);"
        "  color: #333;"
        "}"
    )
    window = PokerAnalyzerGUI()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
