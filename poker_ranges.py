#!/usr/bin/env python3
"""
Poker hand range estimation engine.

Provides theoretical preflop ranges by position, range narrowing based on
observed actions, and a hybrid engine that blends theory with empirical
showdown data.  No GUI or database imports — pure logic.
"""

from collections import defaultdict
from itertools import combinations
from typing import Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RANKS = ['A', 'K', 'Q', 'J', 'T', '9', '8', '7', '6', '5', '4', '3', '2']
SUITS = ['h', 'd', 'c', 's']

RANK_ORDER = {r: i for i, r in enumerate(RANKS)}  # A=0 … 2=12

# 13×13 canonical hand grid.
# Diagonal = pairs, above diagonal = suited, below = offsuit.
HAND_GRID: List[List[str]] = []
for i, r1 in enumerate(RANKS):
    row: List[str] = []
    for j, r2 in enumerate(RANKS):
        if i == j:
            row.append(f"{r1}{r2}")        # pair
        elif i < j:
            row.append(f"{r1}{r2}s")       # suited (higher rank first)
        else:
            row.append(f"{r2}{r1}o")       # offsuit (higher rank first)
    HAND_GRID.append(row)

# Flat set of all 169 canonical names for quick lookup
ALL_CANONICAL: Set[str] = {HAND_GRID[i][j] for i in range(13) for j in range(13)}

_all_cards = [f"{r}{s}" for r in RANKS for s in SUITS]

# ---------------------------------------------------------------------------
# Preflop hand strength ranking (Chen formula) — strongest first
# ---------------------------------------------------------------------------

_RANK_VAL  = {'A':10,'K':8,'Q':7,'J':6,'T':5,'9':4.5,'8':4,'7':3.5,
               '6':3,'5':2.5,'4':2,'3':1.5,'2':1}
_RANK_INT  = {r: (14 - i) for i, r in enumerate(RANKS)}   # A=14 … 2=2


def _chen_score(hand: str) -> float:
    """Return Chen formula score for a canonical hand string."""
    if len(hand) == 2:                           # pair (e.g. 'AA')
        return max(5.0, _RANK_VAL[hand[0]] * 2)
    r1, r2, suited = hand[0], hand[1], hand[2] == 's'
    score = _RANK_VAL[r1]
    if suited:
        score += 2
    gap = _RANK_INT[r1] - _RANK_INT[r2] - 1    # 0=connector, 1=one-gap …
    if gap == 0:
        score += 1
    elif gap == 2:
        score -= 1
    elif gap == 3:
        score -= 2
    elif gap >= 4:
        score -= 4
    if gap <= 1 and _RANK_INT[r1] <= 11:        # J or lower: bonus point
        score += 1
    return score


# All 169 hand types ordered from strongest (index 0) to weakest
PREFLOP_HAND_RANK: List[str] = sorted(
    ALL_CANONICAL,
    key=lambda h: (-_chen_score(h), len(h) == 3 and h[2] == 'o', h)
)


def _rank_of(card: str) -> str:
    return card[:-1]


def _suit_of(card: str) -> str:
    return card[-1]


def cards_to_canonical(card1: str, card2: str) -> str:
    """Convert two specific cards (e.g. 'Ah', 'Kh') to canonical name ('AKs')."""
    r1, s1 = _rank_of(card1), _suit_of(card1)
    r2, s2 = _rank_of(card2), _suit_of(card2)
    # Order by rank (higher first)
    if RANK_ORDER.get(r1, 99) > RANK_ORDER.get(r2, 99):
        r1, s1, r2, s2 = r2, s2, r1, s1
    if r1 == r2:
        return f"{r1}{r2}"
    elif s1 == s2:
        return f"{r1}{r2}s"
    else:
        return f"{r1}{r2}o"


# Build every specific 2-card combo for each canonical hand
# Total: 1326 combos across 169 categories
HAND_COMBOS: Dict[str, List[Tuple[str, str]]] = {}
for c1, c2 in combinations(_all_cards, 2):
    canon = cards_to_canonical(c1, c2)
    HAND_COMBOS.setdefault(canon, []).append((c1, c2))


def get_available_combos(hand_name: str, dead_cards: Set[str]) -> List[Tuple[str, str]]:
    """Return combos for *hand_name* that don't use any dead card."""
    return [
        (c1, c2) for c1, c2 in HAND_COMBOS.get(hand_name, [])
        if c1 not in dead_cards and c2 not in dead_cards
    ]


# Reverse lookup: canonical hand name → (row, col) in HAND_GRID
HAND_GRID_INDEX: Dict[str, Tuple[int, int]] = {
    HAND_GRID[i][j]: (i, j) for i in range(13) for j in range(13)
}


