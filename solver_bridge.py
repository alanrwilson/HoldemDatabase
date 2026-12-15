"""Send a hand from the database to the pokersolver project (../poker-solver).

Builds a heads-up postflop spot (board, both players' ranges and known hole cards, pot and effective
stack at the start of a street) and opens the solver's GUI with it. No Qt code, so it can be tested on
its own.
"""

import json
import os
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional

STREETS = ['preflop', 'flop', 'turn', 'river']
BOARD_SIZE = {'flop': 3, 'turn': 4, 'river': 5}
DEFAULT_SOLVER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'poker-solver')

# Bet sizes (fractions of the pot) used for the spot. Flop solves leave out turn and river raises so a
# realistic range pair solves in a few minutes; they can be added in the solver before pressing Solve.
BET_SIZES = {'flop': [0.33, 0.75], 'turn': [0.66], 'river': [0.75]}
RAISE_SIZES_FROM = {
    'flop': {'flop': [1.0], 'turn': [], 'river': []},
    'turn': {'turn': [1.0], 'river': [1.0]},
    'river': {'river': [1.0]},
}


class SpotError(ValueError):
    """The hand cannot be turned into a heads-up postflop spot."""


def solver_dir() -> str:
    return os.environ.get('POKER_SOLVER_DIR') or DEFAULT_SOLVER_DIR


def street_state(actions: List[Dict], street: str) -> Dict:
    """Pot, each player's chips put in, and who folded, before the first action of `street`."""
    target = STREETS.index(street)
    invested: Dict[str, float] = {}
    street_bets: Dict[str, float] = {}
    folded = set()
    current = 'preflop'
    for a in actions:
        s = (a.get('street') or 'preflop').lower()
        if s not in STREETS or STREETS.index(s) >= target:
            continue
        if s != current:
            street_bets = {}
            current = s
        name = a['player_name']
        kind = a['action_type']
        amount = float(a.get('amount') or 0)
        if kind == 'fold':
            folded.add(name)
            continue
        if kind == 'raise' and float(a.get('total_bet') or 0) > 0:
            added = float(a['total_bet']) - street_bets.get(name, 0.0)
            street_bets[name] = float(a['total_bet'])
        elif kind in ('post_sb', 'post_bb', 'bet', 'call', 'raise'):
            added = amount
            street_bets[name] = street_bets.get(name, 0.0) + amount
        else:
            continue
        invested[name] = invested.get(name, 0.0) + added
    return {'pot': sum(invested.values()), 'invested': invested, 'folded': folded}


def postflop_order(seats: Dict[str, int], button_seat: int, max_seat: int = 10) -> List[str]:
    """Player names in postflop acting order: first seat left of the button acts first."""
    return sorted(seats, key=lambda n: (seats[n] - button_seat - 1) % max_seat)


def range_to_text(rng: Dict[str, float]) -> str:
    """{'AKs': 1.0, 'QJo': 0.5} -> 'AKs,QJo:0.5' (the solver's range syntax)."""
    parts = []
    for hand, w in rng.items():
        if w <= 0:
            continue
        parts.append(hand if w >= 0.999 else f"{hand}:{w:.3g}")
    return ','.join(parts)


def compact_cards(cards: str) -> str:
    """'Ah,Kd' -> 'AhKd'."""
    return ''.join(c.strip() for c in (cards or '').split(',') if c.strip())


