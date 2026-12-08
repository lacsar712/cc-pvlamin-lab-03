# -*- coding: utf-8 -*-
"""pv03 · 叠片活参污染治理核心（LAM-RUN-STACK 切口）。

两条治理轨，同一套冻结血缘：

- 甲路（主轨锁写）：层压批切入跑态的同一事务写 ``lam_stack_freeze`` 起跑快照与
  ``stack_lock`` 锁边；跑态中任何正式主档改数（``update_master_stack``）在
  ``BEGIN IMMEDIATE`` 事务内被挡回（``StackLockedError`` → HTTP 409），主档叠片
  计数与冻结血缘边同写不动。未开跑批次允许 CAS 改数，并发争用至多一路提交。
- 乙路（旁路账册 + 影子双轨）：跑态中的改数意图经 ``record_intent`` 在同一事务
  双写 ``stack_change_ledger``（账册轨）与 ``stack_shadow_package``（影子叠片包轨），
  主轨 ``lamin_batch.stack_pcs`` 不动；腔体结案后影子包转 ``archived`` 只读归档；
  固化画布/闸机只读 ``lam_stack_freeze`` 冻结读集合，影子值永不进入正式读轨。

进程内写锁 + SQLite ``BEGIN IMMEDIATE`` + ``busy_timeout`` 保证双路并发下
“至多一路成功、败路整回滚、双写逐笔同源”。
"""
from __future__ import annotations

import math
import secrets
import threading
from typing import Any

from db import audit, connect, now_iso
from services.rules import CAVITY_CLOSED_STATUSES, RUNNING_STATUSES

#: 夹具 LAM-RUN-STACK 的运行键（默认 run_no/batch_no 兜底）
RUN_KEY = "LAM-RUN-STACK"

#: 进程级写串行锁（waitress 多线程 / pytest 线程池共用同一模块实例）
_WRITE_LOCK = threading.Lock()


def write_lock() -> threading.Lock:
    return _WRITE_LOCK


