# Poker Hand Analyzer GUI

A comprehensive poker analysis tool with a graphical interface for analyzing poker hand history data from PostgreSQL database.

## Features

### 📊 **Overview Tab**
- Total hands and Hero-specific statistics
- Profit/loss summaries
- Performance breakdown by street (preflop, flop, turn, river)
- Date range analysis

### 🎯 **Hero Analysis Tab**
- Detailed Hero performance metrics
- Starting hand profitability analysis
- Win rates and biggest wins/losses
- Profit over time visualization (if matplotlib available)

### 🔍 **Hand Browser Tab**
- Searchable and filterable hand history
- Date range and result filters
- Sortable columns
- Export to CSV functionality
- Double-click to view hand details

### 🃏 **River Analysis Tab**
- Showdown vs fold analysis
- River hand performance
- Winning and losing hands breakdown
- Board card analysis

## Installation

1. **Install Dependencies**:
```bash
pip install -r requirements_analyzer.txt
```

2. **Setup Database**:
   - Ensure PostgreSQL is running
   - Import poker hands using `poker_importer.py`
   - Database should contain the poker tables from `poker_tables.sql`

3. **Run the Analyzer**:
```bash
python poker_analyzer.py
```

## Usage

### 1. **Database Connection**
- Enter your PostgreSQL connection details (defaults to localhost:5432)
- Click "Connect" to establish connection
- Connection status will show green checkmark when successful

### 2. **Data Loading**
- Click "Refresh" to load all data from database
- Data loads in background with progress indicators
- All tabs will populate with current statistics

### 3. **Filtering and Analysis**
- Use date filters to analyze specific time periods
- Apply result filters to focus on wins/losses
- Sort tables by clicking column headers
- Export data for external analysis

### 4. **Hand Details**
- Double-click any hand in browser to see full details
- View complete action sequence
- See all player information and results

## Database Requirements

The analyzer expects these tables:
- `hands` - Main hand information
- `hand_players` - Player data per hand
- `hand_actions` - Action sequences
- `hero_hands` view - Hero-specific data

## Dependencies

- **Core**: `tkinter` (built-in), `pandas`, `psycopg2-binary`
- **Optional**: `matplotlib` (for charts)
- **Custom**: `poker_database.py`, `poker_widgets.py`

## Key Components

### Database Classes
- `PokerStatsQuery` - Overall statistics
- `HeroAnalysisQuery` - Hero-specific analysis
- `HandBrowserQuery` - Individual hand data
- `RiverAnalysisQuery` - River hand analysis

### GUI Components
- `HandDetailWindow` - Pop-up hand viewer
- `FilterFrame` - Reusable filter controls
- `DataTable` - Enhanced sortable tables
- `ProgressDialog` - Loading indicators

## Performance Notes

- Queries are optimized with proper indexes
- Background threading prevents UI freezing
- Data is cached for responsive filtering
- Large datasets are paginated automatically

## Troubleshooting

### Connection Issues
- Verify PostgreSQL service is running
- Check connection parameters
- Ensure database contains poker tables

### Missing Data
- Import hand history files using `poker_importer.py`
- Verify Hero hands exist in database
- Check date ranges match your data

### Performance Issues
- Use date filters for large datasets
- Consider adding database indexes
- Close other applications if memory constrained

## Future Enhancements

- Real-time data refresh
- More visualization types
- Advanced statistics (VPIP, PFR, etc.)
- Multi-player analysis
- Tournament vs cash game separation
- Hand range analysis tools