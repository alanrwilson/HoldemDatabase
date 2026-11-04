#!/usr/bin/env python3
"""
Poker hand evaluator and Monte Carlo equity calculator.

Provides:
- card_to_int / int_to_card  — integer card encoding
- evaluate_hand              — 7-card hand evaluation (best of 21 five-card combos)
- calculate_equity           — Monte Carlo equity simulation for ranges
"""

import random
from itertools import combinations
from typing import Dict, List, Optional, Set, Tuple

from poker_ranges import RANKS, SUITS, get_available_combos

# ---------------------------------------------------------------------------
# Card encoding:  rank 2=0 .. A=12,  suit h=0 d=1 c=2 s=3
# card_int = rank * 4 + suit  → 0..51
# ---------------------------------------------------------------------------

_RANK_TO_INT = {r: i for i, r in enumerate('23456789TJQKA')}
_INT_TO_RANK = '23456789TJQKA'
_SUIT_TO_INT = {'h': 0, 'd': 1, 'c': 2, 's': 3}
_INT_TO_SUIT = 'hdcs'


def card_to_int(card_str: str) -> int:
    """Convert card string like 'Ah' to integer 0-51."""
    rank_char = card_str[0] if len(card_str) == 2 else card_str[:-1]
    suit_char = card_str[-1]
    return _RANK_TO_INT[rank_char] * 4 + _SUIT_TO_INT[suit_char]


