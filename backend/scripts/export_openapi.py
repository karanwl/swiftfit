

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


backend_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_root))
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "openapi-export-not-a-runtime-secret-123456")

from app.main import app  # noqa: E402


destination = Path(sys.argv[1] if len(sys.argv) > 1 else "openapi.json")
destination.write_text(json.dumps(app.openapi(), indent=2) + "\n", encoding="utf-8")
