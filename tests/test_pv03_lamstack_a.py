# -*- coding: utf-8 -*-
"""pv03 · 甲侧：层压跑起来后叠片字段锁写。

契约：
- 开跑瞬间把主档叠片计数与冻结血缘边在同一事务写定（起跑快照）；
- 进行中批次的主档叠片计数任何正式写口都不得动，改数在同事务被挡回（409），
  主表叠片与冻结血缘边同写不动；
- 锁写理由写回层压详情；跑态保持；只读账号不可写；
- 夹具 LAM-RUN-STACK 绕过写口偷改主档后，系统必须检出对账不符并保持跑态，
  不得静默、不得把腔体标成结案/放行。

本文件在修复前必须先见红（features 缺失/断言失败），修复后全绿。
"""
from __future__ import annotations

import pytest

from lamstack_kit import (
    ENG_A,
    FROZEN_PCS,
    ROGUE_PCS,
    RUN_KEY,
    LamStackKit,
    kit,  # noqa: F401  pytest fixture
)


def test_a01_run_start_freezes_stack_count_and_lineage_edge_together(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    assert batch["status"] == "升温中"
    assert float(batch["stack_pcs"]) == FROZEN_PCS

    freeze = kit.ls.get_freeze(batch_id=bid)
    assert freeze is not None, "开跑必须写起跑冻结快照"
    assert float(freeze["stack_pcs"]) == FROZEN_PCS
    assert freeze["batch_no"] == RUN_KEY
    assert freeze["run_no"] == RUN_KEY or freeze["run_no"]
    assert freeze["status"] == "frozen"
    # 冻结血缘边必须把主边批次行与冻结边串起来
    edge = str(freeze["lineage_edge"])
    assert str(bid) in edge and str(freeze["id"]) in edge, edge

    lock = kit.ls.get_lock(batch_id=bid)
    assert lock is not None and lock["state"] == "locked"
    assert "冻结" in str(lock["reason"]) and "锁写" in str(lock["reason"])

    rows = kit.raw_query(
        "SELECT channel, verdict, track FROM stack_change_ledger WHERE batch_id=? ORDER BY id",
        (bid,),
    )
    assert any(r["track"] == "freeze-edge" and r["verdict"] == "frozen" for r in rows), rows


def test_a02_master_stack_edit_while_running_blocked_in_same_txn(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    freeze_before = kit.ls.get_freeze(batch_id=bid)

    with pytest.raises(kit.ls.StackLockedError) as exc:
        kit.ls.update_master_stack(
            bid, ROGUE_PCS, ENG_A, reason="值班途中改叠片 13->17", request_id="req-a02-1"
        )
    err = exc.value
    assert err.code == "STACK_LOCKED"
    assert err.status == 409
    assert err.payload.get("lock_reason")

    # 主边叠片零改动
    after = kit.get_batch(bid)
    assert float(after["stack_pcs"]) == FROZEN_PCS
    assert after["status"] == "升温中"  # 跑态保持
    # 冻结血缘边同写不动
    freeze_after = kit.ls.get_freeze(batch_id=bid)
    assert freeze_after["id"] == freeze_before["id"]
    assert float(freeze_after["stack_pcs"]) == FROZEN_PCS
    assert freeze_after["lineage_edge"] == freeze_before["lineage_edge"]
    # 甲路挡回不得产生主轨 committed 账/影子包
    committed = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=? AND track='main' AND verdict='committed'",
        (bid,),
    )[0]["c"]
    assert committed == 0
    shadows = kit.raw_query("SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=?", (bid,))[0]["c"]
    assert shadows == 0


def test_a03_blocked_edit_over_http_returns_409_and_reason_in_detail(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login()

    st, data, _ = kit.http(
        "POST",
        f"/api/batches/{bid}/stack",
        {"stack_pcs": ROGUE_PCS, "reason": "值班改数", "operator": ENG_A, "request_id": "req-a03"},
        token=token,
    )
    assert st == 409, data
    assert data["code"] == "STACK_LOCKED"
    assert data.get("lock_reason"), data

    st2, detail, _ = kit.http("GET", f"/api/lamstack/batch/{bid}", token=token)
    assert st2 == 200, detail
    assert detail["lock"]["state"] == "locked"
    assert "冻结" in detail["lock"]["reason"]

    st3, one, _ = kit.http("GET", f"/api/batches/{bid}", token=token)
    assert st3 == 200, one
    assert float(one["item"]["stack_pcs"]) == FROZEN_PCS


def test_a04_lock_reason_written_back_to_lamination_detail(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    detail = kit.ls.batch_detail(bid)
    assert detail["batch"]["batch_no"] == RUN_KEY
    reason = detail["lock"]["reason"]
    assert reason and ("LAM-RUN-STACK" in reason or "冻结" in reason)
    assert detail["canvas"]["code"] in {"RUN_BUSY", "STACK_MISMATCH"}


def test_a05_repeated_blocked_attempts_keep_run_state_and_zero_change(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login()
    for i, pcs in enumerate((15.0, 17.0, 21.0)):
        st, data, _ = kit.http(
            "POST", f"/api/batches/{bid}/stack",
            {"stack_pcs": pcs, "reason": f"第{i+1}次手改", "request_id": f"req-a05-{i}"},
            token=token,
        )
        assert st == 409 and data["code"] == "STACK_LOCKED", data
    row = kit.get_batch(bid)
    assert float(row["stack_pcs"]) == FROZEN_PCS
    assert row["status"] == "升温中"


def test_a06_observer_role_cannot_write_stack_lock_endpoint(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login("observer", "pvlamin")
    st, data, _ = kit.http(
        "POST", f"/api/batches/{bid}/stack", {"stack_pcs": ROGUE_PCS}, token=token
    )
    assert st == 403, data
    assert kit.get_batch(bid)["stack_pcs"] == FROZEN_PCS


def test_a07_fixture_rogue_tamper_is_detected_as_mismatch_with_run_kept(kit: LamStackKit):
    """失败测甲：主叠片已被夹具偷改、腔体仍标跑态——系统必须红报对账不符。"""
    batch = kit.create_run_batch()
    bid = batch["id"]
    kit.rogue_tamper(bid, pcs=ROGUE_PCS)  # LAM-RUN-STACK 偷改复现

    # 跑态不得被检测逻辑擅自改写
    still_running = kit.get_batch(bid)
    assert still_running["status"] == "升温中"
    assert float(still_running["stack_pcs"]) == ROGUE_PCS  # 夹具确实污染了主档

    canvas = kit.ls.cure_canvas(batch_no=RUN_KEY)
    assert canvas["lamp"] == "red"
    assert canvas["code"] == "STACK_MISMATCH"
    assert canvas["ready"] is False
    assert canvas["consistent"] is False
    assert float(canvas["official_stack_pcs"]) == ROGUE_PCS
    # 固化读集合仍只认起跑冻结值
    assert float(canvas["frozen_stack_pcs"]) == FROZEN_PCS
    assert float(canvas["cure_read_stack_pcs"]) == FROZEN_PCS

    board = kit.ls.stack_board()
    assert board["mismatch_count"] >= 1
    assert board["lamp"] == "red"

    gate = kit.gate.board()
    assert gate["stack_gate"]["mismatch_count"] >= 1
    assert gate["stack_gate"]["lamp"] == "red"


def test_a08_pre_run_edit_is_allowed_and_freeze_captures_latest_at_start(kit: LamStackKit):
    """锁是跑态锁：未开跑的试压批允许正常改数，开跑瞬间冻结的是改后值。"""
    pre = kit.create_run_batch(batch_no="BATC-PRE", run_status=None)
    bid = pre["id"]
    assert pre["status"] == "试压"
    res = kit.ls.update_master_stack(bid, 14.0, ENG_A, reason="开跑前核定 14 层")
    assert float(res["batch"]["stack_pcs"]) == 14.0

    started = kit.batches.update_status(bid, "升温中", "dispatcher")
    assert started["status"] == "升温中"
    freeze = kit.ls.get_freeze(batch_id=bid)
    assert float(freeze["stack_pcs"]) == 14.0


def test_a09_running_status_changes_do_not_duplicate_freeze(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    kit.batches.update_status(bid, "进行中", "dispatcher")
    kit.batches.update_status(bid, "降温中", "dispatcher")
    rows = kit.raw_query(
        "SELECT COUNT(*) AS c FROM lam_stack_freeze WHERE batch_id=? AND status='frozen'",
        (bid,),
    )[0]["c"]
    assert rows == 1
    assert kit.get_batch(bid)["status"] == "降温中"
