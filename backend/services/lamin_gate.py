# -*- coding: utf-8 -*-
"""联读门闩 · 光伏层压台（pv03：叠片冻结血缘接入闸机齐套灯）。"""
from __future__ import annotations
from typing import Any
from db import connect


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "glasses": conn.execute("SELECT * FROM glass_inbound ORDER BY id DESC LIMIT 8").fetchall(),
        "strings": conn.execute("SELECT * FROM string_layout ORDER BY id DESC LIMIT 8").fetchall(),
        "batches": conn.execute("SELECT * FROM lamin_batch ORDER BY id DESC LIMIT 8").fetchall(),
        "vacuums": conn.execute("SELECT * FROM vacuum_segment ORDER BY id DESC LIMIT 8").fetchall(),
        "cures": conn.execute("SELECT * FROM cure_zone ORDER BY id DESC LIMIT 8").fetchall(),
        "els": conn.execute("SELECT * FROM el_inspect ORDER BY id DESC LIMIT 8").fetchall(),
        "frames": conn.execute("SELECT * FROM frame_pack ORDER BY id DESC LIMIT 8").fetchall(),
        "certs": conn.execute("SELECT * FROM lamin_cert ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })

    # pv03：叠片冻结依赖画布——闸机齐套灯必须绑定起跑快照，活参/影子不得假绿
    stack_canvas = None
    if ref:
        from services import lamstack
        stack_canvas = lamstack.cure_canvas(ref=ref)
        if stack_canvas.get("code") != "BATCH_NOT_FOUND":
            checks.append({
                "title": "lam_stack 叠片冻结",
                "ok": bool(stack_canvas.get("ready")),
                "lamp": stack_canvas.get("lamp"),
                "code": stack_canvas.get("code"),
                "detail": stack_canvas.get("message") or "",
            })

    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "stack": stack_canvas,
        "readiness": {
            "summary_zh": "联读齐套概览（pv03：叠片以起跑冻结快照为唯一读集合）",
            "checks": checks,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试硫", "试排", "试压", "试灰", "试酸", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
        if e.get("slug") == "batches" and e.get("status") in {"升温中", "进行中", "降温中"}:
            items.append({"kind": "叠片锁示忙", "ref": "batches",
                          "text": "层压批跑态：叠片按起跑快照锁写，队列/策略附页/固化画布同步示忙"})
        if e.get("slug") == "cures" and e.get("status") in {"升温中", "进行中", "降温中"}:
            items.append({"kind": "固化示忙", "ref": "cures",
                          "text": "固化温区只认冻结叠片读集合，齐套灯在腔体结案前不得亮绿"})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    from services import lamstack

    snap = snapshot()
    stack_gate = lamstack.stack_board()
    lam_check = {
        "title": "lam_stack 叠片冻结",
        "ok": stack_gate["lamp"] in ("green", "gray"),
        "lamp": stack_gate["lamp"],
        "detail": (
            f"叠片锁灯={stack_gate['lamp']}；锁写批={stack_gate['locked_count']}；"
            f"对账不符={stack_gate['mismatch_count']}；活跃影子包={stack_gate['active_shadow_count']}；"
            f"挡回={stack_gate['blocked_count']}；争用冲突回滚={stack_gate['conflict_count']}"
        ),
    }
    readiness = {
        "summary_zh": snap["readiness"]["summary_zh"],
        "checks": list(snap["readiness"]["checks"]) + [lam_check],
    }
    return {
        "title": '光伏层压台',
        "triage": t,
        "chain": '玻璃到料 → 串焊排版 → 层压批 → 抽真空段 → 固化温区 → EL 检测 → 边框封装 → 出厂层压签',
        "rules": rules_bundle(),
        "readiness": readiness,
        "stack_gate": stack_gate,
    }
