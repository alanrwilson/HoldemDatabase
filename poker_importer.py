#!/usr/bin/env python3
"""
Poker Hand History Importer
Parses poker hand history files and imports them into PostgreSQL database.
"""

import os
import re
import sys
import psycopg2
from datetime import datetime
from typing import List, Dict, Optional, Tuple
import logging
from dataclasses import dataclass

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGroupBox, QLabel, QPushButton, QLineEdit, QRadioButton,
    QButtonGroup, QListWidget, QProgressBar, QPlainTextEdit,
    QMessageBox, QFileDialog
)
from PySide6.QtCore import Qt, QThread, Signal


@dataclass
class HandData:
    hand_id: str
    game_timestamp: datetime
    small_blind: float
    big_blind: float
    table_name: str
    button_seat: int
    total_players: int
    max_players: int
    pot_size: float
    rake: float
    board_cards: str
    players: List[Dict]
    actions: List[Dict]


class PokerHandParser:
    def __init__(self):
        self.logger = logging.getLogger(__name__)

    def parse_file(self, file_path: str) -> List[HandData]:
        """Parse a poker hand history file and return list of HandData objects."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            hands = []
            hand_blocks = self._split_hands(content)

            for header_and_block in hand_blocks:
                if header_and_block[1].strip():  # Check if block content is not empty
                    hand_data = self._parse_hand_block(header_and_block)
                    if hand_data:
                        hands.append(hand_data)

            self.logger.info(f"Parsed {len(hands)} hands from {file_path}")
            return hands

        except Exception as e:
            self.logger.error(f"Error parsing file {file_path}: {e}")
            return []

    def _split_hands(self, content: str) -> List[Tuple[str, str]]:
        """Split content into individual hand blocks with their headers."""
        parts = re.split(r'(\*{5} Hand History For Game [^\*]+ \*{5})', content)

        hand_blocks = []
        for i in range(1, len(parts), 2):
            if i + 1 < len(parts):
                header = parts[i]
                block = parts[i + 1]
                hand_blocks.append((header, block))

        return hand_blocks

    def _parse_hand_block(self, header_and_block: Tuple[str, str]) -> Optional[HandData]:
        """Parse a single hand block into HandData object."""
        try:
            header, block = header_and_block
            lines = [line.strip() for line in block.split('\n') if line.strip()]

            # Extract hand ID from header
            hand_id_match = re.search(r'Game ([^\*]+)', header)
            if not hand_id_match:
                return None
            hand_id = hand_id_match.group(1).strip()

            # Parse game info line
            game_info = self._parse_game_info(lines[0])
            if not game_info:
                return None

            # Parse table info
            table_info = self._parse_table_info(lines[1])
            if not table_info:
                return None

            # Parse players
            players, actual_total_players = self._parse_players(lines)

            # Parse actions
            actions = self._parse_actions(lines)

            # Parse summary
            summary = self._parse_summary(lines)

            # Update player ending balances and net results from summary
            for player in players:
                player_name = player['name']
                if player_name in summary['player_balances']:
                    player['ending_stack'] = summary['player_balances'][player_name]

                    net_key = f'{player_name}_net'
                    if net_key in summary['player_balances']:
                        player['net_result'] = summary['player_balances'][net_key]

            # Parse Hero's hole cards
            for line in lines:
                if line.startswith('Dealt to Hero'):
                    cards_match = re.search(r'Dealt to Hero \[ ([^,]+), ([^\]]+) \]', line)
                    if cards_match:
                        hole_cards = f"{cards_match.group(1)},{cards_match.group(2)}"
                        for player in players:
                            if player['name'] == 'Hero':
                                player['hole_cards'] = hole_cards
                                break

            return HandData(
                hand_id=hand_id,
                game_timestamp=game_info['timestamp'],
                small_blind=game_info['small_blind'],
                big_blind=game_info['big_blind'],
                table_name=table_info['table_name'],
                button_seat=table_info['button_seat'],
                total_players=actual_total_players,
                max_players=table_info['max_players'],
                pot_size=summary.get('pot_size', 0.0),
                rake=summary.get('rake', 0.0),
                board_cards=summary.get('board_cards', ''),
                players=players,
                actions=actions
            )

        except Exception as e:
            self.logger.error(f"Error parsing hand block: {e}")
            return None

    def _parse_game_info(self, line: str) -> Optional[Dict]:
        """Parse game info line."""
        pattern = r'(\d+\.\d+)/(\d+\.\d+) Texas Holdem.*?- (.+)'
        match = re.search(pattern, line)
        if not match:
            return None

        timestamp_str = match.group(3)
        try:
            timestamp = datetime.strptime(timestamp_str, '%a %b %d %H:%M:%S %Z %Y')
        except ValueError:
            try:
                no_tz = re.sub(r' [A-Z]{2,5} ', ' ', timestamp_str)
                timestamp = datetime.strptime(no_tz, '%a %b %d %H:%M:%S %Y')
                self.logger.info(f"Parsed timestamp without timezone: {timestamp_str}")
            except ValueError:
                self.logger.warning(f"Could not parse timestamp: {timestamp_str}")
                timestamp = datetime.now()

        return {
            'small_blind': float(match.group(1)),
            'big_blind': float(match.group(2)),
            'timestamp': timestamp
        }

    def _parse_table_info(self, line: str) -> Optional[Dict]:
        """Parse table info line."""
        table_match = re.search(r'Table ([^(]+)', line)
        button_match = re.search(r'Seat (\d+) is the button', line)

        if not table_match:
            return None

        return {
            'table_name': table_match.group(1).strip(),
            'button_seat': int(button_match.group(1)) if button_match else 0,
            'total_players': 0,
            'max_players': 6
        }

    def _parse_players(self, lines: List[str]) -> Tuple[List[Dict], int]:
        """Parse player seat information."""
        players = []
        total_players = 0

        for line in lines:
            if line.startswith('Total number of players'):
                match = re.search(r'(\d+)/(\d+)', line)
                if match:
                    total_players = int(match.group(1))

            elif line.startswith('Seat '):
                match = re.search(r'Seat (\d+): ([^(]+) \(\$?([0-9.]+)\)', line)
                if match:
                    players.append({
                        'seat': int(match.group(1)),
                        'name': match.group(2).strip(),
                        'starting_stack': float(match.group(3)),
                        'ending_stack': 0.0,
                        'net_result': 0.0,
                        'hole_cards': '',
                        'final_hand': '',
                        'participated': True,
                        'folded': False
                    })

        return players, total_players

    def _parse_actions(self, lines: List[str]) -> List[Dict]:
        """Parse all actions in the hand."""
        actions = []
        action_sequence = 0
        current_street = 'preflop'

        for line in lines:
            if '** Dealing down cards **' in line:
                current_street = 'preflop'
            elif '** Dealing Flop **' in line:
                current_street = 'flop'
            elif '** Dealing Turn **' in line:
                current_street = 'turn'
            elif '** Dealing River **' in line:
                current_street = 'river'
            elif 'posts small blind' in line:
                match = re.search(r'(\w+) posts small blind \(([0-9.]+)\)', line)
                if match:
                    actions.append({
                        'sequence': action_sequence,
                        'player': match.group(1),
                        'action': 'post_sb',
                        'amount': float(match.group(2)),
                        'total_bet': float(match.group(2)),
                        'street': current_street
                    })
                    action_sequence += 1
            elif 'posts big blind' in line:
                match = re.search(r'(\w+) posts big blind \(([0-9.]+)\)', line)
                if match:
                    actions.append({
                        'sequence': action_sequence,
                        'player': match.group(1),
                        'action': 'post_bb',
                        'amount': float(match.group(2)),
                        'total_bet': float(match.group(2)),
                        'street': current_street
                    })
                    action_sequence += 1
            elif ' folds' in line:
                player = line.split(' folds')[0].strip()
                actions.append({
                    'sequence': action_sequence,
                    'player': player,
                    'action': 'fold',
                    'amount': 0.0,
                    'total_bet': 0.0,
                    'street': current_street
                })
                action_sequence += 1
            elif ' calls' in line:
                match = re.search(r'(\w+) calls \(([0-9.]+)\)', line)
                if match:
                    actions.append({
                        'sequence': action_sequence,
                        'player': match.group(1),
                        'action': 'call',
                        'amount': float(match.group(2)),
                        'total_bet': float(match.group(2)),
                        'street': current_street
                    })
                    action_sequence += 1
            elif ' raises' in line:
                match = re.search(r'(\w+) raises ([0-9.]+) to ([0-9.]+)', line)
                if match:
                    actions.append({
                        'sequence': action_sequence,
                        'player': match.group(1),
                        'action': 'raise',
                        'amount': float(match.group(2)),
                        'total_bet': float(match.group(3)),
                        'street': current_street
                    })
                    action_sequence += 1
            elif ' bets' in line:
                match = re.search(r'(\w+) bets \(([0-9.]+)\)', line)
                if match:
                    actions.append({
                        'sequence': action_sequence,
                        'player': match.group(1),
                        'action': 'bet',
                        'amount': float(match.group(2)),
                        'total_bet': float(match.group(2)),
                        'street': current_street
                    })
                    action_sequence += 1
            elif ' checks' in line:
                player = line.split(' checks')[0].strip()
                actions.append({
                    'sequence': action_sequence,
                    'player': player,
                    'action': 'check',
                    'amount': 0.0,
                    'total_bet': 0.0,
                    'street': current_street
                })
                action_sequence += 1

        return actions

    def _parse_summary(self, lines: List[str]) -> Dict:
        """Parse summary section for pot, rake, board cards, and player ending balances."""
        summary = {'pot_size': 0.0, 'rake': 0.0, 'board_cards': '', 'player_balances': {}}

        for line in lines:
            if line.startswith('Main Pot:'):
                pot_match = re.search(r'Main Pot: \$([0-9.]+)', line)
                rake_match = re.search(r'Rake: \$([0-9.]+)', line)
                if pot_match:
                    summary['pot_size'] = float(pot_match.group(1))
                if rake_match:
                    summary['rake'] = float(rake_match.group(1))

            elif line.startswith('Board:'):
                board_match = re.search(r'Board: \[ ([^\]]+) \]', line)
                if board_match:
                    cards = board_match.group(1).replace(' ', '').split(',')
                    summary['board_cards'] = ','.join(cards)

            elif ' balance $' in line:
                balance_match = re.search(r'(\w+) balance \$([0-9.]+)', line)
                if balance_match:
                    player_name = balance_match.group(1)
                    ending_balance = float(balance_match.group(2))
                    summary['player_balances'][player_name] = ending_balance

                    net_match = re.search(r'net ([+-]\$[0-9.]+)', line)
                    if net_match:
                        net_str = net_match.group(1).replace('$', '')
                        summary['player_balances'][f'{player_name}_net'] = float(net_str)
                    elif 'lost $' in line:
                        lost_match = re.search(r'lost \$([0-9.]+)', line)
                        if lost_match:
                            summary['player_balances'][f'{player_name}_net'] = -float(lost_match.group(1))
                    elif "didn't bet" in line:
                        summary['player_balances'][f'{player_name}_net'] = 0.0

        return summary


# Matches PokerStars-style headers: "PokerStars Hand #", "PokerStars Zoom Hand #",
# and the identical Betfair layout ("Betfair Zoom Hand #")
_PS_HEADER_RE = re.compile(r'(?:PokerStars|Betfair) (?:Zoom )?Hand #\d+')


class PokerStarsParser:
    """Parser for PokerStars hand history format (regular and Zoom tables, plus Betfair Zoom)."""

    def __init__(self):
        self.logger = logging.getLogger(__name__)

    def parse_file(self, file_path: str) -> List[HandData]:
        """Parse a PokerStars hand history file and return list of HandData objects."""
        try:
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                content = f.read()

            hands = []
            for block in self._split_hands(content):
                hand = self._parse_hand(block)
                if hand:
                    hands.append(hand)

            self.logger.info(f"Parsed {len(hands)} hands from {file_path}")
            return hands

        except Exception as e:
            self.logger.error(f"Error parsing file {file_path}: {e}")
            return []

    def _split_hands(self, content: str) -> List[str]:
        """Split content into individual hand text blocks."""
        parts = re.split(r'(?=^(?:PokerStars|Betfair) (?:Zoom )?Hand #\d+:)', content, flags=re.MULTILINE)
        return [p.strip() for p in parts if p.strip() and _PS_HEADER_RE.search(p)]

    def _parse_hand(self, text: str) -> Optional[HandData]:
        """Parse a single PokerStars hand block into HandData."""
        try:
            lines = [l.rstrip() for l in text.split('\n')]

            # 1. Parse header
            header = self._parse_header(lines[0])
            if not header:
                return None

            # 2. Parse table info
            table_info = self._parse_table_line(lines[1] if len(lines) > 1 else '')
            if not table_info:
                return None

            # 3. Find hero name (player dealt cards to)
            hero_name = None
            for line in lines:
                m = re.match(r'Dealt to (.+?) \[', line.strip())
                if m:
                    hero_name = m.group(1)
                    break

            # 4. Parse seat lines into players
            players = self._parse_seats(lines, hero_name)

            # 5. Find summary boundary
            summary_start = None
            for i, line in enumerate(lines):
                if line.strip() == '*** SUMMARY ***':
                    summary_start = i
                    break

            action_lines = lines[:summary_start] if summary_start else lines
            summary_lines = lines[summary_start:] if summary_start else []

            # 6. Parse actions and track money flow
            actions, money_in, money_out, folded_players = self._parse_actions(
                action_lines, hero_name, header['small_blind'], header['big_blind']
            )

            # 7. Parse showdown for hole cards and final hands
            self._parse_showdown_cards(action_lines, players, hero_name)

            # 8. Parse summary for pot, rake, board
            pot_size, rake, board_cards = self._parse_summary(summary_lines)

            # 9. Parse shown/mucked cards from summary seat lines
            self._parse_summary_cards(summary_lines, players)

            # 10. Compute net results and clean up player dicts
            for p in players:
                orig = p.pop('_orig_name', p['name'])
                invested = money_in.get(orig, 0.0)
                collected = money_out.get(orig, 0.0)
                p['net_result'] = round(collected - invested, 2)
                p['ending_stack'] = round(p['starting_stack'] + p['net_result'], 2)
                if orig in folded_players:
                    p['folded'] = True

            active_count = sum(1 for p in players if p['participated'])

            return HandData(
                hand_id=header['hand_id'],
                game_timestamp=header['timestamp'],
                small_blind=header['small_blind'],
                big_blind=header['big_blind'],
                table_name=table_info['table_name'],
                button_seat=table_info['button_seat'],
                total_players=active_count,
                max_players=table_info['max_players'],
                pot_size=pot_size,
                rake=rake,
                board_cards=board_cards,
                players=players,
                actions=actions
            )

        except Exception as e:
            self.logger.error(f"Error parsing PokerStars hand: {e}")
            return None

    def _parse_header(self, line: str) -> Optional[Dict]:
        """Parse header: PokerStars|Betfair [Zoom] Hand #ID: Hold'em No Limit ($SB/$BB[ USD]) - YYYY/MM/DD HH:MM:SS UTC"""
        m = re.match(
            r"(?:PokerStars|Betfair) (?:Zoom )?Hand #(\d+):\s+Hold'em No Limit"
            r" \(\$([0-9.]+)/\$([0-9.]+)(?: USD)?\)"
            # hours 0-9 are written with one digit ("2026/11/11 0:04:24 UTC")
            r"\s*-\s*(\d{4}/\d{1,2}/\d{1,2} \d{1,2}:\d{2}:\d{2}) UTC",
            line.strip()
        )
        if not m:
            return None

        return {
            'hand_id': m.group(1),
            'small_blind': float(m.group(2)),
            'big_blind': float(m.group(3)),
            'timestamp': datetime.strptime(m.group(4), '%Y/%m/%d %H:%M:%S')
        }

    def _parse_table_line(self, line: str) -> Optional[Dict]:
        """Parse: Table 'Name' N-max Seat #S is the button"""
        m = re.match(r"Table '([^']+)' (\d+)-max Seat #(\d+) is the button", line.strip())
        if not m:
            return None
        return {
            'table_name': m.group(1),
            'max_players': int(m.group(2)),
            'button_seat': int(m.group(3))
        }

    def _parse_seats(self, lines: List[str], hero_name: Optional[str]) -> List[Dict]:
        """Parse seat lines into player dicts. Renames hero to 'Hero'."""
        players = []
        for line in lines:
            line = line.strip()
            m = re.match(r'Seat (\d+): (.+?) \(\$([0-9.]+) in chips\)', line)
            if m:
                seat = int(m.group(1))
                name = m.group(2)
                stack = float(m.group(3))
                sitting_out = 'is sitting out' in line

                display_name = 'Hero' if (hero_name and name == hero_name) else name

                players.append({
                    'seat': seat,
                    'name': display_name,
                    '_orig_name': name,
                    'starting_stack': stack,
                    'ending_stack': 0.0,
                    'net_result': 0.0,
                    'hole_cards': '',
                    'final_hand': '',
                    'participated': not sitting_out and stack > 0,
                    'folded': False
                })
        return players

    def _parse_actions(self, lines: List[str], hero_name: Optional[str],
                       sb_amount: float, bb_amount: float
                       ) -> Tuple[List[Dict], Dict, Dict, set]:
        """Parse action lines. Returns (actions, money_in, money_out, folded_players).

        money_in/money_out are keyed by original player name.
        """
        actions = []
        money_in: Dict[str, float] = {}
        money_out: Dict[str, float] = {}
        folded_players: set = set()
        street_investment: Dict[str, float] = {}

        action_seq = 0
        current_street = 'preflop'

        def _display(name: str) -> str:
            return 'Hero' if (hero_name and name == hero_name) else name

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # Street markers
            if line == '*** HOLE CARDS ***':
                current_street = 'preflop'
                continue
            if line.startswith('*** FLOP ***'):
                current_street = 'flop'
                street_investment = {}
                continue
            if line.startswith('*** TURN ***'):
                current_street = 'turn'
                street_investment = {}
                continue
            if line.startswith('*** RIVER ***'):
                current_street = 'river'
                street_investment = {}
                continue
            if line.startswith('*** SHOW DOWN ***'):
                continue
            if line.startswith('*** SUMMARY ***'):
                break

            # Non-action informational lines
            if line.startswith('Dealt to '):
                continue
            if line.startswith('Uncalled bet'):
                m = re.match(r'Uncalled bet \(\$([0-9.]+)\) returned to (.+)', line)
                if m:
                    amount = float(m.group(1))
                    player = m.group(2).strip()
                    money_out[player] = money_out.get(player, 0.0) + amount
                continue
            if 'collected $' in line and 'from pot' in line:
                m = re.match(r'(.+?) collected \$([0-9.]+) from pot', line)
                if m:
                    player = m.group(1).strip()
                    amount = float(m.group(2))
                    money_out[player] = money_out.get(player, 0.0) + amount
                continue
            if 'cashed out the hand' in line:
                m = re.match(r'(.+?) cashed out the hand for \$([0-9.]+)', line)
                if m:
                    player = m.group(1).strip()
                    amount = float(m.group(2))
                    money_out[player] = money_out.get(player, 0.0) + amount
                continue
            if 'joins the table' in line or 'leaves the table' in line:
                continue
            if line.startswith('Seat ') or line.startswith('Table ') or _PS_HEADER_RE.match(line):
                continue

            # Player: action lines
            colon_idx = line.find(': ')
            if colon_idx == -1:
                continue

            player = line[:colon_idx]
            action_text = line[colon_idx + 2:].strip()

            # Skip non-action player lines
            if action_text in ('sits out', 'is sitting out', "doesn't show hand", 'mucks hand'):
                continue
            if action_text.startswith('shows ['):
                continue

            display = _display(player)

            # Combined blind (re-entry)
            if 'posts small & big blinds' in action_text:
                m = re.search(r'\$([0-9.]+)', action_text)
                if m:
                    amount = float(m.group(1))
                    money_in[player] = money_in.get(player, 0.0) + amount
                    street_investment[player] = street_investment.get(player, 0.0) + amount
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'post_bb', 'amount': amount,
                        'total_bet': street_investment[player], 'street': current_street
                    })
                    action_seq += 1
                continue

            # Small blind
            if 'posts small blind' in action_text:
                m = re.search(r'\$([0-9.]+)', action_text)
                if m:
                    amount = float(m.group(1))
                    money_in[player] = money_in.get(player, 0.0) + amount
                    street_investment[player] = street_investment.get(player, 0.0) + amount
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'post_sb', 'amount': amount,
                        'total_bet': street_investment[player], 'street': current_street
                    })
                    action_seq += 1
                continue

            # Big blind
            if 'posts big blind' in action_text:
                m = re.search(r'\$([0-9.]+)', action_text)
                if m:
                    amount = float(m.group(1))
                    money_in[player] = money_in.get(player, 0.0) + amount
                    street_investment[player] = street_investment.get(player, 0.0) + amount
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'post_bb', 'amount': amount,
                        'total_bet': street_investment[player], 'street': current_street
                    })
                    action_seq += 1
                continue

            # Folds
            if action_text.startswith('folds'):
                folded_players.add(player)
                actions.append({
                    'sequence': action_seq, 'player': display,
                    'action': 'fold', 'amount': 0.0,
                    'total_bet': 0.0, 'street': current_street
                })
                action_seq += 1
                continue

            # Checks
            if action_text.startswith('checks'):
                actions.append({
                    'sequence': action_seq, 'player': display,
                    'action': 'check', 'amount': 0.0,
                    'total_bet': 0.0, 'street': current_street
                })
                action_seq += 1
                continue

            # Calls
            if action_text.startswith('calls'):
                m = re.search(r'calls \$([0-9.]+)', action_text)
                if m:
                    amount = float(m.group(1))
                    money_in[player] = money_in.get(player, 0.0) + amount
                    street_investment[player] = street_investment.get(player, 0.0) + amount
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'call', 'amount': amount,
                        'total_bet': street_investment[player], 'street': current_street
                    })
                    action_seq += 1
                continue

            # Bets
            if action_text.startswith('bets'):
                m = re.search(r'bets \$([0-9.]+)', action_text)
                if m:
                    amount = float(m.group(1))
                    money_in[player] = money_in.get(player, 0.0) + amount
                    street_investment[player] = street_investment.get(player, 0.0) + amount
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'bet', 'amount': amount,
                        'total_bet': street_investment[player], 'street': current_street
                    })
                    action_seq += 1
                continue

            # Raises
            if action_text.startswith('raises'):
                m = re.search(r'raises \$([0-9.]+) to \$([0-9.]+)', action_text)
                if m:
                    raise_by = float(m.group(1))
                    total_bet = float(m.group(2))
                    prev_invested = street_investment.get(player, 0.0)
                    new_money = total_bet - prev_invested
                    money_in[player] = money_in.get(player, 0.0) + new_money
                    street_investment[player] = total_bet
                    actions.append({
                        'sequence': action_seq, 'player': display,
                        'action': 'raise', 'amount': raise_by,
                        'total_bet': total_bet, 'street': current_street
                    })
                    action_seq += 1
                continue

        return actions, money_in, money_out, folded_players

    def _parse_showdown_cards(self, lines: List[str], players: List[Dict],
                              hero_name: Optional[str]) -> None:
        """Parse hole cards from 'Dealt to' and 'shows' lines. Modifies players in place."""
        orig_to_player = {p.get('_orig_name', p['name']): p for p in players}

        for line in lines:
            line = line.strip()

            # Hero's dealt cards: "Dealt to SavileRow [Td Ac]"
            if line.startswith('Dealt to ') and hero_name:
                m = re.match(r'Dealt to .+? \[(.+?)\]', line)
                if m:
                    cards = m.group(1).split()
                    hole_cards = ','.join(cards)
                    for p in players:
                        if p['name'] == 'Hero':
                            p['hole_cards'] = hole_cards
                            break

            # Showdown shows: "PlayerName: shows [Th 8d] (two pair, Jacks and Tens)"
            colon_shows = line.find(': shows [')
            if colon_shows != -1:
                player = line[:colon_shows]
                cards_m = re.search(r'shows \[(.+?)\]', line)
                hand_m = re.search(r'\((.+)\)', line)
                if cards_m and player in orig_to_player:
                    cards = cards_m.group(1).split()
                    orig_to_player[player]['hole_cards'] = ','.join(cards)
                if hand_m and player in orig_to_player:
                    orig_to_player[player]['final_hand'] = hand_m.group(1)

    def _parse_summary(self, summary_lines: List[str]) -> Tuple[float, float, str]:
        """Parse summary for pot size, rake, and board cards."""
        pot_size = 0.0
        rake = 0.0
        board_cards = ''

        for line in summary_lines:
            line = line.strip()

            m = re.match(r'Total pot \$([0-9.]+) \| Rake \$([0-9.]+)', line)
            if m:
                pot_size = float(m.group(1))
                rake = float(m.group(2))
                continue

            m = re.match(r'Board \[(.+?)\]', line)
            if m:
                cards = m.group(1).split()
                board_cards = ','.join(cards)
                continue

        return pot_size, rake, board_cards

    def _parse_summary_cards(self, summary_lines: List[str], players: List[Dict]) -> None:
        """Parse mucked/shown cards and hand descriptions from summary seat lines."""
        seat_to_player = {p['seat']: p for p in players}

        for line in summary_lines:
            line = line.strip()
            seat_m = re.match(r'Seat (\d+): ', line)
            if not seat_m:
                continue

            seat = int(seat_m.group(1))
            if seat not in seat_to_player:
                continue
            p = seat_to_player[seat]

            # Mucked cards: "mucked [Kc 7d]"
            mucked_m = re.search(r'mucked \[(.+?)\]', line)
            if mucked_m:
                cards = mucked_m.group(1).split()
                p['hole_cards'] = ','.join(cards)

            # Showed and won with hand description
            won_m = re.search(r'showed .+? and won .+? with (.+?)(?:\s*\(pot not awarded|$)', line)
            if won_m and not p['final_hand']:
                p['final_hand'] = won_m.group(1).strip()

            # Showed and lost with hand description
            lost_m = re.search(r'showed .+? and lost with (.+)', line)
            if lost_m and not p['final_hand']:
                p['final_hand'] = lost_m.group(1).strip()