def build_spot(actions: List[Dict], players: Dict[str, Dict], button_seat: int, board: List[str],
               street: str, ranges: Dict[str, Dict[str, float]], big_blind: float,
               hero: str = 'Hero', villain: Optional[str] = None, hand_id: Optional[str] = None) -> Dict:
    """Build a solver spot at the start of `street`.

    players: name -> {'seat': int, 'stack': starting stack, 'cards': 'Ah,Kd' or ''}.
    ranges: name -> {canonical hand: weight} as estimated at the start of the street.
    Amounts are converted to big blinds.
    """
    if street not in BOARD_SIZE:
        raise SpotError("The solver starts on the flop, turn or river; this hand has not reached the flop.")
    n = BOARD_SIZE[street]
    if len(board) < n:
        raise SpotError(f"The {street} has not been dealt in this hand.")
    state = street_state(actions, street)
    in_hand = {a['player_name'] for a in actions if a.get('player_name')}
    alive = [p for p in players if p in in_hand and p not in state['folded']]
    if len(alive) < 2:
        raise SpotError(f"Fewer than two players saw the {street}.")
    if len(alive) == 2:
        pair = alive
    else:
        if hero not in alive:
            raise SpotError(f"{len(alive)} players saw the {street} and the solver is heads-up only. "
                            "Hero is not one of them.")
        if not villain or villain not in alive or villain == hero:
            raise SpotError(f"{len(alive)} players saw the {street}; pick the opponent to solve against.")
        pair = [hero, villain]
    seats = {p: players[p]['seat'] for p in pair}
    oop, ip = postflop_order(seats, button_seat)
    stacks = [players[p]['stack'] - state['invested'].get(p, 0.0) for p in (oop, ip)]
    stack = min(stacks)
    if stack <= 0:
        raise SpotError(f"A player is all-in before the {street}; there is nothing left to decide.")
    texts = {}
    for p in (oop, ip):
        texts[p] = range_to_text(ranges.get(p) or {})
        if not texts[p]:
            raise SpotError(f"No range estimate for {p} on the {street}.")
    bb = big_blind if big_blind and big_blind > 0 else 1.0
    return {
        'board': ''.join(board[:n]),
        'oop_range': texts[oop],
        'ip_range': texts[ip],
        'pot': round(state['pot'] / bb, 2),
        'stack': round(stack / bb, 2),
        'bet_sizes': {s: v for s, v in BET_SIZES.items() if STREETS.index(s) >= STREETS.index(street)},
        'raise_sizes': RAISE_SIZES_FROM[street],
        'add_allin': True,
        'allin_threshold': 0.67,
        'max_raises': 1,
        'players': {
            'oop': {'name': oop, 'cards': compact_cards(players[oop].get('cards', ''))},
            'ip': {'name': ip, 'cards': compact_cards(players[ip].get('cards', ''))},
        },
        'source': f"holdemdatabase hand {hand_id}" if hand_id else "holdemdatabase",
        'units': 'big blinds',
    }


STREET_FIELDS = ('board', 'oop_range', 'ip_range', 'pot', 'stack', 'bet_sizes', 'raise_sizes')


def attach_earlier_streets(spot: Dict, earlier: Dict[str, Dict]) -> Dict:
    """Add `streets`: the spot as it stood at the start of each earlier street (from build_spot), so the
    solver can re-solve from there. Streets with a different pair of players are left out."""
    pair = [spot['players'][k]['name'] for k in ('oop', 'ip')]
    streets = {st: {k: s[k] for k in STREET_FIELDS} for st, s in earlier.items()
               if [s['players'][k]['name'] for k in ('oop', 'ip')] == pair}
    if streets:
        spot['streets'] = streets
    return spot


def launch(spot: Dict, directory: Optional[str] = None) -> str:
    """Write the spot to a temporary file and open the solver GUI with it. Returns the file path."""
    directory = directory or solver_dir()
    script = os.path.join(directory, 'run_gui.pyw')
    if not os.path.exists(script):
        raise FileNotFoundError(f"pokersolver not found at {directory}. Set POKER_SOLVER_DIR to its folder.")
    fd, path = tempfile.mkstemp(prefix='spot_', suffix='.json')
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(spot, f, indent=2)
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), 'pythonw.exe')
    if os.name == 'nt' and os.path.exists(pyw):
        exe = pyw
    subprocess.Popen([exe, script, '--spot', path], cwd=directory)
    return path