def range_to_str(weights_2d: List[List[float]]) -> str:
    """Convert a 13×13 weight grid to compact range string notation.

    Returns a comma-separated string like 'AA-TT,AKs-AJs,AKo'.
    Only cells with weight > 0 are included.
    """
    def _runs(indices: List[int]) -> List[Tuple[int, int]]:
        if not indices:
            return []
        runs: List[Tuple[int, int]] = []
        s = e = indices[0]
        for idx in indices[1:]:
            if idx == e + 1:
                e = idx
            else:
                runs.append((s, e))
                s = e = idx
        runs.append((s, e))
        return runs

    parts: List[str] = []

    # Pairs (diagonal: i == j)
    pair_idxs = [i for i in range(13) if weights_2d[i][i] > 0]
    for s, e in _runs(pair_idxs):
        if s == e:
            parts.append(RANKS[s] * 2)
        else:
            parts.append(f"{RANKS[s]*2}-{RANKS[e]*2}")

    # Suited hands (i < j), grouped by high-rank row i
    for i in range(13):
        j_idxs = [j for j in range(i + 1, 13) if weights_2d[i][j] > 0]
        for s, e in _runs(j_idxs):
            if s == e:
                parts.append(f"{RANKS[i]}{RANKS[s]}s")
            else:
                parts.append(f"{RANKS[i]}{RANKS[s]}s-{RANKS[i]}{RANKS[e]}s")

    # Offsuit hands (i > j), grouped by high-rank col j
    for j in range(13):
        i_idxs = [i for i in range(j + 1, 13) if weights_2d[i][j] > 0]
        for s, e in _runs(i_idxs):
            if s == e:
                parts.append(f"{RANKS[j]}{RANKS[s]}o")
            else:
                parts.append(f"{RANKS[j]}{RANKS[s]}o-{RANKS[j]}{RANKS[e]}o")

    return ','.join(parts)


def _apply_single_token(weights: List[List[float]], hand: str, weight: float = 1.0):
    pos = HAND_GRID_INDEX.get(hand)
    if pos:
        weights[pos[0]][pos[1]] = weight


def _apply_range_token(weights: List[List[float]], left: str, right: str, weight: float = 1.0):
    """Apply a range token like 'AKs-A2s', 'AA-22', or 'AKo-A2o'."""
    if not right:
        _apply_single_token(weights, left, weight)
        return

    # Pair range e.g. "AA-22"
    if len(left) == 2 and left[0] == left[1] and len(right) == 2 and right[0] == right[1]:
        i1, i2 = RANK_ORDER.get(left[0], -1), RANK_ORDER.get(right[0], -1)
        if i1 >= 0 and i2 >= 0:
            for i in range(min(i1, i2), max(i1, i2) + 1):
                weights[i][i] = weight
        return

    # Suited or offsuit range e.g. "AKs-A2s" or "AKo-A2o"
    if len(left) == 3 and len(right) == 3 and left[2] == right[2]:
        suit_char = left[2]
        if left[0] != right[0]:
            return  # different high ranks not supported
        high_i = RANK_ORDER.get(left[0], -1)
        k1 = RANK_ORDER.get(left[1], -1)
        k2 = RANK_ORDER.get(right[1], -1)
        if high_i < 0 or k1 < 0 or k2 < 0:
            return
        for k in range(min(k1, k2), max(k1, k2) + 1):
            if suit_char == 's' and high_i < k:
                weights[high_i][k] = weight
            elif suit_char == 'o' and k > high_i:
                weights[k][high_i] = weight


def str_to_weights(range_str: str) -> List[List[float]]:
    """Parse a range string (e.g. 'AA-TT,AKs,AKo-AJo') into a 13×13 weight grid."""
    weights: List[List[float]] = [[0.0] * 13 for _ in range(13)]
    for token in range_str.replace(' ', '').split(','):
        token = token.strip().strip('-')
        if not token:
            continue
        if '-' in token:
            parts = token.split('-', 1)
            _apply_range_token(weights, parts[0], parts[1])
        else:
            _apply_single_token(weights, token)
    return weights


# ---------------------------------------------------------------------------
# Theoretical pre-flop ranges by position (6-max)
# ---------------------------------------------------------------------------

