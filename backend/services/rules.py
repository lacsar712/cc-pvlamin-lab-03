# -*- coding: utf-8 -*-
"""光伏层压台 · 行业规则册（功能题切口预留；pv03 钉死叠片冻结门闩）。"""
from __future__ import annotations
from typing import Any

CHAIN = '玻璃到料 → 串焊排版 → 层压批 → 抽真空段 → 固化温区 → EL 检测 → 边框封装 → 出厂层压签'
FORBID = '硫化Tc90/生胎入模/鞣制灰碱/游丝位差/试块标养/F0杀菌/窑火入窑'
PRODUCT = 'cc-pvlamin-lab'

#: pv03：层压跑态集合（腔温爬升/运行/降温途中，叠片字段锁写）
RUNNING_STATUSES = ('升温中', '进行中', '降温中')
#: pv03：腔体结案集合（结案后影子包归档，固化仍绑冻结读集合）
CAVITY_CLOSED_STATUSES = ('已完成',)
#: 试/草稿档（未正式开跑，叠片仍可核定修改）
TRIAL_STATUSES = {'草稿', '试硫', '试排', '试压', '试灰', '试酸'}


def _entry(step: int, slug: str, title: str, table: str, row: dict[str, Any] | None, default_status: str) -> dict[str, Any]:
    row = row or {}
    status = str(row.get("status") or default_status)
    return {
        "step": step,
        "slug": slug,
        "title": title,
        "table": table,
        "status": status,
        "default_status": default_status,
        "hint": f"{title}当前态={status}；主链={CHAIN}",
    }


def rule_glasses_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """玻璃到料入口规则：状态与邻工序对照。"""
    return _entry(1, 'glasses', '玻璃到料', 'glass_inbound', row, '草稿')

def rule_glasses_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """玻璃到料阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_glasses_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("玻璃到料仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("玻璃到料失败档禁止签发类写口")
    return out

def rule_strings_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """串焊排版入口规则：状态与邻工序对照。"""
    return _entry(2, 'strings', '串焊排版', 'string_layout', row, '试排')

def rule_strings_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """串焊排版阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_strings_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("串焊排版仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("串焊排版失败档禁止签发类写口")
    return out

def rule_batches_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """层压批入口规则：状态与邻工序对照。"""
    return _entry(3, 'batches', '层压批', 'lamin_batch', row, '试压')

def rule_batches_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """层压批阻断文案（pv03：跑态叠片锁写，活参挡回）。"""
    info = rule_batches_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("层压批仍为试/草稿档，下游正式写口应拒")
    if info["status"] in RUNNING_STATUSES:
        out.append("层压批已开跑：叠片数按起跑快照冻结锁写，活改主档同事务挡回")
    if info["status"] in {"失败"}:
        out.append("层压批失败档禁止签发类写口")
    return out

def rule_vacuums_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """抽真空段入口规则：状态与邻工序对照。"""
    return _entry(4, 'vacuums', '抽真空段', 'vacuum_segment', row, '待开')

def rule_vacuums_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """抽真空段阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_vacuums_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("抽真空段仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("抽真空段失败档禁止签发类写口")
    return out

def rule_cures_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """固化温区入口规则：状态与邻工序对照。"""
    return _entry(5, 'cures', '固化温区', 'cure_zone', row, '升温中')

def rule_cures_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """固化温区阻断文案（pv03：只认起跑冻结叠片读集合，禁止活参假绿）。"""
    info = rule_cures_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("固化温区仍为试/草稿档，下游正式写口应拒")
    if info["status"] in RUNNING_STATUSES:
        out.append("固化依赖画布示忙：层压腔未结案，齐套灯不得亮绿，叠片只认起跑快照")
    if info["status"] in {"失败"}:
        out.append("固化温区失败档禁止签发类写口")
    return out

def rule_els_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """EL检测入口规则：状态与邻工序对照。"""
    return _entry(6, 'els', 'EL检测', 'el_inspect', row, '待测')

def rule_els_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """EL检测阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_els_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("EL检测仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("EL检测失败档禁止签发类写口")
    return out

def rule_frames_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """边框封装入口规则：状态与邻工序对照。"""
    return _entry(7, 'frames', '边框封装', 'frame_pack', row, '未封')

def rule_frames_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """边框封装阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_frames_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("边框封装仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("边框封装失败档禁止签发类写口")
    return out

def rule_certs_entry(row: dict[str, Any] | None = None) -> dict[str, Any]:
    """出厂层压签入口规则：状态与邻工序对照。"""
    return _entry(8, 'certs', '出厂层压签', 'lamin_cert', row, '草稿')

def rule_certs_blockers(row: dict[str, Any] | None = None) -> list[str]:
    """出厂层压签阻断文案（基线占位，出题时钉死真门闩）。"""
    info = rule_certs_entry(row)
    out = []
    if info["status"] in TRIAL_STATUSES:
        out.append("出厂层压签仍为试/草稿档，下游正式写口应拒")
    if info["status"] in {"失败"}:
        out.append("出厂层压签失败档禁止签发类写口")
    return out

def all_rule_entries() -> list[dict[str, Any]]:
    return [
        rule_glasses_entry(),
        rule_strings_entry(),
        rule_batches_entry(),
        rule_vacuums_entry(),
        rule_cures_entry(),
        rule_els_entry(),
        rule_frames_entry(),
        rule_certs_entry(),
    ]

def rules_bundle() -> dict[str, Any]:
    return {
        "product": PRODUCT,
        "chain": CHAIN,
        "forbid": FORBID,
        "entries": all_rule_entries(),
    }
