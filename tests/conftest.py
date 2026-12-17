import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="seocrawler-test-")
os.environ.setdefault("DATA_DIR", _tmp)
os.environ.setdefault("ALLOW_PRIVATE_NETWORKS", "true")
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "password-di-test-123")
os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