class TheoreticalRanges:
    """Hard-coded opening / calling / 3-betting ranges per position."""

    # Position labels used internally
    POSITIONS = ('UTG', 'MP', 'CO', 'BTN', 'SB', 'BB')

    # Opening ranges — dict of canonical hand -> weight (0.0–1.0).
    # Approximate GTO-ish 6-max ranges.  Weights < 1.0 mean mixed.
    _OPEN_RANGES: Dict[str, Dict[str, float]] = {
        'UTG': {  # ~15 %
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A5s': 0.5, 'A4s': 0.5,
            'KQs': 1, 'KJs': 0.5, 'QJs': 0.5, 'JTs': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 0.5, 'KQo': 0.5,
        },
        'MP': {  # ~20 %
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 1, '77': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 0.5, 'A5s': 1, 'A4s': 0.5,
            'KQs': 1, 'KJs': 1, 'KTs': 0.5, 'QJs': 1, 'QTs': 0.5, 'JTs': 1, 'T9s': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 1, 'KQo': 1, 'KJo': 0.5,
        },
        'CO': {  # ~28 %
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 1,
            '77': 1, '66': 0.5, '55': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 1, 'A8s': 0.5,
            'A7s': 0.5, 'A6s': 0.5, 'A5s': 1, 'A4s': 1, 'A3s': 0.5, 'A2s': 0.5,
            'KQs': 1, 'KJs': 1, 'KTs': 1, 'K9s': 0.5,
            'QJs': 1, 'QTs': 1, 'Q9s': 0.5,
            'JTs': 1, 'J9s': 0.5, 'T9s': 1, 'T8s': 0.5, '98s': 0.5, '87s': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 1, 'ATo': 0.5,
            'KQo': 1, 'KJo': 1, 'KTo': 0.5, 'QJo': 1, 'QTo': 0.5, 'JTo': 0.5,
        },
        'BTN': {  # ~45 %
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 1,
            '77': 1, '66': 1, '55': 1, '44': 1, '33': 0.5, '22': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 1, 'A8s': 1,
            'A7s': 1, 'A6s': 1, 'A5s': 1, 'A4s': 1, 'A3s': 1, 'A2s': 1,
            'KQs': 1, 'KJs': 1, 'KTs': 1, 'K9s': 1, 'K8s': 0.5, 'K7s': 0.5,
            'K6s': 0.5, 'K5s': 0.5,
            'QJs': 1, 'QTs': 1, 'Q9s': 1, 'Q8s': 0.5,
            'JTs': 1, 'J9s': 1, 'J8s': 0.5,
            'T9s': 1, 'T8s': 1, 'T7s': 0.5,
            '98s': 1, '97s': 0.5, '87s': 1, '86s': 0.5,
            '76s': 1, '75s': 0.5, '65s': 1, '54s': 1, '43s': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 1, 'ATo': 1, 'A9o': 0.5, 'A8o': 0.5,
            'A7o': 0.5, 'A6o': 0.5, 'A5o': 0.5,
            'KQo': 1, 'KJo': 1, 'KTo': 1, 'K9o': 0.5,
            'QJo': 1, 'QTo': 1, 'Q9o': 0.5,
            'JTo': 1, 'J9o': 0.5, 'T9o': 0.5, '98o': 0.5,
        },
        'SB': {  # ~40 % (open or complete)
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 1,
            '77': 1, '66': 1, '55': 1, '44': 0.5, '33': 0.5, '22': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 1, 'A8s': 1,
            'A7s': 1, 'A6s': 1, 'A5s': 1, 'A4s': 1, 'A3s': 1, 'A2s': 1,
            'KQs': 1, 'KJs': 1, 'KTs': 1, 'K9s': 1, 'K8s': 0.5, 'K7s': 0.5,
            'QJs': 1, 'QTs': 1, 'Q9s': 0.5, 'Q8s': 0.5,
            'JTs': 1, 'J9s': 1, 'J8s': 0.5,
            'T9s': 1, 'T8s': 0.5, '98s': 1, '97s': 0.5,
            '87s': 1, '76s': 1, '65s': 1, '54s': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 1, 'ATo': 1, 'A9o': 0.5, 'A8o': 0.5,
            'KQo': 1, 'KJo': 1, 'KTo': 0.5,
            'QJo': 1, 'QTo': 0.5, 'JTo': 0.5,
        },
        'BB': {  # defending vs open — very wide (~60 %)
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 1, '88': 1,
            '77': 1, '66': 1, '55': 1, '44': 1, '33': 1, '22': 1,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 1, 'A8s': 1,
            'A7s': 1, 'A6s': 1, 'A5s': 1, 'A4s': 1, 'A3s': 1, 'A2s': 1,
            'KQs': 1, 'KJs': 1, 'KTs': 1, 'K9s': 1, 'K8s': 1, 'K7s': 1,
            'K6s': 0.5, 'K5s': 0.5, 'K4s': 0.5,
            'QJs': 1, 'QTs': 1, 'Q9s': 1, 'Q8s': 1, 'Q7s': 0.5,
            'JTs': 1, 'J9s': 1, 'J8s': 1, 'J7s': 0.5,
            'T9s': 1, 'T8s': 1, 'T7s': 0.5,
            '98s': 1, '97s': 1, '96s': 0.5,
            '87s': 1, '86s': 0.5, '76s': 1, '75s': 0.5,
            '65s': 1, '64s': 0.5, '54s': 1, '53s': 0.5, '43s': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 1, 'ATo': 1, 'A9o': 1, 'A8o': 0.5,
            'A7o': 0.5, 'A6o': 0.5, 'A5o': 0.5, 'A4o': 0.5,
            'KQo': 1, 'KJo': 1, 'KTo': 1, 'K9o': 0.5, 'K8o': 0.5,
            'QJo': 1, 'QTo': 1, 'Q9o': 0.5,
            'JTo': 1, 'J9o': 0.5, 'T9o': 1, 'T8o': 0.5,
            '98o': 0.5, '87o': 0.5, '76o': 0.5,
        },
    }

    # 3-bet ranges (tighter subset)
    _3BET_RANGES: Dict[str, Dict[str, float]] = {
        'UTG': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'AKs': 1, 'AKo': 1,
        },
        'MP': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 0.5, 'AKs': 1, 'AKo': 1, 'AQs': 0.5,
        },
        'CO': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 0.5,
            'AKs': 1, 'AQs': 1, 'AKo': 1, 'AQo': 0.5,
            'A5s': 0.5, 'A4s': 0.5,
        },
        'BTN': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 0.5, 'AKo': 1, 'AQo': 1,
            'A5s': 1, 'A4s': 0.5,
            'KQs': 0.5, '76s': 0.5, '65s': 0.5,
        },
        'SB': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 1, '99': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 1, 'ATs': 0.5,
            'AKo': 1, 'AQo': 1, 'AJo': 0.5,
            'A5s': 1, 'A4s': 0.5, 'KQs': 1, 'KJs': 0.5,
        },
        'BB': {
            'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'TT': 0.5,
            'AKs': 1, 'AQs': 1, 'AJs': 0.5,
            'AKo': 1, 'AQo': 0.5, 'A5s': 0.5,
        },
    }

    # Calling ranges — computed after class body (see below)
    _CALL_RANGES: Dict[str, Dict[str, float]] = {}

    @staticmethod
    def get_position(seat: int, button_seat: int,
                     occupied_seats: List[int]) -> str:
        """Determine position label from seat number, button, and active seats.

        Positions are assigned clockwise from the button:
        BTN, SB, BB, then UTG, MP, CO etc. depending on player count.
        """
        if not occupied_seats or seat not in occupied_seats:
            return 'UTG'

        n = len(occupied_seats)
        sorted_seats = sorted(occupied_seats)

        # Rotate so button is first
        btn_idx = sorted_seats.index(button_seat) if button_seat in sorted_seats else 0
        rotated = sorted_seats[btn_idx:] + sorted_seats[:btn_idx]

        seat_idx = rotated.index(seat) if seat in rotated else 0

        if n <= 3:
            return ['BTN', 'SB', 'BB'][seat_idx] if seat_idx < 3 else 'BB'
        elif n == 4:
            return ['BTN', 'SB', 'BB', 'UTG'][seat_idx] if seat_idx < 4 else 'UTG'
        elif n == 5:
            return ['BTN', 'SB', 'BB', 'UTG', 'CO'][seat_idx] if seat_idx < 5 else 'UTG'
        else:  # 6+
            positions_6 = ['BTN', 'SB', 'BB', 'UTG', 'MP', 'CO']
            if seat_idx < len(positions_6):
                return positions_6[seat_idx]
            return 'MP'

    @classmethod
    def get_preflop_range(cls, position: str, action_type: str = 'open',
                          facing_action: str = 'none') -> Dict[str, float]:
        """Return canonical-hand -> weight dict for a given position / action.

        action_type: 'open', 'call', '3bet'
        facing_action: 'none', 'open', '3bet' (what villain is responding to)
        """
        pos = position.upper()
        if pos not in cls.POSITIONS:
            pos = 'UTG'

        if action_type == '3bet' or action_type == 'raise':
            return dict(cls._3BET_RANGES.get(pos, {}))
        elif action_type == 'call':
            return dict(cls._CALL_RANGES.get(pos, {}))
        else:
            return dict(cls._OPEN_RANGES.get(pos, {}))