def detect_format(file_path: str) -> str:
    """Detect hand history format by reading first bytes of file."""
    try:
        with open(file_path, 'r', encoding='utf-8-sig') as f:
            first_chunk = f.read(300)
        if _PS_HEADER_RE.search(first_chunk):
            return 'pokerstars'
    except Exception:
        pass
    return 'original'


class DatabaseImporter:
    def __init__(self, connection_string: str):
        self.connection_string = connection_string
        self.logger = logging.getLogger(__name__)

    def import_hands(self, hands: List[HandData]) -> tuple:
        """Import list of hands into the database. Returns (success, new_hands, skipped_hands)."""
        try:
            new_hands = 0
            skipped_hands = 0

            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    for hand in hands:
                        if self._insert_hand(cur, hand):
                            new_hands += 1
                        else:
                            skipped_hands += 1
                    conn.commit()

            self.logger.info(f"Import complete: {new_hands} new hands, {skipped_hands} duplicates skipped")
            return True, new_hands, skipped_hands

        except Exception as e:
            self.logger.error(f"Database import error: {e}")
            return False, 0, 0

    def _insert_hand(self, cursor, hand: HandData) -> bool:
        """Insert a single hand and its related data."""
        cursor.execute("SELECT 1 FROM hands WHERE hand_id = %s", (hand.hand_id,))
        if cursor.fetchone():
            return False

        cursor.execute("""
            INSERT INTO hands (hand_id, game_timestamp, small_blind, big_blind,
                             table_name, button_seat, total_players, max_players,
                             pot_size, rake, board_cards)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            hand.hand_id, hand.game_timestamp, hand.small_blind, hand.big_blind,
            hand.table_name, hand.button_seat, hand.total_players, hand.max_players,
            hand.pot_size, hand.rake, hand.board_cards
        ))

        for player in hand.players:
            cursor.execute("""
                INSERT INTO hand_players (hand_id, seat_number, player_name,
                                        starting_stack, ending_stack, net_result,
                                        hole_cards, final_hand, participated, folded)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                hand.hand_id, player['seat'], player['name'],
                player['starting_stack'], player['ending_stack'], player['net_result'],
                player['hole_cards'], player['final_hand'],
                player['participated'], player['folded']
            ))

        for action in hand.actions:
            cursor.execute("""
                INSERT INTO hand_actions (hand_id, action_sequence, player_name,
                                        action_type, amount, total_bet, street)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                hand.hand_id, action['sequence'], action['player'],
                action['action'], action['amount'], action['total_bet'], action['street']
            ))

        return True


class ImportWorker(QThread):
    """Background worker for file parsing and database import."""

    progress = Signal(str)
    log = Signal(str)
    finished_import = Signal(str)
    error = Signal(str)

    def __init__(self, connection_string: str, selection_type: str,
                 path: str = "", file_list: list = None):
        super().__init__()
        self.connection_string = connection_string
        self.selection_type = selection_type
        self.path = path
        self.file_list = file_list or []

    def run(self):
        try:
            original_parser = PokerHandParser()
            ps_parser = PokerStarsParser()
            importer = DatabaseImporter(self.connection_string)

            total_new_hands = 0
            total_skipped_hands = 0
            processed_files = 0

            # Build list of files to process
            files_to_process = []
            if self.selection_type == "file":
                files_to_process = [self.path]
            elif self.selection_type == "multiple_files":
                files_to_process = list(self.file_list)
            else:  # directory
                try:
                    files_to_process = [
                        os.path.join(self.path, f)
                        for f in os.listdir(self.path)
                        if f.endswith('.txt')
                    ]
                except OSError as e:
                    self.error.emit(f"Cannot read directory: {e}")
                    return

                if not files_to_process:
                    self.error.emit(f"No .txt files found in directory: {self.path}")
                    return

            for file_path in files_to_process:
                filename = os.path.basename(file_path)
                self.progress.emit(f"Processing {filename}...")

                fmt = detect_format(file_path)
                parser_obj = ps_parser if fmt == 'pokerstars' else original_parser
                hands = parser_obj.parse_file(file_path)
                if hands:
                    success, new_hands, skipped_hands = importer.import_hands(hands)
                    if success:
                        total_new_hands += new_hands
                        total_skipped_hands += skipped_hands
                        processed_files += 1
                        if skipped_hands > 0:
                            self.log.emit(f"{filename}: {new_hands} new, {skipped_hands} duplicates skipped")
                        else:
                            self.log.emit(f"Imported {new_hands} hands from {filename}")
                    else:
                        self.log.emit(f"FAILED to import hands from {filename}")
                else:
                    self.log.emit(f"No hands found in {filename}")

            # Build summary message
            if total_skipped_hands > 0:
                msg = f"Import complete! Processed {processed_files} file(s), {total_new_hands} new hands, {total_skipped_hands} duplicates skipped."
            else:
                msg = f"Import complete! Processed {processed_files} file(s), {total_new_hands} total hands."

            self.finished_import.emit(msg)

        except Exception as e:
            self.error.emit(f"Import failed: {str(e)}")


class PokerImporterGUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Poker Hand History Importer")
        self.resize(850, 750)
        self.selected_files: list = []
        self._worker: Optional[ImportWorker] = None
        self._build_ui()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(10, 10, 10, 10)

        # --- Source Selection ---
        source_group = QGroupBox("Source Selection")
        source_layout = QVBoxLayout()
        source_group.setLayout(source_layout)

        # Radio buttons
        radio_layout = QHBoxLayout()
        self._radio_group = QButtonGroup(self)
        self._radio_dir = QRadioButton("Import Directory")
        self._radio_file = QRadioButton("Import Single File")
        self._radio_multi = QRadioButton("Import Multiple Files")
        self._radio_dir.setChecked(True)

        self._radio_group.addButton(self._radio_dir, 0)
        self._radio_group.addButton(self._radio_file, 1)
        self._radio_group.addButton(self._radio_multi, 2)
        radio_layout.addWidget(self._radio_dir)
        radio_layout.addWidget(self._radio_file)
        radio_layout.addWidget(self._radio_multi)
        radio_layout.addStretch()
        source_layout.addLayout(radio_layout)

        # Single path row
        path_row = QHBoxLayout()
        self._path_label = QLabel("Directory:")
        self._path_edit = QLineEdit()
        self._browse_btn = QPushButton("Browse")
        self._browse_btn.clicked.connect(self._browse_path)
        path_row.addWidget(self._path_label)
        path_row.addWidget(self._path_edit, 1)
        path_row.addWidget(self._browse_btn)
        source_layout.addLayout(path_row)

        # Multiple files widgets (initially hidden)
        self._files_label = QLabel("Selected Files:")
        self._files_label.setVisible(False)
        source_layout.addWidget(self._files_label)

        self._files_list = QListWidget()
        self._files_list.setMaximumHeight(100)
        self._files_list.setVisible(False)
        source_layout.addWidget(self._files_list)

        files_btn_row = QHBoxLayout()
        self._clear_files_btn = QPushButton("Clear All")
        self._clear_files_btn.clicked.connect(self._clear_selected_files)
        self._clear_files_btn.setVisible(False)
        self._remove_file_btn = QPushButton("Remove Selected")
        self._remove_file_btn.clicked.connect(self._remove_selected_file)
        self._remove_file_btn.setVisible(False)
        files_btn_row.addWidget(self._clear_files_btn)
        files_btn_row.addWidget(self._remove_file_btn)
        files_btn_row.addStretch()
        source_layout.addLayout(files_btn_row)

        self._radio_group.idClicked.connect(self._on_selection_type_change)

        main_layout.addWidget(source_group)

        # --- Database Connection ---
        db_group = QGroupBox("Database Connection")
        db_grid = QVBoxLayout()
        db_group.setLayout(db_grid)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Host:"))
        self._host_edit = QLineEdit("localhost")
        self._host_edit.setMaximumWidth(150)
        row1.addWidget(self._host_edit)
        row1.addWidget(QLabel("Port:"))
        self._port_edit = QLineEdit("5432")
        self._port_edit.setMaximumWidth(80)
        row1.addWidget(self._port_edit)
        row1.addStretch()
        db_grid.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Database:"))
        self._dbname_edit = QLineEdit("postgres")
        self._dbname_edit.setMaximumWidth(150)
        row2.addWidget(self._dbname_edit)
        row2.addWidget(QLabel("User:"))
        self._user_edit = QLineEdit("postgres")
        self._user_edit.setMaximumWidth(150)
        row2.addWidget(self._user_edit)
        row2.addStretch()
        db_grid.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("Password:"))
        self._password_edit = QLineEdit()
        self._password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._password_edit.setMaximumWidth(150)
        row3.addWidget(self._password_edit)
        row3.addStretch()
        db_grid.addLayout(row3)

        main_layout.addWidget(db_group)

        # --- Control Buttons ---
        btn_row = QHBoxLayout()
        self._import_btn = QPushButton("Start Import")
        self._import_btn.clicked.connect(self._start_import)
        btn_row.addWidget(self._import_btn)

        test_btn = QPushButton("Test Connection")
        test_btn.clicked.connect(self._test_connection)
        btn_row.addWidget(test_btn)
        btn_row.addStretch()
        main_layout.addLayout(btn_row)

        # --- Progress ---
        progress_row = QHBoxLayout()
        progress_row.addWidget(QLabel("Progress:"))
        self._progress_label = QLabel("Ready")
        progress_row.addWidget(self._progress_label, 1)
        main_layout.addLayout(progress_row)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(False)
        main_layout.addWidget(self._progress_bar)

        # --- Log ---
        main_layout.addWidget(QLabel("Log:"))
        self._log_text = QPlainTextEdit()
        self._log_text.setReadOnly(True)
        main_layout.addWidget(self._log_text, 1)

    # --- Slot helpers ---

    def _on_selection_type_change(self, button_id: int):
        is_multi = button_id == 2
        is_single = button_id != 2

        self._path_label.setVisible(is_single)
        self._path_edit.setVisible(is_single)
        self._browse_btn.setVisible(True)

        self._files_label.setVisible(is_multi)
        self._files_list.setVisible(is_multi)
        self._clear_files_btn.setVisible(is_multi)
        self._remove_file_btn.setVisible(is_multi)

        if button_id == 0:
            self._path_label.setText("Directory:")
        elif button_id == 1:
            self._path_label.setText("File:")

    def _browse_path(self):
        btn_id = self._radio_group.checkedId()
        if btn_id == 0:  # directory
            path = QFileDialog.getExistingDirectory(self, "Select Directory")
            if path:
                self._path_edit.setText(path)
        elif btn_id == 1:  # single file
            path, _ = QFileDialog.getOpenFileName(
                self, "Select Poker Hand History File",
                "", "Text files (*.txt);;All files (*.*)")
            if path:
                self._path_edit.setText(path)
        elif btn_id == 2:  # multiple files
            files, _ = QFileDialog.getOpenFileNames(
                self, "Select Multiple Poker Hand History Files",
                "", "Text files (*.txt);;All files (*.*)")
            if files:
                for f in files:
                    if f not in self.selected_files:
                        self.selected_files.append(f)
                self._update_files_display()

    def _update_files_display(self):
        self._files_list.clear()
        for fp in self.selected_files:
            self._files_list.addItem(os.path.basename(fp))

    def _clear_selected_files(self):
        self.selected_files.clear()
        self._update_files_display()

    def _remove_selected_file(self):
        row = self._files_list.currentRow()
        if row >= 0:
            del self.selected_files[row]
            self._update_files_display()

    def _get_connection_string(self) -> str:
        return (f"host={self._host_edit.text()} port={self._port_edit.text()} "
                f"dbname={self._dbname_edit.text()} user={self._user_edit.text()} "
                f"password={self._password_edit.text()}")

    def _test_connection(self):
        try:
            conn_string = self._get_connection_string()
            with psycopg2.connect(conn_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT version();")
                    version = cur.fetchone()[0]
            QMessageBox.information(self, "Success",
                                    f"Connection successful!\n\nPostgreSQL version:\n{version}")
        except Exception as e:
            QMessageBox.critical(self, "Connection Error",
                                 f"Failed to connect to database:\n\n{str(e)}")

    def _validate_inputs(self) -> bool:
        btn_id = self._radio_group.checkedId()

        if btn_id == 2:  # multiple files
            if not self.selected_files:
                QMessageBox.critical(self, "Error", "Please select one or more poker files.")
                return False
            for fp in self.selected_files:
                if not os.path.exists(fp):
                    QMessageBox.critical(self, "Error", f"File does not exist: {os.path.basename(fp)}")
                    return False
                if not fp.endswith('.txt'):
                    QMessageBox.critical(self, "Error", f"Please select only .txt files: {os.path.basename(fp)}")
                    return False
        else:
            path = self._path_edit.text().strip()
            if not path:
                kind = "file" if btn_id == 1 else "directory"
                QMessageBox.critical(self, "Error", f"Please select a {kind} containing poker data.")
                return False
            if not os.path.exists(path):
                kind = "file" if btn_id == 1 else "directory"
                QMessageBox.critical(self, "Error", f"Selected {kind} does not exist.")
                return False
            if btn_id == 1 and not path.endswith('.txt'):
                QMessageBox.critical(self, "Error", "Please select a .txt file.")
                return False

        required = [
            (self._dbname_edit.text().strip(), "Database name"),
            (self._user_edit.text().strip(), "Database user"),
        ]
        for value, name in required:
            if not value:
                QMessageBox.critical(self, "Error", f"{name} is required.")
                return False

        return True

    def _start_import(self):
        if not self._validate_inputs():
            return

        self._import_btn.setEnabled(False)
        self._progress_bar.setVisible(True)
        self._progress_label.setText("Starting import...")
        self._log_text.clear()

        btn_id = self._radio_group.checkedId()
        sel_type = {0: "directory", 1: "file", 2: "multiple_files"}[btn_id]

        self._worker = ImportWorker(
            connection_string=self._get_connection_string(),
            selection_type=sel_type,
            path=self._path_edit.text().strip(),
            file_list=list(self.selected_files),
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.log.connect(self._on_log)
        self._worker.finished_import.connect(self._on_finished)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_progress(self, message: str):
        self._progress_label.setText(message)

    def _on_log(self, message: str):
        timestamp = datetime.now().strftime('%H:%M:%S')
        self._log_text.appendPlainText(f"{timestamp} - {message}")

    def _on_finished(self, message: str):
        self._progress_bar.setVisible(False)
        self._progress_label.setText("Complete")
        self._import_btn.setEnabled(True)
        timestamp = datetime.now().strftime('%H:%M:%S')
        self._log_text.appendPlainText(f"{timestamp} - {message}")
        QMessageBox.information(self, "Success", message)

    def _on_error(self, message: str):
        self._progress_bar.setVisible(False)
        self._progress_label.setText("Error")
        self._import_btn.setEnabled(True)
        timestamp = datetime.now().strftime('%H:%M:%S')
        self._log_text.appendPlainText(f"{timestamp} - ERROR: {message}")
        QMessageBox.critical(self, "Error", message)


def main():
    """Main function to start the GUI."""
    app = QApplication(sys.argv)
    window = PokerImporterGUI()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
