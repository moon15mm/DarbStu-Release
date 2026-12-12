# -*- coding: utf-8 -*-
"""
api/madrasati_routes.py — مسارات API لمزامنة حسابات المعلمين وترحيل الغياب إلى منصة مدرستي.
"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import madrasati_service as ms

router = APIRouter()

_ADMIN_ROLES = ("admin", "deputy")
_ALL_ROLES = ("admin", "deputy", "teacher")


def _get_user(request: Request, roles=_ALL_ROLES):
    from api.web_routes import _get_current_user

    u = _get_current_user(request)
    if not u or u.get("role") not in roles:
        return None
    return u


def _unauth():
    return JSONResponse({"ok": False, "msg": "غير مصرّح"}, status_code=401)


def _forbidden():
    return JSONResponse({"ok": False, "msg": "صلاحية المدير أو الوكيل مطلوبة"}, status_code=403)


# ── ربط المعلم لحسابه (مرة واحدة) ─────────────────────────────────
@router.get("/web/api/madrasati/my-account", response_class=JSONResponse)
async def api_my_madrasati_account(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    acc = ms.get_teacher_account(
        teacher_name=u.get("full_name") or "",
        username=u.get("username") or "",
    )
    if not acc:
        return JSONResponse({"ok": True, "linked": False})
    return JSONResponse({
        "ok": True,
        "linked": True,
        "email": acc.get("email", ""),
        "teacher_name": acc.get("teacher_name", ""),
        "session_valid": bool(acc.get("session_valid")),
        "last_sync_at": acc.get("last_sync_at", ""),
        "last_error": acc.get("last_error", ""),
    })


@router.post("/web/api/madrasati/my-account", response_class=JSONResponse)
async def api_save_my_madrasati_account(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    d = await request.json()
    email = str(d.get("email") or "").strip()
    password = str(d.get("password") or "")
    t_name = (u.get("full_name") or u.get("username") or "").strip()
    ok, msg = ms.save_teacher_account(
        teacher_name=t_name,
        email=email,
        password=password,
        username=u.get("username") or "",
        teacher_key=u.get("username") or t_name,
    )
    return JSONResponse({"ok": ok, "msg": msg}, status_code=200 if ok else 400)


@router.post("/web/api/madrasati/my-account/test", response_class=JSONResponse)
async def api_test_my_madrasati_account(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    t_name = (u.get("full_name") or u.get("username") or "").strip()
    ok, msg = ms.verify_teacher_login(t_name, interactive=False)
    return JSONResponse({"ok": ok, "msg": msg})


# ── إدارة الترحيل (المدير والوكيل) ────────────────────────────────
@router.get("/web/api/madrasati/accounts", response_class=JSONResponse)
async def api_madrasati_accounts(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    return JSONResponse({"ok": True, "rows": ms.list_teacher_accounts_summary()})


@router.post("/web/api/madrasati/teacher-account", response_class=JSONResponse)
async def api_admin_save_teacher_account(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    d = await request.json()
    ok, msg = ms.save_teacher_account(
        teacher_name=str(d.get("teacher_name") or "").strip(),
        email=str(d.get("email") or "").strip(),
        password=str(d.get("password") or ""),
        username=str(d.get("username") or "").strip(),
        teacher_key=str(d.get("teacher_key") or d.get("teacher_name") or "").strip(),
    )
    return JSONResponse({"ok": ok, "msg": msg}, status_code=200 if ok else 400)


@router.get("/web/api/madrasati/preview", response_class=JSONResponse)
async def api_madrasati_preview(
    request: Request,
    period: int = 1,
    date: str = "",
    excuse_mode: str = ms.DEFAULT_EXCUSE_MODE,
):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    plan = ms.build_period_sync_plan(
        period=int(period),
        date_str=date or None,
        excuse_mode=excuse_mode or ms.DEFAULT_EXCUSE_MODE,
    )
    return JSONResponse(plan)


@router.post("/web/api/madrasati/sync-period", response_class=JSONResponse)
async def api_madrasati_sync_period(request: Request):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    d = await request.json()
    period = int(d.get("period") or 1)
    date_str = str(d.get("date") or "").strip() or None
    excuse_mode = str(d.get("excuse_mode") or ms.DEFAULT_EXCUSE_MODE).strip()
    only_teachers = d.get("only_teachers")
    job_id = ms.start_period_sync_job(
        period=period,
        date_str=date_str,
        excuse_mode=excuse_mode,
        only_teachers=only_teachers,
    )
    return JSONResponse({"ok": True, "job_id": job_id})


@router.get("/web/api/madrasati/job/{job_id}", response_class=JSONResponse)
async def api_madrasati_job_status(request: Request, job_id: str):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    st = ms.get_job_status(job_id)
    if not st:
        return JSONResponse({"ok": False, "msg": "المهمة غير موجودة"}, status_code=404)
    return JSONResponse({"ok": True, **st})


@router.get("/web/api/madrasati/logs", response_class=JSONResponse)
async def api_madrasati_logs(request: Request, date: str = "", period: int = None):
    u = _get_user(request, _ALL_ROLES)
    if not u:
        return _unauth()
    if u.get("role") not in _ADMIN_ROLES:
        return _forbidden()
    rows = ms.get_sync_logs(date_str=date or None, period=period)
    return JSONResponse({"ok": True, "rows": rows})