# Build call ranges now that the class body is fully defined
TheoreticalRanges._CALL_RANGES = {
    pos: {
        h: w for h, w in TheoreticalRanges._OPEN_RANGES[pos].items()
        if h not in TheoreticalRanges._3BET_RANGES.get(pos, {})
    }
    for pos in TheoreticalRanges.POSITIONS
}

# Ranges against re-raises, the same for every position. They are intersected with what the player
# already has (an open range when an opener faces a 3-bet), so they only need the shape.
TheoreticalRanges._4BET_RANGE = {
    'AA': 1, 'KK': 1, 'QQ': 0.5, 'AKs': 1, 'AKo': 0.75, 'A5s': 0.5, 'A4s': 0.25,
}
TheoreticalRanges._CALL_3BET_RANGE = {
    'AA': 0.25, 'KK': 0.5, 'QQ': 0.75, 'JJ': 1, 'TT': 1, '99': 1, '88': 1, '77': 0.75,
    '66': 0.5, '55': 0.5, '44': 0.25,
    'AKs': 0.5, 'AQs': 1, 'AJs': 1, 'ATs': 1, 'A9s': 0.5, 'A5s': 0.5, 'A4s': 0.5,
    'KQs': 1, 'KJs': 1, 'KTs': 0.75, 'QJs': 1, 'QTs': 0.75, 'JTs': 1, 'T9s': 1,
    '98s': 1, '87s': 1, '76s': 1, '65s': 0.75, '54s': 0.5,
    'AKo': 0.25, 'AQo': 0.75, 'AJo': 0.25, 'KQo': 0.5,
}
TheoreticalRanges._CALL_4BET_RANGE = {
    'AA': 0.25, 'KK': 0.5, 'QQ': 1, 'JJ': 0.75, 'TT': 0.25, 'AKs': 1, 'AKo': 0.75, 'AQs': 0.5,
}

PREFLOP_FACING = ('none', 'open', '3bet', '4bet')


