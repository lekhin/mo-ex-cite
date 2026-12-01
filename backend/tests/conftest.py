import os
import sys
from pathlib import Path

# tests run with cwd=backend
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tempfile

_tmp = tempfile.mkdtemp(prefix="invest-test-")
os.environ["DB_PATH"] = str(Path(_tmp) / "test.db")
os.environ["READONLY_TOKEN"] = ""
os.environ["AI_API_KEY"] = ""   # ИИ-режим по умолчанию выключен (тестируем и вкл.)
