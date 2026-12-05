"""pytest loads this before any test module: isolate runtime files and MongoDB first."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401