def preflop_facing(actions, index: int) -> str:
    """What the action at `index` responds to preflop: 'none', 'open', '3bet' or '4bet' (4-bet or more).

    Counts the raises before it; blinds and limps are not raises. Works with action dicts or objects
    that have action_type and street.
    """
    raises = 0
    for a in actions[:index]:
        get = a.get if isinstance(a, dict) else (lambda k, d=None, a=a: getattr(a, k, d))
        if (get('street') or 'preflop').lower() != 'preflop':
            break
        if (get('action_type') or '').lower() in ('raise', '3bet', 'bet'):
            raises += 1
    return PREFLOP_FACING[min(raises, 3)]


# ---------------------------------------------------------------------------
# Board-texture helpers
# ---------------------------------------------------------------------------

def evaluate_board_texture(board_cards: List[str]) -> Dict:
    """Analyze board cards for flush / straight / pairing potential.

    board_cards: list of card strings like ['8h', 'Jd', 'Kd'].
    """
    if not board_cards:
        return {'flush_draw': False, 'monotone': False, 'paired': False,
                'connected': False, 'high_card_rank': None}

    suits = [_suit_of(c) for c in board_cards]
    ranks = [RANK_ORDER[_rank_of(c)] for c in board_cards]

    suit_counts = {}
    for s in suits:
        suit_counts[s] = suit_counts.get(s, 0) + 1
    max_suit = max(suit_counts.values())

    # Paired board
    rank_counts = {}
    for r in ranks:
        rank_counts[r] = rank_counts.get(r, 0) + 1
    paired = any(v >= 2 for v in rank_counts.values())

    # Connected: any two cards within 1 gap of each other
    sorted_ranks = sorted(set(ranks))
    connected = False
    for i in range(len(sorted_ranks) - 1):
        if sorted_ranks[i + 1] - sorted_ranks[i] <= 2:
            connected = True
            break

    high_rank = RANKS[min(ranks)] if ranks else None

    return {
        'flush_draw': max_suit >= 2,
        'monotone': max_suit >= 3,
        'paired': paired,
        'connected': connected,
        'high_card_rank': high_rank,
        'suit_counts': suit_counts,
    }


def hand_connects_with_board(hand_cards: Tuple[str, str],
                             board_cards: List[str]) -> Dict[str, bool]:
    """Check how a specific 2-card hand interacts with the board.

    Returns dict with flags: pair, two_pair, set, flush_draw, straight_draw.
    """
    h_ranks = [RANK_ORDER[_rank_of(c)] for c in hand_cards]
    h_suits = [_suit_of(c) for c in hand_cards]
    b_ranks = [RANK_ORDER[_rank_of(c)] for c in board_cards]
    b_suits = [_suit_of(c) for c in board_cards]

    result = {
        'pair': False, 'overpair': False, 'two_pair': False,
        'set': False, 'flush_draw': False, 'straight_draw': False,
    }

    # Pair / set detection
    matches = sum(1 for br in b_ranks for hr in h_ranks if br == hr)
    if h_ranks[0] == h_ranks[1]:
        if h_ranks[0] in b_ranks:
            result['set'] = True
        elif b_ranks and h_ranks[0] < min(b_ranks):
            result['overpair'] = True
        else:
            result['pair'] = True
    elif matches >= 2:
        result['two_pair'] = True
    elif matches >= 1:
        result['pair'] = True

    # Flush draw
    all_suits = h_suits + b_suits
    suit_counts: Dict[str, int] = {}
    for s in all_suits:
        suit_counts[s] = suit_counts.get(s, 0) + 1
    if any(v >= 4 for v in suit_counts.values()):
        result['flush_draw'] = True

    # Straight draw (simplified: 4 unique ranks within span of 5)
    all_ranks = sorted(set(h_ranks + b_ranks))
    for i in range(len(all_ranks)):
        window = [r for r in all_ranks if all_ranks[i] <= r <= all_ranks[i] + 4]
        if len(window) >= 4:
            result['straight_draw'] = True
            break

    return result


# ---------------------------------------------------------------------------
# Hand classification and range distribution
# ---------------------------------------------------------------------------

