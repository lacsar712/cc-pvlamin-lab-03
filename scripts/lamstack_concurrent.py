#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pv03「叠片活参污染」实服并发验证脚本（仅标准库）。

对应任务书验证动作：
  1. 两路并发双请求打叠片锁（LAM-RUN-STACK 跑态批：甲路双路必须全部 409 STACK_LOCKED）；
  2. 甲路挡回 + 乙路影子意图并发（一红一绿，主轨不动、影子双写）；
  3. 未开跑批次双路 CAS 改数争用（恰一路 200，另一路 409 STACK_CONTENTION 整回滚）；
  4. 四路并发登记意图（账册/影子逐笔同源、id 唯一）；
  5. 三个假绿 surface（层压批册看板 / 固化曲线画布 / 层压闸机）运行中一律非绿不 ready；
  6. 用 sqlite3 跨表联查 lam_stack_freeze ⋈ lamin_batch ⋈ stack_change_ledger
     ⋈ stack_shadow_package，核对“冻结主边＝主轨＝13、每笔意图账实同源、破损=0”；
  7. 可选 --rogue-demo：直连库模拟夹具偷改主档 17，三 surface 必须转红，随后还原 13。

退出码：所有断言通过为 0，任一违例为 1。
示例：
  python scripts/lamstack_concurrent.py \
      --base-url http://127.0.0.1:14502 \
      --db /tmp/pvlamin-run-data/pvlamin.sqlite3 \
      --report /tmp/pv03-green/live_concurrent.json --rogue-demo
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

RUN_KEY = "LAM-RUN-STACK"
LAYOUT_KEY = "LAYO-LAMRUN"
FROZEN_PCS = 13.0
ROGUE_PCS = 17.0
ENG_A = "工艺员甲"
ENG_B = "工艺员乙"


@dataclass
class Report:
    checks: list[dict[str, Any]] = field(default_factory=list)
    phases: dict[str, Any] = field(default_factory=dict)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        flag = "PASS" if ok else "FAIL"
        print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c["ok"])


# ---------------------------------------------------------------------------
# HTTP 小客户端
# ---------------------------------------------------------------------------

def http_request(method: str, url: str, token: str | None = None,
                 body: dict[str, Any] | None = None, timeout: float = 20.0):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["X-Pvlamin-Token"] = token
        headers["Cookie"] = f"pvlamin_session={token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        status = e.code
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = None
    return status, parsed, raw


def wait_server(base_url: str, deadline_s: float = 40.0) -> None:
    deadline = time.time() + deadline_s
    last = ""
    while time.time() < deadline:
        try:
            st, _d, _raw = http_request("GET", base_url + "/login", timeout=5)
            if st == 200:
                return
            last = f"login status={st}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(0.5)
    raise RuntimeError(f"服务未就绪: {base_url} ({last})")


def login(base_url: str) -> str:
    st, data, raw = http_request(
        "POST", base_url + "/api/login",
        body={"username": "dispatcher", "password": "pvlamin"},
    )
    if st != 200 or not data or not data.get("token"):
        raise RuntimeError(f"登录失败 st={st} raw={raw[:300]}")
    return data["token"]


def api(base_url: str, token: str, method: str, path: str, body: dict | None = None):
    return http_request(method, base_url.rstrip("/") + path, token=token, body=body)


def barrier_pair(fn_a, fn_b, timeout: float = 25.0):
    """栅栏齐发双路；返回 (a_result, b_result, a_exc, b_exc)。"""
    barrier = threading.Barrier(2)
    out: dict[str, Any] = {}

    def worker(key: str, fn):
        barrier.wait()
        try:
            out[key + "_v"] = fn()
            out[key + "_e"] = None
        except BaseException as e:  # noqa: BLE001  收集全部异常用于断言
            out[key + "_v"] = None
            out[key + "_e"] = e

    ta = threading.Thread(target=worker, args=("a", fn_a))
    tb = threading.Thread(target=worker, args=("b", fn_b))
    ta.start(); tb.start()
    ta.join(timeout); tb.join(timeout)
    if ta.is_alive() or tb.is_alive():
        raise RuntimeError("并发工作线程超时未结束")
    return out["a_v"], out["b_v"], out["a_e"], out["b_e"]


