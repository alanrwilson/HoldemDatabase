-- Query to show hands where Hero saw the river with net results
-- This identifies hands where Hero was involved through all betting rounds

SELECT
    h.hand_id,
    h.game_timestamp,
    h.table_name,
    hp.hole_cards,
    h.board_cards,
    hp.starting_stack,
    hp.ending_stack,
    hp.net_result,
    h.pot_size,
    h.rake,
    -- Count Hero's actions to verify participation
    (SELECT COUNT(*)
     FROM hand_actions ha
     WHERE ha.hand_id = h.hand_id
     AND ha.player_name = 'Hero') as hero_actions,
    -- Show if Hero folded at any point
    CASE
        WHEN EXISTS (
            SELECT 1 FROM hand_actions ha
            WHERE ha.hand_id = h.hand_id
            AND ha.player_name = 'Hero'
            AND ha.action_type = 'fold'
        ) THEN 'Folded'
        ELSE 'Went to Showdown'
    END as outcome_type
FROM hands h
JOIN hand_players hp ON h.hand_id = hp.hand_id
WHERE hp.player_name = 'Hero'
    -- Only hands where board has 5 cards (river was dealt)
    AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4  -- 4 commas = 5 cards
    -- Hero didn't fold (stayed until river)
    AND NOT EXISTS (
        SELECT 1 FROM hand_actions ha
        WHERE ha.hand_id = h.hand_id
        AND ha.player_name = 'Hero'
        AND ha.action_type = 'fold'
    )
ORDER BY h.game_timestamp DESC;

-- Alternative query: All river hands (including folds) with more detail
SELECT
    h.hand_id,
    h.game_timestamp,
    hp.hole_cards,
    h.board_cards,
    hp.net_result,
    h.pot_size,
    -- Hero's final action on each street
    MAX(CASE WHEN ha.street = 'preflop' THEN ha.action_type END) as preflop_action,
    MAX(CASE WHEN ha.street = 'flop' THEN ha.action_type END) as flop_action,
    MAX(CASE WHEN ha.street = 'turn' THEN ha.action_type END) as turn_action,
    MAX(CASE WHEN ha.street = 'river' THEN ha.action_type END) as river_action,
    -- Streets where Hero was active
    CASE WHEN EXISTS (SELECT 1 FROM hand_actions ha2 WHERE ha2.hand_id = h.hand_id AND ha2.player_name = 'Hero' AND ha2.street = 'river')
         THEN 'Yes' ELSE 'No' END as acted_on_river
FROM hands h
JOIN hand_players hp ON h.hand_id = hp.hand_id
LEFT JOIN hand_actions ha ON h.hand_id = ha.hand_id AND ha.player_name = 'Hero'
WHERE hp.player_name = 'Hero'
    AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4  -- River was dealt
GROUP BY h.hand_id, h.game_timestamp, hp.hole_cards, h.board_cards, hp.net_result, h.pot_size
ORDER BY h.game_timestamp DESC;

-- Summary stats for Hero's river hands
SELECT
    COUNT(*) as total_river_hands,
    COUNT(CASE WHEN hp.net_result > 0 THEN 1 END) as winning_hands,
    COUNT(CASE WHEN hp.net_result < 0 THEN 1 END) as losing_hands,
    COUNT(CASE WHEN hp.net_result = 0 THEN 1 END) as break_even_hands,
    ROUND(SUM(hp.net_result), 2) as total_net_result,
    ROUND(AVG(hp.net_result), 2) as avg_net_per_hand,
    ROUND(AVG(h.pot_size), 2) as avg_pot_size
FROM hands h
JOIN hand_players hp ON h.hand_id = hp.hand_id
WHERE hp.player_name = 'Hero'
    AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4
    AND NOT EXISTS (
        SELECT 1 FROM hand_actions ha
        WHERE ha.hand_id = h.hand_id
        AND ha.player_name = 'Hero'
        AND ha.action_type = 'fold'
    );