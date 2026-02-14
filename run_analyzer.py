#!/usr/bin/env python3
"""
Quick start script for Poker Analyzer GUI
"""

import sys
import os

try:
    # Add current directory to path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

    # Import and run the analyzer
    from poker_analyzer import main

    print("Starting Poker Hand Analyzer...")
    print("Make sure your PostgreSQL database is running and contains poker hand data.")
    print("Use poker_importer.py to import hand history files if needed.\n")

    main()

except ImportError as e:
    print(f"Import Error: {e}")
    print("\nMissing dependencies. Please install required packages:")
    print("pip install -r requirements_analyzer.txt")
    print("\nRequired: PySide6, psycopg2-binary, pandas, matplotlib")
    sys.exit(1)

except Exception as e:
    print(f"Error starting analyzer: {e}")
    print("\nPlease check:")
    print("1. PostgreSQL is running")
    print("2. Database contains poker tables")
    print("3. All Python dependencies are installed (pip install -r requirements_analyzer.txt)")
    sys.exit(1)