def classify_holding(hole1: str, hole2: str, board: List[str]) -> Tuple[str, List[str]]:
    """Classify a 2-card holding against the current board.

    Returns (made_category, [draw_categories]).

    made_category (highest applicable):
      'straight', 'flush', 'trips', 'two_pair', 'overpair', 'top_pair',
      'mid_pair', 'bottom_pair', 'underpair', 'no_pair'.

    draw_categories (only when board has 3–4 cards, multiple may apply):
      'flush_draw', 'oesd', 'gutshot', 'backdoor_fd', 'overcards'.
    """
    h_ranks = [RANK_ORDER[_rank_of(hole1)], RANK_ORDER[_rank_of(hole2)]]
    h_suits = [_suit_of(hole1), _suit_of(hole2)]
    b_ranks = [RANK_ORDER[_rank_of(c)] for c in board]
    b_suits  = [_suit_of(c) for c in board]
    n_board  = len(board)

    all_ranks = h_ranks + b_ranks
    all_suits = h_suits + b_suits

    # Rank / suit tallies across hole + board cards
    rank_counts: Dict[int, int] = {}
    for r in all_ranks:
        rank_counts[r] = rank_counts.get(r, 0) + 1

    suit_counts: Dict[str, int] = {}
    for s in all_suits:
        suit_counts[s] = suit_counts.get(s, 0) + 1

    # ---- Made hand detection ----

    is_flush = any(v >= 5 for v in suit_counts.values())

    # Straight: 5 distinct ranks spanning exactly 4 positions.
    # RANK_ORDER: A=0 (high) … 2=12.  Add low-ace (13) for wheel detection.
    unique_sorted = sorted(set(all_ranks))
    if 0 in unique_sorted:
        unique_sorted = unique_sorted + [13]
    is_straight = False
    for i in range(len(unique_sorted)):
        base = unique_sorted[i]
        window = [r for r in unique_sorted if base <= r <= base + 4]
        if len(window) >= 5:
            is_straight = True
            break

    trip_ranks   = [r for r, cnt in rank_counts.items() if cnt >= 3]
    paired_ranks = [r for r, cnt in rank_counts.items() if cnt >= 2]
    is_trips       = bool(trip_ranks)
    is_two_pair    = len(paired_ranks) >= 2 and not is_trips
    is_pocket_pair = h_ranks[0] == h_ranks[1]

    if not board:
        made = 'overpair' if is_pocket_pair else 'no_pair'
    elif is_straight:
        made = 'straight'
    elif is_flush:
        made = 'flush'
    elif is_trips:
        made = 'trips'
    elif is_two_pair:
        made = 'two_pair'
    elif is_pocket_pair:
        pp = h_ranks[0]
        if pp < min(b_ranks):          # pair rank better than all board → overpair
            made = 'overpair'
        elif pp > max(b_ranks):        # pair rank worse than all board → underpair
            made = 'underpair'
        else:
            made = 'no_pair'           # pocket pair sandwiched between board cards
    else:
        h_pairs_on_board = [hr for hr in h_ranks if hr in b_ranks]
        if not h_pairs_on_board:
            made = 'no_pair'
        else:
            # lower RANK_ORDER = higher card; pick the better-ranked paired hole card
            pr        = min(h_pairs_on_board)
            board_min = min(b_ranks)   # highest board rank
            board_max = max(b_ranks)   # lowest board rank
            if pr == board_min:
                made = 'top_pair'
            elif pr == board_max:
                made = 'bottom_pair'
            else:
                made = 'mid_pair'

    # ---- Draw detection (only with 3–4 board cards) ----
    draws: List[str] = []

    if 3 <= n_board <= 4:
        max_suit_cnt = max(suit_counts.values())
        if max_suit_cnt == 4:
            draws.append('flush_draw')
        elif n_board == 3 and max_suit_cnt == 3:
            draws.append('backdoor_fd')

        # Straight draws
        rs = sorted(set(all_ranks))
        if 0 in rs:
            rs = rs + [13]
        has_oesd    = False
        has_gutshot = False
        for i in range(len(rs)):
            base   = rs[i]
            w_vals = sorted(r for r in rs if base <= r <= base + 4)
            n_w    = len(w_vals)
            if n_w >= 4 and not is_straight:
                span = w_vals[-1] - w_vals[0]
                if span == 3 and n_w == 4:
                    has_oesd = True
                elif span == 4 and n_w == 4:
                    has_gutshot = True

        if has_oesd:
            draws.append('oesd')
        elif has_gutshot:
            draws.append('gutshot')

        # Overcards: both hole cards better than all board, no pair/straight/flush made
        if (b_ranks
                and made == 'no_pair'
                and not is_pocket_pair
                and h_ranks[0] < min(b_ranks)
                and h_ranks[1] < min(b_ranks)):
            draws.append('overcards')

    return made, draws


def calc_range_distribution(weights_2d: List[List[float]],
                             board_cards: List[str],
                             known_hand: Optional[Tuple[str, str]] = None) -> Dict[str, float]:
    """Compute hand-type distribution for a weighted range vs. a board.

    weights_2d: 13×13 grid matching HAND_GRID (0.0 = not in range, 1.0 = full).
    board_cards: list of card strings like ['8h', 'Jd', 'Kd'].
    known_hand: if provided (c1, c2), only evaluate that specific combo for its
                canonical hand (avoids false flush/draw detection from other suits).
    Returns dict mapping hand-type key → percentage of weighted combos (0–100).
    """
    board_set   = set(board_cards)
    known_canonical = cards_to_canonical(*known_hand) if known_hand else None
    totals: Dict[str, float] = defaultdict(float)
    grand_total = 0.0

    _pair_made = frozenset((
        'top_pair', 'mid_pair', 'bottom_pair',
        'overpair', 'underpair', 'two_pair', 'trips',
    ))

    for row in range(13):
        for col in range(13):
            w = weights_2d[row][col]
            if w == 0.0:
                continue
            canonical = HAND_GRID[row][col]
            combos = get_available_combos(canonical, board_set)
            # When a known specific hand is provided, restrict to that exact combo
            if known_canonical and canonical == known_canonical and known_hand:
                combos = [(known_hand[0], known_hand[1])] if (
                    known_hand[0] not in board_set and known_hand[1] not in board_set
                ) else []
            for c1, c2 in combos:
                made, draw_cats = classify_holding(c1, c2, board_cards)
                totals[made] += w
                for d in draw_cats:
                    totals[d] += w
                # Combo categories (made pair + draw simultaneously)
                pair_made = made in _pair_made
                if 'flush_draw' in draw_cats:
                    if pair_made:
                        totals['fd_pair'] += w
                    if 'oesd' in draw_cats:
                        totals['fd_oesd'] += w
                    if 'gutshot' in draw_cats:
                        totals['fd_gutshot'] += w
                if 'oesd' in draw_cats and pair_made:
                    totals['oesd_pair'] += w
                if 'gutshot' in draw_cats and pair_made:
                    totals['gutshot_pair'] += w
                grand_total += w

    if grand_total > 0:
        return {k: v / grand_total * 100 for k, v in totals.items()}
    return {}


