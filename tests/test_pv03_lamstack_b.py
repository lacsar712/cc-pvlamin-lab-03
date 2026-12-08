# -*- coding: utf-8 -*-
"""pv03 · 乙侧：改数意图入旁路账册，双写两轨影子叠片包。

契约：
- 进行中允许登记“改数意图”：账册行 + 影子叠片包在同一事务双写，账实同源；
  主轨 lamin_batch.stack_pcs 与冻结边一律不动；
- 固化温区席服务只认起跑快照读集合；进行中固化齐套灯必须示忙（不得假绿）；
- 假绿分属三处：层压批册（batch detail/board）、固化曲线屏（cure canvas）、
  层压闸机（gate board/snapshot readiness）——三处都不得在活参混入时亮绿；
- 腔体结案（批次 -> 已完成）后影子包进只读归档，固化仍绑冻结叠片；
- 串焊排版不显示虚构新层数；五个指定页面须携带同步示忙/锁态载体。

修复前先见红，修复后全绿。
"""
from __future__ import annotations

import pytest

from lamstack_kit import (
    ENG_B,
    FROZEN_PCS,
    INTENT_PCS,
    ROGUE_PCS,
    RUN_KEY,
    LAYOUT_KEY,
    LamStackKit,
    kit,  # noqa: F401
)

PAGES = [
    ("/batches.html", "叠片锁"),
    ("/cures.html", "固化依赖画布"),
    ("/vacuums.html", "stack-busy-strip"),
    ("/els.html", "stack-busy-strip"),
    ("/frames.html", "stack-busy-strip"),
]


def test_b01_intent_double_writes_ledger_and_shadow_package(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    rec = kit.ls.record_intent(
        bid, INTENT_PCS, ENG_B, reason="值班核对疑似 19 层，登记意图", request_id="req-b01"
    )
    assert rec["ledger"]["verdict"] == "recorded"
    assert rec["ledger"]["track"] == "intent"
    assert float(rec["ledger"]["to_pcs"]) == INTENT_PCS
    assert rec["shadow"]["id"] == rec["ledger"]["shadow_id"] or rec["shadow"]["ledger_id"] == rec["ledger"]["id"]
    assert float(rec["shadow"]["shadow_pcs"]) == INTENT_PCS
    assert float(rec["shadow"]["base_pcs"]) == FROZEN_PCS
    assert rec["shadow"]["status"] == "active"

    # 主轨叠片不动
    assert float(kit.get_batch(bid)["stack_pcs"]) == FROZEN_PCS
    freeze = kit.ls.get_freeze(batch_id=bid)
    assert float(freeze["stack_pcs"]) == FROZEN_PCS

    # 跨表联查：冻结主边 ⋈ 主档 ⋈ 账册 ⋈ 影子包，账实同源
    join = kit.raw_query(
        """
        SELECT f.batch_no AS fno, f.stack_pcs AS frozen_pcs, b.stack_pcs AS main_pcs,
               l.id AS ledger_id, l.to_pcs AS intent_pcs, l.verdict AS verdict,
               s.id AS shadow_id, s.shadow_pcs AS shadow_pcs, s.status AS shadow_status
        FROM lam_stack_freeze f
        JOIN lamin_batch b ON b.id = f.batch_id
        JOIN stack_change_ledger l ON l.freeze_id = f.id AND l.id = ?
        JOIN stack_shadow_package s ON s.ledger_id = l.id
        WHERE f.batch_no = ?
        """,
        (rec["ledger"]["id"], RUN_KEY),
    )
    assert len(join) == 1, join
    j = join[0]
    assert j["fno"] == RUN_KEY
    assert float(j["frozen_pcs"]) == float(j["main_pcs"]) == FROZEN_PCS
    assert float(j["intent_pcs"]) == float(j["shadow_pcs"]) == INTENT_PCS
    assert j["verdict"] == "recorded" and j["shadow_status"] == "active"


def test_b02_multiple_intents_each_double_written_and_reconcilable(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    for i, pcs in enumerate((15.0, 17.0, 21.0)):
        kit.ls.record_intent(bid, pcs, f"工艺员乙{i}", reason=f"意图{i}", request_id=f"req-b02-{i}")
    ledgers = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=? AND track='intent' AND verdict='recorded'",
        (bid,),
    )[0]["c"]
    shadows = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=? AND status='active'", (bid,)
    )[0]["c"]
    assert ledgers == 3 and shadows == 3
    # 每条影子都能回链唯一账册，且数值同源
    pairs = kit.raw_query(
        """SELECT l.to_pcs AS lp, s.shadow_pcs AS sp, COUNT(*) AS c
           FROM stack_shadow_package s JOIN stack_change_ledger l ON l.id=s.ledger_id
           WHERE s.batch_id=? GROUP BY s.id""",
        (bid,),
    )
    assert len(pairs) == 3
    assert all(float(p["lp"]) == float(p["sp"]) for p in pairs)


