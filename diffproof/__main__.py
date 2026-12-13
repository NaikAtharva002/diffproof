"""Module entrypoint for `python -m diffproof`."""

from __future__ import annotations

import sys

from diffproof.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
