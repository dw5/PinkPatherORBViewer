"""Entry point so ``python -m PinkPatherORBViewer <cmd>`` works from the
parent directory."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
