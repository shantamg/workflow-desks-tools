"""Subprocess fixture for Desk and Sweep tests using isolated transports."""
import importlib.util
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    if not (os.environ.get("FAKE_HC_DATA") or os.environ.get("FAKE_HC")):
        sys.exit("Requires a fake test world")
    path = Path(__file__).resolve().parents[1] / "desk.py"
    spec = importlib.util.spec_from_file_location("desk", path)
    desk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(desk)
    desk.HQ_MACHINE = "hub-node"
    sys.exit(desk.main(sys.argv[1:]))
