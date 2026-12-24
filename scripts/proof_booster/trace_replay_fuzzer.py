#!/usr/bin/env python3
"""Run Proof Booster trace-replay; invoke with --help for flags and failure behavior."""
import runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("trace-replay"))
