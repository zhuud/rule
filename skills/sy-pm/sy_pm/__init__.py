"""PM source adapter for task-flow."""
import os
import sys
from pathlib import Path

_sso_root = os.environ.get("SY_SSO_HOME") or str(Path(__file__).resolve().parents[2] / "sy-sso")
if _sso_root not in sys.path:
    sys.path.insert(0, _sso_root)
