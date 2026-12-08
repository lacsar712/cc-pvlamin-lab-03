# -*- coding: utf-8 -*-
"""Framework-agnostic handlers; adapters translate Request/Response."""
from __future__ import annotations

import json
import re
from importlib import import_module
from pathlib import Path
import os

from auth import ensure_users, login, user_of
from db import ensure_db
from seed import seed_data
from session_util import COOKIE, TOKEN_HDR, current_user, require_login, require_write
from services.policy import policy_bundle
from services import GATE_MOD

FRONTEND = Path(os.environ.get("LAB_FRONTEND") or str(Path(__file__).resolve().parents[1] / "frontend"))


def boot() -> None:
    ensure_users()
    ensure_db()
    seed_data()


def json_bytes(data, status: int = 200):
    return status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"


def html_bytes(name: str):
    path = FRONTEND / name
    if not path.is_file():
        return 404, b"not found", "text/plain"
    return 200, path.read_text(encoding="utf-8").encode("utf-8"), "text/html; charset=utf-8"


def static_bytes(rel: str):
    base = FRONTEND.resolve()
    fp = (FRONTEND / rel).resolve()
    if not str(fp).startswith(str(base)) or not fp.is_file():
        return 404, b"not found", "text/plain"
    ctype = "application/octet-stream"
    if fp.suffix == ".css":
        ctype = "text/css; charset=utf-8"
    elif fp.suffix == ".js":
        ctype = "application/javascript; charset=utf-8"
    return 200, fp.read_bytes(), ctype


