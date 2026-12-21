#!/usr/bin/env python3
"""Recheck a persisted canonical trace bundle independently of its generator process."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runner import main
raise SystemExit(main("verify-bundle"))
