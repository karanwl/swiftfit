"""PyInstaller's entry point for the desktop builds."""

import multiprocessing
import sys

from app.launcher import main

if __name__ == "__main__":
    # Required in a frozen app on Windows and macOS before anything spawns.
    multiprocessing.freeze_support()
    sys.exit(main())