def handle(method: str, path: str, body: dict | None, cookies: dict, headers: dict, path_params: dict | None = None):
    """Return (status, body_bytes, content_type, set_cookie|None, del_cookie|None, redirect|None)."""
    class R:
        pass
    req = R()
    req.cookies = cookies or {}
    req.headers = headers or {}
    req.json_body = body or {}
    req.query = {}
    if "?" in path:
        path, qs = path.split("?", 1)
        for part in qs.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                req.query[k] = v

    path_params = path_params or {}

    def _user():
        return current_user(req)

    if method == "GET" and path == "/login":
        st, b, ct = html_bytes("login.html")
        return st, b, ct, None, None, None
    if method == "GET" and path in ("/", ""):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        # first page
        from services import FIRST_PAGE
        st, b, ct = html_bytes(f"{FIRST_PAGE}.html")
        return st, b, ct, None, None, None
    if method == "GET" and path.endswith(".html"):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        st, b, ct = html_bytes(path.lstrip("/"))
        return st, b, ct, None, None, None
    if method == "GET" and path.startswith("/static/"):
        st, b, ct = static_bytes(path[len("/static/"):])
        return st, b, ct, None, None, None

    if method == "POST" and path == "/api/login":
        token = login(str((body or {}).get("username") or ""), str((body or {}).get("password") or ""))
        if not token:
            return json_bytes({"error": "用户名或密码错误"}, 401) + (None, None, None)
        st, b, ct = json_bytes({"ok": True, "user": user_of(token), "token": token})
        return st, b, ct, (COOKIE, token), None, None
    if method == "POST" and path == "/api/logout":
        st, b, ct = json_bytes({"ok": True})
        return st, b, ct, None, COOKIE, None
    if method == "GET" and path == "/api/me":
        try:
            u = require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes({"user": u}) + (None, None, None)
    if method == "GET" and path == "/api/policy":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(policy_bundle()) + (None, None, None)

    gate = import_module(f"services.{GATE_MOD}")
    if method == "GET" and path.startswith("/api/gate/snapshot"):
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.snapshot(req.query.get("ref") or req.query.get("batch_no") or "")) + (None, None, None)
    if method == "GET" and path == "/api/gate/triage":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.triage()) + (None, None, None)
    if method == "GET" and path == "/api/gate/board":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.board()) + (None, None, None)

    # ---- pv03 叠片活参治理：冻结血缘 / 甲路锁写挡回 / 乙路影子双写 / 固化画布 ----
    from services import lamstack as _lamstack
    from services.cures_svc import stack_canvas as _cure_stack_canvas

    def _lam_respond(payload: dict, status: int = 200):
        return json_bytes(payload, status) + (None, None, None)

    def _lam_unauth():
        return json_bytes({"error": "未登录"}, 401) + (None, None, None)

    def _lam_forbidden(e: PermissionError):
        return json_bytes({"error": str(e)}, 403) + (None, None, None)

    def _lam_error(exc: Exception):
        if isinstance(exc, _lamstack.LamStackError):
            return _lam_respond(
                {"error": str(exc), "code": exc.code, **(exc.payload or {})}, exc.status
            )
        return _lam_respond({"error": str(exc)}, 400)

    if method == "GET" and path in ("/api/lamstack/locks", "/api/lamstack/board", "/api/gate/stack-board"):
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        return _lam_respond(_lamstack.stack_board())

    if method == "GET" and path == "/api/lamstack/archive":
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        bid_raw = req.query.get("batch_id")
        try:
            bid = int(bid_raw) if bid_raw else None
        except (TypeError, ValueError):
            bid = None
        return _lam_respond({"items": _lamstack.list_archived_shadows(bid)})

    if method == "GET" and path == "/api/lamstack/layout":
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        return _lam_respond(_lamstack.stack_view_for_layout(req.query.get("layout_no") or ""))

    if method == "GET" and path in ("/api/lamstack/canvas", "/api/cures/stack-canvas", "/api/cures/readiness"):
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        q = req.query
        bid_raw = q.get("batch_id")
        try:
            bid = int(bid_raw) if bid_raw else None
        except (TypeError, ValueError):
            bid = None
        bno = q.get("batch_no") or q.get("ref") or ""
        return _lam_respond(_cure_stack_canvas(batch_no=bno, batch_id=bid))

    m_lam_detail = re.fullmatch(r"/api/lamstack/batch/(\d+)", path)
    if method == "GET" and m_lam_detail:
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        try:
            return _lam_respond(_lamstack.batch_detail(int(m_lam_detail.group(1))))
        except ValueError as e:
            return _lam_respond({"error": str(e)}, 404)

    m_batch_one = re.fullmatch(r"/api/batches/(\d+)", path)
    if method == "GET" and m_batch_one:
        try:
            require_login(req)
        except PermissionError:
            return _lam_unauth()
        from services import batches_svc as _batches_svc
        item = _batches_svc.get_item(int(m_batch_one.group(1)))
        if not item:
            return _lam_respond({"error": "记录不存在"}, 404)
        return _lam_respond({"item": item})

    m_stack_write = re.fullmatch(r"/api/batches/(\d+)/(stack|stack-intent|stack-shadow|stack-ledger)", path)
    if method == "POST" and m_stack_write:
        try:
            u = require_write(req)
        except PermissionError as e:
            return _lam_forbidden(e)
        bid = int(m_stack_write.group(1))
        kind = m_stack_write.group(2)
        payload = body or {}
        pcs = payload.get("stack_pcs") if payload.get("stack_pcs") is not None else payload.get("to_pcs")
        try:
            if kind == "stack":
                res = _lamstack.update_master_stack(
                    bid, pcs, u["username"],
                    reason=payload.get("reason"), expected_pcs=payload.get("expected_pcs"),
                    request_id=payload.get("request_id"), operator=payload.get("operator"),
                )
            else:
                res = _lamstack.record_intent(
                    bid, pcs, u["username"],
                    reason=payload.get("reason"), request_id=payload.get("request_id"),
                    operator=payload.get("operator"),
                )
            return _lam_respond({"item": res, "detail": _lamstack.batch_detail(bid)})
        except _lamstack.LamStackError as e:
            return _lam_error(e)
        except ValueError as e:
            return _lam_respond({"error": str(e)}, 400)

    from services import API_MAP
    for slug, modname in API_MAP.items():
        base = f"/api/{slug}"
        if path == base and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes({"items": svc.list_items()}) + (None, None, None)
        if path == base + "/summary" and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes(svc.summarize()) + (None, None, None)
        if path == base and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.create_item(body or {}, u["username"])
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)
        if path.startswith(base + "/") and path.endswith("/status") and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            parts = path.strip("/").split("/")
            # api/{slug}/{id}/status
            try:
                item_id = int(parts[2])
            except Exception:
                return json_bytes({"error": "bad id"}, 400) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.update_status(item_id, str((body or {}).get("status") or ""), u["username"])
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)

    return 404, b"not found", "text/plain", None, None, None
