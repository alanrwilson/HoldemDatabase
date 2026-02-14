-- PostgreSQL tables for poker hand history data

-- Main hands table - one record per hand
CREATE TABLE hands (
    hand_id VARCHAR(50) PRIMARY KEY,
    game_timestamp TIMESTAMP,
    small_blind DECIMAL(10,2),
    big_blind DECIMAL(10,2),
    table_name VARCHAR(100),
    button_seat INTEGER,
    total_players INTEGER,
    max_players INTEGER,
    pot_size DECIMAL(10,2),
    rake DECIMAL(10,2),
    board_cards VARCHAR(20), -- e.g., "8h,Jd,Kd,6c,3c"
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Players in each hand
CREATE TABLE hand_players (
    id SERIAL PRIMARY KEY,
    hand_id VARCHAR(50) REFERENCES hands(hand_id),
    seat_number INTEGER,
    player_name VARCHAR(50),
    starting_stack DECIMAL(10,2),
    ending_stack DECIMAL(10,2),
    net_result DECIMAL(10,2),
    hole_cards VARCHAR(10), -- e.g., "6h,Qd" - only populated for Hero
    final_hand VARCHAR(100), -- e.g., "a pair of eights -- Kh,8c,8s,6c,5s"
    participated BOOLEAN DEFAULT TRUE,
    folded BOOLEAN DEFAULT FALSE
);

-- Actions taken during each hand
CREATE TABLE hand_actions (
    id SERIAL PRIMARY KEY,
    hand_id VARCHAR(50) REFERENCES hands(hand_id),
    action_sequence INTEGER,
    player_name VARCHAR(50),
    action_type VARCHAR(20), -- 'fold', 'call', 'bet', 'raise', 'check', 'post_sb', 'post_bb'
    amount DECIMAL(10,2),
    total_bet DECIMAL(10,2), -- for raises, the total amount
    street VARCHAR(10) -- 'preflop', 'flop', 'turn', 'river'
);

-- Indexes for better query performance
CREATE INDEX idx_hands_timestamp ON hands(game_timestamp);
CREATE INDEX idx_hands_table ON hands(table_name);
CREATE INDEX idx_hand_players_hand_id ON hand_players(hand_id);
CREATE INDEX idx_hand_players_player ON hand_players(player_name);
CREATE INDEX idx_hand_actions_hand_id ON hand_actions(hand_id);
CREATE INDEX idx_hand_actions_player ON hand_actions(player_name);
CREATE INDEX idx_hand_actions_street ON hand_actions(street);

-- View for Hero's hands only
CREATE VIEW hero_hands AS
SELECT
    h.*,
    hp.hole_cards,
    hp.starting_stack as hero_starting_stack,
    hp.ending_stack as hero_ending_stack,
    hp.net_result as hero_net_result
FROM hands h
JOIN hand_players hp ON h.hand_id = hp.hand_id
WHERE hp.player_name = 'Hero';

-- View for hand summaries with action counts
CREATE VIEW hand_summaries AS
SELECT
    h.hand_id,
    h.game_timestamp,
    h.table_name,
    h.pot_size,
    h.rake,
    h.total_players,
    COUNT(DISTINCT ha.player_name) as active_players,
    COUNT(ha.id) as total_actions,
    SUM(CASE WHEN ha.action_type IN ('bet', 'raise', 'call') THEN ha.amount ELSE 0 END) as total_action_amount
FROM hands h
LEFT JOIN hand_actions ha ON h.hand_id = ha.hand_id
GROUP BY h.hand_id, h.game_timestamp, h.table_name, h.pot_size, h.rake, h.total_players;