# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a comprehensive poker hand history analysis system that parses poker hand history text files, stores them in PostgreSQL, and provides a GUI for analyzing performance. The project consists of three main components:

1. **Poker Hand Importer** (`poker_importer.py`) - Parses poker hand history files and imports them into PostgreSQL
2. **Analysis Database Layer** (`poker_database.py`) - Query classes for retrieving statistics and hand data
3. **Analysis GUI** (`poker_analyzer.py`) - PyQt6-based interface for visualizing and exploring data

## Architecture

### Data Flow
1. Raw hand history text files → `poker_importer.py` (parser) → PostgreSQL database
2. PostgreSQL database → `poker_database.py` (query layer) → `poker_analyzer.py` (GUI) → User

### Core Components

**poker_importer.py**
- `PokerHandParser` class: Parses hand history text files with regex-based extraction
- `DatabaseImporter` class: Handles PostgreSQL insertion with duplicate detection
- `ImportWorker(QThread)`: Background thread for file parsing and database import
- `PokerImporterGUI(QMainWindow)`: PyQt6 interface for importing files with progress tracking
- Hand history format: Parses specific poker site format with headers like `***** Hand History For Game [ID] *****`

**poker_database.py**
- `PokerDatabase`: Base database connection and query execution
- `PokerStatsQuery`: Overall statistics and street-by-street performance
- `HeroAnalysisQuery`: Hero-specific analysis (starting hands, profit tracking, biggest wins/losses, action patterns)
- `HandBrowserQuery`: Searchable/filterable hand retrieval
- `RiverAnalysisQuery`: River decision analysis (showdown vs fold)

**poker_analyzer.py**
- `PokerAnalyzerGUI(QMainWindow)`: Main GUI with QTabWidget (5 tabs: Overview, Hero Analysis, Hand Browser, River Analysis, Action Patterns)
- `DataLoadWorker(QThread)`: Background thread for bulk data loading with signals/slots
- `QueryWorker(QThread)`: Background thread for individual queries (filters, hand details)
- Each tab is a separate QWidget subclass (OverviewTab, HeroAnalysisTab, HandBrowserTab, RiverAnalysisTab, ActionPatternsTab)
- Optional matplotlib integration for profit visualization (uses QtAgg backend)

**poker_widgets.py**
- `HandDetailDialog(QDialog)`: Modal dialog showing complete hand replay
- `FilterFrame(QGroupBox)`: Reusable date/result filtering with QDateEdit and QDoubleSpinBox, emits `filtersApplied(dict)` signal
- `DataTable(QWidget)`: QTableView + QStandardItemModel + QSortFilterProxyModel with sorting, hand_id tracking, and CSV export
- `SummaryCard(QGroupBox)`: Card widget for displaying summary statistics
- `ProgressDialog(QDialog)`: Indeterminate progress bar for long operations

### Database Schema

**Tables:**
- `hands` - Core hand information (blinds, pot, board cards, timestamps)
- `hand_players` - Player-specific data per hand (stacks, results, hole cards)
- `hand_actions` - Complete action sequence with street tracking

**Views:**
- `hero_hands` - Filtered view for Hero's hands only
- `hand_summaries` - Aggregated action counts per hand

**Key indexes:** On hand_id, player_name, game_timestamp, and street for query performance

## Development Commands

### Setup
```bash
# Install importer dependencies
pip install -r requirements.txt

# Install analyzer dependencies (includes pandas, matplotlib)
pip install -r requirements_analyzer.txt

# Create database tables
psql -d your_database -f poker_tables.sql
```

### Running the Applications

**Import hand histories:**
```bash
python poker_importer.py
```

**Run analyzer GUI:**
```bash
python poker_analyzer.py
# Or use the quick-start wrapper:
python run_analyzer.py
```

### Database Operations

**Connect to database:**
```bash
psql -d poker_db -U postgres
```

