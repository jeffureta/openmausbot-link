"""Entrypoint for `python3 -m linkbot`."""

import sys

from linkbot.cli import main

if __name__ == "__main__":
    sys.exit(main())
