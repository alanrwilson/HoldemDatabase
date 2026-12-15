#!/usr/bin/env python3
"""
Database query classes for poker analysis GUI
"""

import psycopg2
from datetime import datetime, timedelta
from typing import List, Dict, Optional, Tuple
import logging


class PokerDatabase:
    """Base database connection and query class."""

    _excluded_table_ready: set = set()   # connection strings already checked

    def __init__(self, connection_string: str):
        self.connection_string = connection_string
        self.logger = logging.getLogger(__name__)
        self._ensure_excluded_table()

    def _ensure_excluded_table(self):
        """Create excluded_hands (hands the user removed from results) if missing."""
        if not self.connection_string or self.connection_string in PokerDatabase._excluded_table_ready:
            return
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS excluded_hands (
                            hand_id VARCHAR(50) PRIMARY KEY
                                REFERENCES hands(hand_id) ON DELETE CASCADE,
                            excluded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    """)
                conn.commit()
            PokerDatabase._excluded_table_ready.add(self.connection_string)
        except Exception as e:
            self.logger.error(f"ensure excluded_hands failed: {e}")

    def test_connection(self) -> Tuple[bool, str]:
        """Test database connection. Returns (success, message)."""
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM hands")
                    count = cur.fetchone()[0]
                    return True, f"Connected successfully. {count} hands in database."
        except Exception as e:
            return False, f"Connection failed: {str(e)}"

    def execute_query(self, query: str, params: tuple = ()) -> List[Dict]:
        """Execute a query and return results as a list of dicts."""
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    if params:
                        cur.execute(query, params)
                    else:
                        cur.execute(query)
                    columns = [desc[0] for desc in cur.description]
                    return [dict(zip(columns, row)) for row in cur.fetchall()]
        except Exception as e:
            self.logger.error(f"Query execution failed: {e}")
            return []

    # Position of player hp in hand h.
    # Whoever posted the first small/big blind is SB/BB (heads-up the SB is the button).
    # Everyone else is placed by r = number of players in the hand sitting clockwise
    # between the button and them, so empty seats don't shift the labels.
    _POSITION_EXPR = """
        (SELECT CASE
                    WHEN pos_b.first_bb = hp.player_name THEN 'BB'
                    WHEN pos_b.first_sb = hp.player_name THEN
                        CASE WHEN pos_x.n = 2 THEN 'BTN' ELSE 'SB' END
                    WHEN pos_x.n = 2 THEN CASE WHEN pos_x.r = 0 THEN 'BTN' ELSE 'BB' END
                    WHEN pos_x.r = 0 THEN 'BTN'
                    WHEN pos_x.r = 1 THEN 'SB'
                    WHEN pos_x.r = 2 THEN 'BB'
                    WHEN pos_x.r = 3 THEN 'UTG'
                    WHEN pos_x.n - pos_x.r = 1 THEN 'CO'
                    WHEN pos_x.n - pos_x.r = 2 THEN 'HJ'
                    WHEN pos_x.n - pos_x.r = 3 THEN 'LJ'
                    ELSE 'UTG+1'
                END
         FROM (SELECT COUNT(*) AS n,
                      COUNT(*) FILTER (WHERE MOD(p2.seat_number - h.button_seat + 100, 100)
                                           < MOD(hp.seat_number - h.button_seat + 100, 100)) AS r
               FROM hand_players p2
               WHERE p2.hand_id = h.hand_id AND p2.participated) pos_x,
              (SELECT (SELECT a.player_name FROM hand_actions a
                       WHERE a.hand_id = h.hand_id AND a.action_type = 'post_sb'
                       ORDER BY a.action_sequence LIMIT 1) AS first_sb,
                      (SELECT a.player_name FROM hand_actions a
                       WHERE a.hand_id = h.hand_id AND a.action_type = 'post_bb'
                       ORDER BY a.action_sequence LIMIT 1) AS first_bb) pos_b)
    """

    # Hero's (hp's) last voluntary action in hand h: fold/check/call/bet/raise,
    # or 'none' if they never acted (blind posts don't count)
    _LAST_ACTION_EXPR = """
        COALESCE((SELECT a.action_type FROM hand_actions a
                  WHERE a.hand_id = h.hand_id AND a.player_name = hp.player_name
                    AND a.action_type NOT IN ('post_sb', 'post_bb')
                  ORDER BY a.action_sequence DESC LIMIT 1), 'none')
    """

    _STREETS = ('preflop', 'flop', 'turn', 'river')

    # Line steps meaning "the hand had already ended for Hero before this street"
    _ENDED_LINE_VALUES = ('ended', 'ended_won', 'ended_folded', 'ended_noaction')
    _BOARD_COUNT_EXPR = "COALESCE(array_length(string_to_array(NULLIF(h.board_cards, ''), ','), 1), 0)"

    # Every other player in the hand folded at some point (Hero won without a showdown).
    # Seated players with no actions at all (sitting out) aren't in the hand.
    _OPP_ALL_FOLDED_EXPR = (
        "NOT EXISTS (SELECT 1 FROM hand_players o WHERE o.hand_id = h.hand_id "
        "AND o.player_name <> hp.player_name "
        "AND EXISTS (SELECT 1 FROM hand_actions x WHERE x.hand_id = o.hand_id AND x.player_name = o.player_name) "
        "AND NOT EXISTS (SELECT 1 FROM hand_actions f "
        "WHERE f.hand_id = o.hand_id AND f.player_name = o.player_name AND f.action_type = 'fold'))")

    # Street on which Hero won with everyone else folding (Hero's last decision), else NULL
    _HERO_WON_STREET_EXPR = (
        f"(CASE WHEN {_OPP_ALL_FOLDED_EXPR} AND NOT EXISTS (SELECT 1 FROM hand_actions wf "
        "WHERE wf.hand_id = h.hand_id AND wf.player_name = hp.player_name AND wf.action_type = 'fold') "
        "THEN (SELECT wl.street FROM hand_actions wl WHERE wl.hand_id = h.hand_id "
        "AND wl.player_name = hp.player_name "
        "AND wl.action_type IN ('fold', 'check', 'call', 'bet', 'raise') "
        "ORDER BY wl.action_sequence DESC LIMIT 1) END)")

    @staticmethod
    def _won_here_condition(street: str):
        """SQL (and params) for: Hero won the hand (net > 0, didn't fold) and `street` was the
        last street Hero acted on - everyone else folded, or Hero won the showdown."""
        streets = PokerDatabase._STREETS
        later = list(streets[streets.index(street) + 1:]) or ['']
        hero_act = ("EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                    "AND la.player_name = hp.player_name AND la.street = %s "
                    "AND la.action_type IN ('fold', 'check', 'call', 'bet', 'raise'))")
        hero_later = ("EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                      "AND la.player_name = hp.player_name AND la.street = ANY(%s) "
                      "AND la.action_type IN ('fold', 'check', 'call', 'bet', 'raise'))")
        hero_fold = ("EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                     "AND la.player_name = hp.player_name AND la.action_type = 'fold')")
        return (f"({hero_act} AND NOT {hero_later} AND NOT {hero_fold} "
                f"AND COALESCE(hp.net_result, 0) > 0)", [street, later])

    @staticmethod
    def _ended_before_condition(street: str, kind: str):
        """SQL (and params) for: Hero didn't act on `street` because the hand had ended for them.

        ended          - any reason
        ended_won      - Hero hadn't folded and the street was never dealt (everyone else folded)
        ended_folded   - Hero folded on an earlier street
        ended_noaction - the street was dealt but Hero didn't act (all-in earlier)
        """
        streets = PokerDatabase._STREETS
        earlier = list(streets[:streets.index(street)])
        need = {'flop': 3, 'turn': 4, 'river': 5}[street]
        acted = ("EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                 "AND la.player_name = hp.player_name AND la.street = %s "
                 "AND la.action_type NOT IN ('post_sb', 'post_bb', 'post_ante'))")
        folded = ("EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                  "AND la.player_name = hp.player_name AND la.action_type = 'fold' "
                  "AND la.street = ANY(%s))")
        board = PokerDatabase._BOARD_COUNT_EXPR
        if kind == 'ended':
            return f"NOT {acted}", [street]
        if kind == 'ended_folded':
            return f"(NOT {acted} AND {folded})", [street, earlier]
        op = '<' if kind == 'ended_won' else '>='
        return f"(NOT {acted} AND NOT {folded} AND {board} {op} {need})", [street, earlier]

    _IS_EXCLUDED_EXPR = "EXISTS (SELECT 1 FROM excluded_hands x WHERE x.hand_id = h.hand_id)"

    # Rake Hero paid in the hand: net_result is already after rake, and the rake comes out
    # of the pot Hero won (split between winners by their winnings). net + this = before rake.
    _HERO_RAKE_EXPR = (
        "(CASE WHEN COALESCE(hp.net_result, 0) > 0 AND COALESCE(h.rake, 0) > 0 "
        "THEN h.rake * hp.net_result / NULLIF((SELECT SUM(w.net_result) FROM hand_players w "
        "WHERE w.hand_id = h.hand_id AND w.net_result > 0), 0) ELSE 0 END)")

    # Hero's first flop action (NULL if Hero didn't act on the flop)
    _HERO_FIRST_FLOP_SEQ = (
        "(SELECT MIN(fa.action_sequence) FROM hand_actions fa WHERE fa.hand_id = h.hand_id "
        "AND fa.street = 'flop' AND fa.player_name = hp.player_name)")
    # Some other player first acts on the flop after Hero, i.e. Hero is not last to act
    _OPP_ACTS_AFTER_HERO = (
        "EXISTS (SELECT 1 FROM hand_actions fb WHERE fb.hand_id = h.hand_id "
        "AND fb.street = 'flop' AND fb.player_name <> hp.player_name "
        f"GROUP BY fb.player_name HAVING MIN(fb.action_sequence) > {_HERO_FIRST_FLOP_SEQ})")

    @staticmethod
    def _street_last_action_expr(street: str) -> str:
        """Like _LAST_ACTION_EXPR but limited to one street ('none' = Hero didn't act on it)."""
        if street not in PokerDatabase._STREETS:
            raise ValueError(f"Unknown street: {street}")
        return PokerDatabase._LAST_ACTION_EXPR.replace(
            "AND a.action_type NOT IN",
            f"AND a.street = '{street}' AND a.action_type NOT IN")

    # Display order for positions (earliest to act preflop last)
    _POSITION_ORDER = """
        CASE position WHEN 'BTN' THEN 0 WHEN 'SB' THEN 1 WHEN 'BB' THEN 2 WHEN 'UTG' THEN 3
                      WHEN 'UTG+1' THEN 4 WHEN 'LJ' THEN 5 WHEN 'HJ' THEN 6 WHEN 'CO' THEN 7
                      ELSE 8 END
    """

    @staticmethod
    def _build_filter_conditions(filters: Optional[Dict] = None):
        """Build WHERE conditions and params from a filters dict.
        Returns (conditions_list, params_list).
        All conditions reference table aliases h (hands) and hp (hand_players)."""
        conditions = ["hp.player_name = 'Hero'"]
        params = []
        # Excluded hands: 'hide' (default), 'include' or 'only'
        excluded = (filters or {}).get('excluded', 'hide')
        if excluded == 'hide':
            conditions.append(f"NOT {PokerDatabase._IS_EXCLUDED_EXPR}")
        elif excluded == 'only':
            conditions.append(PokerDatabase._IS_EXCLUDED_EXPR)
        if not filters:
            return conditions, params

        start_date = filters.get('start_date')
        end_date = filters.get('end_date')
        if start_date and end_date and start_date > end_date:
            start_date, end_date = end_date, start_date
        if start_date:
            conditions.append("h.game_timestamp >= %s")
            params.append(start_date)
        if end_date:
            conditions.append("h.game_timestamp <= %s")
            params.append(end_date)
        # Min / Max $ are sizes of the win or loss: with Outcome = Lost, min 5 / max 20 means
        # lost $5-$20; with Won, won $5-$20; with Any, won or lost $5-$20.
        if filters.get('min_result') is not None:
            conditions.append("ABS(COALESCE(hp.net_result, 0)) >= %s")
            params.append(abs(filters['min_result']))
        if filters.get('max_result') is not None:
            conditions.append("ABS(COALESCE(hp.net_result, 0)) <= %s")
            params.append(abs(filters['max_result']))
        # ...and the same in big blinds
        if filters.get('min_result_bb') is not None:
            conditions.append("ABS(COALESCE(hp.net_result, 0)) >= %s * h.big_blind")
            params.append(abs(filters['min_result_bb']))
        if filters.get('max_result_bb') is not None:
            conditions.append("ABS(COALESCE(hp.net_result, 0)) <= %s * h.big_blind")
            params.append(abs(filters['max_result_bb']))
        if filters.get('showdown'):
            # Showdown = hand ended with a call (any street) OR river was reached
            # and the last action was a check (all remaining players checked down).
            # Also require Hero didn't fold.
            conditions.append("""
                EXISTS (
                    SELECT 1
                    FROM (
                        SELECT hx.action_type,
                               EXISTS (
                                   SELECT 1 FROM hand_actions hr
                                   WHERE hr.hand_id = hx.hand_id AND hr.street = 'river'
                               ) AS has_river
                        FROM hand_actions hx
                        WHERE hx.hand_id = h.hand_id
                        ORDER BY hx.action_sequence DESC
                        LIMIT 1
                    ) last_act
                    WHERE last_act.action_type = 'call'
                       OR (last_act.action_type = 'check' AND last_act.has_river)
                )
                AND NOT EXISTS (
                    SELECT 1 FROM hand_actions ha_fold
                    WHERE ha_fold.hand_id = h.hand_id
                      AND ha_fold.player_name = 'Hero'
                      AND ha_fold.action_type = 'fold'
                )""")
        if filters.get('opp_cards_known'):
            conditions.append(
                "EXISTS (SELECT 1 FROM hand_players hp3 "
                "WHERE hp3.hand_id = h.hand_id AND hp3.player_name != 'Hero' "
                "AND hp3.hole_cards IS NOT NULL AND hp3.hole_cards != '')")
        if filters.get('final_hand_populated'):
            conditions.append("hp.final_hand IS NOT NULL AND hp.final_hand != ''")
        if filters.get('ended_preflop'):
            conditions.append("COALESCE(h.board_cards, '') = ''")      # no flop dealt
        if filters.get('hero_folded_preflop'):
            conditions.append(
                "EXISTS (SELECT 1 FROM hand_actions ha "
                "WHERE ha.hand_id = h.hand_id AND ha.player_name = 'Hero' "
                "AND ha.street = 'preflop' AND ha.action_type = 'fold')")
        if filters.get('hero_saw_flop'):
            conditions.append(
                "NOT EXISTS (SELECT 1 FROM hand_actions ha "
                "WHERE ha.hand_id = h.hand_id AND ha.player_name = 'Hero' "
                "AND ha.street = 'preflop' AND ha.action_type = 'fold')")
        cat = filters.get('hand_category', '')
        if cat and cat != 'Any' and not cat.startswith('──'):
            r1 = "SUBSTRING(hp.hole_cards, 1, 1)"
            s1 = "SUBSTRING(hp.hole_cards, 2, 1)"
            r2 = "SUBSTRING(hp.hole_cards, 4, 1)"
            s2 = "SUBSTRING(hp.hole_cards, 5, 1)"
            broadway = "ANY(ARRAY['T','J','Q','K','A'])"
            if cat == 'Pocket Pairs':
                conditions.append(f"{r1} = {r2} AND hp.hole_cards IS NOT NULL")
            elif cat == 'Premium Pairs (AA-QQ)':
                conditions.append(f"{r1} = {r2} AND {r1} = ANY(ARRAY['A','K','Q'])")
            elif cat == 'Medium Pairs (JJ-77)':
                conditions.append(f"{r1} = {r2} AND {r1} = ANY(ARRAY['J','T','9','8','7'])")
            elif cat == 'Small Pairs (66-22)':
                conditions.append(f"{r1} = {r2} AND {r1} = ANY(ARRAY['6','5','4','3','2'])")
            elif cat == 'Suited':
                conditions.append(f"{s1} = {s2} AND {r1} != {r2}")
            elif cat == 'Suited Connectors':
                conditions.append(
                    f"{s1} = {s2} AND {r1} != {r2} AND "
                    f"ABS(STRPOS('23456789TJQKA', {r1}) - STRPOS('23456789TJQKA', {r2})) = 1")
            elif cat == 'Suited Aces':
                conditions.append(f"{s1} = {s2} AND ({r1} = 'A' OR {r2} = 'A') AND {r1} != {r2}")
            elif cat == 'Suited Kings':
                conditions.append(f"{s1} = {s2} AND ({r1} = 'K' OR {r2} = 'K') AND {r1} != {r2}")
            elif cat == 'Broadway Suited':
                conditions.append(
                    f"{s1} = {s2} AND {r1} = {broadway} AND {r2} = {broadway} AND {r1} != {r2}")
            elif cat == 'Offsuit':
                conditions.append(f"{s1} != {s2} AND {r1} != {r2}")
            elif cat == 'Broadway Offsuit':
                conditions.append(
                    f"{s1} != {s2} AND {r1} = {broadway} AND {r2} = {broadway} AND {r1} != {r2}")
            elif cat == 'Ace-x Offsuit':
                conditions.append(
                    f"{s1} != {s2} AND ({r1} = 'A' OR {r2} = 'A') AND {r1} != {r2}")
            elif cat == 'Broadway':
                conditions.append(f"{r1} = {broadway} AND {r2} = {broadway} AND {r1} != {r2}")
        hands = filters.get('hero_hands')
        if hands:
            # Hero's hole cards ("Ah,Kd") as a starting hand ("AKo"), higher rank first
            r1 = "SUBSTRING(hp.hole_cards, 1, 1)"
            s1 = "SUBSTRING(hp.hole_cards, 2, 1)"
            r2 = "SUBSTRING(hp.hole_cards, 4, 1)"
            s2 = "SUBSTRING(hp.hole_cards, 5, 1)"
            hi_first = f"STRPOS('23456789TJQKA', {r1}) >= STRPOS('23456789TJQKA', {r2})"
            conditions.append(
                f"(CASE WHEN {hi_first} THEN {r1} || {r2} ELSE {r2} || {r1} END"
                f" || CASE WHEN {r1} = {r2} THEN '' WHEN {s1} = {s2} THEN 's' ELSE 'o' END)"
                " = ANY(%s)")
            params.append(list(hands))
        pos = filters.get('hero_position', '')
        if pos and pos != 'Any':
            conditions.append(f"({PokerDatabase._POSITION_EXPR.strip()}) = %s")
            params.append(pos)
        # In position = Hero acts last postflop (judged on the flop); needs Hero to act on the flop
        ip = filters.get('hero_ip', '')
        if ip in ('ip', 'oop'):
            conditions.append(f"{PokerDatabase._HERO_FIRST_FLOP_SEQ} IS NOT NULL")
            conditions.append(("NOT " if ip == 'ip' else "") + PokerDatabase._OPP_ACTS_AFTER_HERO)
        result = filters.get('result', '')
        if result == 'Won':
            conditions.append("COALESCE(hp.net_result, 0) > 0")
        elif result == 'Lost':
            conditions.append("COALESCE(hp.net_result, 0) < 0")
        elif result == 'PFF':
            conditions.append(
                "COALESCE(hp.net_result, 0) = 0 AND hp.final_hand IS NULL "
                "AND EXISTS (SELECT 1 FROM hand_actions ha "
                "WHERE ha.hand_id = h.hand_id AND ha.player_name = 'Hero' "
                "AND ha.street = 'preflop' AND ha.action_type = 'fold')")
        num_players = filters.get('num_players', '')
        if num_players == '2 (HU)':
            conditions.append("h.max_players = 2")
        elif num_players == '6-max':
            conditions.append("h.max_players = 6")
        elif num_players == '6+':
            conditions.append("h.max_players > 6")
        opponent = filters.get('opponent', '')
        if opponent:
            # Hands where this opponent was seated (case-insensitive exact name)
            conditions.append(
                "EXISTS (SELECT 1 FROM hand_players hpo "
                "WHERE hpo.hand_id = h.hand_id AND hpo.player_name != 'Hero' "
                "AND LOWER(hpo.player_name) = LOWER(%s))")
            params.append(opponent)
        last_action = filters.get('last_action', '')
        street = filters.get('last_action_street', '')
        if filters.get('last_action_mode') == 'took' and last_action and last_action != 'none':
            # Hero made this action at some point (on the street, if one is given)
            street_cond = "AND a.street = %s" if street else ""
            conditions.append(
                "EXISTS (SELECT 1 FROM hand_actions a WHERE a.hand_id = h.hand_id "
                f"AND a.player_name = hp.player_name AND a.action_type = %s {street_cond})")
            params.append(last_action)
            if street:
                params.append(street)
        elif street:
            expr = PokerDatabase._street_last_action_expr(street).strip()
            if last_action:
                conditions.append(f"{expr} = %s")
                params.append(last_action)
            else:
                # Any action on that street = Hero acted on it
                conditions.append(f"{expr} <> 'none'")
        elif last_action:
            conditions.append(f"{PokerDatabase._LAST_ACTION_EXPR.strip()} = %s")
            params.append(last_action)
        won_street = (filters.get('hero_line') or {}).get('won')
        if won_street in PokerDatabase._STREETS:
            cond, cond_params = PokerDatabase._won_here_condition(won_street)
            conditions.append(cond)
            params.extend(cond_params)
            if filters['hero_line'].get('won_bet'):
                # ...by everyone folding to Hero's bet or raise on that street
                conditions.append(PokerDatabase._OPP_ALL_FOLDED_EXPR)
                conditions.append(
                    "EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                    "AND la.player_name = hp.player_name AND la.street = %s "
                    "AND la.action_type IN ('bet', 'raise'))")
                params.append(won_street)
        for line_street, line_action in (filters.get('hero_line') or {}).items():
            if line_street not in PokerDatabase._STREETS:
                continue
            if line_action in ('fold', 'check', 'call', 'bet', 'raise'):
                conditions.append(
                    "EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                    "AND la.player_name = hp.player_name AND la.street = %s AND la.action_type = %s)")
                params.extend([line_street, line_action])
            elif line_action == 'fold_to_raise':
                # Hero bet or raised, was raised (the only way Hero acts again), then folded
                conditions.append(
                    "EXISTS (SELECT 1 FROM hand_actions la WHERE la.hand_id = h.hand_id "
                    "AND la.player_name = hp.player_name AND la.street = %s AND la.action_type = 'fold' "
                    "AND EXISTS (SELECT 1 FROM hand_actions lb WHERE lb.hand_id = la.hand_id "
                    "AND lb.player_name = la.player_name AND lb.street = la.street "
                    "AND lb.action_sequence < la.action_sequence AND lb.action_type IN ('bet', 'raise')))")
                params.append(line_street)
            elif line_action in PokerDatabase._ENDED_LINE_VALUES and line_street != 'preflop':
                cond, cond_params = PokerDatabase._ended_before_condition(line_street, line_action)
                conditions.append(cond)
                params.extend(cond_params)
        max_bb = filters.get('max_action_bb')
        if max_bb:
            # Exclude hands where Hero makes a single action of one of these types
            # (call/bet/raise) of more than max_bb big blinds; raises count their 'to' size
            types = [t for t in filters.get('max_action_bb_types') or ('call', 'bet', 'raise')
                     if t in ('call', 'bet', 'raise')]
            # Optionally only on one street
            streets = [filters['max_action_bb_street']] if filters.get('max_action_bb_street') \
                else list(PokerDatabase._STREETS)
            conditions.append(
                "NOT EXISTS (SELECT 1 FROM hand_actions a WHERE a.hand_id = h.hand_id "
                "AND a.player_name = hp.player_name "
                "AND a.action_type = ANY(%s) AND a.street = ANY(%s) "
                "AND CASE WHEN a.action_type = 'raise' THEN COALESCE(a.total_bet, a.amount) "
                "ELSE a.amount END > %s * h.big_blind)")
            params.extend([types, streets, max_bb])
        return conditions, params


class PokerStatsQuery(PokerDatabase):
    """Queries for overall poker statistics."""

    def get_overall_stats(self, filters: Optional[Dict] = None) -> Dict:
        """Get overall poker statistics."""
        where_conditions, params = self._build_filter_conditions(filters)
        # For overall stats we want all hands, not just Hero's; use the hero filter
        # only to identify which player is Hero for profit aggregation.
        # Build date/result conditions without the player restriction.
        date_cond = ""
        date_params = []
        if filters:
            start_date = filters.get('start_date')
            end_date   = filters.get('end_date')
            if start_date and end_date and start_date > end_date:
                start_date, end_date = end_date, start_date
            if start_date:
                date_cond += " AND h.game_timestamp >= %s"
                date_params.append(start_date)
            if end_date:
                date_cond += " AND h.game_timestamp <= %s"
                date_params.append(end_date)

        # Hero-scoped conditions for the profit/hand-count sub-expressions
        hero_where_clause = " AND ".join(where_conditions)

        query = f"""
        SELECT
            COUNT(DISTINCT h.hand_id) as total_hands,
            COUNT(DISTINCT CASE WHEN hp.player_name = 'Hero' THEN h.hand_id END) as hero_hands,
            ROUND(SUM(CASE WHEN hp.player_name = 'Hero' THEN COALESCE(hp.net_result, 0) ELSE 0 END), 2) as total_profit,
            ROUND(AVG(CASE WHEN hp.player_name = 'Hero' THEN COALESCE(hp.net_result, 0) ELSE NULL END), 2) as avg_profit_per_hand,
            ROUND(AVG(h.pot_size), 2) as avg_pot_size,
            ROUND(SUM(CASE WHEN hp.player_name = 'Hero' THEN {self._HERO_RAKE_EXPR} ELSE 0 END), 2) as rake_paid,
            COUNT(DISTINCT h.table_name) as tables_played,
            MIN(h.game_timestamp) as first_hand,
            MAX(h.game_timestamp) as last_hand
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {hero_where_clause}
        """

        rows = self.execute_query(query, tuple(params))
        if not rows:
            return {}

        row = rows[0]
        return {
            'total_hands': int(row.get('total_hands') or 0),
            'hero_hands': int(row.get('hero_hands') or 0),
            'total_profit': float(row.get('total_profit') or 0),
            'avg_profit_per_hand': float(row.get('avg_profit_per_hand') or 0),
            'avg_pot_size': float(row.get('avg_pot_size') or 0),
            'rake_paid': float(row.get('rake_paid') or 0),
            'profit_before_rake': float(row.get('total_profit') or 0) + float(row.get('rake_paid') or 0),
            'tables_played': int(row.get('tables_played') or 0),
            'first_hand': row.get('first_hand'),
            'last_hand': row.get('last_hand')
        }

    def get_street_statistics(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Get statistics by street where Hero acted."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH hero_actions AS (
            SELECT
                h.hand_id,
                hp.net_result,
                {self._HERO_RAKE_EXPR} AS rake_paid,
                ha.street,
                ha.action_type,
                ROW_NUMBER() OVER (PARTITION BY h.hand_id ORDER BY ha.action_sequence DESC) as last_action
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            JOIN hand_actions ha ON h.hand_id = ha.hand_id
            WHERE {where_clause} AND ha.player_name = 'Hero'
        )
        SELECT
            street,
            COUNT(*) as hands,
            COUNT(CASE WHEN net_result > 0 THEN 1 END) as wins,
            COUNT(CASE WHEN net_result < 0 THEN 1 END) as losses,
            ROUND(SUM(net_result), 2) as total_result,
            ROUND(SUM(rake_paid), 2) as rake_paid,
            ROUND(AVG(net_result), 2) as avg_result
        FROM hero_actions
        WHERE last_action = 1
        GROUP BY street
        ORDER BY
            CASE street
                WHEN 'preflop' THEN 1
                WHEN 'flop' THEN 2
                WHEN 'turn' THEN 3
                WHEN 'river' THEN 4
                ELSE 5
            END
        """
        return self.execute_query(query, tuple(params))


class HeroAnalysisQuery(PokerDatabase):
    """Queries for Hero-specific analysis."""

    def get_hero_summary(self, filters: Optional[Dict] = None) -> Dict:
        """Get Hero's overall performance summary."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        SELECT
            COUNT(*) as total_hands,
            COUNT(CASE WHEN COALESCE(hp.net_result, 0) > 0 THEN 1 END) as winning_hands,
            COUNT(CASE WHEN COALESCE(hp.net_result, 0) < 0 THEN 1 END) as losing_hands,
            COUNT(CASE WHEN COALESCE(hp.net_result, 0) = 0 THEN 1 END) as break_even_hands,
            ROUND(SUM(COALESCE(hp.net_result, 0)), 2) as total_profit,
            ROUND(AVG(COALESCE(hp.net_result, 0)), 2) as avg_profit_per_hand,
            ROUND(100.0 * COUNT(CASE WHEN COALESCE(hp.net_result, 0) > 0 THEN 1 END) / NULLIF(COUNT(*), 0), 1) as win_rate,
            MAX(COALESCE(hp.net_result, 0)) as biggest_win,
            MIN(COALESCE(hp.net_result, 0)) as biggest_loss,
            ROUND(SUM({self._HERO_RAKE_EXPR}), 2) as rake_paid,
            COUNT(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM hand_actions pa WHERE pa.hand_id = h.hand_id
                AND pa.player_name = hp.player_name AND pa.street = 'preflop'
                AND pa.action_type IN ('call', 'bet', 'raise'))) as vpip_hands,
            COUNT(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM hand_actions pa WHERE pa.hand_id = h.hand_id
                AND pa.player_name = hp.player_name AND pa.street = 'preflop'
                AND pa.action_type IN ('bet', 'raise'))) as pfr_hands,
            COUNT(*) FILTER (WHERE {self._HERO_WON_STREET_EXPR} = 'preflop' AND EXISTS (
                SELECT 1 FROM hand_actions pa WHERE pa.hand_id = h.hand_id
                AND pa.player_name = hp.player_name AND pa.street = 'preflop'
                AND pa.action_type IN ('bet', 'raise'))) as pfr_won_hands
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause}
        """

        rows = self.execute_query(query, tuple(params))
        if not rows:
            return {}

        row = rows[0]
        return {
            'total_hands': int(row.get('total_hands') or 0),
            'winning_hands': int(row.get('winning_hands') or 0),
            'losing_hands': int(row.get('losing_hands') or 0),
            'break_even_hands': int(row.get('break_even_hands') or 0),
            'total_profit': float(row.get('total_profit') or 0),
            'avg_profit_per_hand': float(row.get('avg_profit_per_hand') or 0),
            'win_rate': float(row.get('win_rate') or 0),
            'biggest_win': float(row.get('biggest_win') or 0),
            'biggest_loss': float(row.get('biggest_loss') or 0),
            'rake_paid': float(row.get('rake_paid') or 0),
            'profit_before_rake': float(row.get('total_profit') or 0) + float(row.get('rake_paid') or 0),
            'vpip_hands': int(row.get('vpip_hands') or 0),
            'pfr_hands': int(row.get('pfr_hands') or 0),
            'pfr_won_hands': int(row.get('pfr_won_hands') or 0),
        }

    def get_starting_hands_performance(self, limit: int = 20, filters: Optional[Dict] = None) -> List[Dict]:
        """Get performance by starting hand."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        SELECT
            hp.hole_cards,
            COUNT(*) as hands_played,
            COUNT(CASE WHEN hp.net_result > 0 THEN 1 END) as wins,
            ROUND(SUM(hp.net_result), 2) as total_profit,
            ROUND(SUM({self._HERO_RAKE_EXPR}), 2) as rake_paid,
            ROUND(AVG(hp.net_result), 2) as avg_profit,
            ROUND(100.0 * COUNT(CASE WHEN hp.net_result > 0 THEN 1 END) / COUNT(*), 1) as win_rate
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause} AND hp.hole_cards IS NOT NULL AND hp.hole_cards != ''
        GROUP BY hp.hole_cards
        HAVING COUNT(*) >= 3
        ORDER BY total_profit DESC
        LIMIT {limit}
        """
        return self.execute_query(query, tuple(params))

    def get_profit_over_time(self, period: str = 'day', filters: Optional[Dict] = None) -> List[Dict]:
        """Get cumulative profit over time."""
        if period not in ('day', 'week', 'month'):
            period = 'day'
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        SELECT
            DATE_TRUNC('{period}', h.game_timestamp) as period,
            COUNT(*) as hands,
            ROUND(SUM(hp.net_result), 2) as profit,
            ROUND(SUM(SUM(hp.net_result)) OVER (ORDER BY DATE_TRUNC('{period}', h.game_timestamp)), 2) as cumulative_profit
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause}
        GROUP BY DATE_TRUNC('{period}', h.game_timestamp)
        ORDER BY period
        """
        return self.execute_query(query, tuple(params))

    def get_action_patterns_by_street(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Get Hero's action patterns by street with win/loss breakdown."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH hero_street_actions AS (
            SELECT
                h.hand_id,
                ha.street,
                ha.action_type,
                hp.net_result,
                CASE
                    WHEN hp.net_result > 0 THEN 'Win'
                    WHEN hp.net_result < 0 THEN 'Loss'
                    ELSE 'Push'
                END as result_category
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            JOIN hand_actions ha ON h.hand_id = ha.hand_id AND ha.player_name = 'Hero'
            WHERE {where_clause}
        )
        SELECT
            street,
            action_type,
            result_category,
            COUNT(*) as action_count,
            ROUND(AVG(net_result), 2) as avg_result,
            ROUND(SUM(net_result), 2) as total_result
        FROM hero_street_actions
        GROUP BY street, action_type, result_category
        ORDER BY
            CASE street
                WHEN 'preflop' THEN 1
                WHEN 'flop' THEN 2
                WHEN 'turn' THEN 3
                WHEN 'river' THEN 4
                ELSE 5
            END,
            action_type,
            result_category
        """
        return self.execute_query(query, params)

    def get_bet_when_checked_to(self, filters: Optional[Dict] = None) -> List[Dict]:
        """For each postflop street: opportunities where no prior bet/raise, and how often Hero bets."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_postflop AS (
            SELECT ha.hand_id, ha.street, ha.action_sequence, ha.action_type
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.street IN ('flop', 'turn', 'river')
              AND ha.action_type IN ('bet', 'check')
        ),
        checked_to AS (
            SELECT hp2.hand_id, hp2.street, hp2.action_type
            FROM hero_postflop hp2
            WHERE NOT EXISTS (
                SELECT 1 FROM hand_actions ha2
                WHERE ha2.hand_id = hp2.hand_id
                  AND ha2.street = hp2.street
                  AND ha2.action_sequence < hp2.action_sequence
                  AND ha2.action_type IN ('bet', 'raise')
            )
        )
        SELECT
            street,
            COUNT(*) AS opportunities,
            SUM(CASE WHEN action_type = 'bet' THEN 1 ELSE 0 END) AS bets,
            ROUND(SUM(CASE WHEN action_type = 'bet' THEN 1 ELSE 0 END) * 100.0 / COUNT(*), 1) AS bet_pct
        FROM checked_to
        GROUP BY street
        ORDER BY
            CASE street WHEN 'flop' THEN 1 WHEN 'turn' THEN 2 WHEN 'river' THEN 3 END
        """
        return self.execute_query(query, tuple(params))

    def get_cbet_stats(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Continuation bet stats per postflop street after Hero raised preflop.
        Opportunity = Hero's first action on that street was bet or check (no prior aggression).
        Cbet = Hero's first action was a bet."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_pf_raiser AS (
            SELECT DISTINCT ha.hand_id
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.street = 'preflop'
              AND ha.action_type = 'raise'
        ),
        hero_first_postflop AS (
            SELECT DISTINCT ON (ha.hand_id, ha.street)
                   ha.hand_id, ha.street, ha.action_type
            FROM hand_actions ha
            JOIN hero_pf_raiser pfr ON ha.hand_id = pfr.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.street IN ('flop', 'turn', 'river')
            ORDER BY ha.hand_id, ha.street, ha.action_sequence
        )
        SELECT
            street,
            COUNT(*) FILTER (WHERE action_type IN ('bet', 'check')) AS opportunities,
            COUNT(*) FILTER (WHERE action_type = 'bet')             AS cbets,
            ROUND(
                COUNT(*) FILTER (WHERE action_type = 'bet') * 100.0 /
                NULLIF(COUNT(*) FILTER (WHERE action_type IN ('bet', 'check')), 0),
                1
            ) AS cbet_pct
        FROM hero_first_postflop
        GROUP BY street
        ORDER BY CASE street WHEN 'flop' THEN 1 WHEN 'turn' THEN 2 WHEN 'river' THEN 3 END
        """
        return self.execute_query(query, tuple(params))

    def get_barrel_stats(self, filters: Optional[Dict] = None) -> List[Dict]:
        """How often Hero bets the next street after having bet the previous street.
        Turn row = flop-bet → turn-bet%; River row = turn-bet → river-bet%.
        Opportunity requires Hero's first action on the next street was bet or check
        (i.e. no prior aggression — Hero had the option to be the aggressor)."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_first_action AS (
            SELECT DISTINCT ON (ha.hand_id, ha.street)
                   ha.hand_id, ha.street, ha.action_type
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.street IN ('flop', 'turn', 'river')
            ORDER BY ha.hand_id, ha.street, ha.action_sequence
        ),
        barrel_opps AS (
            SELECT
                nxt.street,
                nxt.action_type AS next_action
            FROM hero_first_action prev
            JOIN hero_first_action nxt ON prev.hand_id = nxt.hand_id
            WHERE prev.action_type = 'bet'
              AND (   (prev.street = 'flop'  AND nxt.street = 'turn')
                   OR (prev.street = 'turn'  AND nxt.street = 'river'))
              AND nxt.action_type IN ('bet', 'check')
        )
        SELECT
            street,
            COUNT(*) AS opportunities,
            COUNT(*) FILTER (WHERE next_action = 'bet') AS barrels,
            ROUND(
                COUNT(*) FILTER (WHERE next_action = 'bet') * 100.0 / COUNT(*),
                1
            ) AS barrel_pct
        FROM barrel_opps
        GROUP BY street
        ORDER BY CASE street WHEN 'turn' THEN 1 WHEN 'river' THEN 2 END
        """
        return self.execute_query(query, tuple(params))

    def get_call_continuation_stats(self, filters: Optional[Dict] = None) -> List[Dict]:
        """How often Hero calls again on the next street after having called the previous street.
        Turn row = called flop → call% facing bet on turn.
        River row = called turn → call% facing bet on river.
        Opportunity requires Hero faces a bet (first action is call/fold/raise, not bet/check)."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_first_action AS (
            SELECT DISTINCT ON (ha.hand_id, ha.street)
                   ha.hand_id, ha.street, ha.action_type
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.street IN ('flop', 'turn', 'river')
            ORDER BY ha.hand_id, ha.street, ha.action_sequence
        ),
        call_opps AS (
            SELECT
                nxt.street,
                nxt.action_type AS next_action
            FROM hero_first_action prev
            JOIN hero_first_action nxt ON prev.hand_id = nxt.hand_id
            WHERE prev.action_type = 'call'
              AND (   (prev.street = 'flop'  AND nxt.street = 'turn')
                   OR (prev.street = 'turn'  AND nxt.street = 'river'))
              AND nxt.action_type IN ('call', 'fold', 'raise')
        )
        SELECT
            street,
            COUNT(*) AS opportunities,
            COUNT(*) FILTER (WHERE next_action = 'call') AS calls,
            ROUND(
                COUNT(*) FILTER (WHERE next_action = 'call') * 100.0 / COUNT(*),
                1
            ) AS call_pct
        FROM call_opps
        GROUP BY street
        ORDER BY CASE street WHEN 'turn' THEN 1 WHEN 'river' THEN 2 END
        """
        return self.execute_query(query, tuple(params))

    def get_opponent_fold_to_bet(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Per street: when Hero bets, what % of the time do all opponents fold
        (no call or raise follows Hero's bet on that street)."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_bets AS (
            SELECT ha.hand_id, ha.street, ha.action_sequence
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.action_type = 'bet'
              AND ha.street IN ('preflop', 'flop', 'turn', 'river')
        ),
        bet_results AS (
            SELECT
                hb.street,
                CASE WHEN EXISTS (
                    SELECT 1 FROM hand_actions ha2
                    WHERE ha2.hand_id = hb.hand_id
                      AND ha2.street = hb.street
                      AND ha2.action_sequence > hb.action_sequence
                      AND ha2.player_name != 'Hero'
                      AND ha2.action_type IN ('call', 'raise')
                ) THEN 0 ELSE 1 END AS all_folded
            FROM hero_bets hb
        )
        SELECT
            street,
            COUNT(*)        AS bets,
            SUM(all_folded) AS folds,
            ROUND(SUM(all_folded) * 100.0 / COUNT(*), 1) AS fold_pct
        FROM bet_results
        GROUP BY street
        ORDER BY CASE street
            WHEN 'preflop' THEN 1 WHEN 'flop' THEN 2
            WHEN 'turn'    THEN 3 WHEN 'river' THEN 4
        END
        """
        return self.execute_query(query, tuple(params))

    def get_street_tendencies(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Per street (preflop..river):

        fold_opps / folds     - Hero decisions facing a bet or raise, and how many were folds
        checked_opps / checked_bets - Hero's first decision with no bet yet and someone checked
                                before (preflop: no raise yet), and how many were a bet/raise
        bet_hands / bet_wins / bet_net - hands where Hero bet or raised, won (net > 0), net result
        bet_won_here - of bet_hands, everyone else folded on that street (Hero won, hand ended)
        raise_opps / raise_folds - Hero decisions after Hero had bet or raised on the street
                                (so Hero was raised), and how many were folds
        """
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH fh AS (
            SELECT h.hand_id, COALESCE(hp.net_result, 0) AS net_result,
                   {self._HERO_WON_STREET_EXPR} AS won_street
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero AS (
            SELECT ha.hand_id, ha.street, ha.action_sequence, ha.action_type, fh.net_result, fh.won_street,
                   ROW_NUMBER() OVER (PARTITION BY ha.hand_id, ha.street
                                      ORDER BY ha.action_sequence) = 1 AS is_first
            FROM hand_actions ha
            JOIN fh ON fh.hand_id = ha.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.action_type IN ('fold', 'check', 'call', 'bet', 'raise')
        ),
        ctx AS (
            SELECT hero.*,
                EXISTS (SELECT 1 FROM hand_actions o WHERE o.hand_id = hero.hand_id
                        AND o.street = hero.street AND o.action_sequence < hero.action_sequence
                        AND o.player_name <> 'Hero' AND o.action_type IN ('bet', 'raise')) AS facing,
                EXISTS (SELECT 1 FROM hand_actions o WHERE o.hand_id = hero.hand_id
                        AND o.street = hero.street AND o.action_sequence < hero.action_sequence
                        AND o.player_name <> 'Hero' AND o.action_type = 'check') AS prior_check,
                EXISTS (SELECT 1 FROM hand_actions o WHERE o.hand_id = hero.hand_id
                        AND o.street = hero.street AND o.action_sequence < hero.action_sequence
                        AND o.player_name = 'Hero' AND o.action_type IN ('bet', 'raise')) AS was_raised
            FROM hero
        ),
        bet_hands AS (
            SELECT DISTINCT hand_id, street, net_result, won_street
            FROM hero WHERE action_type IN ('bet', 'raise')
        ),
        per_street AS (
            SELECT street,
                COUNT(*) FILTER (WHERE facing) AS fold_opps,
                COUNT(*) FILTER (WHERE facing AND action_type = 'fold') AS folds,
                COUNT(*) FILTER (WHERE is_first AND NOT facing
                                 AND (street = 'preflop' OR prior_check)) AS checked_opps,
                COUNT(*) FILTER (WHERE is_first AND NOT facing
                                 AND (street = 'preflop' OR prior_check)
                                 AND action_type IN ('bet', 'raise')) AS checked_bets,
                COUNT(*) FILTER (WHERE was_raised) AS raise_opps,
                COUNT(*) FILTER (WHERE was_raised AND action_type = 'fold') AS raise_folds
            FROM ctx
            GROUP BY street
        ),
        bet_results AS (
            SELECT street,
                COUNT(*) AS bet_hands,
                COUNT(*) FILTER (WHERE net_result > 0) AS bet_wins,
                COUNT(*) FILTER (WHERE won_street = street) AS bet_won_here,
                ROUND(SUM(net_result), 2) AS bet_net
            FROM bet_hands
            GROUP BY street
        )
        SELECT ps.*, COALESCE(br.bet_hands, 0) AS bet_hands,
               COALESCE(br.bet_wins, 0) AS bet_wins, COALESCE(br.bet_net, 0) AS bet_net,
               COALESCE(br.bet_won_here, 0) AS bet_won_here
        FROM per_street ps
        LEFT JOIN bet_results br ON br.street = ps.street
        WHERE ps.street IN ('preflop', 'flop', 'turn', 'river')
        ORDER BY CASE ps.street WHEN 'preflop' THEN 1 WHEN 'flop' THEN 2
                                WHEN 'turn' THEN 3 WHEN 'river' THEN 4 END
        """
        return self.execute_query(query, tuple(params))

    def get_action_frequencies_by_street(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Get percentage of time Hero took each action on each street."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH filtered_hands AS (
            SELECT h.hand_id
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        hero_acts AS (
            SELECT ha.hand_id, ha.street, ha.action_type
            FROM hand_actions ha
            JOIN filtered_hands fh ON ha.hand_id = fh.hand_id
            WHERE ha.player_name = 'Hero'
              AND ha.action_type NOT IN ('post_sb', 'post_bb', 'post_ante')
        ),
        hero_actions AS (
            SELECT street, action_type, COUNT(*) AS action_count
            FROM hero_acts
            GROUP BY street, action_type
        ),
        street_totals AS (
            SELECT street, COUNT(*) AS total, COUNT(DISTINCT hand_id) AS hands
            FROM hero_acts
            GROUP BY street
        )
        SELECT
            ha.street,
            ha.action_type,
            ha.action_count,
            st.total AS street_total,
            st.hands AS street_hands,
            ROUND(ha.action_count * 100.0 / st.total, 1) AS pct
        FROM hero_actions ha
        JOIN street_totals st ON ha.street = st.street
        ORDER BY
            CASE ha.street
                WHEN 'preflop' THEN 1
                WHEN 'flop'    THEN 2
                WHEN 'turn'    THEN 3
                WHEN 'river'   THEN 4
                ELSE 5
            END,
            ha.action_count DESC
        """
        return self.execute_query(query, params)

    def get_street_reach(self, filters: Optional[Dict] = None) -> List[Dict]:
        """For each street: of the matching hands, how many Hero acted on, and why the rest
        had already ended for Hero.

        Per street row: total, acted, hero_folded (Hero folded on an earlier street),
        opp_folded (everyone else folded before the street was dealt, Hero won),
        no_action (street dealt but Hero didn't act: all-in earlier, or a walk preflop).
        acted + hero_folded + opp_folded + no_action = total.
        won_here (part of acted): Hero won the hand and this was the last street Hero acted on;
        won_here_fold of those, everyone else folded (the rest Hero won at showdown).
        """
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = ' AND '.join(where_conditions)
        query = f"""
        WITH fh AS (
            SELECT h.hand_id, hp.player_name,
                   COALESCE(array_length(string_to_array(NULLIF(h.board_cards, ''), ','), 1), 0) AS nboard,
                   -- only needed for hands Hero won (CASE skips the subquery otherwise)
                   CASE WHEN COALESCE(hp.net_result, 0) > 0
                        THEN {self._OPP_ALL_FOLDED_EXPR} ELSE FALSE END AS opp_all_folded,
                   COALESCE(hp.net_result, 0) > 0 AS hero_won
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        per AS (
            SELECT fh.hand_id, fh.nboard, fh.opp_all_folded, fh.hero_won,
                   MAX(CASE a.street WHEN 'preflop' THEN 1 WHEN 'flop' THEN 2
                                     WHEN 'turn' THEN 3 WHEN 'river' THEN 4 END) AS last_idx,
                   BOOL_OR(a.street = 'preflop') AS a1, BOOL_OR(a.street = 'flop') AS a2,
                   BOOL_OR(a.street = 'turn') AS a3,    BOOL_OR(a.street = 'river') AS a4,
                   MIN(CASE WHEN a.action_type = 'fold' THEN
                           CASE a.street WHEN 'preflop' THEN 1 WHEN 'flop' THEN 2
                                         WHEN 'turn' THEN 3 WHEN 'river' THEN 4 END END) AS fold_idx
            FROM fh
            LEFT JOIN hand_actions a ON a.hand_id = fh.hand_id AND a.player_name = fh.player_name
                                    AND a.action_type NOT IN ('post_sb', 'post_bb', 'post_ante')
            GROUP BY fh.hand_id, fh.nboard, fh.opp_all_folded, fh.hero_won
        ),
        flags AS (
            SELECT s.street, s.idx, p.nboard, p.fold_idx, s.need, p.last_idx, p.opp_all_folded, p.hero_won,
                   COALESCE(CASE s.idx WHEN 1 THEN p.a1 WHEN 2 THEN p.a2
                                       WHEN 3 THEN p.a3 ELSE p.a4 END, FALSE) AS acted
            FROM per p
            CROSS JOIN (VALUES ('preflop', 1, 0), ('flop', 2, 3), ('turn', 3, 4), ('river', 4, 5))
                 AS s(street, idx, need)
        )
        SELECT street,
               COUNT(*) AS total,
               COUNT(*) FILTER (WHERE acted) AS acted,
               COUNT(*) FILTER (WHERE acted AND last_idx = idx AND fold_idx IS NULL
                                AND hero_won) AS won_here,
               COUNT(*) FILTER (WHERE acted AND last_idx = idx AND fold_idx IS NULL
                                AND hero_won AND opp_all_folded) AS won_here_fold,
               COUNT(*) FILTER (WHERE NOT acted AND fold_idx < idx) AS hero_folded,
               COUNT(*) FILTER (WHERE NOT acted AND (fold_idx IS NULL OR fold_idx >= idx)
                                AND nboard < need) AS opp_folded,
               COUNT(*) FILTER (WHERE NOT acted AND (fold_idx IS NULL OR fold_idx >= idx)
                                AND nboard >= need) AS no_action
        FROM flags
        GROUP BY street, idx
        ORDER BY idx
        """
        return self.execute_query(query, tuple(params))

    def get_position_breakdown(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Get Hero's P&L broken down by position."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH positioned AS (
            SELECT
                hp.net_result,
                {self._HERO_RAKE_EXPR} AS rake_paid,
                {self._POSITION_EXPR} AS position
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        )
        SELECT
            position,
            {self._WIN_LOSS_COLUMNS}
        FROM positioned
        GROUP BY position
        ORDER BY {self._POSITION_ORDER}
        """
        return self.execute_query(query, tuple(params))

    # Shared aggregate columns over a set of Hero rows with a net_result column
    _WIN_LOSS_COLUMNS = """
            COUNT(*) AS hands,
            COUNT(CASE WHEN COALESCE(net_result, 0) > 0 THEN 1 END) AS wins,
            COUNT(CASE WHEN COALESCE(net_result, 0) < 0 THEN 1 END) AS losses,
            ROUND(100.0 * COUNT(CASE WHEN COALESCE(net_result, 0) > 0 THEN 1 END)
                  / NULLIF(COUNT(*), 0), 1) AS win_rate,
            ROUND(SUM(COALESCE(net_result, 0)), 2) AS total_profit,
            ROUND(SUM(rake_paid), 2) AS rake_paid,
            ROUND(AVG(COALESCE(net_result, 0)), 2) AS avg_profit
    """

    def get_last_action_stats(self, filters: Optional[Dict] = None) -> List[Dict]:
        """Get Hero's results grouped by Hero's last voluntary action in each hand.

        Blind posts are ignored; hands where Hero never acted (e.g. a walk in the BB)
        are grouped as 'none'.
        """
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH last_act AS (
            SELECT
                hp.net_result,
                {self._HERO_RAKE_EXPR} AS rake_paid,
                {self._LAST_ACTION_EXPR} AS last_action
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        )
        SELECT
            last_action,
            {self._WIN_LOSS_COLUMNS}
        FROM last_act
        GROUP BY last_action
        ORDER BY CASE last_action WHEN 'fold' THEN 0 WHEN 'check' THEN 1 WHEN 'call' THEN 2
                                  WHEN 'bet' THEN 3 WHEN 'raise' THEN 4 ELSE 5 END
        """
        return self.execute_query(query, tuple(params))

    def get_session_summary(self, session_gap_hours: int = 4, filters: Optional[Dict] = None) -> List[Dict]:
        """Group hands into sessions and summarise P&L per session."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH hero_ordered AS (
            SELECT h.hand_id, h.game_timestamp, hp.net_result AS hero_net_result,
                   {self._HERO_RAKE_EXPR} AS hero_rake
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
            ORDER BY h.game_timestamp
        ),
        with_prev AS (
            SELECT hand_id, game_timestamp, hero_net_result, hero_rake,
                LAG(game_timestamp) OVER (ORDER BY game_timestamp) AS prev_ts
            FROM hero_ordered
        ),
        session_starts AS (
            SELECT hand_id, game_timestamp, hero_net_result, hero_rake,
                CASE
                    WHEN prev_ts IS NULL
                      OR game_timestamp - prev_ts > INTERVAL '{session_gap_hours} hours'
                    THEN 1 ELSE 0
                END AS is_new_session
            FROM with_prev
        ),
        with_session_id AS (
            SELECT hand_id, game_timestamp, hero_net_result, hero_rake,
                SUM(is_new_session) OVER (
                    ORDER BY game_timestamp
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ) AS session_id
            FROM session_starts
        )
        SELECT
            session_id,
            MIN(game_timestamp) AS session_start,
            MAX(game_timestamp) AS session_end,
            COUNT(*) AS hands,
            COUNT(CASE WHEN COALESCE(hero_net_result, 0) > 0 THEN 1 END) AS wins,
            ROUND(SUM(COALESCE(hero_net_result, 0)), 2) AS total_profit,
            ROUND(SUM(hero_rake), 2) AS rake_paid,
            ROUND(AVG(COALESCE(hero_net_result, 0)), 2) AS avg_profit
        FROM with_session_id
        GROUP BY session_id
        ORDER BY session_start DESC
        """
        return self.execute_query(query, tuple(params))

    def get_opponent_stats(self, min_hands: int = 5, filters: Optional[Dict] = None) -> List[Dict]:
        """Get Hero's P&L against each opponent (min_hands together), plus the opponent's tendencies
        in those hands:

        vpip_hands       - hands where they called, bet or raised preflop (blind posts don't count)
        pfr_hands        - hands where they raised preflop
        fold_opps/folds  - their flop/turn/river decisions facing a bet or raise, and folds among them
        <street>_hands / <street>_bets - hands where they acted on the street, and bet or raised
        """
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH fh AS (
            SELECT h.hand_id, COALESCE(hp.net_result, 0) AS net_result,
                   {self._HERO_RAKE_EXPR} AS hero_rake
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
        ),
        base AS (
            SELECT
                o.player_name AS opponent,
                COUNT(*) AS hands_together,
                COUNT(*) FILTER (WHERE fh.net_result > 0) AS hero_wins,
                ROUND(100.0 * COUNT(*) FILTER (WHERE fh.net_result > 0) / NULLIF(COUNT(*), 0), 1)
                    AS hero_win_rate,
                ROUND(SUM(fh.net_result), 2) AS hero_profit_vs,
                ROUND(SUM(fh.hero_rake), 2) AS hero_rake_vs,
                ROUND(AVG(fh.net_result), 2) AS hero_avg_vs
            FROM fh
            JOIN hand_players o ON o.hand_id = fh.hand_id AND o.player_name != 'Hero'
            GROUP BY o.player_name
            HAVING COUNT(*) >= %s
        ),
        acts AS (
            -- every decision in these hands, with the number of bets/raises before it on the street
            SELECT a.hand_id, a.player_name, a.street, a.action_type,
                   COALESCE(SUM(CASE WHEN a.action_type IN ('bet', 'raise') THEN 1 ELSE 0 END) OVER (
                       PARTITION BY a.hand_id, a.street ORDER BY a.action_sequence
                       ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS prior_aggr
            FROM hand_actions a
            JOIN fh ON fh.hand_id = a.hand_id
            WHERE a.action_type IN ('fold', 'check', 'call', 'bet', 'raise')
        ),
        opp_acts AS (
            SELECT acts.* FROM acts JOIN base ON base.opponent = acts.player_name
        ),
        per_hand AS (
            SELECT hand_id, player_name,
                bool_or(street = 'preflop' AND action_type IN ('call', 'bet', 'raise')) AS vpip,
                bool_or(street = 'preflop' AND action_type IN ('bet', 'raise')) AS pfr,
                bool_or(street = 'flop')  AS flop_seen,
                bool_or(street = 'flop'  AND action_type IN ('bet', 'raise')) AS flop_bet,
                bool_or(street = 'turn')  AS turn_seen,
                bool_or(street = 'turn'  AND action_type IN ('bet', 'raise')) AS turn_bet,
                bool_or(street = 'river') AS river_seen,
                bool_or(street = 'river' AND action_type IN ('bet', 'raise')) AS river_bet
            FROM opp_acts
            GROUP BY hand_id, player_name
        ),
        tend AS (
            SELECT player_name,
                COUNT(*) FILTER (WHERE vpip) AS vpip_hands,
                COUNT(*) FILTER (WHERE pfr) AS pfr_hands,
                COUNT(*) FILTER (WHERE flop_seen)  AS flop_hands,
                COUNT(*) FILTER (WHERE flop_bet)   AS flop_bets,
                COUNT(*) FILTER (WHERE turn_seen)  AS turn_hands,
                COUNT(*) FILTER (WHERE turn_bet)   AS turn_bets,
                COUNT(*) FILTER (WHERE river_seen) AS river_hands,
                COUNT(*) FILTER (WHERE river_bet)  AS river_bets
            FROM per_hand
            GROUP BY player_name
        ),
        facing AS (
            SELECT player_name,
                COUNT(*) AS fold_opps,
                COUNT(*) FILTER (WHERE action_type = 'fold') AS folds
            FROM opp_acts
            WHERE street IN ('flop', 'turn', 'river') AND prior_aggr > 0
            GROUP BY player_name
        )
        SELECT base.*,
            COALESCE(t.vpip_hands, 0) AS vpip_hands, COALESCE(t.pfr_hands, 0) AS pfr_hands,
            COALESCE(f.fold_opps, 0) AS fold_opps, COALESCE(f.folds, 0) AS folds,
            COALESCE(t.flop_hands, 0) AS flop_hands, COALESCE(t.flop_bets, 0) AS flop_bets,
            COALESCE(t.turn_hands, 0) AS turn_hands, COALESCE(t.turn_bets, 0) AS turn_bets,
            COALESCE(t.river_hands, 0) AS river_hands, COALESCE(t.river_bets, 0) AS river_bets
        FROM base
        LEFT JOIN tend t ON t.player_name = base.opponent
        LEFT JOIN facing f ON f.player_name = base.opponent
        ORDER BY hands_together DESC
        """
        return self.execute_query(query, tuple(params) + (min_hands,))

    def get_opponent_names(self) -> List[str]:
        """All opponent names Hero has played with, most frequent first."""
        rows = self.execute_query("""
            SELECT hp_opp.player_name
            FROM hand_players hp_opp
            JOIN hand_players hp_hero ON hp_hero.hand_id = hp_opp.hand_id
                                     AND hp_hero.player_name = 'Hero'
            WHERE hp_opp.player_name != 'Hero'
            GROUP BY hp_opp.player_name
            ORDER BY COUNT(*) DESC
        """)
        return [r['player_name'] for r in rows]

    def get_top_opponents(self, limit: int = 5, filters: Optional[Dict] = None) -> Dict[str, List[Dict]]:
        """Get the opponents Hero has won the most from and lost the most to.

        Returns {'winners': [...], 'losers': [...]}, each row having
        opponent, hands_together and hero_profit_vs.
        """
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        base = f"""
        SELECT
            hp_opp.player_name AS opponent,
            COUNT(DISTINCT h.hand_id) AS hands_together,
            ROUND(SUM(COALESCE(hp.net_result, 0)), 2) AS hero_profit_vs
        FROM hands h
        JOIN hand_players hp     ON h.hand_id = hp.hand_id
        JOIN hand_players hp_opp ON hp_opp.hand_id = h.hand_id AND hp_opp.player_name != 'Hero'
        WHERE {where_clause}
        GROUP BY hp_opp.player_name
        """
        winners = self.execute_query(
            base + " HAVING SUM(COALESCE(hp.net_result, 0)) > 0 ORDER BY hero_profit_vs DESC LIMIT %s",
            tuple(params) + (limit,))
        losers = self.execute_query(
            base + " HAVING SUM(COALESCE(hp.net_result, 0)) < 0 ORDER BY hero_profit_vs ASC LIMIT %s",
            tuple(params) + (limit,))
        return {'winners': winners, 'losers': losers}


class HandBrowserQuery(PokerDatabase):
    """Queries for browsing individual hands."""

    SORT_MAP = {
        'date': 'h.game_timestamp',
        'blinds': 'h.big_blind',
        'hole_cards': 'hp.hole_cards',
        'board': 'h.board_cards',
        'result': 'COALESCE(hp.net_result, 0)',
        'pot_size': 'h.pot_size',
        'rake': 'hero_rake',
        'players': 'h.total_players',
        'type': 'result_type',
        'position': 'hero_position',
        'notes': 'CASE WHEN hn.hand_id IS NOT NULL THEN 1 ELSE 0 END',
    }

    def get_hands_list(self, limit: int = 100, offset: int = 0,
                       filters: Optional[Dict] = None,
                       sort_key: str = 'date',
                       sort_order: str = 'DESC') -> List[Dict]:
        """Get a list of hands with basic information."""

        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)

        order_col = self.SORT_MAP.get(sort_key, 'h.game_timestamp')
        if sort_order not in ('ASC', 'DESC'):
            sort_order = 'DESC'

        query = f"""
        SELECT
            h.hand_id,
            h.game_timestamp,
            h.table_name,
            hp.hole_cards,
            h.board_cards,
            hp.net_result,
            h.pot_size,
            ROUND({self._HERO_RAKE_EXPR}, 2) AS hero_rake,
            h.total_players,
            h.max_players,
            hp.final_hand,
            h.small_blind,
            h.big_blind,
            {self._POSITION_EXPR} AS hero_position,
            {self._IS_EXCLUDED_EXPR} AS is_excluded,
            CASE
                WHEN hp.net_result > 0 THEN 'WIN'
                WHEN hp.net_result < 0 THEN 'LOSS'
                ELSE 'PUSH'
            END as result_type
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        LEFT JOIN hand_notes hn ON hn.hand_id = h.hand_id
        WHERE {where_clause}
        ORDER BY {order_col} {sort_order}
        LIMIT {limit} OFFSET {offset}
        """

        return self.execute_query(query, tuple(params))

    def get_hands_summary(self, filters: Optional[Dict] = None) -> Dict:
        """Get total count and net result for all hands matching filters."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)

        query = f"""
        SELECT
            COUNT(*) as total_hands,
            ROUND(COALESCE(SUM(hp.net_result), 0), 2) as total_net,
            ROUND(COALESCE(AVG(hp.net_result), 0), 2) as avg_net,
            ROUND(COALESCE(SUM({self._HERO_RAKE_EXPR}), 0), 2) as total_rake,
            COUNT(CASE WHEN COALESCE(hp.net_result, 0) > 0 THEN 1 END) as winning_hands,
            COUNT(CASE WHEN COALESCE(hp.net_result, 0) < 0 THEN 1 END) as losing_hands
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause}
        """
        rows = self.execute_query(query, tuple(params))
        if not rows:
            return {'total_hands': 0, 'total_net': 0.0, 'avg_net': 0.0, 'total_rake': 0.0,
                    'winning_hands': 0, 'losing_hands': 0}
        r = rows[0]
        return {
            'total_hands': int(r.get('total_hands') or 0),
            'total_net': float(r.get('total_net') or 0),
            'avg_net': float(r.get('avg_net') or 0),
            'total_rake': float(r.get('total_rake') or 0),
            'winning_hands': int(r.get('winning_hands') or 0),
            'losing_hands': int(r.get('losing_hands') or 0),
        }

    def get_hands_count(self, filters: Optional[Dict] = None) -> int:
        """Get total count of hands matching filters."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)

        query = f"""
        SELECT COUNT(*) as total
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause}
        """

        rows = self.execute_query(query, tuple(params))
        if rows:
            return int(rows[0].get('total', 0))
        return 0

    def get_all_hand_ids(self, filters: Optional[Dict] = None,
                         sort_key: str = 'date',
                         sort_order: str = 'DESC') -> List[str]:
        """Get all hand IDs matching filters, in sort order (no pagination)."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        order_col = self.SORT_MAP.get(sort_key, 'h.game_timestamp')
        if sort_order not in ('ASC', 'DESC'):
            sort_order = 'DESC'

        query = f"""
        SELECT h.hand_id
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        LEFT JOIN hand_notes hn ON hn.hand_id = h.hand_id
        WHERE {where_clause}
        ORDER BY {order_col} {sort_order}
        """
        rows = self.execute_query(query, tuple(params))
        return [str(r['hand_id']) for r in rows]

    def get_hand_details(self, hand_id: str) -> Dict:
        """Get detailed information for a specific hand."""

        # Get basic hand info
        hand_query = """
        SELECT * FROM hands WHERE hand_id = %s
        """
        hand_rows = self.execute_query(hand_query, (hand_id,))

        # Get players info
        players_query = """
        SELECT * FROM hand_players WHERE hand_id = %s ORDER BY seat_number
        """
        players_rows = self.execute_query(players_query, (hand_id,))

        # Get actions
        actions_query = """
        SELECT * FROM hand_actions WHERE hand_id = %s ORDER BY action_sequence
        """
        actions_rows = self.execute_query(actions_query, (hand_id,))

        return {
            'hand_info': hand_rows[0] if hand_rows else {},
            'players': players_rows,
            'actions': actions_rows
        }


class RiverAnalysisQuery(PokerDatabase):
    """Queries for river hand analysis."""

    def get_river_summary(self, filters: Optional[Dict] = None) -> Dict:
        """Get summary of Hero's river performance."""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)
        query = f"""
        WITH river_hands AS (
            SELECT
                h.hand_id,
                hp.net_result,
                h.pot_size,
                NOT EXISTS (
                    SELECT 1 FROM hand_actions ha
                    WHERE ha.hand_id = h.hand_id
                    AND ha.player_name = 'Hero'
                    AND ha.action_type = 'fold'
                ) as went_to_showdown
            FROM hands h
            JOIN hand_players hp ON h.hand_id = hp.hand_id
            WHERE {where_clause}
                AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4
        )
        SELECT
            COUNT(*) as total_river_hands,
            COUNT(CASE WHEN went_to_showdown THEN 1 END) as showdown_hands,
            COUNT(CASE WHEN NOT went_to_showdown THEN 1 END) as folded_hands,
            COUNT(CASE WHEN went_to_showdown AND net_result > 0 THEN 1 END) as showdown_wins,
            COUNT(CASE WHEN went_to_showdown AND net_result < 0 THEN 1 END) as showdown_losses,
            ROUND(SUM(CASE WHEN went_to_showdown THEN net_result ELSE 0 END), 2) as showdown_profit,
            ROUND(SUM(CASE WHEN NOT went_to_showdown THEN net_result ELSE 0 END), 2) as fold_losses
        FROM river_hands
        """

        rows = self.execute_query(query, tuple(params))
        if not rows:
            return {}

        row = rows[0]
        return {
            'total_river_hands': int(row.get('total_river_hands') or 0),
            'showdown_hands': int(row.get('showdown_hands') or 0),
            'folded_hands': int(row.get('folded_hands') or 0),
            'showdown_wins': int(row.get('showdown_wins') or 0),
            'showdown_losses': int(row.get('showdown_losses') or 0),
            'showdown_profit': float(row.get('showdown_profit') or 0),
            'fold_losses': float(row.get('fold_losses') or 0)
        }

    def get_river_hands(self, result_type: str = 'all', filters: Optional[Dict] = None) -> List[Dict]:
        """Get river hands data. result_type: 'all', 'wins', 'losses'"""
        where_conditions, params = self._build_filter_conditions(filters)
        where_clause = " AND ".join(where_conditions)

        result_filter = ""
        if result_type == 'wins':
            result_filter = "AND hp.net_result > 0"
        elif result_type == 'losses':
            result_filter = "AND hp.net_result < 0"

        query = f"""
        SELECT
            h.hand_id,
            h.game_timestamp,
            hp.hole_cards,
            h.board_cards,
            hp.net_result,
            h.pot_size,
            hp.final_hand,
            CASE
                WHEN hp.net_result > 0 THEN 'WIN'
                WHEN hp.net_result < 0 THEN 'LOSS'
                ELSE 'PUSH'
            END as result_type
        FROM hands h
        JOIN hand_players hp ON h.hand_id = hp.hand_id
        WHERE {where_clause}
            AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4
            AND NOT EXISTS (
                SELECT 1 FROM hand_actions ha
                WHERE ha.hand_id = h.hand_id
                AND ha.player_name = 'Hero'
                AND ha.action_type = 'fold'
            )
            {result_filter}
        ORDER BY h.game_timestamp DESC
        """

        return self.execute_query(query, tuple(params))


class OpponentAnalysisQuery(PokerDatabase):
    """Queries for opponent showdown data used by hand range estimation."""

    def get_opponent_showdown_hands(self, player_name: str,
                                    position: Optional[str] = None) -> List[Dict]:
        """Get all showdown hands for a specific opponent.

        Returns list of dicts with hole_cards, seat_number, button_seat,
        net_result, and first preflop action type.
        """
        query = f"""
        SELECT
            hp.hole_cards,
            hp.seat_number,
            h.button_seat,
            hp.net_result,
            h.total_players,
            (
                SELECT ha.action_type
                FROM hand_actions ha
                WHERE ha.hand_id = h.hand_id
                  AND ha.player_name = hp.player_name
                  AND ha.street = 'preflop'
                  AND ha.action_type NOT IN ('post_sb', 'post_bb')
                ORDER BY ha.action_sequence
                LIMIT 1
            ) AS first_preflop_action
        FROM hand_players hp
        JOIN hands h ON h.hand_id = hp.hand_id
        WHERE hp.player_name = %s
          AND hp.hole_cards IS NOT NULL
          AND hp.hole_cards != ''
          AND NOT {self._IS_EXCLUDED_EXPR}
        ORDER BY h.game_timestamp DESC
        """
        return self.execute_query(query, (player_name,))

    def get_aggregate_showdown_by_action(self, preflop_action: str) -> List[Dict]:
        """Get frequency distribution of showdown hands by canonical hand
        for all non-Hero players who took a given preflop action.

        Returns list of dicts with hole_cards and count.
        """
        query = f"""
        SELECT
            hp.hole_cards,
            COUNT(*) as count
        FROM hand_players hp
        JOIN hands h ON h.hand_id = hp.hand_id
        JOIN hand_actions ha ON ha.hand_id = h.hand_id
                            AND ha.player_name = hp.player_name
        WHERE hp.player_name != 'Hero'
          AND hp.hole_cards IS NOT NULL
          AND hp.hole_cards != ''
          AND ha.street = 'preflop'
          AND ha.action_type = %s
          AND ha.action_type NOT IN ('post_sb', 'post_bb')
          AND NOT {self._IS_EXCLUDED_EXPR}
        GROUP BY hp.hole_cards
        ORDER BY count DESC
        """
        return self.execute_query(query, (preflop_action,))


class ExcludedHandsQuery(PokerDatabase):
    """Mark hands as excluded from (or restore them to) all results."""

    def set_excluded(self, hand_ids: List[str], excluded: bool) -> int:
        """Exclude or restore hand_ids. Returns the number of hands changed."""
        if not hand_ids:
            return 0
        with psycopg2.connect(self.connection_string) as conn:
            with conn.cursor() as cur:
                if excluded:
                    cur.execute("""
                        INSERT INTO excluded_hands (hand_id)
                        SELECT UNNEST(%s::varchar[])
                        ON CONFLICT (hand_id) DO NOTHING
                    """, (list(hand_ids),))
                else:
                    cur.execute("DELETE FROM excluded_hands WHERE hand_id = ANY(%s)",
                                (list(hand_ids),))
                changed = cur.rowcount
            conn.commit()
        return changed

    def get_excluded_count(self) -> int:
        rows = self.execute_query("SELECT COUNT(*) AS n FROM excluded_hands")
        return rows[0]['n'] if rows else 0


class HandNotesQuery(PokerDatabase):
    """Save and load AI-generated notes for hands."""

    def ensure_table(self):
        """Create hand_notes table if it doesn't exist."""
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS hand_notes (
                            hand_id VARCHAR(50) PRIMARY KEY
                                REFERENCES hands(hand_id) ON DELETE CASCADE,
                            note_text TEXT NOT NULL DEFAULT '',
                            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                        )
                    """)
                conn.commit()
            return True
        except Exception as e:
            self.logger.error(f"ensure_table failed: {e}")
            return False

    def save_note(self, hand_id: str, note_text: str) -> bool:
        """Insert or update the note for a hand. Returns True on success."""
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO hand_notes (hand_id, note_text, updated_at)
                        VALUES (%s, %s, CURRENT_TIMESTAMP)
                        ON CONFLICT (hand_id) DO UPDATE
                            SET note_text  = EXCLUDED.note_text,
                                updated_at = CURRENT_TIMESTAMP
                    """, (hand_id, note_text))
                conn.commit()
            return True
        except Exception as e:
            self.logger.error(f"save_note failed: {e}")
            return False

    def load_note(self, hand_id: str) -> Optional[str]:
        """Return the note text for a hand, or None if none exists."""
        rows = self.execute_query(
            "SELECT note_text FROM hand_notes WHERE hand_id = %s", (hand_id,))
        return rows[0]['note_text'] if rows else None

    def get_noted_hand_ids(self, hand_ids: List[str]) -> set:
        """Return the subset of hand_ids that have saved notes."""
        if not hand_ids:
            return set()
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT hand_id FROM hand_notes WHERE hand_id = ANY(%s)",
                        (hand_ids,))
                    return {row[0] for row in cur.fetchall()}
        except Exception as e:
            self.logger.error(f"get_noted_hand_ids failed: {e}")
            return set()