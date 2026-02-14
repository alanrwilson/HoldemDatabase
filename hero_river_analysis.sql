-- Hero's River Hands Analysis with Board Cards and Hand Descriptions
-- Shows winning and losing hands that went to showdown on the river

-- Function to describe poker hand strength (simplified version)
-- This would ideally be a stored function, but using CASE statements for compatibility

WITH river_hands AS (
    SELECT
        h.hand_id,
        h.game_timestamp,
        hp.hole_cards,
        h.board_cards,
        hp.net_result,
        hp.starting_stack,
        hp.ending_stack,
        h.pot_size,
        h.rake,
        -- Check if Hero went to showdown (didn't fold)
        NOT EXISTS (
            SELECT 1 FROM hand_actions ha
            WHERE ha.hand_id = h.hand_id
            AND ha.player_name = 'Hero'
            AND ha.action_type = 'fold'
        ) as went_to_showdown,
        -- Get Hero's final hand description if available
        hp.final_hand
    FROM hands h
    JOIN hand_players hp ON h.hand_id = hp.hand_id
    WHERE hp.player_name = 'Hero'
        -- Only hands where river was dealt (5 cards on board)
        AND LENGTH(h.board_cards) - LENGTH(REPLACE(h.board_cards, ',', '')) = 4
        -- Only hands where Hero didn't fold
        AND NOT EXISTS (
            SELECT 1 FROM hand_actions ha
            WHERE ha.hand_id = h.hand_id
            AND ha.player_name = 'Hero'
            AND ha.action_type = 'fold'
        )
),

hand_analysis AS (
    SELECT
        *,
        -- Categorize result
        CASE
            WHEN net_result > 0 THEN 'WIN'
            WHEN net_result < 0 THEN 'LOSS'
            ELSE 'PUSH'
        END as result_type,
        -- Split hole cards
        SPLIT_PART(hole_cards, ',', 1) as hole_card1,
        SPLIT_PART(hole_cards, ',', 2) as hole_card2,
        -- Split board cards
        SPLIT_PART(board_cards, ',', 1) as flop1,
        SPLIT_PART(board_cards, ',', 2) as flop2,
        SPLIT_PART(board_cards, ',', 3) as flop3,
        SPLIT_PART(board_cards, ',', 4) as turn_card,
        SPLIT_PART(board_cards, ',', 5) as river_card,
        -- Simple hand strength estimation based on final_hand text
        CASE
            WHEN final_hand LIKE '%royal flush%' THEN 'Royal Flush'
            WHEN final_hand LIKE '%straight flush%' THEN 'Straight Flush'
            WHEN final_hand LIKE '%four of a kind%' OR final_hand LIKE '%quads%' THEN 'Four of a Kind'
            WHEN final_hand LIKE '%full house%' THEN 'Full House'
            WHEN final_hand LIKE '%flush%' THEN 'Flush'
            WHEN final_hand LIKE '%straight%' THEN 'Straight'
            WHEN final_hand LIKE '%three of a kind%' OR final_hand LIKE '%trips%' THEN 'Three of a Kind'
            WHEN final_hand LIKE '%two pair%' THEN 'Two Pair'
            WHEN final_hand LIKE '%pair%' THEN 'One Pair'
            WHEN final_hand LIKE '%high card%' THEN 'High Card'
            ELSE 'Unknown'
        END as hand_strength_category
    FROM river_hands
)

-- Main Query: Hero's River Results with Hand Analysis
SELECT
    result_type,
    hand_id,
    TO_CHAR(game_timestamp, 'YYYY-MM-DD HH24:MI:SS') as hand_time,
    hole_cards as hero_hole_cards,
    board_cards,
    flop1 || ' ' || flop2 || ' ' || flop3 as flop,
    turn_card as turn,
    river_card as river,
    hand_strength_category as hero_hand,
    COALESCE(final_hand, 'No description available') as hand_description,
    ROUND(net_result, 2) as net_result,
    ROUND(pot_size, 2) as pot_size,
    -- Calculate win rate as percentage of pot
    CASE
        WHEN pot_size > 0 THEN ROUND(100.0 * net_result / pot_size, 1)
        ELSE 0
    END as pot_percentage
FROM hand_analysis
ORDER BY result_type DESC, ABS(net_result) DESC, game_timestamp DESC;

-- Summary Statistics
SELECT
    result_type,
    COUNT(*) as hand_count,
    ROUND(AVG(net_result), 2) as avg_result,
    ROUND(SUM(net_result), 2) as total_result,
    ROUND(AVG(pot_size), 2) as avg_pot_size,
    -- Most common hand types
    STRING_AGG(
        hand_strength_category || ' (' ||
        (SELECT COUNT(*) FROM hand_analysis ha2
         WHERE ha2.result_type = ha.result_type
         AND ha2.hand_strength_category = ha.hand_strength_category) || ')',
        ', ' ORDER BY hand_strength_category
    ) as hand_types
FROM hand_analysis ha
GROUP BY result_type
ORDER BY result_type DESC;

-- Biggest Wins and Losses
(
    SELECT
        'BIGGEST WINS' as category,
        hand_id,
        hole_cards,
        board_cards,
        hand_strength_category,
        ROUND(net_result, 2) as amount,
        ROUND(pot_size, 2) as pot_size
    FROM hand_analysis
    WHERE result_type = 'WIN'
    ORDER BY net_result DESC
    LIMIT 5
)
UNION ALL
(
    SELECT
        'BIGGEST LOSSES' as category,
        hand_id,
        hole_cards,
        board_cards,
        hand_strength_category,
        ROUND(net_result, 2) as amount,
        ROUND(pot_size, 2) as pot_size
    FROM hand_analysis
    WHERE result_type = 'LOSS'
    ORDER BY net_result ASC
    LIMIT 5
);

-- Hand Strength Performance Analysis
SELECT
    hand_strength_category,
    COUNT(*) as total_hands,
    COUNT(CASE WHEN result_type = 'WIN' THEN 1 END) as wins,
    COUNT(CASE WHEN result_type = 'LOSS' THEN 1 END) as losses,
    COUNT(CASE WHEN result_type = 'PUSH' THEN 1 END) as pushes,
    ROUND(
        100.0 * COUNT(CASE WHEN result_type = 'WIN' THEN 1 END) / COUNT(*), 1
    ) as win_percentage,
    ROUND(SUM(net_result), 2) as total_result,
    ROUND(AVG(net_result), 2) as avg_result_per_hand
FROM hand_analysis
WHERE hand_strength_category != 'Unknown'
GROUP BY hand_strength_category
ORDER BY
    CASE hand_strength_category
        WHEN 'Royal Flush' THEN 1
        WHEN 'Straight Flush' THEN 2
        WHEN 'Four of a Kind' THEN 3
        WHEN 'Full House' THEN 4
        WHEN 'Flush' THEN 5
        WHEN 'Straight' THEN 6
        WHEN 'Three of a Kind' THEN 7
        WHEN 'Two Pair' THEN 8
        WHEN 'One Pair' THEN 9
        WHEN 'High Card' THEN 10
        ELSE 11
    END;

-- Recent River Hands (Last 20)
SELECT
    result_type,
    TO_CHAR(game_timestamp, 'MM-DD HH24:MI') as time,
    hole_cards,
    flop1 || ' ' || flop2 || ' ' || flop3 as flop,
    turn_card as turn,
    river_card as river,
    hand_strength_category as hand,
    ROUND(net_result, 2) as result,
    ROUND(pot_size, 2) as pot
FROM hand_analysis
ORDER BY game_timestamp DESC
LIMIT 20;