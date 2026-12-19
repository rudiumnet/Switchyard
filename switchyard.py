#!/usr/bin/env python3
"""Run without installing:  python switchyard.py gui   |   python switchyard.py convert photo.png --to jpg"""
import sys
from switchyard.cli import main

sys.exit(main(sys.argv[1:] or ["gui"]))
