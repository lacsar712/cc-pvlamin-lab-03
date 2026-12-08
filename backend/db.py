# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("PVLAMIN_DATA") or "/data")
DB_PATH = DATA / "pvlamin.sqlite3"


def data_dir() -> Path:
    """数据目录按调用时的环境变量解析（测试逐用例切换 PVLAMIN_DATA 也能隔离）。"""
    return Path(os.environ.get("PVLAMIN_DATA") or "/data")


def db_path() -> Path:
    return data_dir() / "pvlamin.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS glass_inbound(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  glass_lot TEXT NOT NULL,
  vendor TEXT NOT NULL,
  thick_mm REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS string_layout(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  layout_no TEXT NOT NULL,
  glass_lot TEXT NOT NULL,
  cell_count REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS lamin_batch(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_no TEXT NOT NULL,
  layout_no TEXT NOT NULL,
  stack_pcs REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS vacuum_segment(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  vac_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  mbar REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS cure_zone(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  zone_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  hold_c REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS el_inspect(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  el_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  dark_pct REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS frame_pack(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  frame_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  seal_mm REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS lamin_cert(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cert_no TEXT NOT NULL,
  batch_no TEXT NOT NULL,
  power_w REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
-- pv03 叠片活参污染治理：起跑冻结主边 + 叠片锁 + 旁路账册 + 影子叠片包
CREATE TABLE IF NOT EXISTS lam_stack_freeze(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL,
  batch_no TEXT NOT NULL,
  run_no TEXT NOT NULL,
  stack_pcs REAL NOT NULL,
  layout_no TEXT,
  status TEXT NOT NULL DEFAULT 'frozen',
  lineage_edge TEXT NOT NULL,
  frozen_by TEXT,
  frozen_at TEXT NOT NULL,
  closed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lsf_batch ON lam_stack_freeze(batch_id, status);
CREATE TABLE IF NOT EXISTS stack_lock(
  batch_id INTEGER PRIMARY KEY,
  batch_no TEXT NOT NULL,
  freeze_id INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'locked',
  reason TEXT NOT NULL,
  holder TEXT,
  acquired_at TEXT NOT NULL,
  released_at TEXT
);
CREATE TABLE IF NOT EXISTS stack_change_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL,
  batch_no TEXT NOT NULL,
  freeze_id INTEGER,
  request_id TEXT,
  channel TEXT NOT NULL,
  track TEXT NOT NULL,
  verdict TEXT NOT NULL,
  from_pcs REAL,
  to_pcs REAL,
  reason TEXT,
  operator TEXT,
  actor TEXT,
  detail TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scl_batch ON stack_change_ledger(batch_id, id);
CREATE INDEX IF NOT EXISTS idx_scl_req ON stack_change_ledger(request_id);
CREATE TABLE IF NOT EXISTS stack_shadow_package(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ledger_id INTEGER NOT NULL,
  batch_id INTEGER NOT NULL,
  batch_no TEXT NOT NULL,
  freeze_id INTEGER NOT NULL,
  base_pcs REAL NOT NULL,
  shadow_pcs REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'active',
  operator TEXT,
  reason TEXT,
  created_at TEXT NOT NULL,
  archived_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ssp_batch ON stack_shadow_package(batch_id, status);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path(), timeout=10)
    conn.row_factory = sqlite3.Row
    # 并发双请求/多线程争用时等待写锁，避免 "database is locked" 假红
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def ensure_db() -> None:
    # 整段建表脚本包在一个事务里：避免逐条 DDL 各自自动提交、
    # 在 synchronous=FULL 下产生数十次 fsync（测试逐用例新建隔离库时尤甚）。
    with connect() as conn:
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