# ---------------------------------------------------------------------------
# Range narrowing engine
# ---------------------------------------------------------------------------

class RangeNarrower:
    """Progressively narrows a hand range based on observed actions."""

    def __init__(self, initial_range: Dict[str, float],
                 dead_cards: Optional[Set[str]] = None):
        self._range = dict(initial_range)  # canonical -> weight
        self._dead_cards: Set[str] = dead_cards or set()

    @property
    def range(self) -> Dict[str, float]:
        return dict(self._range)

    def set_range(self, new_range: Dict[str, float]):
        """Override the current range (used when injecting locked/edited ranges)."""
        self._range = dict(new_range)

    def add_dead_cards(self, cards: List[str]):
        """Add newly revealed board cards to dead-card set."""
        self._dead_cards.update(cards)

    def apply_preflop_action(self, action_type: str, position: str,
                             facing: str = 'none',
                             bet_size_bb: float = 0.0):
        """Narrow range based on a preflop action."""
        action_lower = action_type.lower()

        if action_lower == 'fold':
            # Folding removes this player entirely
            self._range.clear()
            return

        # facing = what the player is responding to: 'none' (unopened or limped), 'open', '3bet', '4bet'.
        # Use preflop_facing() to work it out from the action list.
        # The starting range already carries the open-table weights, so opening and flatting an open
        # only drop hands (weight 1 for members) instead of applying those weights a second time.
        ref = None
        if action_lower in ('raise', '3bet', 'bet'):
            if facing == 'none':
                ref = dict.fromkeys(TheoreticalRanges.get_preflop_range(position, 'open'), 1.0)
            elif facing == 'open':
                ref = TheoreticalRanges.get_preflop_range(position, '3bet')
            else:
                ref = TheoreticalRanges._4BET_RANGE
        elif action_lower == 'call':
            if facing == 'open':
                ref = dict.fromkeys(TheoreticalRanges.get_preflop_range(position, 'call'), 1.0)
            elif facing == '3bet':
                ref = TheoreticalRanges._CALL_3BET_RANGE
            elif facing == '4bet':
                ref = TheoreticalRanges._CALL_4BET_RANGE
            # a limp (facing 'none') doesn't narrow
        # 'check' from BB doesn't narrow
        if ref is not None:
            before = dict(self._range)
            self._intersect(ref)
            if not any(w > 0 for w in self._range.values()):
                # The reference tables can disagree with what the player actually did (e.g. a hand
                # history the ranges don't cover); keep the last non-empty range rather than none.
                self._range = before

    def apply_postflop_action(self, action_type: str, street: str,
                              board_cards: List[str],
                              pot_size: float = 0.0,
                              bet_amount: float = 0.0):
        """Apply multiplicative weight adjustments based on postflop action."""
        action_lower = action_type.lower()

        if action_lower == 'fold':
            self._range.clear()
            return

        texture = evaluate_board_texture(board_cards)

        # Determine bet-size category
        if pot_size > 0 and bet_amount > 0:
            ratio = bet_amount / pot_size
        else:
            ratio = 0.0

        for hand_name in list(self._range.keys()):
            combos = get_available_combos(hand_name, self._dead_cards)
            if not combos:
                self._range.pop(hand_name, None)
                continue

            # Use representative combo for board interaction
            sample = combos[0]
            interaction = hand_connects_with_board(sample, board_cards)

            # Strength score: how well this hand connects
            strength = 0.0
            if interaction['set']:
                strength = 1.0
            elif interaction['two_pair']:
                strength = 0.85
            elif interaction['overpair']:
                strength = 0.80
            elif interaction['pair']:
                strength = 0.55
            elif interaction['flush_draw'] or interaction['straight_draw']:
                strength = 0.40
            else:
                strength = 0.15

            multiplier = self._action_multiplier(action_lower, strength,
                                                  ratio, street)
            self._range[hand_name] = self._range[hand_name] * multiplier

        # Prune near-zero weights
        self._range = {h: w for h, w in self._range.items() if w > 0.01}

    @staticmethod
    def _action_multiplier(action: str, strength: float,
                           bet_ratio: float, street: str) -> float:
        """Compute a weight multiplier given action, hand strength, and sizing."""
        # Street factor: later streets = more polarizing
        street_factor = {'preflop': 1.0, 'flop': 1.0,
                         'turn': 1.15, 'river': 1.3}.get(street, 1.0)

        if action in ('bet', 'raise'):
            # Betting / raising favors strong hands; larger bets more polarizing
            size_factor = 1.0 + min(bet_ratio, 2.0) * 0.3
            # Strong hands keep weight; weak hands lose weight
            mult = (0.3 + 0.7 * strength) * size_factor * street_factor
            return min(mult, 1.5)

        elif action == 'call':
            # Calling favors medium-strength hands and draws
            # Very strong hands would raise; air would fold
            if strength > 0.8:
                mult = 0.7  # strong hands sometimes just call
            elif strength > 0.3:
                mult = 1.1  # medium hands and draws — main calling range
            else:
                mult = 0.5
            return mult * street_factor

        elif action == 'check':
            # Checking de-emphasizes strong hands somewhat
            if strength > 0.8:
                mult = 0.6
            elif strength > 0.3:
                mult = 1.0
            else:
                mult = 0.9
            return mult

        return 1.0

    def _intersect(self, reference: Dict[str, float]):
        """Keep only hands present in reference, scaling weights."""
        new_range = {}
        for hand, weight in self._range.items():
            if hand in reference:
                new_range[hand] = weight * reference[hand]
        self._range = new_range

    def get_grid_weights(self) -> List[List[float]]:
        """Return 13×13 grid of weights (matching HAND_GRID layout)."""
        grid = []
        for i in range(13):
            row = []
            for j in range(13):
                name = HAND_GRID[i][j]
                raw_weight = self._range.get(name, 0.0)
                # Also factor in dead-card blockers
                if raw_weight > 0:
                    total = len(HAND_COMBOS.get(name, []))
                    available = len(get_available_combos(name, self._dead_cards))
                    if total > 0:
                        blocker_factor = available / total
                    else:
                        blocker_factor = 0
                    row.append(raw_weight * blocker_factor)
                else:
                    row.append(0.0)
            grid.append(row)
        return grid

    def get_top_hands(self, n: int = 15) -> List[Tuple[str, float]]:
        """Return top N hands by weight."""
        items = sorted(self._range.items(), key=lambda x: x[1], reverse=True)
        return items[:n]

    def get_range_stats(self) -> Dict:
        """Return combo count and percentage of total combos in range."""
        total_combos = 0
        total_possible = 1326
        for hand, weight in self._range.items():
            available = len(get_available_combos(hand, self._dead_cards))
            total_combos += available * weight
        pct = (total_combos / total_possible * 100) if total_possible > 0 else 0
        return {
            'combo_count': round(total_combos),
            'percentage': round(pct, 1),
        }


