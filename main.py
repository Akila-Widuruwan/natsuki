"""
Entry point for hosts that assume `python main.py`.

Some panels (and a few PaaS defaults) ignore any start command you configure and
just run `python main.py` from the project root. That is why the first deploy
failed with:

    python: can't open file '/app/main.py': [Errno 2] No such file or directory

The real entry point is bot.py, so this file is deliberately a two-line shim
rather than a second copy of the logic - there is exactly one place to change
how the bot boots.

Running `python bot.py` directly still works and is what run.bat uses.
"""

from __future__ import annotations

import sys

from bot import main

if __name__ == "__main__":
    sys.exit(main())
