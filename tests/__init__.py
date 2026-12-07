"""Spectra OCR tests. Run from the repository root: python spectra.py test"""
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
for path in (REPO / "reader", REPO):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
