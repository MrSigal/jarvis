import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SIGI_DATA_DIR", tempfile.mkdtemp(prefix="sigi_test_"))