def int_to_card(n: int) -> str:
    """Convert integer 0-51 back to card string like 'Ah'."""
    return _INT_TO_RANK[n // 4] + _INT_TO_SUIT[n % 4]


# ---------------------------------------------------------------------------
# 5-card hand evaluator
# Returns an integer score:  category << 20 | tiebreakers
# Higher score = better hand
# Categories: 1=High Card, 2=Pair, 3=Two Pair, 4=Trips, 5=Straight,
#             6=Flush, 7=Full House, 8=Quads, 9=Straight Flush
# ---------------------------------------------------------------------------

def _eval5(cards: List[int]) -> int:
    """Evaluate a 5-card hand. Returns integer rank (higher = better)."""
    ranks = sorted((c // 4 for c in cards), reverse=True)
    suits = [c % 4 for c in cards]

    # Rank histogram
    rank_counts: Dict[int, int] = {}
    for r in ranks:
        rank_counts[r] = rank_counts.get(r, 0) + 1

    # Sort by (count desc, rank desc) for tiebreaker ordering
    groups = sorted(rank_counts.items(), key=lambda x: (x[1], x[0]), reverse=True)
    counts = [g[1] for g in groups]
    sorted_ranks = [g[0] for g in groups]

    # Flush check
    is_flush = len(set(suits)) == 1

    # Straight check
    unique_ranks = sorted(set(ranks), reverse=True)
    is_straight = False
    straight_high = 0

    if len(unique_ranks) == 5:
        if unique_ranks[0] - unique_ranks[4] == 4:
            is_straight = True
            straight_high = unique_ranks[0]
        # Ace-low straight (A-2-3-4-5): ranks are [12, 3, 2, 1, 0]
        elif unique_ranks == [12, 3, 2, 1, 0]:
            is_straight = True
            straight_high = 3  # 5-high straight

    # Build tiebreaker from sorted_ranks (up to 5 nibbles packed into 20 bits)
    def _pack_tiebreaker(rank_list: List[int]) -> int:
        val = 0
        for i, r in enumerate(rank_list[:5]):
            val |= r << (4 * (4 - i))
        return val

    if is_straight and is_flush:
        return (9 << 20) | (straight_high << 16)
    elif counts == [4, 1]:
        return (8 << 20) | _pack_tiebreaker(sorted_ranks)
    elif counts == [3, 2]:
        return (7 << 20) | _pack_tiebreaker(sorted_ranks)
    elif is_flush:
        return (6 << 20) | _pack_tiebreaker(ranks)
    elif is_straight:
        return (5 << 20) | (straight_high << 16)
    elif counts == [3, 1, 1]:
        return (4 << 20) | _pack_tiebreaker(sorted_ranks)
    elif counts == [2, 2, 1]:
        return (3 << 20) | _pack_tiebreaker(sorted_ranks)
    elif counts == [2, 1, 1, 1]:
        return (2 << 20) | _pack_tiebreaker(sorted_ranks)
    else:
        return (1 << 20) | _pack_tiebreaker(sorted_ranks)


# ---------------------------------------------------------------------------
# 7-card evaluator — scores the best five directly (same scores as the best of
# the 21 five-card combos through _eval5, ~20x faster)
# ---------------------------------------------------------------------------

def _pack(rank_list) -> int:
    val = 0
    for i, r in enumerate(rank_list[:5]):
        val |= r << (4 * (4 - i))
    return val


def _straight_high(rank_mask: int) -> int:
    """High card of the best straight in a 13-bit rank mask (bit r = rank r), or -1."""
    for high in range(12, 3, -1):                    # A-high .. 6-high
        m = 0x1F << (high - 4)
        if rank_mask & m == m:
            return high
    if rank_mask & 0x100F == 0x100F:                 # A-2-3-4-5 (wheel): 5-high
        return 3
    return -1


def evaluate_hand(cards: List[int]) -> int:
    """Evaluate a 5-7 card hand. Returns the best five-card score (higher = better)."""
    counts = [0] * 13
    suit_ranks = ([], [], [], [])
    for c in cards:
        r = c >> 2
        counts[r] += 1
        suit_ranks[c & 3].append(r)

    # Flush / straight flush
    flush = None
    for sr in suit_ranks:
        if len(sr) >= 5:
            flush = sr
            break
    if flush is not None:
        mask = 0
        for r in flush:
            mask |= 1 << r
        sf = _straight_high(mask)
        if sf >= 0:
            return (9 << 20) | (sf << 16)

    quads, trips, pairs, singles = [], [], [], []
    rank_mask = 0
    for r in range(12, -1, -1):                      # high to low
        n = counts[r]
        if n:
            rank_mask |= 1 << r
            if n == 4:
                quads.append(r)
            elif n == 3:
                trips.append(r)
            elif n == 2:
                pairs.append(r)
            else:
                singles.append(r)

    if quads:
        q = quads[0]
        kicker = max(r for r in range(13) if counts[r] and r != q)
        return (8 << 20) | _pack([q, kicker])
    if trips and (len(trips) > 1 or pairs):
        t = trips[0]
        p = max(trips[1:] + pairs)
        return (7 << 20) | _pack([t, p])
    if flush is not None:
        return (6 << 20) | _pack(sorted(flush, reverse=True))
    sh = _straight_high(rank_mask)
    if sh >= 0:
        return (5 << 20) | (sh << 16)
    if trips:
        t = trips[0]
        return (4 << 20) | _pack([t] + [r for r in singles][:2])
    if len(pairs) >= 2:
        hi, lo = pairs[0], pairs[1]
        kicker = max(pairs[2:] + singles)
        return (3 << 20) | _pack([hi, lo, kicker])
    if pairs:
        return (2 << 20) | _pack([pairs[0]] + singles[:3])
    return (1 << 20) | _pack(singles[:5])


# ---------------------------------------------------------------------------
# Monte Carlo equity calculator
# ---------------------------------------------------------------------------

def calculate_equity(
    hero_range: Dict[str, float],
    villain_range: Dict[str, float],
    board: List[str],
    dead_cards: Optional[Set[str]] = None,
    hero_hand: Optional[Tuple[str, str]] = None,
    villain_hand: Optional[Tuple[str, str]] = None,
    num_trials: int = 10000,
) -> Tuple[float, float, float]:
    """Run Monte Carlo equity simulation.

    Args:
        hero_range: canonical_hand -> weight (e.g. {'AA': 1.0, 'AKs': 0.5})
        villain_range: same format for opponent
        board: 0-5 board cards as strings (e.g. ['8h', 'Jd', 'Kd'])
        dead_cards: known dead cards to exclude from deck
        hero_hand: exact hero hole cards if known (e.g. ('Ah', 'Kh'))
        villain_hand: exact villain hole cards if known (e.g. ('Qd', 'Qc'))
        num_trials: number of Monte Carlo trials

    Returns:
        (hero_equity, villain_equity, tie_pct) as floats 0.0-1.0
    """
    if not hero_range or not villain_range:
        return (0.0, 0.0, 0.0)

    dead = set(dead_cards) if dead_cards else set()
    board_set = set(board)
    all_dead = dead | board_set

    # Convert board cards to ints
    board_ints = [card_to_int(c) for c in board]
    cards_to_deal = 5 - len(board_ints)

    # Pre-expand ranges to weighted combo lists
    hero_combos, hero_weights = _expand_range(hero_range, all_dead, hero_hand)
    villain_combos, villain_weights = _expand_range(villain_range, all_dead, villain_hand)

    if not hero_combos or not villain_combos:
        return (0.0, 0.0, 0.0)

    # Build cumulative weight arrays for fast weighted sampling
    hero_cum = _cumulative_weights(hero_weights)
    villain_cum = _cumulative_weights(villain_weights)

    # Card strings -> ints once, not per trial
    combo_ints = {c: (card_to_int(c[0]), card_to_int(c[1]))
                  for c in set(hero_combos) | set(villain_combos)}
    base_used = set()
    for c in all_dead:
        try:
            base_used.add(card_to_int(c))
        except (KeyError, IndexError):
            pass                         # not a card (e.g. '') — nothing to exclude

    hero_wins = 0
    villain_wins = 0
    ties = 0
    valid_trials = 0

    for _ in range(num_trials):
        # Sample hero hand
        h_cards = _sample_combo(hero_combos, hero_cum)
        h_set = {h_cards[0], h_cards[1]}

        # Sample villain hand (reject if card conflict with hero)
        v_cards = None
        for _retry in range(100):
            candidate = _sample_combo(villain_combos, villain_cum)
            if candidate[0] not in h_set and candidate[1] not in h_set:
                v_cards = candidate
                break
        if v_cards is None:
            continue

        # Build remaining deck (exclude hero, villain, board, dead)
        h_ints, v_ints = combo_ints[h_cards], combo_ints[v_cards]
        used = base_used | {h_ints[0], h_ints[1], v_ints[0], v_ints[1]}
        remaining = [i for i in range(52) if i not in used]

        if len(remaining) < cards_to_deal:
            continue

        # Deal remaining community cards
        if cards_to_deal > 0:
            full_board = board_ints + random.sample(remaining, cards_to_deal)
        else:
            full_board = board_ints

        # Evaluate
        hero_cards = [h_ints[0], h_ints[1]] + full_board
        villain_cards = [v_ints[0], v_ints[1]] + full_board

        h_score = evaluate_hand(hero_cards)
        v_score = evaluate_hand(villain_cards)

        if h_score > v_score:
            hero_wins += 1
        elif v_score > h_score:
            villain_wins += 1
        else:
            ties += 1
        valid_trials += 1

    if valid_trials == 0:
        return (0.0, 0.0, 0.0)

    return (
        hero_wins / valid_trials,
        villain_wins / valid_trials,
        ties / valid_trials,
    )


def _expand_range(
    range_dict: Dict[str, float],
    dead_cards: Set[str],
    exact_hand: Optional[Tuple[str, str]],
) -> Tuple[List[Tuple[str, str]], List[float]]:
    """Expand a canonical range into (combo_list, weight_list).

    If exact_hand is provided, returns just that hand with weight 1.0.
    """
    if exact_hand:
        # Known hand — return it directly (don't filter against dead_cards,
        # since the owner's own hole cards may be in the dead set)
        return ([exact_hand], [1.0])

    combos: List[Tuple[str, str]] = []
    weights: List[float] = []
    for hand_name, weight in range_dict.items():
        if weight <= 0:
            continue
        for combo in get_available_combos(hand_name, dead_cards):
            combos.append(combo)
            weights.append(weight)
    return (combos, weights)


def _cumulative_weights(weights: List[float]) -> List[float]:
    """Build cumulative weight array for weighted random sampling."""
    cum = []
    total = 0.0
    for w in weights:
        total += w
        cum.append(total)
    return cum


def _sample_combo(
    combos: List[Tuple[str, str]],
    cum_weights: List[float],
) -> Tuple[str, str]:
    """Weighted random sample from combo list using cumulative weights."""
    total = cum_weights[-1]
    r = random.random() * total
    # Binary search
    lo, hi = 0, len(cum_weights) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if cum_weights[mid] < r:
            lo = mid + 1
        else:
            hi = mid
    return combos[lo]
