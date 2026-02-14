-- Query to show which street Hero loses most money on
-- This analyzes Hero's losses by the street where Hero last acted before folding

WITH hero_fold_analysis AS (
    SELECT
        h.hand_id,
        h.game_timestamp,
        hp.hole_cards,
        h.board_cards,
        hp.net_result,
        -- Find the street where Hero folded
        (SELECT ha.street
         FROM hand_actions ha
         WHERE ha.hand_id = h.hand_id
         AND ha.player_name = 'Hero'
         AND ha.action_type = 'fold'
         LIMIT 1) as fold_street,
        -- Find Hero's last action street (even if not fold)
        (SELECT ha.street
         FROM hand_actions ha
         WHERE ha.hand_id = h.hand_id
         AND ha.player_name = 'Hero'
         ORDER BY ha.action_sequence DESC
         LIMIT 1) as last_action_street,
        -- Total amount Hero invested in the hand
        (SELECT COALESCE(SUM(ha.amount), 0)
         FROM hand_actions ha
         WHERE ha.hand_id = h.hand_id
         AND ha.player_name = 'Hero'
         AND ha.action_type IN ('bet', 'raise', 'call', 'post_sb', 'post_bb')) as total_invested
    FROM hands h
    JOIN hand_players hp ON h.hand_id = hp.hand_id
    WHERE hp.player_name = 'Hero'
    AND hp.net_result < 0  -- Only losing hands
)

-- Summary by fold street
SELECT
    COALESCE(fold_street, 'showdown') as street,
    COUNT(*) as hands_count,
    ROUND(SUM(ABS(net_result)), 2) as total_losses,
    ROUND(AVG(ABS(net_result)), 2) as avg_loss_per_hand,
    ROUND(AVG(total_invested), 2) as avg_invested_per_hand,
    -- Show percentage of total losses
    ROUND(100.0 * SUM(ABS(net_result)) / SUM(SUM(ABS(net_result))) OVER (), 1) as pct_of_total_losses
FROM hero_fold_analysis
GROUP BY COALESCE(fold_street, 'showdown')
ORDER BY total_losses DESC;

-- Detailed breakdown by street with examples
SELECT
    COALESCE(fold_street, 'showdown') as street,
    COUNT(*) as hands,
    ROUND(SUM(ABS(net_result)), 2) as losses,
    -- Show some example hands
    STRING_AGG(
        CASE WHEN hole_cards IS NOT NULL
        THEN hole_cards || ' (' || ROUND(ABS(net_result), 2) || ')'
        ELSE '(' || ROUND(ABS(net_result), 2) || ')'
        END,
        ', '
        ORDER BY ABS(net_result) DESC
    ) FILTER (WHERE ROW_NUMBER() OVER (PARTITION BY COALESCE(fold_street, 'showdown') ORDER BY ABS(net_result) DESC) <= 3) as top_3_losses
FROM hero_fold_analysis
GROUP BY COALESCE(fold_street, 'showdown')
ORDER BY losses DESC;

-- Alternative analysis: Losses by final board state
WITH street_mapping AS (
    SELECT
        h.hand_id,
        hp.net_result,
        hp.hole_cards,
        h.board_cards,
        CASE
            WHEN h.board_cards = '' OR h.board_cards IS NULL THEN 'preflop'
            WHEN LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 2 THEN 'flop'
            WHEN LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 3 THEN 'turn'
            WHEN LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4 THEN 'river'
            ELSE 'unknown'
        END as final_street,
        -- Check if Hero folded
        EXISTS (
            SELECT 1 FROM hand_actions ha
            WHERE ha.hand_id = h.hand_id
            AND ha.player_name = 'Hero'
            AND ha.action_type = 'fold'
        ) as hero_folded
    FROM hands h
    JOIN hand_players hp ON h.hand_id = hp.hand_id
    WHERE hp.player_name = 'Hero'
    AND hp.net_result < 0
)

SELECT
    final_street,
    COUNT(*) as losing_hands,
    COUNT(CASE WHEN hero_folded THEN 1 END) as folded_hands,
    COUNT(CASE WHEN NOT hero_folded THEN 1 END) as showdown_losses,
    ROUND(SUM(ABS(net_result)), 2) as total_losses,
    ROUND(AVG(ABS(net_result)), 2) as avg_loss
FROM street_mapping
GROUP BY final_street
ORDER BY
    CASE final_street
        WHEN 'preflop' THEN 1
        WHEN 'flop' THEN 2
        WHEN 'turn' THEN 3
        WHEN 'river' THEN 4
        ELSE 5
    END;

-- Hero's action patterns by street (wins vs losses)
SELECT
    ha.street,
    ha.action_type,
    COUNT(*) as action_count,
    COUNT(CASE WHEN hp.net_result > 0 THEN 1 END) as winning_hands,
    COUNT(CASE WHEN hp.net_result < 0 THEN 1 END) as losing_hands,
    COUNT(CASE WHEN hp.net_result = 0 THEN 1 END) as break_even,
    ROUND(AVG(hp.net_result), 2) as avg_result,
    ROUND(SUM(CASE WHEN hp.net_result < 0 THEN ABS(hp.net_result) ELSE 0 END), 2) as total_losses
FROM hand_actions ha
JOIN hand_players hp ON ha.hand_id = hp.hand_id
WHERE ha.player_name = 'Hero'
AND hp.player_name = 'Hero'
GROUP BY ha.street, ha.action_type
ORDER BY ha.street, total_losses DESC;