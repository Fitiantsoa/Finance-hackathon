"""Test isolation: import this BEFORE anything from engine/ or shared/.
Runtime files (audit, feedback flags) go to a temp folder and MongoDB is never contacted."""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # desk/

_runtime = tempfile.mkdtemp(prefix="desk-tests-")
atexit.register(shutil.rmtree, _runtime, ignore_errors=True)
os.environ["DESK_RUNTIME_DIR"] = _runtime
os.environ["MONGODB_URI"] = ""          # wins over desk/.env (load_dotenv does not override)
os.environ["USE_FAKE_AGENTS"] = "true"  # API tests use the fakes; test_agents.py imports agents.interface directly
import shared.config  # noqa: E402,F401  (settings are read once, here, with the isolated environment)
os.environ["USE_COGNEE"] = "false"            # tests never write to Cognee Cloud
os.environ["NEGOTIATION_STEP_SECONDS"] = "0"  # agent negotiation runs instantly in tests
