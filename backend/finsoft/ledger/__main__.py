"""``python -m finsoft.ledger init [PATH]``: the same as ``python -m finsoft ledger init``."""
import sys

from ..__main__ import main

if __name__ == "__main__":
    main(["ledger", *sys.argv[1:]])