# ---------------------------------------------------------------------------
# Hybrid engine: blends theoretical + empirical showdown data
# ---------------------------------------------------------------------------

class HybridRangeEngine:
    """Blends theoretical ranges with observed showdown data."""

    def __init__(self, showdown_data: Optional[List[Dict]] = None):
        """showdown_data: list of dicts with 'canonical_hand' and optionally
        'count', 'preflop_action', 'position'.
        """
        self._showdown: Dict[str, int] = {}
        self._total_showdowns = 0
        if showdown_data:
            for row in showdown_data:
                hand = row.get('canonical_hand', '')
                count = int(row.get('count', 1))
                if hand and hand in ALL_CANONICAL:
                    self._showdown[hand] = self._showdown.get(hand, 0) + count
                    self._total_showdowns += count

    @property
    def showdown_count(self) -> int:
        return self._total_showdowns

    def get_initial_range(self, position: str, action_type: str = 'open',
                          facing: str = 'none') -> Dict[str, float]:
        """Return blended initial range."""
        theoretical = TheoreticalRanges.get_preflop_range(position, action_type, facing)

        if self._total_showdowns == 0:
            return theoretical

        # Build empirical distribution
        empirical: Dict[str, float] = {}
        max_count = max(self._showdown.values()) if self._showdown else 1
        for hand, count in self._showdown.items():
            empirical[hand] = count / max_count

        # Blend weights based on sample size
        if self._total_showdowns >= 20:
            emp_w, theo_w = 0.70, 0.30
        elif self._total_showdowns >= 5:
            emp_w, theo_w = 0.40, 0.60
        else:
            emp_w, theo_w = 0.10, 0.90

        # Merge
        all_hands = set(theoretical.keys()) | set(empirical.keys())
        blended: Dict[str, float] = {}
        for h in all_hands:
            t = theoretical.get(h, 0.0)
            e = empirical.get(h, 0.0)
            blended[h] = t * theo_w + e * emp_w
        return blended

    def source_label(self) -> str:
        """Human-readable label describing the data source."""
        if self._total_showdowns == 0:
            return "Theoretical"
        return f"Hybrid ({self._total_showdowns} showdowns)"
