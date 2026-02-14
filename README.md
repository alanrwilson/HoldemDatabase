# Poker Hand History Importer

Python script to parse poker hand history files and import them into PostgreSQL.

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Create the database tables:
```bash
psql -d your_database -f poker_tables.sql
```

## Usage

```bash
python poker_importer.py /path/to/poker/files \
  --db-name your_database \
  --db-user your_username \
  --db-password your_password \
  --db-host localhost \
  --db-port 5432
```

## Example

```bash
python poker_importer.py "c:\Users\alanr\OneDrive\Poker Hands" \
  --db-name poker_db \
  --db-user postgres \
  --db-password mypassword
```

The script will:
- Parse all .txt files in the specified directory
- Extract hand data, players, and actions
- Insert everything into the PostgreSQL tables
- Handle duplicate hands (won't re-import)
- Provide detailed logging

## Database Schema

See `poker_tables.sql` for the complete schema with:
- `hands` table - main hand information
- `hand_players` table - player data per hand
- `hand_actions` table - all betting actions
- Views for analysis (`hero_hands`, `hand_summaries`)