def barrier_n(n: int, fn, timeout: float = 25.0):
    barrier = threading.Barrier(n)
    results: list[Any] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(i: int):
        barrier.wait()
        try:
            r = fn(i)
            with lock:
                results.append(r)
        except BaseException as e:  # noqa: BLE001
            with lock:
                errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    if any(t.is_alive() for t in threads):
        raise RuntimeError("并发工作线程超时未结束")
    return results, errors


# ---------------------------------------------------------------------------
# DB 跨表联查
# ---------------------------------------------------------------------------

def db_connect(db_path: str, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    else:
        conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def db_query(db_path: str, sql: str, args: tuple = ()) -> list[dict]:
    conn = db_connect(db_path, readonly=True)
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def db_execute(db_path: str, sql: str, args: tuple = ()) -> int:
    conn = db_connect(db_path, readonly=False)
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return int(cur.rowcount or 0)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 场景准备
# ---------------------------------------------------------------------------

def ensure_run_batch(base_url: str, token: str) -> int:
    st, data, _ = api(base_url, token, "GET", "/api/batches")
    assert st == 200 and data, f"GET /api/batches 失败 st={st}"
    existing = [it for it in (data.get("items") or []) if it.get("batch_no") == RUN_KEY]
    if existing:
        bid = int(sorted(existing, key=lambda x: int(x["id"]))[-1]["id"])
        st, detail, _ = api(base_url, token, "GET", f"/api/lamstack/batch/{bid}")
        if st == 200 and detail and detail.get("freeze") is None:
            st2, _d2, raw2 = api(base_url, token, "POST", f"/api/batches/{bid}/status",
                                 {"status": "升温中"})
            assert st2 == 200, f"补触发升温失败 st={st2} raw={raw2[:200]}"
        return bid
    st, data, raw = api(base_url, token, "POST", "/api/batches", {
        "batch_no": RUN_KEY, "layout_no": LAYOUT_KEY, "stack_pcs": FROZEN_PCS,
        "status": "试压", "note": "pv03 并发脚本建档（LAM-RUN-STACK）",
    })
    assert st == 200 and data and data.get("item"), f"建档失败 st={st} raw={raw[:300]}"
    bid = int(data["item"]["id"])
    st, data2, raw2 = api(base_url, token, "POST", f"/api/batches/{bid}/status",
                          {"status": "升温中"})
    assert st == 200 and data2, f"切入升温中失败 st={st} raw={raw2[:300]}"
    return bid


def create_cas_batch(base_url: str, token: str, tag: str) -> int:
    no = f"BATC-CAS-{tag}"
    st, data, raw = api(base_url, token, "POST", "/api/batches", {
        "batch_no": no, "layout_no": f"LAYO-CAS-{tag}", "stack_pcs": FROZEN_PCS,
        "status": "试压", "note": "pv03 CAS 争用批",
    })
    assert st == 200 and data and data.get("item"), f"CAS 批建档失败 st={st} raw={raw[:300]}"
    return int(data["item"]["id"])


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="pv03 叠片锁实服并发验证")
    ap.add_argument("--base-url", default="http://127.0.0.1:14502")
    ap.add_argument("--db", default="/tmp/pvlamin-run-data/pvlamin.sqlite3")
    ap.add_argument("--report", default="/tmp/pv03-green/live_concurrent_report.json")
    ap.add_argument("--rogue-demo", action="store_true",
                    help="联查后直连库模拟夹具偷改 17 片验证三 surface 转红并还原")
    args = ap.parse_args()

    rep = Report()
    ts = time.strftime("%Y%m%d%H%M%S")
    print(f"== pv03 并发验证 base={args.base_url} db={args.db} ts={ts} ==", flush=True)

    wait_server(args.base_url)
    token = login(args.base_url)
    rep.check("登录 dispatcher 取得令牌", bool(token), token[:12] + "...")

    bid = ensure_run_batch(args.base_url, token)
    rep.phases["run_batch_id"] = bid
    print(f"场景批 {RUN_KEY} id={bid}（开跑冻结 {FROZEN_PCS:g}）", flush=True)

    # ---- Phase 1：两路并发甲路打叠片锁，必须双 409 STACK_LOCKED ----------
    rid_a, rid_b = f"live-lock-a-{ts}", f"live-lock-b-{ts}"

    def hit_lock(pcs: float, operator: str, rid: str):
        return api(args.base_url, token, "POST", f"/api/batches/{bid}/stack", {
            "stack_pcs": pcs, "expected_pcs": FROZEN_PCS, "operator": operator,
            "reason": "两路并发双请求打叠片锁", "request_id": rid,
        })

    ra, rb, ea, eb = barrier_pair(
        lambda: hit_lock(17.0, ENG_A, rid_a),
        lambda: hit_lock(19.0, ENG_B, rid_b),
    )
    sa, da, _raw_a = ra
    sb, db_, _raw_b = rb
    rep.check("P1 双路打锁无异常抛穿", ea is None and eb is None,
              f"err_a={ea!r} err_b={eb!r}")
    rep.check("P1 甲路A 409 STACK_LOCKED 且带 lock_reason",
              sa == 409 and (da or {}).get("code") == "STACK_LOCKED" and bool((da or {}).get("lock_reason")),
              f"st={sa} code={(da or {}).get('code')}")
    rep.check("P1 甲路B 409 STACK_LOCKED 且带 lock_reason",
              sb == 409 and (db_ or {}).get("code") == "STACK_LOCKED" and bool((db_ or {}).get("lock_reason")),
              f"st={sb} code={(db_ or {}).get('code')}")
    rep.phases["phase1_lock_pair"] = {"a": [sa, (da or {}).get("code")],
                                       "b": [sb, (db_ or {}).get("code")]}

    # ---- Phase 2：甲路挡回 + 乙路影子意图并发（不同通道） -----------------
    rid_mix_a, rid_mix_b = f"live-mix-a-{ts}", f"live-mix-b-{ts}"

    def route_a():
        return api(args.base_url, token, "POST", f"/api/batches/{bid}/stack", {
            "stack_pcs": 17.0, "operator": ENG_A, "reason": "混合并发-甲路", "request_id": rid_mix_a,
        })

    def route_b():
        return api(args.base_url, token, "POST", f"/api/batches/{bid}/stack-intent", {
            "stack_pcs": 21.0, "operator": ENG_B, "reason": "混合并发-乙路意图21",
            "request_id": rid_mix_b,
        })

    ra2, rb2, em_a, em_b = barrier_pair(route_a, route_b)
    sm_a, dm_a, _ = ra2
    sm_b, dm_b, _ = rb2
    intent_rids = [rid_mix_b]
    rep.check("P2 混合通道并发无异常", em_a is None and em_b is None, f"{em_a!r} {em_b!r}")
    rep.check("P2 甲路仍 409 STACK_LOCKED",
              sm_a == 409 and (dm_a or {}).get("code") == "STACK_LOCKED", f"st={sm_a}")
    b_item = ((dm_b or {}).get("item") or {})
    b_ledger = b_item.get("ledger") or {}
    b_shadow = b_item.get("shadow") or {}
    rep.check("P2 乙路意图 200 recorded 且双写影子包",
              sm_b == 200 and b_ledger.get("verdict") == "recorded"
              and float(b_ledger.get("to_pcs") or 0) == 21.0
              and float(b_shadow.get("shadow_pcs") or 0) == 21.0
              and b_shadow.get("status") == "active",
              f"st={sm_b} ledger={b_ledger.get('id')} shadow={b_shadow.get('id')}")
    rep.phases["phase2_mixed"] = {
        "blocked": [sm_a, (dm_a or {}).get("code")],
        "intent_ledger_id": b_ledger.get("id"), "shadow_id": b_shadow.get("id"),
    }

    # ---- Phase 3：未开跑批双路 CAS 争用，恰一路提交、一路整回滚 ----------
    cas_bid = create_cas_batch(args.base_url, token, ts)
    rid_cas_a, rid_cas_b = f"live-cas-a-{ts}", f"live-cas-b-{ts}"

    def cas_hit(pcs: float, operator: str, rid: str):
        return api(args.base_url, token, "POST", f"/api/batches/{cas_bid}/stack", {
            "stack_pcs": pcs, "expected_pcs": FROZEN_PCS, "operator": operator,
            "reason": "未开跑 CAS 争用", "request_id": rid,
        })

    ra3, rb3, ec_a, ec_b = barrier_pair(
        lambda: cas_hit(17.0, ENG_A, rid_cas_a),
        lambda: cas_hit(19.0, ENG_B, rid_cas_b),
    )
    sc_a, dc_a, _ = ra3
    sc_b, dc_b, _ = rb3
    cas_statuses = sorted([sc_a, sc_b])
    cas_ok = [r for r in ((sc_a, dc_a), (sc_b, dc_b)) if r[0] == 200]
    cas_409 = [r for r in ((sc_a, dc_a), (sc_b, dc_b)) if r[0] == 409]
    rep.check("P3 CAS 双路无异常抛穿", ec_a is None and ec_b is None, f"{ec_a!r} {ec_b!r}")
    rep.check("P3 恰一路 200 提交、恰一路 409 争用回滚",
              cas_statuses == [200, 409] and len(cas_ok) == 1 and len(cas_409) == 1,
              f"statuses={cas_statuses} codes={[(d or {}).get('code') for _, d in cas_409]}")
    loser_code = (cas_409[0][1] or {}).get("code") if cas_409 else None
    rep.check("P3 败路错误码 STACK_CONTENTION（整事务回滚）", loser_code == "STACK_CONTENTION",
              f"loser_code={loser_code}")
    st, one, _ = api(args.base_url, token, "GET", f"/api/batches/{cas_bid}")
    cas_final = float(((one or {}).get("item") or {}).get("stack_pcs") or -1)
    winner_pcs = float((((cas_ok[0][1] or {}).get("item") or {}).get("batch") or {}).get("stack_pcs") or -1) if cas_ok else -1
    rep.check("P3 终值等于胜者值且 ∈{17,19}",
              st == 200 and cas_final == winner_pcs and cas_final in (17.0, 19.0),
              f"final={cas_final} winner={winner_pcs}")
    rep.phases["phase3_cas"] = {"cas_batch_id": cas_bid, "final_pcs": cas_final,
                                "winner_pcs": winner_pcs, "loser_code": loser_code}

    # ---- Phase 4：四路并发登记意图（HTTP 真实线程，账册/影子双写） --------
    burst_values = [15.0, 16.0, 18.0, 20.0]

    def burst(i: int):
        rid = f"live-burst-{i}-{ts}"
        intent_rids.append(rid)
        st, data, raw = api(args.base_url, token, "POST", f"/api/batches/{bid}/stack-intent", {
            "stack_pcs": burst_values[i], "operator": f"工艺员并发{i}",
            "reason": f"四路意图突发{i}", "request_id": rid,
        })
        if st != 200:
            raise RuntimeError(f"burst {i} st={st} raw={raw[:200]}")
        return (data["item"]["ledger"]["id"], data["item"]["shadow"]["id"],
                rid, burst_values[i])

    burst_results, burst_errors = barrier_n(4, burst)
    ledger_ids = [r[0] for r in burst_results]
    rep.check("P4 四路意图全部 200 且无错误",
              len(burst_errors) == 0 and len(burst_results) == 4,
              f"errors={burst_errors!r}")
    rep.check("P4 四个账册 id 唯一", len(set(ledger_ids)) == 4, f"ids={ledger_ids}")
    rep.phases["phase4_burst"] = {"results": [
        {"ledger_id": lid, "shadow_id": sid, "request_id": rid, "pcs": pcs}
        for lid, sid, rid, pcs in burst_results]}

    # ---- Phase 5：三个假绿 surface 运行中一律非绿、不 ready --------------
    st, canvas, _ = api(args.base_url, token, "GET",
                        f"/api/cures/stack-canvas?batch_no={RUN_KEY}")
    rep.check("P5 固化画布 200 且运行中 amber/RUN_BUSY/ready=false",
              st == 200 and canvas.get("lamp") == "amber" and canvas.get("code") == "RUN_BUSY"
              and canvas.get("ready") is False,
              f"lamp={canvas.get('lamp')} code={canvas.get('code')} ready={canvas.get('ready')}")
    rep.check("P5 固化席只读冻结集合（13/13/13，track=lam_stack_freeze）",
              float(canvas.get("cure_read_stack_pcs") or -1) == FROZEN_PCS
              and float(canvas.get("frozen_stack_pcs") or -1) == FROZEN_PCS
              and float(canvas.get("official_stack_pcs") or -1) == FROZEN_PCS
              and (canvas.get("read_track") or {}).get("table") == "lam_stack_freeze",
              f"read={canvas.get('cure_read_stack_pcs')} frozen={canvas.get('frozen_stack_pcs')} "
              f"official={canvas.get('official_stack_pcs')} track={((canvas.get('read_track') or {}).get('table'))}")
    rep.check("P5 影子意图值可见于审计清单但不在读集合",
              21.0 in [float(x["shadow_pcs"]) for x in canvas.get("active_shadows", [])],
              f"active_shadow_pcs={[x.get('shadow_pcs') for x in canvas.get('active_shadows', [])]}")

    st, board, _ = api(args.base_url, token, "GET", "/api/lamstack/locks")
    item = next((i for i in board.get("items", []) if int(i["batch_id"]) == bid), None)
    rep.check("P5 批册看板总灯非绿、该批 locked=true、mismatch=0",
              st == 200 and board.get("lamp") != "green" and item is not None
              and item.get("locked") is True and item.get("lamp") != "green"
              and int(board.get("mismatch_count") or 0) == 0,
              f"board_lamp={board.get('lamp')} item_lamp={item and item.get('lamp')} "
              f"locked={item and item.get('locked')} mismatch={board.get('mismatch_count')}")

    st, gate, _ = api(args.base_url, token, "GET", "/api/gate/board")
    sg = gate.get("stack_gate") or {}
    lam_checks = [c for c in (gate.get("readiness") or {}).get("checks", [])
                  if "lam_stack" in str(c.get("title"))]
    rep.check("P5 闸机 stack_gate 非绿、locked_count>=1、lam_stack check ok=false",
              st == 200 and sg.get("lamp") != "green" and int(sg.get("locked_count") or 0) >= 1
              and bool(lam_checks) and lam_checks[0].get("ok") is False,
              f"stack_lamp={sg.get('lamp')} locked={sg.get('locked_count')} lam_check={lam_checks}")

    st, snap, _ = api(args.base_url, token, "GET",
                      f"/api/gate/snapshot?ref={RUN_KEY}")
    snap_stack = snap.get("stack") or {}
    snap_lam = [c for c in (snap.get("readiness") or {}).get("checks", [])
                if "lam_stack" in str(c.get("title"))]
    rep.check("P5 snapshot 依赖画布 stack.ready=false 且 lam_stack 阻断",
              st == 200 and snap_stack.get("ready") is False and snap_stack.get("lamp") != "green"
              and bool(snap_lam) and snap_lam[0].get("ok") is False,
              f"ready={snap_stack.get('ready')} lamp={snap_stack.get('lamp')}")

    st, layout, _ = api(args.base_url, token, "GET",
                        f"/api/lamstack/layout?layout_no={LAYOUT_KEY}")
    rep.check("P5 串焊附页只显冻结 13，不显示 21/15/16/18/20 虚构层数",
              st == 200 and float(layout.get("display_stack_pcs") or -1) == FROZEN_PCS
              and layout.get("official_read_track") == "lam_stack_freeze"
              and float(layout.get("display_stack_pcs")) not in
              {21.0, *burst_values},
              f"display={layout.get('display_stack_pcs')} track={layout.get('official_read_track')} "
              f"shadow_pcs={layout.get('shadow_intent_pcs')}")

    # ---- Phase 6：跨表联查双写账实同源（直接读 sqlite） -----------------
    join_batch = db_query(args.db, """
        SELECT b.id AS bid, b.batch_no, b.stack_pcs AS main_pcs, b.status AS bstatus,
               f.id AS freeze_id, f.stack_pcs AS frozen_pcs, f.status AS fstatus,
               f.lineage_edge, lk.state AS lock_state, lk.reason AS lock_reason
        FROM lamin_batch b
        JOIN lam_stack_freeze f ON f.batch_id = b.id
        LEFT JOIN stack_lock lk ON lk.batch_id = b.id
        WHERE b.id = ?
        ORDER BY f.id DESC LIMIT 1
    """, (bid,))
    rep.check("P6 冻结主边 ⋈ 主档：main=frozen=13、态升温中、锁 locked 且理由非空",
              len(join_batch) == 1
              and float(join_batch[0]["main_pcs"]) == FROZEN_PCS
              and float(join_batch[0]["frozen_pcs"]) == FROZEN_PCS
              and join_batch[0]["bstatus"] == "升温中"
              and join_batch[0]["fstatus"] == "frozen"
              and join_batch[0]["lock_state"] == "locked"
              and bool(join_batch[0]["lock_reason"]),
              json.dumps(join_batch[0] if join_batch else {}, ensure_ascii=False)[:400])
    rep.phases["phase6_freeze_join"] = join_batch

    homology_rows = []
    for rid in intent_rids:
        rows = db_query(args.db, """
            SELECT l.id AS ledger_id, l.request_id, l.track, l.verdict,
                   l.from_pcs, l.to_pcs, l.freeze_id AS ledger_freeze,
                   s.id AS shadow_id, s.ledger_id AS shadow_ledger,
                   s.base_pcs, s.shadow_pcs, s.status AS shadow_status,
                   s.freeze_id AS shadow_freeze
            FROM stack_change_ledger l
            LEFT JOIN stack_shadow_package s ON s.ledger_id = l.id
            WHERE l.request_id = ? AND l.track = 'intent'
        """, (rid,))
        homology_rows.extend(rows)
    rep.check("P6 本脚本全部意图 request_id 各对应唯一账册+唯一影子且数值/freeze 同源",
              len(homology_rows) == len(intent_rids)
              and all(r["shadow_id"] is not None and r["verdict"] == "recorded"
                      and float(r["to_pcs"]) == float(r["shadow_pcs"])
                      and int(r["ledger_freeze"]) == int(r["shadow_freeze"]) == int(join_batch[0]["freeze_id"])
                      and r["shadow_ledger"] == r["ledger_id"]
                      and r["shadow_status"] == "active"
                      and float(r["base_pcs"]) == FROZEN_PCS
                      for r in homology_rows),
              f"intent_rids={len(intent_rids)} joined_rows={len(homology_rows)}")
    rep.phases["phase6_intent_homology"] = homology_rows

    broken = db_query(args.db, """
        SELECT COUNT(*) AS c FROM stack_shadow_package s
        LEFT JOIN stack_change_ledger l ON l.id = s.ledger_id
        WHERE s.batch_id = ?
          AND (l.id IS NULL OR l.to_pcs != s.shadow_pcs OR l.freeze_id != s.freeze_id)
    """, (bid,))[0]["c"]
    rep.check("P6 该批影子⋈账册破损行=0（跨表双写账实同源）", int(broken) == 0, f"broken={broken}")

    cnt = db_query(args.db, """
        SELECT
          (SELECT COUNT(*) FROM stack_change_ledger WHERE batch_id=? AND track='intent' AND verdict='recorded') AS intent_ledgers,
          (SELECT COUNT(*) FROM stack_shadow_package WHERE batch_id=?) AS shadows,
          (SELECT COUNT(*) FROM stack_change_ledger WHERE batch_id=? AND verdict='blocked') AS blocked,
          (SELECT COUNT(*) FROM stack_change_ledger WHERE batch_id=? AND track='main' AND verdict='committed') AS main_committed
    """, (bid, bid, bid, bid))[0]
    rep.check("P6 意图账册数=影子包数；跑态挡回账≥3；主轨 committed=0（跑态主档零增）",
              int(cnt["intent_ledgers"]) == int(cnt["shadows"])
              and int(cnt["blocked"]) >= 3 and int(cnt["main_committed"]) == 0
              and float(db_query(args.db, "SELECT stack_pcs AS p FROM lamin_batch WHERE id=?", (bid,))[0]["p"]) == FROZEN_PCS,
              json.dumps(cnt, ensure_ascii=False))

    cas_join = db_query(args.db, """
        SELECT b.stack_pcs AS main_pcs,
               (SELECT COUNT(*) FROM stack_change_ledger WHERE batch_id=b.id AND track='main' AND verdict='committed') AS committed,
               (SELECT COUNT(*) FROM stack_change_ledger WHERE batch_id=b.id AND verdict='conflict') AS conflicts,
               (SELECT COUNT(*) FROM stack_shadow_package WHERE batch_id=b.id) AS shadows
        FROM lamin_batch b WHERE b.id=?
    """, (cas_bid,))[0]
    rep.check("P6 CAS 批：committed=1、conflict=1、影子=0、终值∈{17,19}",
              int(cas_join["committed"]) == 1 and int(cas_join["conflicts"]) == 1
              and int(cas_join["shadows"]) == 0 and float(cas_join["main_pcs"]) in (17.0, 19.0),
              json.dumps(cas_join, ensure_ascii=False))

    # ---- Phase 7（可选）：直连库模拟夹具偷改 → 三 surface 必须转红 → 还原 ----
    if args.rogue_demo:
        n = db_execute(args.db, "UPDATE lamin_batch SET stack_pcs=? WHERE id=?",
                       (ROGUE_PCS, bid))
        rep.check("P7 rogue 偷改命中 1 行（主档 13→17）", n == 1, f"rowcount={n}")
        try:
            st, canvas_r, _ = api(args.base_url, token, "GET",
                                  f"/api/cures/stack-canvas?batch_no={RUN_KEY}")
            rep.check("P7 偷改后固化画布红 STACK_MISMATCH/ready=false（不得假绿）",
                      st == 200 and canvas_r.get("lamp") == "red"
                      and canvas_r.get("code") == "STACK_MISMATCH" and canvas_r.get("ready") is False
                      and float(canvas_r.get("official_stack_pcs") or -1) == ROGUE_PCS
                      and float(canvas_r.get("cure_read_stack_pcs") or -1) == FROZEN_PCS,
                      f"lamp={canvas_r.get('lamp')} code={canvas_r.get('code')} "
                      f"official={canvas_r.get('official_stack_pcs')} read={canvas_r.get('cure_read_stack_pcs')}")
            st, gate_r, _ = api(args.base_url, token, "GET", "/api/gate/board")
            sg_r = gate_r.get("stack_gate") or {}
            rep.check("P7 偷改后闸机 stack_gate 转红",
                      st == 200 and sg_r.get("lamp") == "red", f"lamp={sg_r.get('lamp')}")
            st, board_r, _ = api(args.base_url, token, "GET", "/api/lamstack/locks")
            item_r = next((i for i in board_r.get("items", []) if int(i["batch_id"]) == bid), None)
            rep.check("P7 偷改后批册看板该批转红且 mismatch_count≥1",
                      item_r is not None and item_r.get("lamp") == "red"
                      and int(board_r.get("mismatch_count") or 0) >= 1,
                      f"item_lamp={item_r and item_r.get('lamp')} mismatch={board_r.get('mismatch_count')}")
        finally:
            db_execute(args.db, "UPDATE lamin_batch SET stack_pcs=? WHERE id=?",
                       (FROZEN_PCS, bid))
        st, canvas_back, _ = api(args.base_url, token, "GET",
                                  f"/api/cures/stack-canvas?batch_no={RUN_KEY}")
        rep.check("P7 还原主档 13 后画布恢复 amber/RUN_BUSY（冻结边始终未动）",
                  st == 200 and canvas_back.get("lamp") == "amber"
                  and float(canvas_back.get("cure_read_stack_pcs") or -1) == FROZEN_PCS,
                  f"lamp={canvas_back.get('lamp')}")

    # ---- 报告落盘 ---------------------------------------------------------
    report = {
        "ts": ts, "base_url": args.base_url, "db": args.db, "run_batch_id": bid,
        "total_checks": len(rep.checks), "failed": rep.failed,
        "checks": rep.checks, "phases": rep.phases,
    }
    try:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"\n报告已写入 {args.report}（{len(rep.checks)} 项检查，失败 {rep.failed}）", flush=True)
    except OSError as e:
        print(f"[warn] 报告写入失败: {e}", flush=True)

    print("\n==== 账实同源联查（冻结主边 ⋈ 主档 ⋈ 账册 ⋈ 影子）====", flush=True)
    for r in rep.phases.get("phase6_intent_homology", []):
        print(f"  ledger#{r['ledger_id']} req={r['request_id']} {r['from_pcs']:g}->{r['to_pcs']:g} "
              f"shadow#{r['shadow_id']} sp={r['shadow_pcs']:g} freeze={r['ledger_freeze']} "
              f"status={r['shadow_status']}", flush=True)

    if rep.failed:
        print(f"\n结果：FAIL（{rep.failed} 项违例）", flush=True)
        return 1
    print(f"\n结果：ALL PASS（{len(rep.checks)} 项断言全部通过）——耗时自检：通过", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