def test_b03_cure_canvas_reads_only_frozen_set_while_running(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    kit.ls.record_intent(bid, INTENT_PCS, ENG_B, reason="活改意图", request_id="req-b03")

    canvas = kit.ls.cure_canvas(batch_no=RUN_KEY)
    # 固化服务只认起跑快照
    assert float(canvas["cure_read_stack_pcs"]) == FROZEN_PCS
    assert float(canvas["frozen_stack_pcs"]) == FROZEN_PCS
    assert float(canvas["official_stack_pcs"]) == FROZEN_PCS
    assert canvas["read_track"]["table"] == "lam_stack_freeze"
    # 影子意图值可见于审计清单，但不得进入读集合
    assert INTENT_PCS in [float(x["shadow_pcs"]) for x in canvas["active_shadows"]]
    # 运行中必须示忙，齐套灯不得绿
    assert canvas["lamp"] == "amber"
    assert canvas["code"] == "RUN_BUSY"
    assert canvas["ready"] is False
    assert any("冻结" in r for r in canvas["reasons"])


def test_b04_no_false_green_on_batch_book_cure_screen_and_gate(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login()
    kit.ls.record_intent(bid, INTENT_PCS, ENG_B, reason="乙路意图", request_id="req-b04")

    # 表面 1：层压批册（详情/批看板）
    detail = kit.ls.batch_detail(bid)
    assert detail["canvas"]["ready"] is False
    assert detail["canvas"]["lamp"] != "green"
    board = kit.ls.stack_board()
    item = next(i for i in board["items"] if i["batch_id"] == bid)
    assert item["locked"] is True
    assert item["lamp"] != "green"

    # 表面 2：固化曲线屏（HTTP 画布接口）
    st, canvas, _ = kit.http("GET", f"/api/cures/stack-canvas?batch_no={RUN_KEY}", token=token)
    assert st == 200, canvas
    assert canvas["ready"] is False
    assert canvas["lamp"] in {"amber", "red"}
    assert float(canvas["cure_read_stack_pcs"]) == FROZEN_PCS

    # 表面 3：层压闸机（board 总览 + snapshot 依赖画布 + readiness 灯）
    gate = kit.gate.board()
    sg = gate["stack_gate"]
    assert sg["lamp"] != "green"
    assert sg["locked_count"] >= 1
    lam_checks = [c for c in gate["readiness"]["checks"] if "lam_stack" in str(c.get("title"))]
    assert lam_checks and lam_checks[0]["ok"] is False, gate["readiness"]

    st, snap, _ = kit.http("GET", f"/api/gate/snapshot?ref={RUN_KEY}", token=token)
    assert st == 200, snap
    assert snap["stack"]["ready"] is False
    assert snap["stack"]["lamp"] != "green"
    snap_lam = [c for c in snap["readiness"]["checks"] if "lam_stack" in str(c.get("title"))]
    assert snap_lam and snap_lam[0]["ok"] is False


def test_b05_after_cavity_close_shadow_archived_and_cure_green_still_frozen(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    kit.ls.record_intent(bid, INTENT_PCS, ENG_B, reason="结案前意图", request_id="req-b05")

    # 腔体结案：层压批走到已完成（状态口同事务结影子归档）
    closed = kit.batches.update_status(bid, "已完成", "dispatcher")
    assert closed["status"] == "已完成"

    freeze = kit.ls.get_freeze(batch_id=bid)
    assert freeze["status"] == "closed" and freeze["closed_at"]

    shadows = kit.raw_query("SELECT * FROM stack_shadow_package WHERE batch_id=?", (bid,))
    assert shadows and all(s["status"] == "archived" and s["archived_at"] for s in shadows)
    assert all(float(s["shadow_pcs"]) == INTENT_PCS for s in shadows)

    archive = kit.ls.list_archived_shadows(batch_id=bid)
    assert len(archive) == 1 and float(archive[0]["shadow_pcs"]) == INTENT_PCS
    assert kit.ls.active_shadows(batch_id=bid) == []

    canvas = kit.ls.cure_canvas(batch_no=RUN_KEY)
    assert canvas["lamp"] == "green"
    assert canvas["code"] == "CURE_READY"
    assert canvas["ready"] is True
    # 结案后固化仍绑冻结叠片，不是影子 19
    assert float(canvas["cure_read_stack_pcs"]) == FROZEN_PCS
    assert canvas["archived_shadow_count"] == 1


def test_b06_stringer_layout_never_shows_fabricated_layers(kit: LamStackKit):
    batch = kit.create_run_batch(layout_no=LAYOUT_KEY)
    bid = batch["id"]
    token = kit.login()
    kit.ls.record_intent(bid, INTENT_PCS, ENG_B, reason="虚构层数", request_id="req-b06")

    view = kit.ls.stack_view_for_layout(LAYOUT_KEY)
    assert view["layout_no"] == LAYOUT_KEY
    assert float(view["display_stack_pcs"]) == FROZEN_PCS
    assert view["official_read_track"] == "lam_stack_freeze"
    # 官方排版展示字段里不得出现虚构新层数
    assert INTENT_PCS not in [float(view["display_stack_pcs"])]

    st, data, _ = kit.http("GET", f"/api/lamstack/layout?layout_no={LAYOUT_KEY}", token=token)
    assert st == 200, data
    assert float(data["display_stack_pcs"]) == FROZEN_PCS

    # 串焊页本体可打开且带叠片策略附页载体
    st, _data, html_raw = kit.http("GET", "/strings.html", token=token)
    assert st == 200 and "叠片策略附页" in html_raw.decode("utf-8")


def test_b07_intent_double_write_is_atomic_on_bad_input(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    before_l = kit.raw_query("SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=?", (bid,))[0]["c"]
    before_s = kit.raw_query("SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=?", (bid,))[0]["c"]
    with pytest.raises(ValueError):
        kit.ls.record_intent(bid, -3.0, ENG_B, reason="非法负数", request_id="req-b07-bad")
    with pytest.raises(ValueError):
        kit.ls.record_intent(999999, 17.0, ENG_B, reason="不存在批次", request_id="req-b07-missing")
    after_l = kit.raw_query("SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=?", (bid,))[0]["c"]
    after_s = kit.raw_query("SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=?", (bid,))[0]["c"]
    assert before_l == after_l and before_s == after_s


def test_b08_five_required_pages_carry_sync_busy_surface(kit: LamStackKit):
    token = kit.login()
    for path, marker in PAGES:
        st, _data, raw = kit.http("GET", path, token=token)
        assert st == 200, f"{path} 打开失败 st={st}"
        text = raw.decode("utf-8")
        assert marker in text, f"{path} 缺少同步示忙/锁态载体标记 {marker!r}"
    for asset in (
        "/static/js/common.js",
        "/static/js/pages/batches.js",
        "/static/js/pages/cures.js",
        "/static/js/pages/vacuums.js",
        "/static/js/pages/els.js",
        "/static/js/pages/frames.js",
        "/static/css/pvlamin.css",
    ):
        st, _data, raw = kit.http("GET", asset)
        assert st == 200 and raw, f"资源缺失 {asset}"
    batches_js = kit.http("GET", "/static/js/pages/batches.js")[2].decode("utf-8")
    assert "/stack-intent" in batches_js and "/stack" in batches_js
    cures_js = kit.http("GET", "/static/js/pages/cures.js")[2].decode("utf-8")
    assert "stack-canvas" in cures_js


def test_b09_rogue_tamper_via_fixture_makes_cure_lamp_red_not_green(kit: LamStackKit):
    """乙侧假绿的进攻面：夹具偷改主档后，固化看板绝不能亮可进入绿。"""
    batch = kit.create_run_batch()
    bid = batch["id"]
    kit.rogue_tamper(bid, pcs=ROGUE_PCS)
    token = kit.login()
    st, canvas, _ = kit.http("GET", f"/api/cures/stack-canvas?batch_no={RUN_KEY}", token=token)
    assert st == 200
    assert canvas["lamp"] == "red" and canvas["ready"] is False
    st, gate, _ = kit.http("GET", "/api/gate/board", token=token)
    assert st == 200
    assert gate["stack_gate"]["lamp"] == "red"
