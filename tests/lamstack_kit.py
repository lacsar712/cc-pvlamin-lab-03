# -*- coding: utf-8 -*-
"""pv03「叠片活参污染」复现夹具 LAM-RUN-STACK（红测与修复后绿测共用）。

场景契约（来自任务书）：
- 夹具键 ``LAM-RUN-STACK``：层压批开跑瞬间冻结叠片数 ``FROZEN_PCS=13``；
- 腔温爬升（状态=升温中）途中，值班/旁路用 ``rogue_tamper`` 把主档叠片
  偷改为 ``ROGUE_PCS=17``，模拟绕过正式写口的活参污染；
- 甲路：正式主档改数口在跑态必须同事务挡回，主表叠片与冻结血缘边不动；
- 乙路：改数意图只进旁路账册 + 影子叠片包双写，主轨不动，固化只认冻结读集合。

所有测试函数使用函数级 ``tmp_path`` + ``monkeypatch`` 隔离 SQLite 数据目录。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

#: 夹具/运行号字面量
RUN_KEY = "LAM-RUN-STACK"
#: 夹具关联的串焊排版号
LAYOUT_KEY = "LAYO-LAMRUN"
#: 开跑瞬间冻结叠片数
FROZEN_PCS = 13.0
#: 夹具偷改的虚构叠片数（活参污染值）
ROGUE_PCS = 17.0
#: 乙路影子意图值
INTENT_PCS = 19.0
ENG_A = "工艺员甲"
ENG_B = "工艺员乙"

SESSION_COOKIE = "pvlamin_session"
TOKEN_HDR = "X-Pvlamin-Token"


class LamStackKit:
    """隔离库上的场景构造 + 薄 HTTP 适配调用。"""

    def __init__(self, data_dir: Path, frontend_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.frontend_dir = Path(frontend_dir)
        import db  # noqa: F401  (env 已在 fixture 中设置)
        import seed
        seed.seed_data()
        from services import batches_svc, cures_svc, lamstack, lamin_gate, strings_svc

        self.db = db
        self.seed = seed
        self.batches = batches_svc
        self.cures = cures_svc
        self.ls = lamstack
        self.gate = lamin_gate
        self.strings = strings_svc

    # ---------- 场景 ----------
    def create_run_batch(
        self,
        *,
        batch_no: str = RUN_KEY,
        pcs: float = FROZEN_PCS,
        pre_status: str = "试压",
        run_status: str | None = "升温中",
        layout_no: str = LAYOUT_KEY,
        actor: str = "dispatcher",
    ) -> dict[str, Any]:
        """建档（默认试压）并可切入跑态；切入跑态时由后端同事务写起跑冻结。"""
        batch = self.batches.create_item(
            {
                "batch_no": batch_no,
                "layout_no": layout_no,
                "stack_pcs": pcs,
                "status": pre_status,
                "note": f"夹具 {RUN_KEY} 开跑前建档",
            },
            actor=actor,
        )
        if run_status:
            batch = self.batches.update_status(batch["id"], run_status, actor)
        return batch

    def get_batch(self, batch_id: int) -> dict[str, Any]:
        return self.batches.get_item(batch_id)

    def find_batch_id(self, batch_no: str = RUN_KEY) -> int:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM lamin_batch WHERE batch_no=? ORDER BY id DESC LIMIT 1",
                (batch_no,),
            ).fetchone()
        if not row:
            raise AssertionError(f"夹具批次不存在: {batch_no}")
        return int(row["id"])

    def rogue_tamper(
        self,
        batch_id: int | None = None,
        batch_no: str = RUN_KEY,
        pcs: float = ROGUE_PCS,
        actor: str = "fixture-LAM-RUN-STACK",
    ) -> dict[str, Any]:
        """LAM-RUN-STACK 偷改动作：绕过全部服务写口，直接改主档叠片计数。

        这是题面指定的复现动作——真实值班手改/旁路直写库的模拟。
        """
        bid = batch_id if batch_id is not None else self.find_batch_id(batch_no)
        with self.db.connect() as conn:
            cur = conn.execute(
                "UPDATE lamin_batch SET stack_pcs=?, updated_at=? WHERE id=?",
                (float(pcs), self.db.now_iso(), bid),
            )
            conn.commit()
            changed = cur.rowcount
        assert changed == 1, f"偷改未命中批次 id={bid}"
        self.audit_raw("lamin_batch", bid, "fixture_rogue_stack", f"{RUN_KEY} 偷改叠片->{pcs}", actor)
        return {"batch_id": bid, "rogue_pcs": float(pcs)}

    def audit_raw(self, table: str, row_id: int, action: str, detail: str, actor: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (table, row_id, action, detail, actor, self.db.now_iso()),
            )
            conn.commit()

    def raw_query(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    # ---------- HTTP 适配（与 backend/main.py 同一 handle） ----------
    def http(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> tuple[int, Any, bytes]:
        from http_core import handle

        cookies = {SESSION_COOKIE: token} if token else {}
        headers = {TOKEN_HDR: token} if token else {}
        st, b, _ct, _set_c, _del_c, _redir = handle(
            method, path, body or {}, cookies, headers
        )
        try:
            data = json.loads(b.decode("utf-8"))
        except Exception:
            data = None
        return st, data, b

    def login(self, username: str = "dispatcher", password: str = "pvlamin") -> str:
        st, data, _ = self.http("POST", "/api/login", {"username": username, "password": password})
        assert st == 200 and data and data.get("token"), f"登录失败 st={st} data={data}"
        return data["token"]


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LamStackKit:
    monkeypatch.setenv("PVLAMIN_DATA", str(tmp_path))
    monkeypatch.setenv("LAB_FRONTEND", str(FRONTEND_DIR))
    return LamStackKit(tmp_path, FRONTEND_DIR)
