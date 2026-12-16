import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sweep

sweep.MACHINES = ["mac", "lab-node", "archive-node", "model-node"]
sweep.LOCAL = "mac"
sweep.TELEGRAM_HUB = "lab-node"
sweep.HUB_PEERS = {"mac": "mac", "model-node": "model-node", "archive-node": "archive-node"}
sweep.GIT_ROOTS = {
    "mac": [{"path": "~/Software", "maxdepth": 3}],
    "lab-node": [{"path": "~", "maxdepth": 4}],
    "archive-node": [{"path": "~", "maxdepth": 4}],
    "model-node": [{"path": "~", "maxdepth": 4}],
}
sweep.HQ = "hub-node"

if __name__ == "__main__":
    raise SystemExit(sweep.main())