class LamStackError(ValueError):
    """叠片域业务错误；``status`` 为建议 HTTP 状态码，``payload`` 随响应下发。"""

    code = "LAM_STACK_ERROR"
    status = 400

    def __init__(self, message: str, *, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.payload: dict[str, Any] = dict(payload or {})
        self.payload.setdefault("code", self.code)


class StackLockedError(LamStackError):
    """跑态叠片锁写挡回（甲路）。"""

    code = "STACK_LOCKED"
    status = 409


class StackConflictError(LamStackError):
    """并发争用/CAS 失败：败路整事务回滚。"""

    code = "STACK_CONTENTION"
    status = 409


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _validate_pcs(value: Any) -> float:
    try:
        pcs = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("叠片数必须是数值") from exc
    if not math.isfinite(pcs) or pcs <= 0:
        raise ValueError("叠片数必须为正数")
    return pcs


def _dicts(rows: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


def ensure_stack_tables() -> None:
    """防御性建表（正常路径由 db.SCHEMA/boot 保证）。"""
    from db import SCHEMA  # 局部导入避免循环

    with connect() as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def _find_batch_row(conn, batch_id: int | None, ref: str | None) -> Any:
    if batch_id is not None:
        return conn.execute("SELECT * FROM lamin_batch WHERE id=?", (int(batch_id),)).fetchone()
    if ref is None or ref == "":
        return None
    text = str(ref)
    if text.isdigit():
        row = conn.execute("SELECT * FROM lamin_batch WHERE id=?", (int(text),)).fetchone()
        if row:
            return row
    return conn.execute(
        "SELECT * FROM lamin_batch WHERE batch_no=? ORDER BY id DESC LIMIT 1", (text,)
    ).fetchone()


def _latest_freeze_row(conn, batch_id: int) -> Any:
    return conn.execute(
        "SELECT * FROM lam_stack_freeze WHERE batch_id=? ORDER BY id DESC LIMIT 1", (int(batch_id),)
    ).fetchone()


def _active_freeze_row(conn, batch_id: int) -> Any:
    return conn.execute(
        "SELECT * FROM lam_stack_freeze WHERE batch_id=? AND status='frozen' ORDER BY id DESC LIMIT 1",
        (int(batch_id),),
    ).fetchone()


def _lock_row(conn, batch_id: int) -> Any:
    return conn.execute("SELECT * FROM stack_lock WHERE batch_id=?", (int(batch_id),)).fetchone()


def _lineage_edge(batch_id: int, batch_no: str, freeze_id: int, run_no: str, pcs: float) -> str:
    return (
        f"lamin_batch#{batch_id}({batch_no}).stack_pcs={pcs:g} "
        f"-> lam_stack_freeze#{freeze_id}(run={run_no})"
    )


def _default_lock_reason(batch: Any, freeze: Any) -> str:
    run = freeze["run_no"] if freeze is not None else RUN_KEY
    pcs = freeze["stack_pcs"] if freeze is not None else batch["stack_pcs"]
    return (
        f"层压批 {batch['batch_no']} 开跑（{run}）后叠片字段锁写："
        f"起跑冻结 {float(pcs):g} 片，跑态活改主档同事务挡回"
    )


def _append_ledger(
    conn,
    *,
    batch: Any,
    freeze: Any,
    channel: str,
    track: str,
    verdict: str,
    from_pcs: float | None,
    to_pcs: float | None,
    reason: str | None,
    operator: str | None,
    actor: str,
    request_id: str | None,
    detail: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO stack_change_ledger(
          batch_id, batch_no, freeze_id, request_id, channel, track, verdict,
          from_pcs, to_pcs, reason, operator, actor, detail, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            int(batch["id"]), batch["batch_no"],
            freeze["id"] if freeze is not None else None,
            request_id, channel, track, verdict,
            from_pcs, to_pcs, reason, operator, actor, detail, now_iso(),
        ),
    )
    return int(cur.lastrowid)


def _append_blocked_trail(
    batch: Any, freeze: Any, attempted: float, *, actor: str, operator: str | None,
    reason: str | None, request_id: str | None, lock_reason: str,
) -> None:
    """挡回事件的旁路留痕（独立短事务；不触碰主表/冻结边）。"""
    try:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _append_ledger(
                conn, batch=batch, freeze=freeze, channel="stack-lock", track="main",
                verdict="blocked", from_pcs=float(batch["stack_pcs"]), to_pcs=attempted,
                reason=reason or lock_reason, operator=operator or actor, actor=actor,
                request_id=request_id, detail=lock_reason,
            )
            conn.commit()
    except Exception:
        # 留痕失败不得改变挡回结论
        pass


def _append_conflict_trail(batch: Any, attempted: float, *, actor: str, expected: float, request_id: str | None) -> None:
    try:
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _append_ledger(
                conn, batch=batch, freeze=_latest_freeze_row(conn, batch["id"]),
                channel="stack-cas", track="main", verdict="conflict",
                from_pcs=float(batch["stack_pcs"]), to_pcs=attempted,
                reason=f"CAS 期望基准 {expected:g} 与当前 {float(batch['stack_pcs']):g} 不符，整回滚",
                operator=actor, actor=actor, request_id=request_id,
            )
            conn.commit()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 起跑冻结 / 结案（供 batches_svc 在同一事务内调用）
# ---------------------------------------------------------------------------

def start_run_in_txn(conn, batch_row: Any, *, actor: str = "dispatcher", run_no: str | None = None) -> dict[str, Any]:
    """在调用方事务内同写：冻结主边 + 叠片锁 + 血缘账册。不提交。"""
    batch = dict(batch_row)
    bid = int(batch["id"])
    existing = _active_freeze_row(conn, bid)
    if existing is not None:
        return dict(existing)

    pcs = float(batch["stack_pcs"])
    run = run_no or (RUN_KEY if batch.get("batch_no") == RUN_KEY else f"RUN-{batch['batch_no']}")
    ts = now_iso()
    cur = conn.execute(
        """
        INSERT INTO lam_stack_freeze(
          batch_id, batch_no, run_no, stack_pcs, layout_no, status, lineage_edge, frozen_by, frozen_at)
        VALUES (?,?,?,?,?, 'frozen', '', ?, ?)
        """,
        (bid, batch["batch_no"], run, pcs, batch.get("layout_no"), actor, ts),
    )
    freeze_id = int(cur.lastrowid)
    edge = _lineage_edge(bid, batch["batch_no"], freeze_id, run, pcs)
    conn.execute("UPDATE lam_stack_freeze SET lineage_edge=? WHERE id=?", (edge, freeze_id))

    reason = (
        f"层压批 {batch['batch_no']} 开跑（{run} @ {ts}），叠片数 {pcs:g} 片按起跑瞬间冻结；"
        f"跑态期间叠片字段锁写，活改主档同事务挡回（理由随层压详情回写）"
    )
    conn.execute(
        """
        INSERT INTO stack_lock(batch_id, batch_no, freeze_id, state, reason, holder, acquired_at)
        VALUES (?,?,?, 'locked', ?, ?, ?)
        ON CONFLICT(batch_id) DO UPDATE SET
          batch_no=excluded.batch_no, freeze_id=excluded.freeze_id, state='locked',
          reason=excluded.reason, holder=excluded.holder, acquired_at=excluded.acquired_at,
          released_at=NULL
        """,
        (bid, batch["batch_no"], freeze_id, reason, actor, ts),
    )
    _append_ledger(
        conn, batch=batch, freeze={"id": freeze_id}, channel="run-start", track="freeze-edge",
        verdict="frozen", from_pcs=None, to_pcs=pcs, reason=reason, operator=actor, actor=actor,
        request_id=f"freeze-{run}", detail=edge,
    )
    row = conn.execute("SELECT * FROM lam_stack_freeze WHERE id=?", (freeze_id,)).fetchone()
    return dict(row)


def close_cavity_in_txn(conn, batch_id: int, *, actor: str = "dispatcher") -> dict[str, Any]:
    """腔体结案（调用方事务内）：冻结边 closed、锁释放、影子包归档、账册留痕。"""
    freeze = _latest_freeze_row(conn, int(batch_id))
    if freeze is None:
        return {"closed": False, "freeze_id": None, "archived_shadows": 0}
    ts = now_iso()
    if freeze["status"] == "frozen":
        conn.execute(
            "UPDATE lam_stack_freeze SET status='closed', closed_at=? WHERE id=?", (ts, freeze["id"])
        )
        conn.execute(
            "UPDATE stack_lock SET state='released', released_at=? "
            "WHERE batch_id=? AND state='locked'",
            (ts, int(batch_id)),
        )
    cur = conn.execute(
        "UPDATE stack_shadow_package SET status='archived', archived_at=? "
        "WHERE batch_id=? AND status='active'",
        (ts, int(batch_id)),
    )
    archived = int(cur.rowcount or 0)
    batch_row = conn.execute("SELECT * FROM lamin_batch WHERE id=?", (int(batch_id),)).fetchone()
    detail = (
        f"腔体结案：冻结边 freeze#{freeze['id']}（{freeze['run_no']}，"
        f"冻结叠片 {float(freeze['stack_pcs']):g}）封账；影子包归档 {archived} 条；"
        f"固化后续仍绑冻结叠片读集合，影子进只读归档"
    )
    _append_ledger(
        conn, batch=batch_row, freeze=freeze, channel="cavity-close", track="archive",
        verdict="archived", from_pcs=float(freeze["stack_pcs"]), to_pcs=float(freeze["stack_pcs"]),
        reason=detail, operator=actor, actor=actor, request_id=f"close-{freeze['id']}", detail=detail,
    )
    return {"closed": True, "freeze_id": int(freeze["id"]), "archived_shadows": archived}


def freeze_at_run_start(
    batch_id: int | None = None,
    batch_no: str | None = None,
    *,
    actor: str = "dispatcher",
    run_no: str | None = None,
) -> dict[str, Any]:
    """独立入口：为批次写起跑冻结（与状态切换服务等价的编程入口）。"""
    ensure_stack_tables()
    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            batch = _find_batch_row(conn, batch_id, batch_no)
            if batch is None:
                raise ValueError(f"层压批不存在: id={batch_id} no={batch_no}")
            freeze = start_run_in_txn(conn, batch, actor=actor, run_no=run_no)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    audit("lamin_batch", int(freeze["batch_id"]), "stack_freeze", freeze["lineage_edge"], actor)
    return freeze


def close_cavity(
    batch_id: int | None = None, batch_no: str | None = None, *, actor: str = "dispatcher"
) -> dict[str, Any]:
    """独立入口：腔体结案并归档影子。"""
    ensure_stack_tables()
    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            batch = _find_batch_row(conn, batch_id, batch_no)
            if batch is None:
                raise ValueError(f"层压批不存在: id={batch_id} no={batch_no}")
            result = close_cavity_in_txn(conn, int(batch["id"]), actor=actor)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    audit("lamin_batch", int(batch["id"]), "cavity_close", str(result), actor)
    return result


# ---------------------------------------------------------------------------
# 甲路：主档叠片改数（跑态挡回 / 未跑 CAS 争用）
# ---------------------------------------------------------------------------

def update_master_stack(
    batch_id: int,
    new_pcs: Any,
    actor: str,
    *,
    reason: str | None = None,
    expected_pcs: Any = None,
    request_id: str | None = None,
    operator: str | None = None,
) -> dict[str, Any]:
    """改主档 ``lamin_batch.stack_pcs``。

    - 跑态/已有未结冻结：同事务挡回 ``StackLockedError``（409），主表与冻结边不动；
    - 未开跑：可选 ``expected_pcs`` 做 CAS；期望值不符或条件更新 0 行 →
      ``StackConflictError``（409），整事务回滚，并发下至多一路提交。
    """
    pcs = _validate_pcs(new_pcs)
    expected = _validate_pcs(expected_pcs) if expected_pcs is not None else None
    req_id = request_id or f"stack-{secrets.token_hex(6)}"

    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            batch = _find_batch_row(conn, int(batch_id), None)
            if batch is None:
                raise ValueError(f"层压批不存在: id={batch_id}")
            freeze = _active_freeze_row(conn, int(batch_id))
            lock = _lock_row(conn, int(batch_id))
            running = str(batch["status"] or "") in RUNNING_STATUSES

            if freeze is not None or running:
                lock_reason = str(lock["reason"]) if lock is not None and lock["reason"] else _default_lock_reason(batch, freeze)
                payload = {
                    "code": "STACK_LOCKED",
                    "lock_reason": lock_reason,
                    "batch_no": batch["batch_no"],
                    "status": batch["status"],
                    "official_stack_pcs": float(batch["stack_pcs"]),
                    "frozen_stack_pcs": float(freeze["stack_pcs"]) if freeze else float(batch["stack_pcs"]),
                    "freeze_id": int(freeze["id"]) if freeze else None,
                    "lineage_edge": freeze["lineage_edge"] if freeze else None,
                    "request_id": req_id,
                }
                conn.rollback()
                _append_blocked_trail(
                    batch, freeze, pcs, actor=actor, operator=operator, reason=reason,
                    request_id=req_id, lock_reason=lock_reason,
                )
                raise StackLockedError(f"叠片已锁写，跑态主档计数不得改动：{lock_reason}", payload=payload)

            current = float(batch["stack_pcs"])
            if expected is not None and abs(current - expected) > 1e-6:
                conn.rollback()
                _append_conflict_trail(
                    batch, pcs, actor=operator or actor, expected=expected, request_id=req_id
                )
                raise StackConflictError(
                    f"叠片争用失败：你看到的基准 {expected:g} 片已被他路改为 {current:g} 片，本路整回滚",
                    payload={
                        "code": "STACK_CONTENTION", "expected_pcs": expected,
                        "current_pcs": current, "batch_no": batch["batch_no"], "request_id": req_id,
                    },
                )

            cur = conn.execute(
                "UPDATE lamin_batch SET stack_pcs=?, updated_at=? WHERE id=? AND stack_pcs=?",
                (pcs, now_iso(), int(batch_id), current),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise StackConflictError(
                    "叠片争用失败：条件更新未命中，本路整回滚",
                    payload={"code": "STACK_CONTENTION", "batch_no": batch["batch_no"], "request_id": req_id},
                )
            ledger_id = _append_ledger(
                conn, batch=batch, freeze=None, channel="direct", track="main", verdict="committed",
                from_pcs=current, to_pcs=pcs, reason=reason, operator=operator or actor, actor=actor,
                request_id=req_id, detail=f"主档叠片 {current:g}->{pcs:g}（未开跑窗口 CAS）",
            )
            conn.commit()
        except (StackLockedError, StackConflictError, ValueError):
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    audit("lamin_batch", int(batch_id), "stack_update", f"main stack_pcs -> {pcs:g} req={req_id}", actor)
    return {"batch": get_batch(int(batch_id)), "ledger_id": ledger_id, "request_id": req_id}


# ---------------------------------------------------------------------------
# 乙路：旁路账册 + 影子叠片包双写
# ---------------------------------------------------------------------------

def _insert_shadow(
    conn, ledger_id: int, batch: Any, freeze: Any, shadow_pcs: float,
    operator: str | None, reason: str | None, ts: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO stack_shadow_package(
          ledger_id, batch_id, batch_no, freeze_id, base_pcs, shadow_pcs,
          status, operator, reason, created_at)
        VALUES (?,?,?,?,?,?, 'active', ?, ?, ?)
        """,
        (
            int(ledger_id), int(batch["id"]), batch["batch_no"], int(freeze["id"]),
            float(freeze["stack_pcs"]), float(shadow_pcs), operator, reason, ts,
        ),
    )
    return int(cur.lastrowid)


def record_intent(
    batch_id: int,
    new_pcs: Any,
    actor: str,
    *,
    reason: str | None = None,
    request_id: str | None = None,
    operator: str | None = None,
) -> dict[str, Any]:
    """登记改数意图：账册行与影子叠片包在同一事务双写；主轨不动。"""
    pcs = _validate_pcs(new_pcs)
    req_id = request_id or f"intent-{secrets.token_hex(6)}"

    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            batch = _find_batch_row(conn, int(batch_id), None)
            if batch is None:
                raise ValueError(f"层压批不存在: id={batch_id}")
            # 幂等：同一 request_id 的双写请求直接返回既有两轨
            dup = conn.execute(
                "SELECT * FROM stack_change_ledger WHERE request_id=? AND track='intent'", (req_id,)
            ).fetchone()
            if dup is not None:
                shadow = conn.execute(
                    "SELECT * FROM stack_shadow_package WHERE ledger_id=?", (dup["id"],)
                ).fetchone()
                conn.commit()
                return {
                    "ledger": {**dict(dup), "shadow_id": shadow["id"] if shadow else None},
                    "shadow": dict(shadow) if shadow else None,
                    "idempotent": True,
                }
            freeze = _active_freeze_row(conn, int(batch_id)) or _latest_freeze_row(conn, int(batch_id))
            if freeze is None:
                raise ValueError("批次尚无起跑冻结快照，活改意图只能挂在冻结血缘边之后登记")

            ts = now_iso()
            ledger_id = _append_ledger(
                conn, batch=batch, freeze=freeze, channel="intent", track="intent",
                verdict="recorded", from_pcs=float(freeze["stack_pcs"]), to_pcs=pcs,
                reason=reason, operator=operator or actor, actor=actor, request_id=req_id,
                detail=f"改数意图 {float(freeze['stack_pcs']):g}->{pcs:g}：旁路账册+影子包双写，主轨不动",
            )
            shadow_id = _insert_shadow(
                conn, ledger_id, batch, freeze, pcs, operator or actor, reason, ts
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    audit(
        "stack_change_ledger", ledger_id, "stack_intent_double_write",
        f"batch={batch['batch_no']} shadow={pcs:g} shadow_id={shadow_id} req={req_id}", actor,
    )
    ledger_row = get_ledger(ledger_id)
    shadow_row = get_shadow(shadow_id)
    assert ledger_row is not None and shadow_row is not None
    ledger_row["shadow_id"] = shadow_id
    return {"ledger": ledger_row, "shadow": shadow_row, "idempotent": False}


# ---------------------------------------------------------------------------
# 读模型：层压详情 / 固化画布 / 串焊附页 / 看板 / 归档
# ---------------------------------------------------------------------------

def get_batch(batch_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM lamin_batch WHERE id=?", (int(batch_id),)).fetchone()
    return dict(row) if row else None


def get_freeze(batch_id: int | None = None, batch_no: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if batch_id is not None:
            row = _latest_freeze_row(conn, int(batch_id))
        elif batch_no:
            row = conn.execute(
                "SELECT * FROM lam_stack_freeze WHERE batch_no=? ORDER BY id DESC LIMIT 1", (batch_no,)
            ).fetchone()
        else:
            return None
    return dict(row) if row else None


def get_lock(batch_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = _lock_row(conn, int(batch_id))
    return dict(row) if row else None


def get_ledger(ledger_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM stack_change_ledger WHERE id=?", (int(ledger_id),)).fetchone()
    return dict(row) if row else None


def get_shadow(shadow_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM stack_shadow_package WHERE id=?", (int(shadow_id),)).fetchone()
    return dict(row) if row else None


def active_shadows(batch_id: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM stack_shadow_package WHERE status='active'"
    args: tuple[Any, ...] = ()
    if batch_id is not None:
        sql += " AND batch_id=?"
        args = (int(batch_id),)
    sql += " ORDER BY id"
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return _dicts(rows)


def list_archived_shadows(batch_id: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM stack_shadow_package WHERE status='archived'"
    args: tuple[Any, ...] = ()
    if batch_id is not None:
        sql += " AND batch_id=?"
        args = (int(batch_id),)
    sql += " ORDER BY id"
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return _dicts(rows)


def batch_detail(batch_id: int) -> dict[str, Any]:
    batch = get_batch(int(batch_id))
    if batch is None:
        raise ValueError(f"层压批不存在: id={batch_id}")
    freeze = get_freeze(batch_id=int(batch_id))
    lock = get_lock(int(batch_id))
    with connect() as conn:
        ledger = _dicts(conn.execute(
            "SELECT * FROM stack_change_ledger WHERE batch_id=? ORDER BY id", (int(batch_id),)
        ).fetchall())
        shadows = _dicts(conn.execute(
            "SELECT * FROM stack_shadow_package WHERE batch_id=? ORDER BY id", (int(batch_id),)
        ).fetchall())
    return {
        "batch": batch,
        "freeze": freeze,
        "lock": lock or {"state": "none", "reason": "该批次尚未开跑，叠片锁未建立"},
        "ledger": ledger,
        "shadows": shadows,
        "canvas": cure_canvas(batch_id=int(batch_id)),
    }


def cure_canvas(
    *,
    batch_id: int | None = None,
    batch_no: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """固化依赖画布：固化温区席唯一认的叠片读集合 = 起跑冻结快照。"""
    target = ref if ref is not None else batch_no
    with connect() as conn:
        batch = _find_batch_row(conn, batch_id, target)
        if batch is None:
            return {
                "ref": target, "batch_id": batch_id, "batch_no": batch_no, "run_no": None,
                "status": None, "lamp": "gray", "ready": False, "code": "BATCH_NOT_FOUND",
                "message": f"未找到引用批次: {target}", "reasons": [f"未找到引用批次: {target}"],
                "official_stack_pcs": None, "frozen_stack_pcs": None, "cure_read_stack_pcs": None,
                "consistent": None, "lineage_edge": None, "lock_reason": None,
                "active_shadows": [], "shadow_intent_pcs": [], "archived_shadow_count": 0,
                "read_track": {"table": "lam_stack_freeze", "column": "stack_pcs",
                               "source": "run_start_snapshot"},
            }
        bid = int(batch["id"])
        freeze = _latest_freeze_row(conn, bid)
        lock = _lock_row(conn, bid)
        shadows = _dicts(conn.execute(
            "SELECT * FROM stack_shadow_package WHERE batch_id=? AND status='active' ORDER BY id", (bid,)
        ).fetchall())
        archived_n = conn.execute(
            "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=? AND status='archived'", (bid,)
        ).fetchone()["c"]

    status = str(batch["status"] or "")
    main_pcs = float(batch["stack_pcs"])
    frozen_pcs = float(freeze["stack_pcs"]) if freeze is not None else None
    consistent = (
        frozen_pcs is not None and abs(main_pcs - frozen_pcs) <= 1e-6
    )
    lock_reason = str(lock["reason"]) if lock is not None and lock["reason"] else (
        freeze["lineage_edge"] if freeze is not None else None
    )

    reasons: list[str] = []
    if freeze is None and status in RUNNING_STATUSES:
        lamp, code, ready = "red", "NO_FREEZE", False
        reasons.append(f"批次处于「{status}」但无起跑冻结快照，固化没有叠片读集合")
    elif freeze is None and status in CAVITY_CLOSED_STATUSES:
        lamp, code, ready = "red", "NO_FREEZE", False
        reasons.append("腔体已结案却无起跑冻结边，固化对账无据，禁止齐套放行")
    elif freeze is None:
        lamp, code, ready = "gray", "NOT_STARTED", False
        reasons.append(f"批次当前态「{status}」，尚未开跑冻结叠片，固化画布待起跑快照")
    elif not consistent:
        lamp, code, ready = "red", "STACK_MISMATCH", False
        reasons.append(
            f"主档叠片 {main_pcs:g} 与起跑冻结 {frozen_pcs:g} 不一致（活参污染，夹具/旁路偷改），"
            f"固化对账对不上开跑瞬间冻结值，齐套灯红"
        )
    elif status in RUNNING_STATUSES:
        lamp, code, ready = "amber", "RUN_BUSY", False
        reasons.append(
            f"层压腔体运行中（{status}），叠片已锁写并同步示忙；固化只认起跑冻结 {frozen_pcs:g} 片，"
            f"须待腔体结案"
        )
    elif status in CAVITY_CLOSED_STATUSES or freeze["status"] == "closed":
        lamp, code, ready = "green", "CURE_READY", True
        reasons.append(f"腔体已结案，固化绑定起跑冻结叠片 {frozen_pcs:g} 片，对账同源")
        if archived_n:
            reasons.append(f"{archived_n} 条影子改数意图已进只读归档，不进入固化正式读轨")
    else:
        lamp, code, ready = "amber", "FROZEN_HOLD", False
        reasons.append(f"已有起跑冻结 {frozen_pcs:g} 片，但批次当前态「{status}」，未达固化齐套")

    return {
        "ref": target,
        "batch_id": bid,
        "batch_no": batch["batch_no"],
        "run_no": freeze["run_no"] if freeze is not None else None,
        "status": status,
        "lamp": lamp,
        "ready": ready,
        "code": code,
        "message": "；".join(reasons),
        "reasons": reasons,
        "official_stack_pcs": main_pcs,
        "frozen_stack_pcs": frozen_pcs,
        "cure_read_stack_pcs": frozen_pcs if freeze is not None else None,
        "consistent": consistent if freeze is not None else None,
        "lineage_edge": freeze["lineage_edge"] if freeze is not None else None,
        "lock_reason": lock_reason,
        "active_shadows": shadows,
        "shadow_intent_pcs": [float(s["shadow_pcs"]) for s in shadows],
        "archived_shadow_count": int(archived_n),
        "read_track": {
            "table": "lam_stack_freeze",
            "column": "stack_pcs",
            "source": "run_start_snapshot",
            "rule": "固化温区席服务只认起跑快照；禁止进行中活参混入正式读轨",
        },
    }


def stack_view_for_layout(layout_no: str) -> dict[str, Any]:
    """串焊排版附页：只呈现与该排版关联批次的起跑冻结层数。"""
    if not layout_no:
        raise ValueError("layout_no不能为空")
    with connect() as conn:
        batch = conn.execute(
            "SELECT * FROM lamin_batch WHERE layout_no=? ORDER BY id DESC LIMIT 1", (str(layout_no),)
        ).fetchone()
        if batch is None:
            return {
                "layout_no": layout_no, "found": False, "batch_no": None,
                "display_stack_pcs": None, "frozen_stack_pcs": None, "main_stack_pcs": None,
                "official_read_track": None, "shadow_intent_pcs": [],
                "note": "该排版尚无关联层压批，串焊排版不显示任何层数",
            }
        freeze = _latest_freeze_row(conn, int(batch["id"]))
        shadow_pcs = [
            float(r["shadow_pcs"]) for r in conn.execute(
                "SELECT shadow_pcs FROM stack_shadow_package WHERE batch_id=? ORDER BY id", (int(batch["id"]),)
            ).fetchall()
        ]
    frozen_pcs = float(freeze["stack_pcs"]) if freeze is not None else None
    display = frozen_pcs if frozen_pcs is not None else float(batch["stack_pcs"])
    return {
        "layout_no": layout_no,
        "found": True,
        "batch_no": batch["batch_no"],
        "status": batch["status"],
        "display_stack_pcs": display,
        "frozen_stack_pcs": frozen_pcs,
        "main_stack_pcs": float(batch["stack_pcs"]),
        "official_read_track": "lam_stack_freeze" if freeze is not None else "lamin_batch",
        "shadow_intent_pcs": shadow_pcs,
        "note": "串焊排版只显示起跑冻结层数；影子改数意图仅存旁路账册/只读归档，不显示为虚构新层数",
    }


_LAMP_RANK = {"red": 3, "amber": 2, "gray": 1, "green": 0}


def stack_board() -> dict[str, Any]:
    """层压闸机/批册共用的叠片锁看板：逐批灯态 + 聚合最坏灯。"""
    with connect() as conn:
        batches = _dicts(conn.execute("SELECT * FROM lamin_batch ORDER BY id").fetchall())
        counts = {
            "mismatch": conn.execute(
                "SELECT COUNT(*) AS c FROM lam_stack_freeze f JOIN lamin_batch b ON b.id=f.batch_id "
                "WHERE f.status='frozen' AND ABS(f.stack_pcs-b.stack_pcs)>1e-6"
            ).fetchone()["c"],
            "active_shadows": conn.execute(
                "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE status='active'"
            ).fetchone()["c"],
            "archived_shadows": conn.execute(
                "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE status='archived'"
            ).fetchone()["c"],
            "blocked": conn.execute(
                "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE verdict='blocked'"
            ).fetchone()["c"],
            "conflict": conn.execute(
                "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE verdict='conflict'"
            ).fetchone()["c"],
            "intents": conn.execute(
                "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE track='intent' AND verdict='recorded'"
            ).fetchone()["c"],
        }

    items: list[dict[str, Any]] = []
    locked_count = 0
    worst = "green"
    for b in batches:
        canvas = cure_canvas(batch_id=int(b["id"]))
        freeze = get_freeze(batch_id=int(b["id"]))
        is_locked = (
            freeze is not None
            and freeze["status"] == "frozen"
            and str(b["status"] or "") in RUNNING_STATUSES
        )
        if is_locked:
            locked_count += 1
        lamp = canvas["lamp"]
        if _LAMP_RANK.get(lamp, 0) > _LAMP_RANK.get(worst, 0):
            worst = lamp
        items.append({
            "batch_id": int(b["id"]),
            "batch_no": b["batch_no"],
            "layout_no": b.get("layout_no"),
            "status": b["status"],
            "main_stack_pcs": float(b["stack_pcs"]),
            "frozen_stack_pcs": canvas["frozen_stack_pcs"],
            "locked": is_locked,
            "consistent": canvas["consistent"],
            "lamp": lamp,
            "code": canvas["code"],
            "ready": canvas["ready"],
            "lock_reason": canvas["lock_reason"],
            "run_no": canvas["run_no"],
            "active_shadows": len(canvas["active_shadows"]),
            "archived_shadows": canvas["archived_shadow_count"],
            "message": canvas["message"],
        })

    return {
        "title": "叠片锁 · 冻结血缘与影子账册看板",
        "running_statuses": list(RUNNING_STATUSES),
        "lamp": worst if items else "green",
        "ready_all": all(i["ready"] for i in items) if items else True,
        "total_batches": len(items),
        "locked_count": locked_count,
        "mismatch_count": int(counts["mismatch"]),
        "active_shadow_count": int(counts["active_shadows"]),
        "archived_shadow_count": int(counts["archived_shadows"]),
        "blocked_count": int(counts["blocked"]),
        "conflict_count": int(counts["conflict"]),
        "intent_count": int(counts["intents"]),
        "items": items,
    }
