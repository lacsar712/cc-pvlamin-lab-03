# -*- coding: utf-8 -*-
"""pv03 · r 侧：同一层压批双路并发改叠片的争用安全。

契约（自核口径）：两名工艺员并发改数时，争用至多一路成功，其余整事务回滚，
不得出现丢失更新/半写；跑态批次上的双路 HTTP 双请求必须全部被叠片锁挡回；
乙路影子双写并发下账册与影子包仍逐笔同源；开跑冻结在并发状态切换下只写一次。

修复前先见红，修复后全绿。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from lamstack_kit import (
    ENG_A,
    ENG_B,
    FROZEN_PCS,
    RUN_KEY,
    LamStackKit,
    kit,  # noqa: F401
)


def _run_pair(fn_a, fn_b):
    """栅栏齐发的双路并发，返回 (结果A, 结果B, 异常A, 异常B)。"""
    barrier = threading.Barrier(2)
    out: dict[str, object] = {}

    def worker(key, fn):
        barrier.wait()
        try:
            out[key + "_ok"] = fn()
            out[key + "_err"] = None
        except BaseException as e:  # noqa: BLE001  争用路径需要收集全部异常
            out[key + "_ok"] = None
            out[key + "_err"] = e

    t_a = threading.Thread(target=worker, args=("a", fn_a))
    t_b = threading.Thread(target=worker, args=("b", fn_b))
    t_a.start(); t_b.start()
    t_a.join(15); t_b.join(15)
    assert not t_a.is_alive() and not t_b.is_alive(), "并发工作线程超时"
    return out["a_ok"], out["b_ok"], out["a_err"], out["b_err"]


def test_r01_pre_run_concurrent_cas_at_most_one_commits_each_round(kit: LamStackKit):
    """未开跑批次：两路带同一期望值的 CAS 改数，每轮恰好一路提交，另一路整回滚。"""
    for round_i in range(5):
        pre = kit.create_run_batch(batch_no=f"BATC-RACE-{round_i}", run_status=None)
        bid = pre["id"]
        assert float(pre["stack_pcs"]) == FROZEN_PCS

        ok_a, ok_b, err_a, err_b = _run_pair(
            lambda: kit.ls.update_master_stack(
                bid, 17.0, ENG_A, expected_pcs=FROZEN_PCS, request_id=f"r{round_i}-a"
            ),
            lambda: kit.ls.update_master_stack(
                bid, 19.0, ENG_B, expected_pcs=FROZEN_PCS, request_id=f"r{round_i}-b"
            ),
        )
        successes = [o for o in (ok_a, ok_b) if o is not None]
        errors = [e for e in (err_a, err_b) if e is not None]
        assert len(successes) == 1, f"round {round_i} 成功路数={len(successes)}"
        assert len(errors) == 1
        assert isinstance(errors[0], kit.ls.StackConflictError), errors[0]
        assert errors[0].status == 409

        final_pcs = float(kit.get_batch(bid)["stack_pcs"])
        winner_pcs = float(successes[0]["batch"]["stack_pcs"])
        assert final_pcs == winner_pcs in (17.0, 19.0)

        committed = kit.raw_query(
            "SELECT COUNT(*) AS c FROM stack_change_ledger "
            "WHERE batch_id=? AND track='main' AND verdict='committed'",
            (bid,),
        )[0]["c"]
        assert committed == 1, "败路必须整回滚，账册只留一笔 committed"
        # 败路不得留下影子/半写
        shadows = kit.raw_query(
            "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=?", (bid,)
        )[0]["c"]
        assert shadows == 0


def test_r02_running_batch_dual_http_requests_both_hit_lock(kit: LamStackKit):
    """题面脚本等价测：同一 LAM-RUN-STACK 批双路并发 HTTP 打叠片锁。"""
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login()

    def hit(pcs, tag):
        st, data, _ = kit.http(
            "POST", f"/api/batches/{bid}/stack",
            {"stack_pcs": pcs, "expected_pcs": FROZEN_PCS, "operator": tag,
             "request_id": f"r02-{tag}"},
            token=token,
        )
        return st, data

    ok_a, ok_b, err_a, err_b = _run_pair(
        lambda: hit(17.0, ENG_A), lambda: hit(19.0, ENG_B)
    )
    assert err_a is None and err_b is None  # HTTP 适配不应抛穿
    results = [ok_a, ok_b]
    assert all(st == 409 for st, _ in results), results
    assert all(data.get("code") == "STACK_LOCKED" for _, data in results), results
    assert all(data.get("lock_reason") for _, data in results)

    assert float(kit.get_batch(bid)["stack_pcs"]) == FROZEN_PCS
    freeze = kit.ls.get_freeze(batch_id=bid)
    assert float(freeze["stack_pcs"]) == FROZEN_PCS and freeze["status"] == "frozen"
    assert kit.get_batch(bid)["status"] == "升温中"


def test_r03_two_routes_concurrent_direct_block_and_intent_double_write(kit: LamStackKit):
    """两路不同通道并发：甲路主轨挡回，乙路影子双写成功，账实同源。"""
    batch = kit.create_run_batch()
    bid = batch["id"]
    token = kit.login()
    barrier = threading.Barrier(2)
    out: dict[str, object] = {}

    def route_a():
        barrier.wait()
        st, data, _ = kit.http(
            "POST", f"/api/batches/{bid}/stack",
            {"stack_pcs": 17.0, "operator": ENG_A, "request_id": "r03-a"},
            token=token,
        )
        out["a"] = (st, data)

    def route_b():
        barrier.wait()
        st, data, _ = kit.http(
            "POST", f"/api/batches/{bid}/stack-intent",
            {"stack_pcs": 19.0, "reason": "并发意图", "operator": ENG_B, "request_id": "r03-b"},
            token=token,
        )
        out["b"] = (st, data)

    t1 = threading.Thread(target=route_a); t2 = threading.Thread(target=route_b)
    t1.start(); t2.start(); t1.join(15); t2.join(15)
    assert not t1.is_alive() and not t2.is_alive()
    assert out["a"][0] == 409 and out["a"][1]["code"] == "STACK_LOCKED"
    assert out["b"][0] == 200 and out["b"][1]["item"]["ledger"]["verdict"] == "recorded"

    assert float(kit.get_batch(bid)["stack_pcs"]) == FROZEN_PCS
    shadows = kit.raw_query("SELECT * FROM stack_shadow_package WHERE batch_id=?", (bid,))
    assert len(shadows) == 1 and float(shadows[0]["shadow_pcs"]) == 19.0
    blocked = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=? AND verdict='blocked'", (bid,)
    )[0]["c"]
    assert blocked >= 1


def test_r04_concurrent_intents_all_double_write_without_lock_errors(kit: LamStackKit):
    batch = kit.create_run_batch()
    bid = batch["id"]
    n = 8
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []
    ids: list[int] = []
    lock = threading.Lock()

    def one(i: int):
        barrier.wait()
        try:
            rec = kit.ls.record_intent(
                bid, 14.0 + i, f"工艺员{i}", reason=f"并发意图{i}", request_id=f"r04-{i}"
            )
            with lock:
                ids.append(rec["ledger"]["id"])
        except BaseException as e:  # noqa: BLE001
            with lock:
                errors.append(e)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for t in threads: t.start()
    for t in threads: t.join(20)
    assert not any(t.is_alive() for t in threads)
    assert errors == [], errors
    assert len(ids) == n and len(set(ids)) == n

    ledgers = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=? AND track='intent'", (bid,)
    )[0]["c"]
    shadows = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=? AND status='active'", (bid,)
    )[0]["c"]
    assert ledgers == n and shadows == n
    broken = kit.raw_query(
        """SELECT COUNT(*) AS c FROM stack_shadow_package s
           LEFT JOIN stack_change_ledger l ON l.id=s.ledger_id
           WHERE s.batch_id=? AND (l.id IS NULL OR l.to_pcs != s.shadow_pcs OR l.freeze_id != s.freeze_id)""",
        (bid,),
    )[0]["c"]
    assert broken == 0


def test_r05_concurrent_run_start_freezes_exactly_once(kit: LamStackKit):
    pre = kit.create_run_batch(batch_no="BATC-RUNRACE", run_status=None)
    bid = pre["id"]
    n = 4
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def start():
        barrier.wait()
        try:
            kit.batches.update_status(bid, "升温中", "dispatcher")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=start) for _ in range(n)]
    for t in threads: t.start()
    for t in threads: t.join(20)
    assert errors == [], errors
    freeze_count = kit.raw_query(
        "SELECT COUNT(*) AS c FROM lam_stack_freeze WHERE batch_id=?", (bid,)
    )[0]["c"]
    assert freeze_count == 1
    assert kit.get_batch(bid)["status"] == "升温中"


def test_r06_shadow_double_write_rolls_back_together_when_shadow_insert_fails(
    kit: LamStackKit, monkeypatch: pytest.MonkeyPatch
):
    batch = kit.create_run_batch()
    bid = batch["id"]

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated shadow rail failure")

    monkeypatch.setattr(kit.ls, "_insert_shadow", boom)
    with pytest.raises(RuntimeError, match="shadow rail failure"):
        kit.ls.record_intent(bid, 18.0, ENG_B, reason="双写中途失败", request_id="r06-boom")

    lc = kit.raw_query(
        "SELECT COUNT(*) AS c FROM stack_change_ledger WHERE batch_id=? AND track='intent'", (bid,)
    )[0]["c"]
    sc = kit.raw_query("SELECT COUNT(*) AS c FROM stack_shadow_package WHERE batch_id=?", (bid,))[0]["c"]
    assert lc == 0 and sc == 0, "账册意图轨与影子包必须同事务整回滚（开跑冻结账册不计）"
    assert float(kit.get_batch(bid)["stack_pcs"]) == FROZEN_PCS
