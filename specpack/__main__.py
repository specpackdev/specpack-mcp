"""Allow `python -m specpack <cmd>` — the PATH-independent fallback that
`specpack config` emits when no console script is on the user's PATH."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
