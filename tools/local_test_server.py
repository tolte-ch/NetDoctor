"""Compatibility entry point for the manual local HTTP test server."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from netdoctor.local_target import Handler, main


if __name__ == "__main__":
    main()