**Common queries for debugging:**
```sql
-- Check hand count
SELECT COUNT(*) FROM hands;

-- Check Hero hands
SELECT COUNT(*) FROM hero_hands;

-- View recent hands
SELECT hand_id, game_timestamp, pot_size FROM hands ORDER BY game_timestamp DESC LIMIT 10;
```

## Key Implementation Details

### Hand History Parsing
- Regex patterns extract hand IDs, timestamps, blinds, table info, player stacks, and actions
- Actions are parsed with street context (preflop, flop, turn, river)
- Board cards stored as comma-separated string (e.g., "8h,Jd,Kd")
- Hero's hole cards are extracted; other players' cards are only known at showdown

### Database Import Strategy
- Duplicate detection via SELECT before INSERT
- Three-phase insert: hands → hand_players → hand_actions
- Transaction-based: entire hand import succeeds or fails atomically
- Import progress tracked via QThread signals

### GUI Architecture (PyQt6)
- All GUI widgets use PyQt6 (QMainWindow, QDialog, QTabWidget, QTableView, etc.)
- Background work uses QThread subclasses with pyqtSignal/slot connections (no Queue polling)
- DataTable uses QStandardItemModel + QSortFilterProxyModel for built-in sorting
- hand_id is stored in Qt.ItemDataRole.UserRole on table items for reliable detail lookups
- FilterFrame emits `filtersApplied(dict)` signal for decoupled filter handling
- ProgressDialog shown during initial data load and filtered queries

### Sending hands to pokersolver
- `solver_bridge.py` (no Qt) turns a hand into a heads-up postflop spot for the solver in `../poker-solver`
  (override with the `POKER_SOLVER_DIR` environment variable) and opens its GUI with `run_gui.pyw --spot <file>`.
- ScenarioTab's **Send to Solver** button uses it: the solve starts at the start of the street the replay is on
  (the flop when still preflop), with pot and effective stack in big blinds and each player's estimated range
  from `_compute_range_at_street` after every action before that street. Multiway pots use Hero against the
  opponent selected in the range panel.

### Module Dependencies
- `poker_importer.py` depends on psycopg2 and PyQt6
- `poker_analyzer.py` imports both `poker_database` and `poker_widgets`
- `poker_database.py` depends on psycopg2 and pandas (no GUI code)
- `poker_widgets.py` depends on PyQt6 and pandas (no database code)

## Common Development Patterns

### Adding a New Analysis Query
1. Add query method to appropriate class in `poker_database.py` (e.g., `HeroAnalysisQuery`)
2. Return results as pandas DataFrame for tabular data or Dict for summary stats
3. Add corresponding tab widget class in `poker_analyzer.py`
4. Use `QueryWorker(QThread)` for queries that may take >1 second

### Adding a New Filter
1. Use `FilterFrame` class from `poker_widgets.py` or extend it
2. Connect `filtersApplied` signal to a handler slot
3. Use QueryWorker to run filtered query in background
4. Update relevant DataTable/QTableWidget displays in the result slot

### Adding a New Tab
1. Create a new `QWidget` subclass in `poker_analyzer.py`
2. Add it to `QTabWidget` in `PokerAnalyzerGUI._build_ui()`
3. Add data loading to `DataLoadWorker.run()` and populate in `_on_data_loaded()`

### Testing Database Queries
- Test queries directly in psql before adding to code
- Use small date ranges for initial testing
- Verify query performance with EXPLAIN ANALYZE
- Check that Hero filtering works correctly (player_name = 'Hero')

## Notes

- Hero is the player being tracked (identified by player_name = 'Hero' in database)
- Hand results are in dollars/chips, stored as DECIMAL(10,2)
- Timestamps are in local time zone from hand history files
- GUI requires Python 3.8+ and PyQt6
- Matplotlib is optional; GUI will disable charts if not available
- COALESCE is used on net_result comparisons to handle NULL values safely
