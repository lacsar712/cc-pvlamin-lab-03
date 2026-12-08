# -*- coding: utf-8 -*-
"""pytest 引导：无论从仓库根还是 tests 目录启动，都把 backend/ 放入 sys.path。"""
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
