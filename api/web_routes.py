# -*- coding: utf-8 -*-
"""
api/web_routes.py — مسارات لوحة التحكم الويب /web/*
"""
import datetime, json, base64, os, io, hashlib, hmac, re, sqlite3, subprocess, zipfile, urllib.request, threading
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Request, File, UploadFile, Form
from fastapi.responses import HTMLResponse, JSONResponse, Response

from constants import (DB_PATH, DATA_DIR, HOST, PORT, TZ_OFFSET,
                       STATIC_DOMAIN, BASE_DIR, BACKUP_DIR,
                       STUDENTS_JSON, TEACHERS_JSON, CONFIG_JSON,
                       now_riyadh_date, CURRENT_USER, ROLES, ROLE_TABS,
                       APP_VERSION, INBOX_ATTACHMENTS_DIR, SCHOOL_REPORTS_DIR,
                       monitor_allowed, strip_monitor_tabs)
from config_manager import (load_config, save_config, get_terms,
                             logo_img_tag_from_config, render_message,
                             invalidate_config_cache)
import hashlib as _hl
import security as _sec
import teacher_tools as _tt
# سر التوقيع فريد لكل تثبيت ويُولَّد عشوائياً عند أول تشغيل (security.py).
# لا يُشتق من ثابت في الكود حتى لا يمكن تزوير الجلسات من المصدر العلني.
_JWT_SECRET = _sec.get_jwt_secret()
_JWT_EXPIRE = 8  # ساعات

from database import (get_db, load_students, load_teachers,
                      get_student_id_by_portal_token, create_parent_call,
                      get_parent_calls, set_parent_call_status, get_parent_call_stats,
                      query_absences, query_tardiness, query_excuses,
                      insert_absences, insert_tardiness, delete_tardiness,
                      insert_excuse, delete_excuse,
                      create_backup, get_backup_list, get_all_users,
                      create_user, delete_user, toggle_user_active,
                      update_user_password, clear_student_results,
                      authenticate, hash_password, save_user_allowed_tabs,
                      delete_circular, get_user_allowed_tabs, get_user_info,
                      import_students_from_excel_sheet2_format,
                      import_teachers_from_excel,
                      create_student_referral, get_referrals_for_teacher,
                      get_all_referrals, get_referral_by_id,
                      update_referral_deputy, update_referral_counselor, close_referral,
                      create_academic_inquiry, get_academic_inquiries,
                      get_academic_inquiry, reply_academic_inquiry,
                      create_circular, get_circulars, mark_circular_as_read,
                      get_unread_circulars_count, delete_circular,
                      insert_counselor_session, get_counselor_sessions,
                      delete_counselor_session, insert_counselor_alert,
                      get_counselor_alerts, insert_behavioral_contract,
                      get_behavioral_contracts, delete_behavioral_contract,
                      delete_absence, delete_excuse, save_user_phone,
                      get_exempted_students, add_exempted_student, remove_exempted_student)
from whatsapp_service import (send_whatsapp_message, send_whatsapp_pdf,
                               check_whatsapp_server_status)
from alerts_service import (log_message_status, run_smart_alerts,
                             build_daily_summary_message, send_daily_report_to_admin,
                             get_students_exceeding_threshold, get_student_full_analysis,
                             get_top_absent_students, get_student_absence_count,
                             get_tardiness_recipients, save_tardiness_recipients,
                             query_permissions, insert_permission,
                             update_permission_status, load_schedule, save_schedule,
                             send_permission_request, build_absent_groups,
                             delete_permission, query_today_messages,
                             get_week_comparison, get_absence_by_day_of_week)
from report_builder import (generate_daily_report, generate_monthly_report,
                             generate_weekly_report, export_to_noor_excel,
                             build_daily_report_df, get_live_monitor_status,
                             compute_today_metrics, detect_suspicious_patterns,
                             query_absences_in_range)
from pdf_generator import (generate_session_pdf, generate_behavioral_contract_pdf,
                            _render_pdf_page_as_png, save_results_to_db,
                            parse_results_pdf, get_student_result)
from config_manager import get_message_template

try:
    from gui.tabs.teacher_forms_tab import _make_lesson_pdf as generate_lesson_pdf, _make_program_pdf as generate_program_pdf
except ImportError:
    generate_lesson_pdf = lambda d: b""
    generate_program_pdf = lambda d: b""
from grade_analysis import _ga_parse_file, _ga_build_html

router = APIRouter()

def _create_token(username: str, role: str, full_name: str = "") -> str:
    import jwt as _jwt, datetime as _dt
    payload = {
        "sub":  username,
        "role": role,
        "full_name": full_name,
        "exp":  _dt.datetime.utcnow() + _dt.timedelta(hours=_JWT_EXPIRE)
    }
    return _jwt.encode(payload, _JWT_SECRET, algorithm="HS256")

def _verify_token(token: str) -> dict:
    import jwt as _jwt
    try:
        return _jwt.decode(token, _JWT_SECRET, algorithms=["HS256"])
    except Exception:
        return {}

def _get_current_user(request: Request) -> dict:
    token = request.cookies.get("darb_token","") or request.headers.get("Authorization","").replace("Bearer ","")
    if not token: return {}
    
    # 1. جرب التحقق من الـ Access Token الثابت (المستخدم في الربط السحابي)
    cfg = load_config()
    master_token = cfg.get("cloud_token") or ""
    # مقارنة ثابتة الزمن، ونرفض أي توكن قصير حتى لا يصبح مفتاحاً ضعيفاً
    if len(master_token) >= 16 and hmac.compare_digest(token, master_token):
        return {"sub": "master_sync", "role": "admin", "username": "master_sync"}

    # 2. جرب التحقق من الـ JWT العادي (المستخدم في لوحة الويب)
    data = _verify_token(token)
    if data:
        data["username"] = data.get("sub", "")
    return data


# ─── Login API ───────────────────────────────────────────────

@router.get("/web/dashboard.js")
async def web_dashboard_js(request: Request):
    """يخدم JavaScript الـ dashboard كملف خارجي لتجنب CSP."""
    user = _get_current_user(request)
    # نعطي الـ JS لأي زائر (الحماية في الـ API نفسها)
    js = _get_dashboard_js()
    from starlette.responses import Response
    return Response(
        content=js,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "script-src 'self' 'unsafe-inline' 'unsafe-eval'"
        }
    )

@router.get("/web", response_class=HTMLResponse)
async def web_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/web/dashboard")

@router.get("/web/login", response_class=HTMLResponse)
async def web_login_page():
    return HTMLResponse(_web_login_html())

# ── تحديد محاولات الدخول ─────────────────────────────────────
# لوحة الويب مكشوفة للإنترنت عبر نفق Cloudflare، فبدون هذا يمكن تخمين
# كلمة المرور بعدد لا نهائي من المحاولات.
_LOGIN_FAILS: Dict[str, list] = {}
_LOGIN_MAX_FAILS  = 10          # محاولات فاشلة
_LOGIN_WINDOW_SEC = 300         # خلال ٥ دقائق
_LOGIN_BLOCK_SEC  = 300         # مدة الحظر

def _login_key(req: Request, username: str) -> str:
    ip = req.client.host if req.client else "?"
    return f"{ip}|{username.lower()}"

def _login_blocked(key: str) -> int:
    """يُرجع عدد الثواني المتبقية للحظر، أو 0 إذا لم يكن محظوراً."""
    import time
    now  = time.time()
    fails = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_SEC]
    _LOGIN_FAILS[key] = fails
    if len(fails) >= _LOGIN_MAX_FAILS:
        return int(_LOGIN_BLOCK_SEC - (now - fails[-1])) or 1
    return 0

def _login_record_fail(key: str):
    import time
    _LOGIN_FAILS.setdefault(key, []).append(time.time())
    # تنظيف دوري حتى لا ينمو القاموس بلا حدود
    if len(_LOGIN_FAILS) > 5000:
        now = time.time()
        for k in [k for k, v in _LOGIN_FAILS.items()
                  if not v or now - v[-1] > _LOGIN_WINDOW_SEC]:
            _LOGIN_FAILS.pop(k, None)


@router.post("/web/api/login", response_class=JSONResponse)
async def web_login(req: Request):
    try:
        data = await req.json()
        username = data.get("username", "")
        key = _login_key(req, username)
        wait = _login_blocked(key)
        if wait > 0:
            return JSONResponse({"ok": False,
                                 "msg": f"محاولات كثيرة — حاول بعد {wait // 60 + 1} دقيقة"},
                                status_code=429)
        user = authenticate(username, data.get("password",""))
        if not user:
            _login_record_fail(key)
            return JSONResponse({"ok": False, "msg": "اسم المستخدم أو كلمة المرور غير صحيحة"})
        _LOGIN_FAILS.pop(key, None)
        token        = _create_token(user["username"], user["role"], user.get("full_name", ""))
        allowed_tabs = strip_monitor_tabs(user["role"],
                                          get_user_allowed_tabs(user["username"]))
        resp  = JSONResponse({"ok": True, "role": user["role"],
                               "name": user.get("full_name") or user["username"],
                               "allowed_tabs": allowed_tabs})
        resp.set_cookie("darb_token", token, httponly=True,
                        max_age=_JWT_EXPIRE*3600, samesite="lax")
        return resp
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/logout")
async def web_logout():
    from fastapi.responses import RedirectResponse
    resp = RedirectResponse("/web/login")
    resp.delete_cookie("darb_token")
    return resp

@router.get("/web/dashboard", response_class=HTMLResponse)
async def web_dashboard(request: Request):
    user = _get_current_user(request)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    # يُسقط تبويبات المراقبة للأدوار الممنوعة ولو كانت محفوظةً في
    # صلاحيات المستخدم من قبل — الدمج في get_user_allowed_tabs يُبقيها.
    allowed = strip_monitor_tabs(user["role"], get_user_allowed_tabs(user["sub"]))
    html    = _web_dashboard_html(user["sub"], user["role"], allowed)
    return HTMLResponse(
        content=html,
        headers={
            "Content-Security-Policy":
                "default-src * 'unsafe-inline' 'unsafe-eval' data: blob:; script-src * 'unsafe-inline' 'unsafe-eval'; style-src * 'unsafe-inline';",
            "X-Content-Security-Policy":
                "default-src * 'unsafe-inline' 'unsafe-eval' data: blob:; script-src * 'unsafe-inline' 'unsafe-eval'; style-src * 'unsafe-inline';",
        }
    )


# ─── API Endpoints للواجهة الويب ─────────────────────────────
@router.get("/web/api/dashboard-data", response_class=JSONResponse)
async def web_dashboard_data(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if not monitor_allowed(user.get("role")):
        return JSONResponse({"ok": False, "msg": "غير مصرح — بيانات المدرسة الشاملة"}, status_code=403)
    try:
        d       = date or now_riyadh_date()
        metrics = compute_today_metrics(d)
        # «التأخر» في اللوحة يجب أن يطابق «متأخر» في الحضور الموحّد —
        # كلاهما سؤال واحد، فلا يصحّ أن تُجيب شاشتان بجوابين.
        #
        # كان يُحسب بعدّ سجلّات جدول التأخر **خاماً**، وجدولُها يمتلئ
        # بسجلّات صفرية من بوابة البصمة في وضع «attendance»، فقرأت
        # اللوحة ٣٢٠ متأخراً (كل الحاضرين) بينما الحقيقة ٧٤.
        # الخلطة تحسبه من وقت البصمة الفعلي، فهي المرجع.
        _tot = metrics.setdefault("totals", {})
        if "late" in _tot:
            _tot["tardiness"] = _tot["late"]
        else:
            # مسار السحابة لا يمرّ بالخلطة — نستبعد الصفرية يدوياً
            tard = query_tardiness(date_filter=d)
            _tot["tardiness"] = sum(
                1 for r in tard if int(r.get("minutes_late") or 0) > 0)
        return JSONResponse({"ok": True, "date": d, "metrics": metrics})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/sync-info", response_class=JSONResponse)
async def api_sync_info(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("SELECT COUNT(*) FROM absences")
        abs_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM tardiness")
        tard_count = cur.fetchone()[0]
        con.close()
        return JSONResponse({
            "ok": True,
            "last_sync": now_riyadh_date(),
            "total_records": abs_count + tard_count,
            "absences": abs_count,
            "tardiness": tard_count,
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# --- Analytics Endpoints ---

@router.get("/web/api/analytics/dashboard", response_class=JSONResponse)
async def api_analytics_dashboard(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "Unauthenticated"}, status_code=401)
    if not monitor_allowed(user.get("role")):
        return JSONResponse({"ok": False, "msg": "غير مصرح — بيانات المدرسة الشاملة"}, status_code=403)
    try:
        d = date or now_riyadh_date()
        metrics = compute_today_metrics(d)
        weekly = get_week_comparison()
        tard = query_tardiness(date_filter=d)
        metrics["totals"]["tardiness"] = len(tard)
        return JSONResponse({
            "ok": True,
            "metrics": metrics,
            "weekly": weekly
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/analytics/weekly-comparison", response_class=JSONResponse)
async def api_weekly_comparison(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        return JSONResponse({"ok": True, "data": get_week_comparison()})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/analytics/top-absent", response_class=JSONResponse)
async def api_top_absent(request: Request, month: str = None, limit: int = 10):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = get_top_absent_students(month=month, limit=limit)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/analytics/absence-by-dow", response_class=JSONResponse)
async def api_absence_by_dow(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = get_absence_by_day_of_week()
        return JSONResponse({"ok": True, "data": data})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/student-analytics/{student_id}", response_class=JSONResponse)
async def api_student_analytics(request: Request, student_id: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_student_analytics_data
        data = get_student_analytics_data(student_id)
        return JSONResponse({"ok": True, "data": data})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# ─── ADMIN POINTS MANAGEMENT API ───────────────────────────────────

@router.get("/web/api/admin/points-logs", response_class=JSONResponse)
async def api_admin_points_logs(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_admin_points_logs
        logs = get_admin_points_logs(limit=500)
        return JSONResponse({"ok": True, "logs": logs})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/admin/points-usage", response_class=JSONResponse)
async def api_admin_points_usage(request: Request, month: str):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_teachers_points_usage
        usage = get_teachers_points_usage(month)
        return JSONResponse({"ok": True, "usage": usage})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/admin/points-settings", response_class=JSONResponse)
async def api_admin_points_settings(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await request.json()
        limit = int(data.get("limit", 100))
        from config_manager import load_config, save_config
        cfg = load_config()
        cfg["monthly_points_limit"] = limit
        save_config(cfg)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/admin/points-delete/{record_id}", response_class=JSONResponse)
async def api_admin_points_delete(request: Request, record_id: int):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import delete_points_record
        delete_points_record(record_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/admin/points-adjust", response_class=JSONResponse)
async def api_admin_points_adjust(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await request.json()
        uname = data.get("username")
        pts = int(data.get("points", 0))
        reason = data.get("reason", "")
        month = data.get("month") or datetime.date.today().isoformat()[:7]
        if not uname: return JSONResponse({"ok": False, "msg": "اختر مستخدماً"})
        
        from database import add_teacher_points_adjustment
        add_teacher_points_adjustment(uname, pts, reason, month)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/absences", response_class=JSONResponse)
async def web_absences(request: Request, date: str = None, class_id: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    date    = date or now_riyadh_date()
    filters = {"date_filter": date}
    if class_id: filters["class_id_filter"] = class_id
    rows    = query_absences(**filters)
    return JSONResponse({"ok": True, "rows": rows, "count": len(rows)})

@router.get("/web/api/tardiness", response_class=JSONResponse)
async def web_tardiness(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    rows = query_tardiness(date_filter=date or now_riyadh_date())
    return JSONResponse({"ok": True, "rows": rows})

@router.get("/web/api/excuses", response_class=JSONResponse)
async def web_excuses(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    rows = query_excuses(date_filter=date or now_riyadh_date())
    return JSONResponse({"ok": True, "rows": rows})

@router.post("/web/api/add-excuse", response_class=JSONResponse)
async def web_add_excuse(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        insert_excuse(
            data["date"], data["student_id"], data["student_name"],
            data.get("class_id",""), data.get("class_name",""),
            data["reason"], source="web", approved_by=user["sub"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


def _log_msg(date_str, sid, sname, cid, cname, phone, ok, mtype, detail=""):
    """
    يسجّل محاولة إرسال في سجلّ الرسائل — ناجحةً كانت أو فاشلة.

    مغلَّفٌ بـ try/except لأن الإرسال هو الأصل: عطبٌ في التسجيل يجب ألا
    يوقف رسائل بقية أولياء الأمور.
    """
    try:
        log_message_status(date_str, sid, sname, cid, cname, phone,
                           "Success" if ok else "Failed",
                           mtype, mtype, detail=str(detail or "")[:300])
    except Exception as e:
        print(f"[MSG-LOG] تعذّر تسجيل الرسالة: {e}")


# ── دفعات الغياب والتأخر: تبدأ في الخادم وتعود فوراً ─────────────────
# كانت الدفعة كلها داخل طلبٍ واحد يمتدّ دقائق (٨–١٦ ثانية بين الرسائل)،
# فيقطعه الاتصال قبل أن ينتهي: لا يظهر شيء والحلقة ماضية في الخادم، فيُضغط
# الزرّ ثانيةً وتدور حلقتان على القائمة نفسها — فوصلت أولياء الأمور رسالتان
# (أكتوبر ٢٠٢٦). صار الطلب يبدأ الدفعة في خيطٍ ويعود فوراً، والصفحة تتابع
# التقدّم من /web/api/send-batch-status، ولا تبدأ دفعةٌ ثانية من النوع نفسه
# والأولى جارية. ومنع التكرار نفسه في send_daily_message — يشمل كل المسارات.
_batches = {}
_batches_lock = threading.Lock()
_BATCH_LABEL = {"absence": "رسائل الغياب", "tardiness": "رسائل التأخر"}


def _batch_snapshot(kind):
    with _batches_lock:
        b = _batches.get(kind)
        return dict(b, skipped_names=list(b["skipped_names"])) if b else None


def _run_batch(kind, date_str, jobs):
    """jobs: قائمة (sid, sname, cid, cname, phone, text, student_data)."""
    import time as _time
    from alerts_service import send_daily_message
    b = _batches[kind]
    sent_once = False

    def _gap():
        # تباعد متصاعد بين الرسائل — الدفعة الطويلة المتسارعة هي ما يلفت كاشف الإزعاج
        try:
            import wa_limits
            _time.sleep(wa_limits.next_delay())
        except Exception:
            import random
            _time.sleep(random.uniform(8, 16))

    try:
        for sid, sname, cid, cname, phone, text, sdata in jobs:
            if not phone:
                _log_msg(date_str, sid, sname, cid, cname, "", False, kind,
                         "لا يوجد رقم جوال لولي الأمر")
                with _batches_lock:
                    b["failed"] += 1
                    b["done"] += 1
                continue
            # التباعد بعد الحجز وحده: المتخطّى (أُرسلت له اليوم) لا ينتظر
            res, _detail = send_daily_message(kind, date_str, sid, sname, cid, cname,
                                              phone, text, student_data=sdata,
                                              humanize=True,
                                              pace=_gap if sent_once else None)
            skipped = res.startswith("skip:")
            with _batches_lock:
                b["done"] += 1
                if res == "sent":
                    b["sent"] += 1
                elif skipped:
                    b["skipped"] += 1
                    if len(b["skipped_names"]) < 50:
                        b["skipped_names"].append(sname)
                elif res == "unsure":
                    b["unsure"] += 1
                else:
                    b["failed"] += 1
            if not skipped:
                sent_once = True
    except Exception as e:
        print(f"[BATCH] {kind}: توقّفت الدفعة: {e}")
        with _batches_lock:
            b["error"] = str(e)
    finally:
        with _batches_lock:
            b["running"] = False
            b["finished_at"] = datetime.datetime.now().isoformat(timespec="seconds")


def _start_batch(kind, date_str, jobs):
    """يبدأ الدفعة في خيط. يُرجع (بدأت؟، لقطة الحالة)."""
    with _batches_lock:
        cur = _batches.get(kind)
        if cur and cur.get("running"):
            return False, dict(cur, skipped_names=list(cur["skipped_names"]))
        _batches[kind] = {"kind": kind, "date": date_str, "total": len(jobs),
                          "done": 0, "sent": 0, "skipped": 0, "unsure": 0, "failed": 0,
                          "skipped_names": [], "running": True, "error": "",
                          "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
                          "finished_at": None}
    try:
        threading.Thread(target=_run_batch, args=(kind, date_str, jobs),
                         daemon=True).start()
    except Exception:
        with _batches_lock:
            _batches[kind]["running"] = False
        raise
    return True, _batch_snapshot(kind)


def _batch_response(kind, started, snap):
    if started:
        return JSONResponse({**snap, "ok": True, "started": True})
    return JSONResponse({**snap, "ok": False, "running": True,
                         "msg": "إرسال %s جارٍ الآن (%d من %d) — انتظر حتى ينتهي" % (
                             _BATCH_LABEL[kind], snap.get("done", 0), snap.get("total", 0))})


@router.get("/web/api/send-batch-status", response_class=JSONResponse)
async def web_send_batch_status(request: Request, kind: str = "tardiness"):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if kind not in _BATCH_LABEL:
        return JSONResponse({"ok": False, "msg": "نوع غير معروف"}, status_code=400)
    snap = _batch_snapshot(kind) or {"running": False, "total": 0}
    return JSONResponse({**snap, "ok": True})


@router.get("/web/api/messages-sent-today", response_class=JSONResponse)
async def web_messages_sent_today(request: Request, date: str = None, kind: str = "tardiness"):
    """من سبقت له رسالة هذا النوع اليوم — من أي مسار، ومنه إشعار جهاز البصمة."""
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if kind not in _BATCH_LABEL:
        return JSONResponse({"ok": False, "msg": "نوع غير معروف"}, status_code=400)
    from alerts_service import daily_sent_map
    return JSONResponse({"ok": True, "sent": daily_sent_map(date or now_riyadh_date(), kind)})


@router.post("/web/api/send-absence-messages", response_class=JSONResponse)
async def web_send_absence_messages(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data     = await req.json()
        date_str = data.get("date", now_riyadh_date())
        students = data.get("students", [])
        if not students:
            return JSONResponse({"ok": False, "msg": "لا يوجد طلاب"})
        # رسالة اليوم في يومها فقط — يُرفض قبل أن تبدأ دفعةٌ يُتخطّى كلّها
        from alerts_service import is_message_day, NOT_TODAY_MSG
        if not is_message_day(date_str):
            return JSONResponse({"ok": False, "msg": NOT_TODAY_MSG})

        # render_message لا template.format: القالب فيه {guardian} و{son}، و.format
        # بأربعة حقول كان يرفع KeyError('guardian') قبل أول رسالة — فظهر
        # «'guardian'» وزرّ «إرسال للمحددين» لا يرسل شيئاً في أي مدرسة (٢٤ أكتوبر ٢٠٢٦)
        from config_manager import render_message
        store    = load_students()

        # ابنِ خريطة الطلاب للحصول على أرقام أولياء الأمور
        phone_map = {}
        for cls in store["list"]:
            for s in cls["students"]:
                phone_map[s["id"]] = s.get("phone", "")

        jobs, seen = [], set()
        for stu in students:
            sid = str(stu.get("student_id", ""))
            if not sid or sid in seen:          # الطالب مرة واحدة ولو تكرّر في القائمة
                continue
            seen.add(sid)
            sname = stu.get("student_name", "")
            cname = stu.get("class_name", "")
            cid   = str(stu.get("class_id", "") or "")
            msg = render_message(sname, cname, date_str)
            jobs.append((sid, sname, cid, cname, phone_map.get(sid, ""), msg,
                         {"student_id": sid, "student_name": sname,
                          "class_name": cname, "date": date_str}))

        started, snap = _start_batch("absence", date_str, jobs)
        return _batch_response("absence", started, snap)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/send-tardiness-messages", response_class=JSONResponse)
async def web_send_tardiness_messages(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data     = await req.json()
        date_str = data.get("date", now_riyadh_date())
        students = data.get("students", [])
        if not students:
            return JSONResponse({"ok": False, "msg": "لا يوجد طلاب"})
        from alerts_service import is_message_day, NOT_TODAY_MSG
        if not is_message_day(date_str):
            return JSONResponse({"ok": False, "msg": NOT_TODAY_MSG})

        cfg      = load_config()
        template = cfg.get("tardiness_message_template",
                           "تنبيه تأخر: {student_name} تأخر {minutes_late} دقيقة بتاريخ {date}")
        store    = load_students()

        phone_map = {}
        for cls in store["list"]:
            for s in cls["students"]:
                phone_map[s["id"]] = s.get("phone", "")

        from config_manager import render_template
        jobs, seen = [], set()
        for stu in students:
            sid = str(stu.get("student_id", ""))
            if not sid or sid in seen:          # الطالب مرة واحدة ولو تكرّر في القائمة
                continue
            seen.add(sid)
            sname = stu.get("student_name", "")
            cname = stu.get("class_name", "")
            cid   = str(stu.get("class_id", "") or "")
            msg = render_template(
                template, student_name=sname, class_name=cname,
                date=date_str, minutes_late=stu.get("minutes_late", 0))
            jobs.append((sid, sname, cid, cname, phone_map.get(sid, ""), msg, None))

        started, snap = _start_batch("tardiness", date_str, jobs)
        return _batch_response("tardiness", started, snap)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/add-permission", response_class=JSONResponse)
async def web_add_permission(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data    = await req.json()
        send_wa = data.get("send_wa", True)
        pid = insert_permission(
            data["date"], data["student_id"], data["student_name"],
            data.get("class_id",""), data.get("class_name",""),
            data.get("parent_phone",""), data.get("reason",""),
            user["sub"])
        msg = "تم تسجيل طلب الاستئذان"
        if send_wa and data.get("parent_phone"):
            ok, status = send_permission_request(pid)
            msg = "✅ تم التسجيل وإرسال واتساب" if ok else "تم التسجيل — فشل إرسال واتساب: "+status
        return JSONResponse({"ok": True, "msg": msg, "id": pid})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/update-permission", response_class=JSONResponse)
async def web_update_permission(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        pid = int(data.get("id", 0))
        update_permission_status(pid, data.get("status", "approved"), user["sub"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/academic-inquiry/{inq_id}", response_class=JSONResponse)
async def web_get_academic_inquiry_detail(inq_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        row = get_academic_inquiry(inq_id)
        return JSONResponse({"ok": True, "row": row})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/daily-report", response_class=JSONResponse)
async def web_daily_report(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        d       = date or now_riyadh_date()
        report  = build_daily_summary_message(d)
        return JSONResponse({"ok": True, "report": report, "date": d})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/send-daily-report", response_class=JSONResponse)
async def web_send_daily_report(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data    = await req.json()
        date_str = data.get("date", now_riyadh_date())
        ok, msg = send_daily_report_to_admin(date_str)
        return JSONResponse({"ok": ok, "msg": msg})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/students", response_class=JSONResponse)
async def web_students(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    store = load_students()
    return JSONResponse({"ok": True, "classes": store["list"]})

@router.post("/web/api/update-students", response_class=JSONResponse)
async def web_update_students(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        classes = data.get("classes")
        if classes is None:
            return JSONResponse({"ok": False, "msg": "بيانات مفقودة"})
        if not classes:
            return JSONResponse({"ok": False, "msg": "لا يمكن حفظ قائمة فصول فارغة"})

        from constants import STUDENTS_JSON, ensure_dirs
        import json, os as _os
        ensure_dirs()
        _tmp = STUDENTS_JSON + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as f:
            json.dump({"classes": classes}, f, ensure_ascii=False, indent=2)
        _os.replace(_tmp, STUDENTS_JSON)

        # تحديث المتجر في الذاكرة أيضاً للسيرفر
        import constants
        constants.STUDENTS_STORE = {"list": classes, "by_id": {c["id"]: c for c in classes}}

        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

def _gender_sibling_class(class_id, classes):
    """
    الفصل المقابل في الجنس — «أول ابتدائي / بنات» ← «… / أولاد».

    الشطر يُنشئ الفصل الثاني بمعرّف الأول + لاحقة، فالمقابلة تُستنتج من
    المعرّف لا من الاسم: الاسم يمرّ على وسيط التأنيث في مدارس البنات
    فيتبدّل، والمعرّف لا يتبدّل أبداً.
    """
    cid = str(class_id or "")
    ids = {str(c.get("id")): c for c in classes}
    for suffix in ("-B", "-G"):
        if cid.endswith(suffix):                 # فصل الجنس الآخر ← الأصل
            base = cid[: -len(suffix)]
            if base in ids:
                return base
        elif (cid + suffix) in ids:               # الأصل ← فصل الجنس الآخر
            return cid + suffix
    return None


@router.get("/web/api/gender-names", response_class=JSONResponse)
async def web_gender_names(request: Request):
    """الأسماء المشتركة التي تنتظر حسم المدرسة، ومن يحملها."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from student_gender import (pending_names, _load_overrides,
                                    screen_applies)
        # الحسم في النقطة لا في الواجهة: الصندوق يختفي من تلقائه حين
        # تكون القائمة فارغة، فحارسٌ واحد هنا يكفي كل من يستدعيها.
        if not screen_applies():
            return JSONResponse({"ok": True, "applies": False,
                                 "pending": [], "decided": {}})
        store = load_students()
        decided = {k: v for k, v in (_load_overrides() or {}).items() if v}
        return JSONResponse({"ok": True, "applies": True,
                             "pending": pending_names(store),
                             "decided": decided})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/gender-names", response_class=JSONResponse)
async def web_gender_names_set(request: Request):
    """
    يحسم جنس اسم، ويَنقل حامليه إلى الفصل الصحيح إن طُلب.

    الحسم وحده لا يكفي: الطالب يبقى في فصله حتى الاستيراد التالي. و
    `apply` يُغلق الحلقة فوراً — وهو ما يريده من فتح الشاشة أصلاً.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from student_gender import set_gender, MALE, FEMALE, screen_applies
        from database import move_or_update_student
        # يُحرَس الحسم كما تُحرَس القراءة: نقلُ طالبٍ إلى «فصل الجنس
        # المقابل» في مدرسةٍ غير مشطورة يضعه في فصلٍ لا وجود له.
        if not screen_applies():
            return JSONResponse({"ok": False,
                                 "msg": "هذا الخيار للابتدائيات المختلطة "
                                        "في مدارس البنات فقط"})
        d = await request.json()
        name = str(d.get("name") or "").strip()
        gender = str(d.get("gender") or "").strip().lower()
        if not name or gender not in (MALE, FEMALE):
            return JSONResponse({"ok": False, "msg": "بيانات ناقصة"})
        if not set_gender(name, gender):
            return JSONResponse({"ok": False, "msg": "تعذّر الحفظ"})

        moved = 0
        if d.get("apply"):
            cfg = load_config()
            school = FEMALE if cfg.get("school_gender") != "boys" else MALE
            store = load_students()
            classes = store.get("list", []) or []
            # يُنقل من يخالف جنسُه جنسَ المدرسة فقط — فالموافق في فصله
            if gender != school:
                for c in classes:
                    sib = _gender_sibling_class(c.get("id"), classes)
                    if not sib:
                        continue
                    for s in list(c.get("students", []) or []):
                        nm = (s.get("name") or "").strip()
                        if nm.split()[:1] == [name]:
                            r = move_or_update_student(str(s.get("id")),
                                                       new_class_id=sib)
                            if r.get("ok"):
                                moved += 1
                if moved:
                    load_students(force_reload=True)
        return JSONResponse({"ok": True, "name": name,
                             "gender": gender, "moved": moved})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/users/generate", response_class=JSONResponse)
async def web_users_generate(request: Request):
    """
    توليد حسابات لأعضاء الطاقم الذين لا حساب لهم — نفس محرّك سطح المكتب.

    كان التوليد في البرنامج المكتبي وحده، فمن يدير المدرسة عن بُعد لا
    يبلغه. المنطق في `staff_accounts` يستعمله الاثنان من مصدر واحد.

    **لا يُرسل شيئاً** ولا يمسّ حساباً قائماً — فتشغيله مرّتين لا يُبدّل
    كلمة مرور أحد.
    """
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from staff_accounts import generate_staff_accounts
        return JSONResponse(generate_staff_accounts())
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


def _attendance_report_params(request: Request) -> dict:
    """يقرأ خيارات تقرير الرصد من الاستعلام — مصدرٌ واحد للنقاط الثلاث."""
    q = request.query_params

    def _i(k, d=0):
        try:
            return int(str(q.get(k, d)).strip() or d)
        except Exception:
            return d

    def _b(k, d=False):
        v = str(q.get(k, "")).strip().lower()
        return d if v == "" else v in ("1", "true", "yes", "on")

    from attendance_report import resolve_range
    start, end = resolve_range(str(q.get("preset") or "month"),
                               q.get("from"), q.get("to"))
    return {
        "start": start, "end": end,
        "include_absence": _b("absence", True),
        "include_tardy": _b("tardy", True),
        "class_id": (q.get("class_id") or "").strip() or None,
        # الصفّ كامل الشعب — أخصّه الفصل عند وجودهما
        "level": (q.get("level") or "").strip() or None,
        "group_by": (q.get("group_by") or "student").strip(),
        "min_absence": _i("min_absence"), "min_tardy": _i("min_tardy"),
        "min_minutes": _i("min_minutes"),
        "exclude_excused": _b("exclude_excused", False),
        "sort": (q.get("sort") or "absence").strip(),
        "limit": _i("limit"),
    }


def _roster_rows():
    """كشف الطلاب مسطّحاً — مصدر تقرير المنضبطين، إذ لا سجلّ لهم في
    جدولَي الغياب والتأخر أصلاً."""
    out = []
    for c in load_students().get("list", []):
        for s in c.get("students", []):
            out.append({"id": str(s.get("id") or ""),
                        "name": s.get("name") or "",
                        "class_id": c.get("id"),
                        "class_name": c.get("name") or ""})
    return out


def _good_standing_report(request: Request):
    from attendance_report import build_good_standing, resolve_range
    q = request.query_params

    def _i(k, d=0):
        try:
            return int(str(q.get(k, d)).strip() or d)
        except Exception:
            return d

    def _b(k, d=False):
        v = str(q.get(k, "")).strip().lower()
        return d if v == "" else v in ("1", "true", "yes", "on")

    start, end = resolve_range(str(q.get("preset") or "month"),
                               q.get("from"), q.get("to"))
    return build_good_standing(
        start, end, _roster_rows(),
        check_absence=_b("absence", True), check_tardy=_b("tardy", True),
        max_absence=_i("max_absence"), max_tardy=_i("max_tardy"),
        excused_ok=_b("excused_ok", True),
        class_id=(q.get("class_id") or "").strip() or None,
        level=(q.get("level") or "").strip() or None,
        sort=(q.get("sort") or "name").strip(), limit=_i("limit"))


def _report_for(request: Request):
    """يختار التقرير حسب `kind` — فتخدم نقطتا الطباعة والتصدير
    التقريرين بلا تكرار، ولا يختلف شكل الورقة بينهما."""
    if str(request.query_params.get("kind") or "").strip() == "good":
        return _good_standing_report(request)
    return _attendance_report(request)


def _attendance_report(request: Request):
    from attendance_report import build_report
    p = _attendance_report_params(request)
    start, end = p.pop("start"), p.pop("end")
    # أعداد الكشف: مقام النسبة للفصل واليوم. لا تُستنتج من سجلّ الغياب —
    # من لم يغب قط لا يظهر فيه فيُصغَّر المقام وتُضخَّم النسبة.
    try:
        store = load_students()
        by_class, by_student, total = {}, {}, 0
        for c in store.get("list", []):
            n = len(c.get("students", []))
            by_class[c.get("id")] = n
            total += n
            # فصلُ كل طالب: به تُرشَّح سجلات البصمة التي لا تحمل
            # معرّف فصل أصلاً
            for st in c.get("students", []):
                by_student[str(st.get("id") or "")] = c.get("id") or ""
        p["roster"] = {"total": total, "by_class": by_class,
                       "by_student": by_student}
    except Exception:
        p["roster"] = None
    return build_report(start, end, **p)


@router.get("/web/api/reports/attendance", response_class=JSONResponse)
async def web_reports_attendance(request: Request):
    """تقرير الرصد: غياب وتأخر ودقائقه بين تاريخين، بخيارات التصفية."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        return JSONResponse(_attendance_report(request))
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/reports/good-standing", response_class=JSONResponse)
async def web_reports_good_standing(request: Request):
    """
    الطلاب المنضبطون: من لم يغب ولم يتأخر في المدى (أو ضمن هامشٍ مسموح).

    مصدره **الكشف** لا جدولا الغياب والتأخر: من لم يغب قط لا سجلّ له
    فيهما، فقلبُ تقرير الرصد يُسقط المنضبطين جميعاً.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        return JSONResponse(_good_standing_report(request))
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/reports/attendance-print")
async def web_reports_attendance_print(request: Request):
    """نسخة A4 تُفتح بنافذة جديدة وتطبع نفسها."""
    # تُفتح بـwindow.open فتُرسل الكوكي تلقائياً، لكنها تحمل أسماء طلاب
    # وأرقام غيابهم — فلا تُخدَم لزائرٍ غير مسجَّل.
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    try:
        from attendance_report import build_print_html
        rep = _report_for(request)
        cfg = load_config()
        html = build_print_html(rep, cfg.get("school_name", ""),
                                request.query_params.get("title") or "")
        html = html.replace(
            "</body>",
            "<script>window.onload=function(){window.print();}</script></body>")
        return HTMLResponse(html)
    except Exception as e:
        return HTMLResponse("<html dir='rtl'><body><h3>تعذّر تجهيز الطباعة: "
                            + str(e) + "</h3></body></html>")


@router.get("/web/api/reports/attendance-export")
async def web_reports_attendance_export(request: Request):
    """تصدير التقرير إلى Excel — نفس أعمدة الطباعة حرفاً."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from attendance_report import build_rows_for_export
        rep = _report_for(request)
        rows = build_rows_for_export(rep)

        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        wb = Workbook()
        ws = wb.active
        ws.title = "الرصد"
        ws.sheet_view.rightToLeft = True          # وإلا قُرئ الجدول معكوساً
        for r in rows:
            ws.append(r)
        hdr_fill = PatternFill("solid", fgColor="15616D")
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = hdr_fill
            c.alignment = Alignment(horizontal="center", vertical="center")
        for col in ws.columns:
            w = max((len(str(c.value or "")) for c in col), default=8)
            ws.column_dimensions[col[0].column_letter].width = min(max(w + 3, 9), 34)
        ws.freeze_panes = "A2"

        import io as _io
        buf = _io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        stem = "good_standing" if rep.get("kind") == "good" else "attendance"
        name = "%s_%s_%s.xlsx" % (stem, rep["from"], rep["to"])
        from fastapi.responses import StreamingResponse
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument."
                       "spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="%s"' % name})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ── التقرير التفصيلي: سجلٌّ لكل فصل — الطالب صفّاً واليوم عموداً ──────────
def _detailed_report(request: Request):
    from attendance_report import build_detailed_register, resolve_range
    q = request.query_params
    start, end = resolve_range(str(q.get("preset") or "month"), q.get("from"), q.get("to"))
    return build_detailed_register(
        start, end, _roster_rows(), mode=str(q.get("mode") or "both").strip(),
        class_id=(q.get("class_id") or "").strip() or None,
        level=(q.get("level") or "").strip() or None)


def _detailed_allowed(request: Request) -> bool:
    user = _get_current_user(request)
    return bool(user and user.get("role") in ("admin", "deputy"))


@router.get("/web/api/reports/detailed", response_class=JSONResponse)
async def web_reports_detailed(request: Request):
    """التقرير التفصيلي للعرض: لكل فصل كشفُ طلابه بخانات الأيام ومجاميعها."""
    if not _detailed_allowed(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        return JSONResponse(_detailed_report(request))
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/reports/detailed-print")
async def web_reports_detailed_print(request: Request):
    """كل فصلٍ في صفحة A4 أفقية، تطبع نفسها — ومنها «حفظ PDF» في نافذة الطباعة."""
    if not _detailed_allowed(request):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    try:
        from attendance_report import build_detailed_print_html
        html = build_detailed_print_html(_detailed_report(request),
                                         load_config().get("school_name", ""))
        html = html.replace(
            "</body>", "<script>window.onload=function(){window.print();}</script></body>")
        return HTMLResponse(html)
    except Exception as e:
        return HTMLResponse("<html dir='rtl'><body><h3>تعذّر تجهيز الطباعة: "
                            + str(e) + "</h3></body></html>")


@router.get("/web/api/reports/detailed-export")
async def web_reports_detailed_export(request: Request):
    """ملف Excel: ورقةٌ لكل فصل بأعمدة الطباعة نفسها."""
    if not _detailed_allowed(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from attendance_report import build_detailed_workbook
        rep = _detailed_report(request)
        data = build_detailed_workbook(rep, load_config().get("school_name", ""))
        import io as _io
        from fastapi.responses import StreamingResponse
        name = "detailed_%s_%s_%s.xlsx" % (rep["mode"], rep["from"], rep["to"])
        return StreamingResponse(
            _io.BytesIO(data),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="%s"' % name})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


def _school_public_url() -> str:
    """
    رابط المدرسة الذي يُرسَل للطاقم — بترتيب الأوثق فالأضعف.

    ملف النفق أولاً: هو ما يعمل فعلاً للمدارس على `darbstu.com`، وهو
    **لكل مرحلة على حدة** فلا تُرسَل المتوسطة رابط الثانوية. ثم النطاق
    المحفوظ في الإعداد، ثم رابط السحابة للتنصيبات القديمة.
    """
    import json as _j
    try:
        from constants import STAGE_ROOT
        p = os.path.join(STAGE_ROOT, ".darb_tunnel.json")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                u = (_j.load(f) or {}).get("public_url", "").strip()
            if u:
                return u.rstrip("/")
    except Exception:
        pass
    try:
        if STATIC_DOMAIN:
            return STATIC_DOMAIN.rstrip("/")
    except Exception:
        pass
    try:
        cfg = load_config()
        u = (cfg.get("cloud_url_internal") or cfg.get("cloud_url") or "").strip()
        return u.rstrip("/")
    except Exception:
        return ""


@router.post("/web/api/users/send-credentials", response_class=JSONResponse)
async def web_users_send_credentials(request: Request):
    """
    يولّد كلمة مرور جديدة ويُرسلها عبر الواتساب — للطاقم كلهم أو لواحد.

    كان هذا في البرنامج المكتبي وحده (تبويب المستخدمين)، فمن يدير مدرسةً
    عن بُعد لا يبلغه.

    ⚠️ **يُبدّل كلمة المرور فعلاً.** من غيّر كلمته لن تعمل القديمة بعدها،
    فالإرسال الجماعي يسأل تأكيداً في الواجهة. و`scope=one` موجود لهذا:
    نسيان معلّمٍ واحد لا يستدعي تبديل كلمات أربعين.
    """
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import random
        from database import (load_teachers, get_all_users,
                              update_user_password)
        from whatsapp_service import send_whatsapp_message

        body = await request.json() if await request.body() else {}
        scope = str(body.get("scope") or "all").strip()
        only = str(body.get("username") or "").strip()

        base = _school_public_url()
        if not base:
            return JSONResponse({"ok": False, "msg":
                "لا يوجد رابط عام للمدرسة بعد — تأكد من عمل الربط، أو "
                "اكتب الرابط في إعدادات المدرسة."})

        existing = {u["username"]: u for u in get_all_users()}
        staff = load_teachers().get("teachers", [])
        if not staff:
            return JSONResponse({"ok": False, "msg": "لا يوجد طاقم في الملف."})

        sent, skipped, reasons = 0, 0, []
        for t in staff:
            name = (t.get("اسم المعلم") or t.get("full_name") or "").strip()
            phone = str(t.get("رقم الجوال") or "").strip()
            civ = str(t.get("رقم الهوية") or "").strip()
            username = civ or phone
            if scope == "one" and username != only:
                continue
            if not username or username not in existing:
                skipped += 1
                if len(reasons) < 8:
                    reasons.append("%s: لا حساب" % (name or username or "—"))
                continue
            if not phone:
                skipped += 1
                if len(reasons) < 8:
                    reasons.append("%s: لا رقم جوال" % (name or username))
                continue
            password = str(random.randint(100000, 999999))
            update_user_password(username, password)
            msg = ("مرحباً أستاذ %s\n\n"
                   "بيانات دخولك للنظام:\n\n"
                   "الرابط: %s/web/login\n"
                   "اسم المستخدم: %s\n"
                   "كلمة المرور: %s\n\n"
                   "مع تحيات إدارة المدرسة" % (name, base, username, password))
            ok_sent, why = send_whatsapp_message(phone, msg)
            if ok_sent:
                sent += 1
            else:
                # كلمة المرور بُدّلت والرسالة لم تصل — يجب أن يُقال
                # صراحةً وإلا بقي صاحبها عاجزاً عن الدخول بلا أن يدري
                skipped += 1
                if len(reasons) < 8:
                    reasons.append("%s: بُدّلت ولم تُرسَل (%s)"
                                   % (name or username, why))
        return JSONResponse({"ok": True, "sent": sent, "skipped": skipped,
                             "reasons": reasons, "url": base})
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/students/update", response_class=JSONResponse)
async def web_student_update(request: Request):
    """تعديل بيانات طالب أو نقله لصف/فصل آخر — الرقم الأكاديمي لا يُمَس."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        sid = str(body.get("student_id") or "").strip()
        if not sid:
            return JSONResponse({"ok": False, "msg": "رقم الطالب مفقود"})
        from database import move_or_update_student
        res = move_or_update_student(
            sid,
            new_class_id=body.get("class_id"),
            name=body.get("name"),
            phone=body.get("phone"),
        )
        if res.get("ok"):
            load_students(force_reload=True)
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/teachers/import", response_class=JSONResponse)
async def web_teachers_import(request: Request):
    """
    استيراد الطاقم من ملف نور عبر الويب — نفس محرّك سطح المكتب.

    كان الاستيراد متاحاً في البرنامج وحده، فمن تُدير النظام من الويب
    تضطر للجلوس إلى جهاز المدرسة لتستورد ملفاً. والمحرّك يدمج ولا
    يستبدل، فرفعُ ملفات نور الأربعة واحداً بعد الآخر يبني الطاقم كاملاً.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    tmp_path = ""
    try:
        import tempfile
        form = await request.form()
        upload = form.get("file")
        if not upload:
            return JSONResponse({"ok": False, "msg": "لم يتم رفع ملف"})
        fn = (getattr(upload, "filename", "") or "").lower()
        suffix = ".xls" if fn.endswith(".xls") else ".xlsx"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix,
                                          prefix="staff_import_")
        tmp.write(await upload.read())
        tmp.close()
        tmp_path = tmp.name

        from database import import_teachers_from_excel
        res = import_teachers_from_excel(tmp_path) or {}
        rows = res.get("teachers") or []

        def _job(t):
            j = str(t.get("الوظيفة", "") or "")
            if "اداري" in j or "إداري" in j:
                return "اداري"
            return "موجه طلابي" if "موجه" in j else "معلم"

        counts = {"معلم": 0, "اداري": 0, "موجه طلابي": 0}
        for t in rows:
            counts[_job(t)] += 1
        return JSONResponse({
            "ok": True,
            "added": res.get("_added", 0),
            "updated": res.get("_updated", 0),
            "in_file": res.get("_file_count", 0),
            "job": res.get("_job", ""),
            "total": len(rows),
            "counts": counts,
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)
    finally:
        if tmp_path:
            try: os.unlink(tmp_path)
            except Exception: pass


@router.post("/web/api/teachers/save", response_class=JSONResponse)
async def web_teachers_save(request: Request):
    """إضافة معلم يدوياً أو تعديل بياناته."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        from database import save_teacher_record
        return JSONResponse(save_teacher_record(
            name=body.get("name", ""),
            phone=body.get("phone", ""),
            subject=body.get("subject", ""),
            national_id=body.get("national_id", ""),
            job=body.get("job", ""),
            original=body.get("original", ""),
        ))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/teachers/delete", response_class=JSONResponse)
async def web_teachers_delete(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        from database import delete_teacher_record
        return JSONResponse(delete_teacher_record(body.get("name", "")))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ── استيراد نور بمعاينة ──────────────────────────────────────────
# الملف المرفوع يُحفظ مؤقتاً ويُعطى رمزاً؛ المعاينة لا تكتب شيئاً، والتطبيق
# يُعيد حساب الخطة من الملف نفسه فلا تتباعد المعاينة عمّا يُنفَّذ فعلاً.
_IMPORT_PENDING = {}


def _clear_pending_imports():
    for _t, _p in list(_IMPORT_PENDING.items()):
        try:
            os.unlink(_p)
        except Exception:
            pass
        _IMPORT_PENDING.pop(_t, None)


@router.post("/web/api/import-students/preview", response_class=JSONResponse)
async def web_import_preview(request: Request):
    """يحلّل ملف نور ويُرجع التغييرات المتوقّعة — دون كتابة أي شيء."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import tempfile, secrets as _secrets
        form = await request.form()
        upload = form.get("file")
        if not upload:
            return JSONResponse({"ok": False, "msg": "لم يتم رفع ملف"})
        fn = getattr(upload, "filename", "") or ""
        suffix = ".xls" if fn.lower().endswith(".xls") else ".xlsx"
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix,
                                          prefix="stu_prev_")
        tmp.write(await upload.read())
        tmp.close()

        from database import plan_students_import
        plan = plan_students_import(tmp.name)

        _clear_pending_imports()
        token = _secrets.token_urlsafe(16)
        _IMPORT_PENDING[token] = tmp.name
        return JSONResponse({"ok": True, "token": token, **plan})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/import-students/apply", response_class=JSONResponse)
async def web_import_apply(request: Request):
    """يطبّق الخطة المعروضة. الأرقام الأكاديمية القائمة تُصان دائماً."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        token = str(body.get("token") or "")
        path = _IMPORT_PENDING.get(token)
        if not path or not os.path.exists(path):
            return JSONResponse({"ok": False,
                                 "msg": "انتهت صلاحية المعاينة — أعد رفع الملف"})
        from database import apply_students_import
        res = apply_students_import(
            path,
            apply_moves=bool(body.get("apply_moves", True)),
            add_new=bool(body.get("add_new", True)),
            remove_missing=bool(body.get("remove_missing", False)),
            generate_numbers=bool(body.get("generate_numbers", True)),
        )
        _IMPORT_PENDING.pop(token, None)
        try:
            os.unlink(path)
        except Exception:
            pass
        load_students(force_reload=True)
        return JSONResponse({"ok": True, **res})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ── تحديث الجوالات من نور: الجوال وحده يتغيّر ─────────────────────────
# كالاستيراد بمعاينة: الملف يُحفظ مؤقتاً برمز، والتطبيق يعيد الحساب منه.
_PHONES_PENDING = {}


@router.post("/web/api/phones-update/preview", response_class=JSONResponse)
async def web_phones_update_preview(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import tempfile, secrets as _secrets
        form = await request.form()
        upload = form.get("file")
        if not upload:
            return JSONResponse({"ok": False, "msg": "لم يتم رفع ملف"})
        fn = getattr(upload, "filename", "") or ""
        tmp = tempfile.NamedTemporaryFile(delete=False, prefix="phones_prev_",
                                          suffix=".xls" if fn.lower().endswith(".xls") else ".xlsx")
        tmp.write(await upload.read())
        tmp.close()
        from database import plan_phone_update
        plan = plan_phone_update(tmp.name)
        for _t, _p in list(_PHONES_PENDING.items()):
            try:
                os.unlink(_p)
            except Exception:
                pass
            _PHONES_PENDING.pop(_t, None)
        token = _secrets.token_urlsafe(16)
        _PHONES_PENDING[token] = tmp.name
        return JSONResponse({"ok": True, "token": token, **plan})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/phones-update/apply", response_class=JSONResponse)
async def web_phones_update_apply(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        path = _PHONES_PENDING.pop(str(body.get("token") or ""), None)
        if not path or not os.path.exists(path):
            return JSONResponse({"ok": False, "msg": "انتهت صلاحية المعاينة — أعد رفع الملف"})
        from database import apply_phone_update
        try:
            res = apply_phone_update(path)
        finally:
            try:
                os.unlink(path)
            except Exception:
                pass
        load_students(force_reload=True)
        return JSONResponse(res)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/classes", response_class=JSONResponse)
async def web_classes(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    store   = load_students()
    # رمز اليوم يُرفق هنا: الروابط المنسوخة من هذا التبويب تُرسَل للمعلمين
    # وتُفتح من خارج المدرسة، وبلا رمز تُرفض جميعاً.
    classes = [{"id": c["id"], "name": c["name"],
                "count": len(c["students"]),
                "k": _sec.class_link_token(str(c["id"]))} for c in store["list"]]
    return JSONResponse({"ok": True, "classes": classes})

@router.get("/web/api/class-students/{class_id}", response_class=JSONResponse)
async def web_class_students(class_id: str, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    
    from database import get_exempted_students
    exempted_ids = {str(e["student_id"]) for e in get_exempted_students()}
    
    store = load_students()
    cls   = next((c for c in store["list"] if c["id"] == class_id), None)
    if not cls: return JSONResponse({"ok": False, "msg": "فصل غير موجود"})
    
    filtered_students = [s for s in cls["students"] if str(s["id"]) not in exempted_ids]
    return JSONResponse({"ok": True, "students": filtered_students, "name": cls["name"]})



@router.post("/web/api/add-absence", response_class=JSONResponse)
async def web_add_absence(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        students = data["students"]
        insert_absences(
            data["date"], data["class_id"], data["class_name"],
            students, None, user["sub"], int(data.get("period", 0)))
        return JSONResponse({"ok": True, "count": len(students)})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/add-tardiness", response_class=JSONResponse)
async def web_add_tardiness(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        insert_tardiness(
            data["date"], data.get("class_id",""), data.get("class_name",""),
            data["student_id"], data["student_name"],
            user["sub"], int(data.get("period", 1)), int(data.get("minutes_late", 5)))
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/stats-monthly", response_class=JSONResponse)
async def web_stats_monthly(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
    cur.execute("""SELECT substr(date,1,7) as month,
                          COUNT(DISTINCT date) as school_days,
                          COUNT(*) as total_abs,
                          COUNT(DISTINCT student_id) as unique_students
                   FROM absences 
                   WHERE student_id NOT IN (SELECT student_id FROM exempted_students)
                   GROUP BY month ORDER BY month DESC LIMIT 6""")
    rows = [dict(r) for r in cur.fetchall()]; con.close()
    return JSONResponse({"ok": True, "rows": rows})

@router.get("/web/api/alerts-students", response_class=JSONResponse)
async def web_alerts_students(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        cfg = load_config()
        threshold = cfg.get("alert_absence_threshold", 5)
        import datetime as _dt
        month = _dt.datetime.now().strftime("%Y-%m")
        rows  = get_students_exceeding_threshold(threshold, month)
        return JSONResponse({"ok": True, "rows": rows, "threshold": threshold})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/student-analysis/{student_id}", response_class=JSONResponse)
async def web_student_analysis(student_id: str, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = get_student_full_analysis(student_id)
        data.pop("monthly", None); data.pop("dow_count", None)
        return JSONResponse({"ok": True, "data": data})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/top-absent", response_class=JSONResponse)
async def web_top_absent(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    import datetime as _dt
    month = _dt.datetime.now().strftime("%Y-%m")
    rows  = get_top_absent_students(month=month, limit=20)
    return JSONResponse({"ok": True, "rows": rows})

@router.get("/web/api/permissions", response_class=JSONResponse)
async def web_permissions(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    rows = query_permissions(date_filter=date or now_riyadh_date())
    return JSONResponse({"ok": True, "rows": rows})

@router.get("/web/api/me", response_class=JSONResponse)
async def web_me(request: Request):
    try:
        user = _get_current_user(request)
        if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
        cfg    = load_config()
        gender = cfg.get("school_gender", "boys")
        school = cfg.get("school_name", "المدرسة")
        user_info = get_user_info(user["sub"])
        full_name = user_info.get("full_name") if user_info and user_info.get("full_name") else user["sub"]
        
        return JSONResponse({
            "ok":      True,
            "username": user["sub"],
            "name":     full_name,
            "role":     user["role"],
            "school":   school,
            "gender":   gender,
            "is_girls": gender == "girls",
        })
    except Exception as e:
        print(f"[API-ME-ERROR] {e}")
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/teachers", response_class=JSONResponse)
async def web_get_teachers(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        # نعيد بيانات المعلمين من ملف teachers.json وليس فقط المستخدمين
        data = load_teachers()
        rows = data.get("teachers", []) or []
        # ⚠️ مفاتيح لاتينية مرافقة — وليست ترفاً.
        # وسيط التأنيث يُعيد كتابة نصّ الصفحة في مدارس البنات، وهو يشمل
        # الجافاسكربت المضمَّن عمداً (تقارن الشيفرةُ نصوصاً معروضة). فكان
        # `t['اسم المعلم']` يصير `t['اسم المعلمة']` — مفتاحاً لا وجود له
        # في البيانات، فتظهر قائمة المعلمات **بلا أسماء** في كل مدرسة
        # بنات. المفتاح اللاتيني لا يطاله التأنيث أبداً.
        out = []
        for t in rows:
            if not isinstance(t, dict):
                continue
            r = dict(t)
            r["name"] = str(t.get("اسم المعلم") or t.get("full_name") or "").strip()
            r["phone"] = str(t.get("رقم الجوال") or t.get("phone") or "").strip()
            r["subject"] = str(t.get("التخصص") or "").strip()
            r["nid"] = str(t.get("رقم الهوية") or "").strip()
            r["job"] = str(t.get("الوظيفة") or "").strip()
            # ⚠️ رمز لاتيني للوظيفة — التصنيف والتصفية يعتمدان عليه.
            # مقارنة الشيفرة بنصّ عربي («اداري») يُعيد التأنيث كتابتَها
            # في مدارس البنات فلا تُطابق البيانات، فيصير الطاقم كله
            # «معلمين» وتتعطّل أزرار التصفية. الرمز اللاتيني لا يُمَسّ.
            _j = r["job"]
            r["job_code"] = ("staff" if ("اداري" in _j or "إداري" in _j)
                             else "counselor" if "موجه" in _j else "teacher")
            out.append(r)
        return JSONResponse({"ok": True, "teachers": out})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/sync/users", response_class=JSONResponse)
async def web_sync_users(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        users = get_all_users()
        # تحويل كائنات sqlite3.Row إلى dict لضمان إمكانية تحويلها لـ JSON
        users_list = [dict(u) if not isinstance(u, dict) else u for u in users]
        return JSONResponse({"ok": True, "users": users_list})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/create-academic-inquiry", response_class=JSONResponse)
async def web_create_academic_inquiry(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        inq_id = create_academic_inquiry(data)
        return JSONResponse({"ok": True, "id": inq_id})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# ─── New Sync Endpoints (Batch 1: Counselor & Deletions) ───────

@router.delete("/web/api/absences/{rec_id}", response_class=JSONResponse)
async def api_delete_absence(rec_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        delete_absence(rec_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/tardiness/{rec_id}", response_class=JSONResponse)
async def api_delete_tardiness(rec_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        delete_tardiness(rec_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/excuses/{rec_id}", response_class=JSONResponse)
async def api_delete_excuse(rec_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        delete_excuse(rec_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/circulars/{circ_id}", response_class=JSONResponse)
async def api_delete_circular_sync(circ_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False, "msg": "Admin only"}, status_code=401)
    try:
        delete_circular(circ_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/permissions/{perm_id}", response_class=JSONResponse)
async def api_delete_permission_sync(perm_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        delete_permission(perm_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# --- Counselor API ---

@router.post("/web/api/counselor/session/create", response_class=JSONResponse)
async def api_create_session(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        sid = insert_counselor_session(data)
        return JSONResponse({"ok": True, "id": sid})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/counselor/sessions", response_class=JSONResponse)
async def api_get_sessions(request: Request, student_id: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = get_counselor_sessions(student_id)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/counselor/session/{sess_id}", response_class=JSONResponse)
async def api_delete_session(sess_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        delete_counselor_session(sess_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/counselor/alert/create", response_class=JSONResponse)
async def api_create_counselor_alert(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        aid = insert_counselor_alert(data)
        return JSONResponse({"ok": True, "id": aid})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/counselor/alerts", response_class=JSONResponse)
async def api_get_counselor_alerts(request: Request, student_id: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = get_counselor_alerts(student_id)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/counselor/contract/create", response_class=JSONResponse)
async def api_create_contract(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        cid = insert_behavioral_contract(data)
        return JSONResponse({"ok": True, "id": cid})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/counselor/contracts", response_class=JSONResponse)
async def api_get_contracts(request: Request, student_id: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = get_behavioral_contracts(student_id)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# --- Exempted Students API ---

@router.get("/web/api/exempted-students", response_class=JSONResponse)
async def api_get_exempted_students(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = get_exempted_students()
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/exempted-students/add", response_class=JSONResponse)
async def api_add_exempted_student(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        data = await req.json()
        # التوقيع (student_id, student_name, class_name, reason, added_by) —
        # بالأسماء لا بالترتيب حتى لا يعود class_id ليحتل مكان class_name.
        add_exempted_student(
            data["student_id"], data["student_name"],
            data.get("class_name", ""),
            reason=data.get("reason", ""),
            added_by=user.get("username") or user.get("sub") or ""
        )
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# --- مراحل المدرسة (كيان بمرحلتين على جهاز واحد) ---

@router.get("/web/api/stages", response_class=JSONResponse)
async def api_get_stages(request: Request):
    """
    وصف مراحل هذا الجهاز والمرحلة التي تخدمها هذه اللوحة.

    مدرسة بمرحلة واحدة ترجع stages فارغة — فتُخفي الواجهة القسم كلّه
    ولا يرى مديرها شيئاً عن ميزة لا تخصّه.
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    try:
        import json as _j
        from constants import BASE_DIR as _BD, STAGE_ID as _SID
        rows = []
        try:
            import stage_manager
            items = stage_manager.load_stages()
        except Exception:
            items = []
        for s in items:
            d = os.path.join(_BD, "stages", s["id"])
            url = ""
            try:
                with open(os.path.join(d, ".darb_tunnel.json"), encoding="utf-8") as f:
                    url = _j.load(f).get("public_url", "")
            except Exception:
                pass
            rows.append({
                "id": s["id"], "name": s["name"],
                "school_name": s.get("school_name", ""),
                "port": s.get("port", 0), "url": url,
                "current": (s["id"] == _SID),
                "ready": os.path.isfile(os.path.join(d, "absences.db")),
            })
        return JSONResponse({"ok": True, "current": _SID, "stages": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/exempted-students/{student_id}", response_class=JSONResponse)
async def api_remove_exempted_student(student_id: str, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "Unauthorized"}, status_code=401)
    try:
        remove_exempted_student(student_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/counselor/contract/{cid}", response_class=JSONResponse)
async def api_delete_contract(cid: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        delete_behavioral_contract(cid)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/academic-inquiries", response_class=JSONResponse)
async def web_get_academic_inquiries(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        is_teacher = user["role"] == "teacher"
        rows = get_academic_inquiries(teacher_username=user["sub"] if is_teacher else None)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/reply-academic-inquiry", response_class=JSONResponse)
async def web_reply_academic_inquiry(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "teacher": 
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        inq_id = int(data.get("id", 0))
        if inq_id <= 0: return JSONResponse({"ok": False, "msg": "معرف الخطاب غير صالح"})
        reply_academic_inquiry(inq_id, data)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/referrals/create", response_class=JSONResponse)
async def web_referral_create(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        ref_id = create_student_referral(data)
        return JSONResponse({"ok": True, "id": ref_id})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/referrals/teacher", response_class=JSONResponse)
async def web_referral_teacher(request: Request, username: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        rows = get_referrals_for_teacher(username)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/referrals/all", response_class=JSONResponse)
async def web_referral_all(request: Request, status: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        rows = get_all_referrals(status_filter=status)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/referrals/detail/{ref_id}", response_class=JSONResponse)
async def web_referral_detail(ref_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        row = get_referral_by_id(ref_id)
        return JSONResponse({"ok": True, "row": row})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/referrals/update-deputy", response_class=JSONResponse)
async def web_referral_update_deputy(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        ref_id = int(data.get("id", 0))
        update_referral_deputy(ref_id, data)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/referrals/update-counselor", response_class=JSONResponse)
async def web_referral_update_counselor_api(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "counselor"):
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        ref_id = int(data.get("id", 0))
        update_referral_counselor(ref_id, data)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/referrals/close", response_class=JSONResponse)
async def web_referral_close(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        close_referral(int(data.get("id", 0)))
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# ─── التعاميم الرسمية (Circulars) ───────────────────────────

@router.post("/web/api/circulars/create", response_class=JSONResponse)
async def web_create_circular(
    request: Request,
    title: str = Form(...),
    content: str = Form(""),
    target_role: str = Form("all"),
    file: UploadFile = File(None)
):
    user = _get_current_user(request)
    if not user or user["role"] != "admin":
        return JSONResponse({"error": "غير مصرح للمدير فقط"}, status_code=401)
    
    try:
        attachment_path = ""
        if file:
            circ_dir = os.path.join(DATA_DIR, "attachments", "circulars")
            os.makedirs(circ_dir, exist_ok=True)
            # توليد اسم فريد للملف
            fext = os.path.splitext(file.filename)[1]
            fname = f"{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}_{hash(file.filename) % 10000}{fext}"
            fpath = os.path.join(circ_dir, fname)
            with open(fpath, "wb") as f:
                f.write(await file.read())
            attachment_path = os.path.join("attachments", "circulars", fname)
        
        data = {
            "title": title,
            "content": content,
            "target_role": target_role,
            "attachment_path": attachment_path,
            "created_by": user["sub"],
            "date": now_riyadh_date()
        }
        cid = create_circular(data)
        
        # إرسال تنبيهات واتساب اختيارية
        cfg = load_config()
        if cfg.get("whatsapp_circular_alerts", True):
            threading.Thread(target=lambda: _send_circular_wa_alerts(data), daemon=True).start()
            
        return JSONResponse({"ok": True, "id": cid})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

def _send_circular_wa_alerts(circ_data):
    """إرسال تنبيهات واتساب للمعلمين عند صدور تعميم."""
    try:
        from database import get_all_users
        users = get_all_users()
        target = circ_data.get("target_role", "all")
        msg = f"🔔 *تعميم جديد من إدارة المدرسة*\n\n*العنوان:* {circ_data['title']}\n\nيرجى فتح التطبيق للاطلاع على التفاصيل."
        
        for u in users:
            if not u.get("active"): continue
            if target != "all" and u["role"] != target: continue
            if u["role"] == "admin": continue # لا نرسل للمرسل
            
            phone = u.get("phone")
            if phone:
                send_whatsapp_message(phone, msg)
    except Exception as e:
        print("[Circular-WA-Error]", e)


# ─── User Management Sync API ─────────────────────────────

@router.post("/web/api/users/create", response_class=JSONResponse)
async def api_create_user(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False, "msg": "Admin only"}, status_code=401)
    try:
        data = await req.json()
        ok, msg = create_user(data["username"], data["password"], data["role"], data.get("full_name",""))
        return JSONResponse({"ok": ok, "msg": msg})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/users/update-password", response_class=JSONResponse)
async def api_update_password(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        update_user_password(data["username"], data["password"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/users/toggle-active", response_class=JSONResponse)
async def api_toggle_active(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        toggle_user_active(data["user_id"], data["active"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/users/{user_id}", response_class=JSONResponse)
async def api_delete_user(user_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False}, status_code=401)
    try:
        delete_user(user_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/users/phone", response_class=JSONResponse)
async def api_user_phone(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        save_user_phone(data["username"], data["phone"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/users/allowed-tabs", response_class=JSONResponse)
async def api_user_allowed_tabs(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        save_user_allowed_tabs(data["username"], data["tabs"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/users/deputy-phones", response_class=JSONResponse)
async def api_deputy_phones(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_deputy_phones
        phones = get_deputy_phones()
        return JSONResponse({"ok": True, "phones": phones})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# --- Schedule & Logs API ---

@router.post("/web/api/schedule/save", response_class=JSONResponse)
async def api_save_schedule(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        save_schedule(data["day_of_week"], data["schedule"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/monitor", response_class=JSONResponse)
async def api_monitor(request: Request, date: str = ""):
    """لقطة شاملة لحالة النظام — تُغذّي لوحة المراقبة."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    if not monitor_allowed(user.get("role")):
        return JSONResponse({"ok": False, "msg": "غير مصرح — بيانات المدرسة الشاملة"}, status_code=403)
    try:
        from monitor_service import build_snapshot
        snap = build_snapshot(date or "")
        # الأقسام الإدارية للمدير والوكيل فقط
        if user.get("role") not in ("admin", "deputy"):
            for k in ("system", "data", "tasks", "whatsapp"):
                snap.pop(k, None)
            snap["alerts"] = [a for a in snap.get("alerts", [])
                              if a.get("level") == "info"]
        return JSONResponse(snap)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/schedule", response_class=JSONResponse)
async def api_get_schedule(request: Request, day_of_week: int = -1):
    """
    الجدول المدرسي — يخدم مستدعيَين بعقدين مختلفين.

    كان المسار مُعرَّفاً مرتين في هذا الملف: نسخة تُلزم `day_of_week`
    وتُرجع `rows` (يستدعيها alerts_service عبر عميل السحابة)، ونسخة بلا
    معامل تُرجع `items` (تستدعيها اللوحة). FastAPI يُثبّت أول تعريف،
    فكانت اللوحة تُرسل طلباً بلا معامل فيردّ ٤٢٢ وتعرض «لا يوجد جدول»
    مهما كان الجدول مُدخَلاً. النسخة الثانية كانت شيفرةً ميتة.

    الآن المعامل اختياري ويُرجع المفتاحين معاً.
    """
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        if day_of_week >= 0:
            cur.execute("SELECT class_id, period, teacher_name FROM schedule "
                        "WHERE day_of_week = ?", (day_of_week,))
        else:
            cur.execute("SELECT * FROM schedule ORDER BY day_of_week, period")
        rows = [dict(r) for r in cur.fetchall()]; con.close()

        # اللوحة تعرض اسم الفصل، والفصول في students.json لا في قاعدة البيانات
        if day_of_week < 0:
            cls_map = {c["id"]: c["name"] for c in load_students()["list"]}
            for r in rows:
                r["class_name"] = cls_map.get(r.get("class_id", ""),
                                              r.get("class_id", ""))
        return JSONResponse({"ok": True, "rows": rows, "items": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e),
                             "rows": [], "items": []}, status_code=500)

# ─── Points & Leaderboard API ────────────────────────────────

@router.get("/web/api/leaderboard", response_class=JSONResponse)
async def api_get_leaderboard(request: Request, limit: int = 20):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_points_leaderboard
        rows = get_points_leaderboard(limit)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/points/add", response_class=JSONResponse)
async def api_add_points(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy", "teacher", "supervisor", "staff", "lab", "guard", "counselor", "activity_leader"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        from database import add_student_points
        author_id = user.get("username") or user.get("sub") or "admin"
        author_name = user.get("full_name")
        
        if not author_name:
            # محاولة جلب الاسم من قاعدة البيانات لضمان الظهور في السجلات
            try:
                from database import get_db
                con = get_db(); cur = con.cursor()
                cur.execute("SELECT full_name FROM users WHERE username = ?", (author_id,))
                row = cur.fetchone()
                if row and row[0]: author_name = row[0]
                con.close()
            except: pass
        
        if not author_name: author_name = author_id

        add_student_points(
            data["student_id"], data["points"], data.get("reason",""),
            author_id=author_id, author_name=author_name
        )
        
        # تحقق من منح شهادة تميز آلياً
        from alerts_service import check_and_award_certificate
        awarded, level = check_and_award_certificate(data["student_id"], data.get("student_name", "الطالب"))
        
        return JSONResponse({"ok": True, "awarded": awarded, "level": level})
    except ValueError as ve:
        return JSONResponse({"ok": False, "msg": str(ve)}, status_code=400)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/points-summary", response_class=JSONResponse)
async def api_points_summary(request: Request, date: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_points_awarded_on_date
        total = get_points_awarded_on_date(date)
        return JSONResponse({"ok": True, "total": total})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/student-analysis/{student_id}", response_class=JSONResponse)
async def api_student_analysis(student_id: str, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_student_analytics_data
        data = get_student_analytics_data(student_id)
        # دمج الاسم والفصل من الـ STORE إذا لم يكن موجوداً (لضمان الدقة)
        from database import load_students
        store = load_students()
        for cls in store.get("list", []):
            for s in cls.get("students", []):
                if s["id"] == student_id:
                    data["name"] = s["name"]
                    data["class_name"] = cls["name"]
                    break
        return JSONResponse({"ok": True, "data": data})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/teacher-balance", response_class=JSONResponse)
async def api_teacher_balance(request: Request, username: str, month: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_teachers_points_usage
        rows = get_teachers_points_usage(month)
        teacher_data = next((r for r in rows if r["username"] == username), None)
        if teacher_data:
            consumed = teacher_data.get("consumed", teacher_data.get("used", 0))
            total_limit = teacher_data.get("total_limit", teacher_data.get("limit", 100))
            extra = teacher_data.get("extra", 0)
            remaining = teacher_data.get("remaining", max(0, total_limit - consumed))
            return JSONResponse({
                "ok": True,
                "balance": consumed,
                "limit": total_limit,
                "remaining": remaining,
                "extra": extra
            })
        
        from config_manager import load_config
        cfg = load_config()
        limit = cfg.get("monthly_points_limit", 100)
        return JSONResponse({"ok": True, "balance": 0, "limit": limit, "remaining": limit, "extra": 0})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/admin/points-logs", response_class=JSONResponse)
async def api_admin_points_logs(request: Request, limit: int = 500):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "صلاحيات غير كافية"}, status_code=403)
    try:
        from database import get_admin_points_logs
        rows = get_admin_points_logs(limit)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/admin/teachers-usage", response_class=JSONResponse)
async def api_admin_teachers_usage(request: Request, month: str = None):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "صلاحيات غير كافية"}, status_code=403)
    try:
        if not month: month = datetime.date.today().isoformat()[:7]
        from database import get_teachers_points_usage
        rows = get_teachers_points_usage(month)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/admin/points-settings", response_class=JSONResponse)
async def api_admin_points_settings(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "صلاحيات غير كافية"}, status_code=403)
    try:
        data = await request.json()
        new_limit = int(data.get("limit", 100))
        from config_manager import load_config, save_config
        cfg = load_config()
        cfg["monthly_points_limit"] = new_limit
        save_config(cfg)
        return JSONResponse({"ok": True, "msg": "تم تحديث الإعدادات"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/admin/points-delete/{record_id}", response_class=JSONResponse)
async def api_admin_points_delete(record_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "صلاحيات غير كافية"}, status_code=403)
    try:
        from database import delete_points_record
        delete_points_record(record_id)
        return JSONResponse({"ok": True, "msg": "تم حذف السجل بنجاح"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/admin/points-adjust", response_class=JSONResponse)
async def api_admin_points_adjust(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "صلاحيات غير كافية"}, status_code=403)
    try:
        data = await request.json()
        target_username = data.get("username")
        points = int(data.get("points", 0))
        reason = data.get("reason", "")
        month = data.get("month") or datetime.date.today().isoformat()[:7]
        
        if not target_username or points <= 0:
            return JSONResponse({"ok": False, "msg": "بيانات غير مكتملة"})
        
        from database import add_teacher_points_adjustment
        add_teacher_points_adjustment(target_username, points, reason, month)
        return JSONResponse({"ok": True, "msg": "تمت زيادة الرصيد بنجاح"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)



@router.post("/web/api/messages-log/create", response_class=JSONResponse)
async def api_create_msg_log(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = await req.json()
        log_message_status(
            data["date"], data["student_id"], data["student_name"],
            data["class_id"], data["class_name"], data["phone"],
            data["status"], data["template_used"], data.get("message_type", "absence"),
            detail=data.get("detail", "")
        )
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/messages-report", response_class=JSONResponse)
async def api_messages_report(request: Request, date_from: str = None,
                              date_to: str = None, message_type: str = "",
                              class_id: str = "", status: str = ""):
    """تقرير الرسائل المُرسَلة (غياب/تأخر) خلال مدة مع ملخّص."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from alerts_service import query_messages_report
        return JSONResponse(query_messages_report(
            date_from=date_from, date_to=date_to,
            message_type=message_type, class_id=class_id, status=status))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/admin/reset-admin", response_class=JSONResponse)
async def api_admin_reset(request: Request):
    """
    إعادة تعيين كلمة مدير المدرسة بتذكرة موقَّعة من المزوّد.

    **النقطة الوحيدة في النظام التي لا تتطلّب تسجيل دخول** — ولا يمكن أن
    تتطلّبه: هي موجودة أصلاً لأن الدخول نفسه هو المعطَّل. فحارسها توقيع
    Ed25519 بمفتاح المزوّد، وهو أقوى من أي جلسة.

    تصل عبر نفق SSH من خادم المزوّد. والرفض يخرج برسالة واحدة مبهمة
    مهما كان السبب، فلا تُستعمل النقطة للاستكشاف.
    """
    try:
        import security as _sec
        from database import update_user_password
        d = await request.json()
        ticket = d.get("ticket")
        sig = d.get("signature")

        good, info = _sec.verify_admin_reset_ticket(ticket, sig)
        if not good:
            print(f"[RESET-ADMIN] ⛔ رُفضت تذكرة: {info}")
            return JSONResponse({"ok": False, "msg": "تذكرة غير مقبولة"},
                                status_code=403)

        username = str(ticket.get("username") or "admin").strip() or "admin"
        new_hash = str(ticket.get("password_hash") or "")
        # التجزئة تُحسب عند المزوّد فلا تعبر كلمةُ المرور الشبكةَ أصلاً
        if not new_hash.startswith("pbkdf2$"):
            return JSONResponse({"ok": False, "msg": "تذكرة غير مقبولة"},
                                status_code=403)

        from database import get_db
        con = get_db()
        try:
            cur = con.cursor()
            cur.execute("UPDATE users SET password=?, active=1 "
                        "WHERE username=?", (new_hash, username))
            changed = cur.rowcount
            con.commit()
        finally:
            con.close()
        if not changed:
            return JSONResponse({"ok": False, "msg": "تذكرة غير مقبولة"},
                                status_code=403)

        _sec.remember_reset_nonce(info)      # لا تُقبل التذكرة مرّتين
        print(f"[RESET-ADMIN] ✅ أُعيد تعيين كلمة «{username}» بتذكرة موقَّعة")
        return JSONResponse({"ok": True, "username": username})
    except Exception as e:
        print(f"[RESET-ADMIN] خطأ: {e}")
        return JSONResponse({"ok": False, "msg": "تذكرة غير مقبولة"},
                            status_code=403)


@router.get("/web/api/messages-report/bad-numbers", response_class=JSONResponse)
async def api_bad_numbers(request: Request, days: int = 30):
    """أرقام أولياء الأمور التي تفشل الرسائل إليها — مجمَّعة بلا تكرار."""
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from alerts_service import query_bad_numbers
        return JSONResponse(query_bad_numbers(max(1, min(365, int(days or 30)))))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/messages-log", response_class=JSONResponse)
async def api_get_msg_log(request: Request, date: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        rows = query_today_messages(date)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/student-absence-count", response_class=JSONResponse)
async def api_student_abs_count(request: Request, student_id: str, month: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        data = get_student_absence_count(student_id, month)
        return JSONResponse({"ok": True, "data": data})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# ─── خدمة المرفقات (Static) ──────────────────────────────────
@router.get("/web/api/circulars/attachment/{filename}")
async def get_circular_attachment(filename: str):
    # basename فقط — يمنع الخروج من مجلد المرفقات عبر ../ أو %2f
    fpath = os.path.join(DATA_DIR, "attachments", "circulars",
                         os.path.basename(filename))
    if not os.path.exists(fpath):
        return Response(status_code=404)
    
    import mimetypes
    mtype, _ = mimetypes.guess_type(fpath)
    with open(fpath, "rb") as f:
        return Response(content=f.read(), media_type=mtype or "application/octet-stream")

# ═══════════════════════════════════════════════════════════════
# HTML صفحات الويب
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# HTML صفحات الويب — واجهة محسّنة بجميع التبويبات
# ═══════════════════════════════════════════════════════════════

def _get_dashboard_js() -> str:
    """JavaScript مدمج — لا يزال مستخدماً لـ /web/dashboard.js."""
    return "// legacy stub"


def _web_login_html() -> str:
    cfg    = load_config()
    school = cfg.get("school_name", "DarbStu")
    return (
        '<!DOCTYPE html><html lang="ar" dir="rtl"><head>'
        '<meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>دخول — ' + school + '</title>'
        '<style>'
        'body{font-family:Tahoma,Arial,sans-serif;direction:rtl;background:linear-gradient(135deg,#1565C0,#0D47A1);'
        'min-height:100vh;display:flex;align-items:center;justify-content:center;margin:0}'
        '.card{background:#fff;border-radius:16px;padding:40px 36px;width:100%;max-width:400px;box-shadow:0 20px 60px rgba(0,0,0,.25)}'
        'h1{color:#1565C0;font-size:24px;text-align:center;margin:0 0 4px}'
        'p{color:#64748B;font-size:13px;text-align:center;margin:0 0 28px}'
        'label{display:block;color:#374151;font-size:13px;font-weight:700;margin-bottom:6px}'
        'input{width:100%;padding:11px 12px;border:2px solid #E0E7FF;border-radius:8px;'
        'font-size:15px;direction:rtl;outline:none;margin-bottom:16px;box-sizing:border-box}'
        'input:focus{border-color:#1565C0;box-shadow:0 0 0 3px rgba(21,101,192,.15)}'
        '.btn{width:100%;padding:13px;background:#1565C0;color:#fff;border:none;border-radius:8px;'
        'font-size:16px;font-weight:700;cursor:pointer;font-family:Tahoma,Arial}'
        '.btn:hover{background:#0D47A1}'
        '.err{background:#FEE2E2;color:#C62828;padding:10px;border-radius:6px;'
        'text-align:center;font-size:13px;margin-top:12px;display:none}'
        '</style></head><body>'
        '<div class="card">'
        '<h1>🏫 ' + school + '</h1>'
        '<p>DarbStu — نظام إدارة الغياب والتأخر</p>'
        '<label>اسم المستخدم</label>'
        '<input id="u" type="text" autofocus placeholder="username">'
        '<label>كلمة المرور</label>'
        '<input id="p" type="password" placeholder="••••••••">'
        '<button class="btn" onclick="login()">تسجيل الدخول</button>'
        '<div class="err" id="err"></div>'
        '</div>'
        '<script>'
        'document.getElementById("u").onkeydown=function(e){if(e.key==="Enter")document.getElementById("p").focus();};'
        'document.getElementById("p").onkeydown=function(e){if(e.key==="Enter")login();};'
        'async function login(){'
        'var u=document.getElementById("u").value.trim();'
        'var p=document.getElementById("p").value;'
        'if(!u||!p){showErr("ادخل الاسم وكلمة المرور");return;}'
        'var r=await fetch("/web/api/login",{method:"POST",headers:{"Content-Type":"application/json"},'
        'body:JSON.stringify({username:u,password:p})});'
        'var d=await r.json();'
        'if(d.ok)window.location.href="/web/dashboard";'
        'else showErr(d.msg||"خطأ في تسجيل الدخول");}'
        'function showErr(m){var e=document.getElementById("err");e.textContent=m;e.style.display="block";}'
        '</script>'
        '</body></html>'
    )


def _build_tabs_content() -> str:
    """stub — لم يعد مستخدماً، الواجهة الجديدة تُولَّد بالكامل في _web_dashboard_html."""
    return ""


def _web_dashboard_html(username: str, role: str, allowed_tabs) -> str:
    """يُنشئ صفحة الـ dashboard الكاملة بجميع التبويبات."""
    cfg    = load_config()
    school         = cfg.get("school_name", "DarbStu")
    principal_name = cfg.get("principal_name", "")
    gender         = cfg.get("school_gender", "boys")

    # جلب التنبيهات الذكية
    from database import get_unread_referrals_count, get_unread_circulars_count
    unread_referrals = 0
    if role in ("admin", "deputy", "supervisor", "counselor"):
        unread_referrals = get_unread_referrals_count()
    unread_circs = get_unread_circulars_count(username, role)

    # ── قائمة التبويبات مع مجموعاتها ──────────────────────────
    SIDEBAR_GROUPS = [
        ("الرئيسية", [
            ("لوحة المراقبة",      "dashboard",            "fas fa-chart-line"),
            ("المراقبة الحية",      "live_monitor",         "fas fa-satellite-dish"),
            ("مناداة أولياء الأمور", "parent_calls_board",  "fas fa-bell"),
            ("الحضور الموحّد",      "link:/web/attendance", "fas fa-layer-group"),
            ("روابط الفصول",        "links",                "fas fa-link"),
            ("جدولة الروابط",       "link:/web/schedule",   "fas fa-calendar-alt"),
        ]),
        ("التسجيل اليومي", [
            ("تسجيل الغياب",        "reg_absence",          "fas fa-user-check"),
            ("تسجيل التأخر",        "reg_tardiness",        "fas fa-stopwatch"),
            ("طلب استئذان",         "new_permission",       "fas fa-bell"),
            ("جهاز البصمة",         "link:/web/biometric",  "fas fa-fingerprint"),
        ]),
        ("المتابعة الانضباطية", [
            ("سجل الغياب",              "absences",             "fas fa-history"),
            ("سجل التأخر",              "tardiness",            "fas fa-clock"),
            ("الأعذار",                 "excuses",              "fas fa-file-medical"),
            ("الاستئذان",               "permissions",          "fas fa-door-open"),
            ("إدارة الغياب",            "absence_mgmt",         "fas fa-users-cog"),
            ("الموجّه الطلابي",         "counselor",            "fas fa-brain"),
            ("استلام تحويلات",          "referral_deputy",      "fas fa-inbox"),
            ("زيارات أولياء الأمور",   "parent_visits",        "fas fa-users"),
            ("هروب واستئذان",           "partial_absence",      "fas fa-door-open"),
        ]),
        ("التقارير والإحصائيات", [
            ("التقارير / الطباعة",  "reports_print",        "fas fa-print"),
            ("تقرير الفصل",         "term_report",          "fas fa-file-alt"),
            ("تقرير الإدارة",       "admin_report",         "fas fa-user-tie"),
            ("تحليل طالب",          "student_analysis",     "fas fa-search"),
            ("أكثر الطلاب غياباً", "top_absent",           "fas fa-award"),
            ("تقرير الرسائل",       "messages_report",      "fas fa-comment-dots"),
            ("الإشعارات الذكية",    "alerts",               "fas fa-exclamation-triangle"),
            ("تقارير المعلمين",     "teacher_reports_admin","fas fa-file-pdf"),
            ("تقارير المدرسة",      "school_reports",       "fas fa-folder-open"),
        ]),
        ("الرسائل والتواصل", [
            ("إرسال رسائل الغياب",  "send_absence",         "fas fa-envelope-open-text"),
            ("إرسال رسائل التأخر",  "send_tardiness",       "fas fa-paper-plane"),
            ("روابط بوابة أولياء الأمور", "portal_links",  "fas fa-user-shield"),
            ("تأكيد أرقام أولياء الأمور", "contact_confirm", "fas fa-address-book"),
            ("التعاميم والنشرات",   "circulars",            "fas fa-scroll"),
            ("قصص المدرسة",         "school_stories",       "fas fa-camera-retro"),
            ("تعزيز الحضور الأسبوعي", "weekly_reward",      "fas fa-medal"),
            ("لوحة الصدارة (النقاط)", "leaderboard",        "fas fa-trophy"),
            ("إدارة النقاط (إداري)",  "points_control",     "fas fa-tasks"),
        ]),
        ("إدارة البيانات", [
            ("إدارة الطلاب",        "student_mgmt",         "fas fa-graduation-cap"),
            ("إدارة المعلمين",      "teachers_mgmt",        "fas fa-chalkboard-teacher"),
            ("إدارة الإداريين",     "admins_mgmt",          "fas fa-user-tie"),
            ("إضافة طالب",          "add_student",          "fas fa-user-plus"),
            ("إدارة الفصول",        "class_naming",         "fas fa-school"),
            ("إدارة الجوالات",      "phones",               "fas fa-mobile-alt"),
            ("الطلاب المستثنون",    "exempted_students",    "fas fa-user-slash"),
            ("نشر النتائج",         "results",              "fas fa-medal"),
            ("تصدير نور",           "noor_export",          "fas fa-cloud-upload-alt"),
            ("ترحيل مدرستي",        "madrasati_sync",       "fas fa-graduation-cap"),
        ]),
        ("أدوات المعلم", [
            ("دفتر المتابعة",       "teacher_gradebook",    "fas fa-table"),
            ("حساب مدرستي",         "madrasati_my_account", "fas fa-key"),
            ("تحويل طالب",          "referral_teacher",     "fas fa-clipboard-list"),
            ("نماذج المعلم",        "teacher_forms",        "fas fa-file-contract"),
            ("تحليل النتائج",       "grade_analysis",       "fas fa-chart-bar"),
        ]),
        ("النقل المدرسي", [
            ("إدارة الباصات",       "buses",                "fas fa-bus"),
        ]),
        ("الإعدادات والنظام", [
            ("إعدادات المدرسة",     "school_settings",      "fas fa-university"),
            ("المستخدمون",          "users",                "fas fa-user-shield"),
            ("إنهاء الفصل / السنة", "end_period",           "fas fa-calendar-check"),
            ("النسخ الاحتياطية",    "backup",               "fas fa-hdd"),
            ("ملاحظات سريعة",       "quick_notes",          "fas fa-sticky-note"),
        ]),
    ]

    # ── بناء شريط التنقل الجانبي ──────────────────────────────
    sidebar_html = ""
    for grp_title, grp_items in SIDEBAR_GROUPS:
        visible = [(n, k, i) for n, k, i in grp_items
                   if allowed_tabs is None or n in allowed_tabs]
        if not visible:
            continue
        sidebar_html += '<div class="sb-group">' + grp_title + '</div>'
        for name, key, icon in visible:
            badge = ''
            # مفتاح يبدأ بـ«link:» صفحةٌ مستقلّة لا تبويب SPA — كصفحة البصمة.
            if key.startswith("link:"):
                sidebar_html += (
                    '<a class="tab-btn" href="' + key[5:] + '" '
                    'style="text-decoration:none">'
                    '<i class="ti ' + icon + '"></i>' + name + '</a>'
                )
                continue
            sidebar_html += (
                '<button class="tab-btn" data-key="' + key + '" onclick="showTab(\'' + key + '\')">'
                '<i class="ti ' + icon + '"></i>' + name + badge + '</button>'
            )
        sidebar_html += '<div class="sb-div"></div>'

    # ── رابط ربط واتساب للمدير والوكيل ────────────────────────
    if role in ("admin", "deputy"):
        sidebar_html += '<div class="sb-group">واتساب</div>'
        sidebar_html += (
            '<a class="tab-btn" href="/web/whatsapp-connect" target="_blank" '
            'style="text-decoration:none;color:inherit">'
            '<i class="ti fas fa-qrcode"></i>ربط واتساب</a>'
        )
        sidebar_html += '<div class="sb-div"></div>'

    # ── CSS المضغوط الكامل ────────────────────────────────────
    css = (
        '@import url(\'https://fonts.googleapis.com/css2?family=Tajawal:wght@400;500;700;900&display=swap\');'
        ':root{--pr:#1565C0;--pr-dk:#0D47A1;--pr-lt:#EFF6FF;--dg:#C62828;--ok:#2E7D32;--wn:#E65100;'
        '--sw:220px;--th:56px;--bg:#F0F4F8;--cd:#fff;--bd:#E2E8F0;--tx:#1E293B;--mu:#64748B;--rd:12px;--sh:0 2px 12px rgba(0,0,0,.07)}'
        '*,*::before,*::after{box-sizing:border-box;-webkit-tap-highlight-color:transparent}'
        'body{font-family:Tajawal,Arial,sans-serif;direction:rtl;background:var(--bg);margin:0;color:var(--tx)}'
        # Topbar
        '.topbar{background:linear-gradient(135deg,var(--pr),var(--pr-dk));color:#fff;height:var(--th);'
        'display:flex;align-items:center;justify-content:space-between;padding:0 18px;'
        'position:fixed;top:0;right:0;left:0;z-index:300;box-shadow:0 2px 16px rgba(21,101,192,.3)}'
        '.tb-l{display:flex;align-items:center;gap:10px}'
        '.tb-r{display:flex;align-items:center;gap:10px}'
        '.topbar h1{font-size:16px;font-weight:900;margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'
        '.ub{font-size:12px;background:rgba(255,255,255,.18);border-radius:20px;padding:4px 12px}'
        '.lo{font-size:12px;background:rgba(255,255,255,.15);border:1px solid rgba(255,255,255,.3);'
        'color:#fff;border-radius:20px;padding:4px 12px;cursor:pointer;text-decoration:none;white-space:nowrap}'
        '.lo:hover{background:rgba(255,255,255,.28)}'
        '#mt{display:none;flex-direction:column;gap:5px;cursor:pointer;padding:6px;border:none;background:transparent}'
        '#mt span{display:block;width:22px;height:2px;background:#fff;border-radius:2px;transition:.3s}'
        '#mt.open span:nth-child(1){transform:rotate(45deg) translate(5px,5px)}'
        '#mt.open span:nth-child(2){opacity:0}'
        '#mt.open span:nth-child(3){transform:rotate(-45deg) translate(5px,-5px)}'
        # Sidebar
        '.sidebar{position:fixed;right:0;top:var(--th);bottom:0;width:var(--sw);background:#fff;'
        'border-left:1px solid var(--bd);overflow-y:auto;z-index:200;transition:transform .25s cubic-bezier(.4,0,.2,1);'
        'scrollbar-width:thin;scrollbar-color:#CBD5E1 transparent}'
        '.sidebar::-webkit-scrollbar{width:4px}'
        '.sidebar::-webkit-scrollbar-thumb{background:#CBD5E1;border-radius:4px}'
        '.sb-group{font-size:10px;font-weight:700;color:#94A3B8;letter-spacing:.8px;padding:14px 14px 4px;text-transform:uppercase}'
        '.tab-btn{display:flex;align-items:center;gap:9px;width:100%;text-align:right;padding:9px 14px;border:none;'
        'background:none;cursor:pointer;font-family:Tajawal,Arial;font-size:13px;color:#475569;'
        'border-right:3px solid transparent;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;transition:all .15s}'
        '.tab-btn .ti{font-size:16px;flex-shrink:0;width:24px;text-align:center;color:var(--mu);transition:color .15s}'
        '.tab-btn:hover .ti,.tab-btn.active .ti{color:var(--pr)}'
        '.tab-btn:hover{background:var(--pr-lt);color:var(--pr)}'
        '.tab-btn.active{background:var(--pr-lt);color:var(--pr);font-weight:700;border-right-color:var(--pr)}'
        '.sb-div{height:1px;background:var(--bd);margin:6px 10px}'
        '#ov{display:none;position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:190}'
        '#ov.show{display:block}'
        # Content
        '.content{margin-right:var(--sw);padding:20px;margin-top:var(--th);min-height:calc(100vh - var(--th))}'
        '#tc>div{display:none}'
        '#tc>div.active{display:block;animation:fi .18s ease}'
        '@keyframes fi{from{opacity:.3;transform:translateY(4px)}to{opacity:1;transform:none}}'
        # Cards
        '.stat-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:12px;margin-bottom:18px}'
        '.sc{background:var(--cd);border-radius:var(--rd);padding:16px 12px;text-align:center;box-shadow:var(--sh);border:1px solid var(--bd);transition:transform .15s,box-shadow .15s}'
        '.sc:hover{transform:translateY(-2px);box-shadow:0 6px 20px rgba(0,0,0,.1)}'
        '.sc .v{font-size:26px;font-weight:900;line-height:1.1}'
        '.sc .l{font-size:11px;color:var(--mu);margin-top:5px;font-weight:500}'
        # ── لوحة المراقبة الشاملة ──
        '.mon-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;align-items:start}'
        '.mon-wide{grid-column:1/-1}'
        '.mon-row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid var(--bd);font-size:13.5px}'
        '.mon-row:last-child{border-bottom:none}'
        '.mon-row .k{color:var(--mu)}'
        '.mon-row .v{font-weight:700;color:var(--tx);font-variant-numeric:tabular-nums}'
        '.mon-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-left:6px;vertical-align:middle}'
        '.dot-ok{background:#16a34a}.dot-warn{background:#d97706}.dot-err{background:#dc2626}.dot-off{background:#94a3b8}'
        '.mon-bar{height:8px;border-radius:5px;background:var(--bd);overflow:hidden;margin-top:6px}'
        '.mon-bar>i{display:block;height:100%;border-radius:5px}'
        '.mon-per{display:grid;grid-template-columns:repeat(auto-fit,minmax(88px,1fr));gap:8px}'
        '.mon-per .p{border:1px solid var(--bd);border-radius:10px;padding:9px 6px;text-align:center;background:var(--cd)}'
        '.mon-per .p .n{font-size:11px;color:var(--mu)}'
        '.mon-per .p .f{font-size:18px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.3}'
        '.mon-chip{display:inline-flex;align-items:center;gap:5px;border-radius:20px;padding:4px 11px;font-size:12px;margin:0 0 6px 6px;border:1px solid var(--bd)}'
        '.chip-on{background:#dcfce7;color:#166534;border-color:#bbf7d0}'
        '.chip-off{background:#f1f5f9;color:#64748b}'
        '.mon-al{border-radius:10px;padding:10px 14px;margin-bottom:8px;font-size:13.5px;display:flex;gap:9px;align-items:center;border-right:3px solid}'
        '.al-err{background:#fee2e2;color:#991b1b;border-color:#dc2626}'
        '.al-warn{background:#fef3c7;color:#92400e;border-color:#d97706}'
        '.al-info{background:#dbeafe;color:#1e40af;border-color:#2563eb}'
        '.mon-spark{display:flex;align-items:flex-end;gap:10px;height:110px;padding-top:8px}'
        '.mon-spark .b{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:4px;height:100%}'
        '.mon-spark .b>i{width:100%;max-width:46px;background:linear-gradient(180deg,#ef4444,#f87171);border-radius:5px 5px 0 0;min-height:3px}'
        '.mon-spark .b .lb{font-size:10.5px;color:var(--mu);white-space:nowrap}'
        '.mon-spark .b .vv{font-size:12px;font-weight:700;font-variant-numeric:tabular-nums}'
        # Section
        '.section{background:var(--cd);border-radius:var(--rd);padding:16px;margin-bottom:16px;box-shadow:var(--sh);border:1px solid var(--bd)}'
        '.st{font-size:14px;font-weight:700;color:var(--pr);margin:0 0 14px;padding-right:10px;border-right:3px solid var(--pr);display:flex;align-items:center;gap:8px}'
        '.pt{font-size:17px;font-weight:800;color:var(--pr);margin:0 0 16px;display:flex;align-items:center;gap:8px}'
        # Table
        '.tw{overflow-x:auto;-webkit-overflow-scrolling:touch;border-radius:8px}'
        'table{width:100%;border-collapse:collapse;font-size:13px;min-width:380px}'
        'thead tr{background:var(--pr-lt)}'
        'th{color:var(--pr);padding:10px 8px;text-align:center;white-space:nowrap;font-weight:700;font-size:12px}'
        'td{padding:9px 8px;border-bottom:1px solid #F1F5F9;text-align:center}'
        'tbody tr:hover{background:#FAFCFF}'
        'tbody tr:last-child td{border-bottom:none}'
        # Badges
        '.badge{padding:3px 9px;border-radius:20px;font-size:11px;font-weight:700;display:inline-block}'
        '.br{background:#FEE2E2;color:#C62828}'
        '.bg{background:#DCFCE7;color:#166534}'
        '.bo{background:#FEF3C7;color:#92400E}'
        '.bb{background:#DBEAFE;color:#1565C0}'
        '@keyframes slideUp{from{opacity:0;transform:translateY(15px)}to{opacity:1;transform:translateY(0)}}'
        '.bp{background:#F3E8FF;color:#7C3AED}'
        # Forms
        '.fg{display:flex;flex-direction:column;gap:5px}'
        '.fl{font-size:12px;font-weight:600;color:var(--mu)}'
        '.fg2{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-bottom:14px}'
        'input[type=text],input[type=date],input[type=tel],input[type=number],input[type=time],select,textarea{'
        'padding:9px 11px;border:1.5px solid var(--bd);border-radius:8px;font-family:Tajawal,Arial;'
        'font-size:13px;color:var(--tx);background:#fff;transition:border-color .2s;width:100%}'
        'input:focus,select:focus,textarea:focus{outline:none;border-color:var(--pr);box-shadow:0 0 0 3px rgba(21,101,192,.1)}'
        'textarea{resize:vertical;min-height:80px}'
        # Buttons
        '.bg-btn{display:flex;gap:8px;flex-wrap:wrap}'
        '.btn{padding:9px 18px;border:none;border-radius:8px;cursor:pointer;font-family:Tajawal,Arial;'
        'font-size:13px;font-weight:700;touch-action:manipulation;transition:all .15s;display:inline-flex;align-items:center;gap:6px}'
        '.btn:hover{opacity:.88;transform:translateY(-1px)}'
        '.btn:active{transform:none;opacity:1}'
        '.btn:disabled{opacity:.5;cursor:not-allowed;transform:none}'
        '.bp1{background:var(--pr);color:#fff}'
        '.bp2{background:#E2E8F0;color:#374151}'
        '.bp3{background:var(--dg);color:#fff}'
        '.bp4{background:var(--ok);color:#fff}'
        '.bp5{background:var(--wn);color:#fff}'
        '.bsm{padding:5px 12px;font-size:12px}'
        # Student cards
        '.sg{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px;margin-bottom:14px}'
        '.sk{display:flex;align-items:center;gap:10px;padding:10px 12px;background:#F8FAFF;'
        'border:1.5px solid #E0E7FF;border-radius:8px;cursor:pointer;transition:all .15s}'
        '.sk:hover{border-color:var(--pr);background:var(--pr-lt)}'
        '.sk input[type=checkbox]{width:16px;height:16px;accent-color:var(--pr);flex-shrink:0}'
        # Inner tabs
        '.it{display:flex;gap:4px;margin-bottom:16px;border-bottom:2px solid var(--bd)}'
        '.itb{padding:8px 16px;border:none;background:none;cursor:pointer;font-family:Tajawal,Arial;'
        'font-size:13px;font-weight:600;color:var(--mu);border-bottom:2px solid transparent;'
        'margin-bottom:-2px;border-radius:6px 6px 0 0;transition:all .15s}'
        '.itb.active{color:var(--pr);border-bottom-color:var(--pr);background:var(--pr-lt)}'
        '.ip{display:none}'
        '.ip.active{display:block;animation:fi .15s ease}'
        # Status
        '.sm{padding:10px 14px;border-radius:8px;font-size:13px;font-weight:500;margin:8px 0}'
        '.sok{background:#DCFCE7;color:#166534}'
        '.ser{background:#FEE2E2;color:#C62828}'
        '.sin{background:#DBEAFE;color:#1565C0}'
        '.loading{text-align:center;padding:40px;color:#94A3B8;font-size:14px}'
        # Alert boxes
        '.ab{padding:12px 16px;border-radius:8px;margin-bottom:14px;display:flex;align-items:center;gap:10px;font-size:13px}'
        '.aw{background:#FEF3C7;border:1px solid #FDE68A;color:#92400E}'
        '.ai{background:#DBEAFE;border:1px solid #BFDBFE;color:#1565C0}'
        '.ad{background:#FEE2E2;border:1px solid #FECACA;color:#C62828}'
        '.as{background:#DCFCE7;border:1px solid #BBF7D0;color:#166534}'
        # Link cards
        '.lc{background:#F8FAFF;border:1.5px solid #E0E7FF;border-radius:10px;padding:14px;'
        'display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px}'
        '.lu{font-size:12px;color:var(--pr);word-break:break-all;flex:1}'
        # Schedule item
        '.sci{background:#F8FAFF;border:1.5px solid #E0E7FF;border-radius:8px;padding:12px;'
        'display:flex;align-items:center;justify-content:space-between;margin-bottom:8px}'
        # Responsive
        '@media(max-width:768px){'
        '#mt{display:flex}'
        '.sidebar{transform:translateX(100%);width:260px}'
        '.sidebar.open{transform:translateX(0)}'
        '.content{margin-right:0;padding:12px}'
        '.stat-cards{grid-template-columns:repeat(2,1fr);gap:8px}'
        '.sc .v{font-size:22px}'
        'table{font-size:12px}'
        'th,td{padding:7px 5px}'
        '.fg2{grid-template-columns:1fr}'
        '.btn{padding:10px 14px;font-size:14px}'
        'input[type=text],input[type=date],select{font-size:16px}'
        '}'
        '@media(max-width:420px){.topbar h1{font-size:13px}.section{padding:12px}}'
        '@media print{.topbar,.sidebar,#ov{display:none!important}.content{margin:0!important;padding:0!important}}'
        # ── دفتر المتابعة ──────────────────────────────────────
        # الشبكة تُمرَّر أفقياً وعمود الطالب ثابت: الفصل ٣٠ طالباً وقد
        # تتجاوز التقييمات العشرين، فبلا تثبيتٍ يضيع صاحب الصف.
        '.tt-bar{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:12px}'
        '.tt-wrap{overflow:auto;max-height:70vh;border:1px solid var(--bd);border-radius:var(--rd);background:#fff}'
        'table.tt{border-collapse:separate;border-spacing:0;font-size:13px;width:max-content;min-width:100%}'
        '.tt th,.tt td{border-bottom:1px solid var(--bd);border-left:1px solid var(--bd);padding:6px 8px;text-align:center;white-space:nowrap}'
        '.tt thead th{position:sticky;top:0;z-index:3;background:var(--pr);color:#fff;font-weight:700}'
        '.tt thead tr:nth-child(2) th{top:34px;font-size:11px;font-weight:500;background:var(--pr-dk)}'
        '.tt .tt-nm{position:sticky;right:0;z-index:4;background:#fff;text-align:right;'
        'min-width:170px;max-width:220px;overflow:hidden;text-overflow:ellipsis;cursor:pointer;font-weight:500}'
        '.tt .tt-nm:hover{background:var(--pr-lt);color:var(--pr)}'
        '.tt thead .tt-nm{background:var(--pr);color:#fff;z-index:5;cursor:default}'
        '.tt tbody tr:nth-child(even) td{background:#FAFBFC}'
        '.tt tbody tr:nth-child(even) .tt-nm{background:#FAFBFC}'
        '.tt tbody tr:hover td{background:var(--pr-lt)}'
        '.tt tbody tr:hover .tt-nm{background:var(--pr-lt)}'
        # الخلية دائرةٌ تُنقَر: أخضر صحيح، أحمر خطأ، رمادي باهت لم يُرصد.
        # «لم يُرصد» يجب أن يُرى مختلفاً عن الصفر وإلا بدا الفصل راسباً.
        '.tt-d{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;'
        'border-radius:50%;cursor:pointer;font-size:12px;font-weight:700;border:1px solid transparent;transition:transform .1s}'
        '.tt-d:hover{transform:scale(1.15)}'
        '.tt-ok{background:#DCFCE7;color:#166534;border-color:#86EFAC}'
        '.tt-no{background:#FEE2E2;color:#991B1B;border-color:#FCA5A5}'
        '.tt-na{background:#F1F5F9;color:#94A3B8;border-color:#E2E8F0}'
        '.tt-nu{background:#DBEAFE;color:#1E40AF;border-color:#93C5FD;width:auto;min-width:26px;padding:0 6px;border-radius:13px}'
        '.tt-hd{cursor:pointer}.tt-hd:hover{text-decoration:underline}'
        '.tt-plus{background:rgba(255,255,255,.18);border:1px dashed rgba(255,255,255,.6);color:#fff;'
        'border-radius:6px;cursor:pointer;padding:1px 7px;font-size:13px}'
        '.tt-plus:hover{background:rgba(255,255,255,.35)}'
        '.tt-sc{font-weight:700;background:#F8FAFC!important;color:var(--pr-dk)}'
        '.tt-tot{font-weight:900;background:#EFF6FF!important;color:var(--pr-dk)}'
        '.tt-low{background:#FEF2F2!important;color:#B91C1C}'
        '.tt-cmp{display:flex;align-items:center;justify-content:space-between;gap:8px;'
        'padding:10px 12px;border:1px solid var(--bd);border-radius:10px;margin-bottom:8px;background:#fff}'
        '.tt-pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:700}'
        '.tt-pp{background:#EDE9FE;color:#5B21B6}.tt-pe{background:#FEF3C7;color:#92400E}'
        '.tt-empty{padding:40px 20px;text-align:center;color:var(--mu)}'
        # أيقونة العجلة: زرٌّ دائري بارز في أعلى الدفتر لا بندٌ في قائمة
        '.tt-ico{width:40px;height:40px;border-radius:50%;border:none;cursor:pointer;font-size:19px;'
        'background:linear-gradient(135deg,#F59E0B,#EF4444);color:#fff;line-height:1;'
        'box-shadow:0 2px 8px rgba(239,68,68,.35);transition:transform .15s}'
        '.tt-ico:hover{transform:rotate(25deg) scale(1.08)}'
        '.tt-att{background:#F0FDF4!important;font-weight:700;color:#166534;cursor:pointer}'
        '.tt-beh{background:#FFF7ED!important;font-weight:700;color:#9A3412;cursor:pointer}'
        '.tt-lvl{border:1px solid var(--bd);border-radius:10px;padding:10px 12px;margin-bottom:10px}'
        '.tt-lvl>b{display:block;margin-bottom:8px;color:var(--pr-dk)}'
        '.tt-chk{display:inline-flex;align-items:center;gap:6px;background:#F8FAFC;border:1px solid var(--bd);'
        'border-radius:8px;padding:6px 10px;margin:0 0 6px 6px;cursor:pointer;font-size:13px}'
        '.tt-chk:hover{background:var(--pr-lt);border-color:var(--pr)}'
        '.tt-chk input{margin:0;cursor:pointer}'
        '.tt-chk.on{background:var(--pr-lt);border-color:var(--pr);color:var(--pr);font-weight:700}'
        '.tt-step{font-size:12px;color:var(--mu);margin:2px 0 10px}'
        '.tt-views{display:flex;gap:6px;margin:0 0 12px;flex-wrap:wrap;border-bottom:2px solid var(--bd);padding-bottom:8px}'
        '.tt-vb{background:none;border:1px solid var(--bd);border-radius:8px;padding:7px 14px;cursor:pointer;'
        'font-family:inherit;font-size:13px;font-weight:600;color:var(--mu);display:flex;align-items:center;gap:6px}'
        '.tt-vb:hover{background:var(--pr-lt);color:var(--pr)}'
        '.tt-vb.active{background:var(--pr);border-color:var(--pr);color:#fff}'
        '.tt-tier{display:inline-block;padding:2px 10px;border-radius:999px;font-size:11px;font-weight:800}'
        '.tt-bar2{height:7px;border-radius:4px;background:#E2E8F0;overflow:hidden;min-width:70px}'
        '.tt-bar2>i{display:block;height:100%;border-radius:4px}'
        '.tt-flag{display:block;font-size:12px;color:#92400E;background:#FFFBEB;border-right:3px solid #F59E0B;'
        'padding:5px 9px;border-radius:5px;margin-bottom:4px}'
        '.tt-act{display:block;font-size:12px;color:#065F46;background:#ECFDF5;border-right:3px solid #10B981;'
        'padding:5px 9px;border-radius:5px;margin-bottom:4px}'
        '.tt-scard{border:1px solid var(--bd);border-radius:10px;padding:12px;margin-bottom:8px;background:#fff;'
        'display:flex;gap:12px;align-items:center;flex-wrap:wrap;cursor:pointer}'
        '.tt-scard:hover{border-color:var(--pr);background:var(--pr-lt)}'
        '</style><script src="https://cdn.jsdelivr.net/npm/chart.js"></script></head><body data-user="' + username + '">'
    )

    # ── محتوى التبويبات ────────────────────────────────────────
    _circ_add_btn = '<button class="btn bp1 bsm" onclick="si(\'circulars\',\'circ-add\')">+ إصدار تعميم</button>' if role == 'admin' else ''
    _alert_referral_html = ('<div class="ab ai" style="background:#FFF7ED; border:1px solid #FFEDD5; color:#C2410C; padding:15px; border-radius:12px; display:flex; align-items:center; gap:12px; cursor:pointer" onclick="showTab(\'referral_deputy\')"><i class="fas fa-exclamation-circle" style="font-size:20px"></i> <div><b>تنبيه:</b> يوجد عدد <b>' + str(unread_referrals) + '</b> تحويلات جديدة بانتظار مراجعتك.</div></div>') if unread_referrals > 0 else ''
    _alert_circs_html = ('<div class="ab ai" style="background:#F0F9FF; border:1px solid #E0F2FE; color:#0369A1; padding:15px; border-radius:12px; display:flex; align-items:center; gap:12px; cursor:pointer" onclick="showTab(\'circulars\')"><i class="fas fa-scroll" style="font-size:20px"></i> <div><b>تعميم جديد:</b> لديك <b>' + str(unread_circs) + '</b> تعاميم غير مقروءة.</div></div>') if unread_circs > 0 else ''
    _alert_lab_html = ''
    content_html = f'''
<div id="tab-dashboard">
  <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;flex-wrap:wrap;gap:10px">
    <h2 class="pt"><i class="fas fa-chart-line"></i> لوحة المراقبة</h2>
    <input type="date" id="dash-date" onchange="loadDashboard()" style="width:auto">
  </div>
  <div id="smart-alert-banner" style="margin-bottom:20px; display: {'block' if (unread_referrals > 0 or unread_circs > 0) else 'none'}">
    <div style="display:flex; flex-direction:column; gap:10px">
      {_alert_referral_html}
      {_alert_circs_html}
      {_alert_lab_html}
    </div>
  </div>
  <div id="mon-alerts"></div>

  <div class="stat-cards" id="dash-cards"><div class="loading">⏳ جارٍ التحميل...</div></div>

  <div class="mon-grid">
    <div class="section mon-wide">
      <div class="st">📡 تغطية الحصص اليوم</div>
      <div style="font-size:12.5px;color:var(--mu);margin:-4px 0 10px">
        كم فصلاً سُجّل غيابه في كل حصة — والفراغ يعني أن أحداً لم يُسجّل بعد
      </div>
      <div id="mon-periods" class="loading">...</div>
    </div>

    <div class="section">
      <div class="st">💬 الواتساب</div>
      <div id="mon-wa" class="loading">...</div>
    </div>

    <div class="section">
      <div class="st">🤖 المهام التلقائية</div>
      <div id="mon-tasks" class="loading">...</div>
    </div>

    <div class="section">
      <div class="st">🗂️ البيانات والنسخ</div>
      <div id="mon-data" class="loading">...</div>
    </div>

    <div class="section">
      <div class="st">📋 ينتظر إجراءً</div>
      <div id="mon-work" class="loading">...</div>
    </div>

    <div class="section mon-wide">
      <div class="st">📉 الغياب — آخر ٧ أيام دراسية</div>
      <div id="mon-trend" class="loading">...</div>
    </div>

    <div class="section mon-wide">
      <div class="st">أكثر الفصول غياباً</div>
      <div class="tw"><table><thead><tr><th>الفصل</th><th>الغائبون</th><th>الحاضرون</th><th>نسبة الغياب</th></tr></thead>
      <tbody id="dash-classes"></tbody></table></div>
    </div>

    <div class="section mon-wide">
      <div class="st">⚙️ النظام</div>
      <div id="mon-sys" class="loading">...</div>
    </div>
  </div>
</div>

<div id="tab-links">
  <h2 class="pt"><i class="fas fa-link"></i> روابط الفصول</h2>
  <div class="ab ai">💡 شارك الرابط مع المعلم ليسجّل الغياب مباشرة من هاتفه</div>
  <div id="links-list" class="loading">⏳ جارٍ التحميل...</div>
</div>

<div id="tab-live_monitor">
  <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;flex-wrap:wrap;gap:10px">
    <h2 class="pt" style="margin:0"><i class="fas fa-satellite-dish"></i> المراقبة الحية</h2>
    <div style="display:flex;gap:8px;align-items:center">
      <input type="date" id="lm-date" style="width:auto">
      <button class="btn bp1" onclick="loadLiveMonitor()"><i class="fas fa-sync-alt"></i> تحديث</button>
    </div>
  </div>
  <div class="stat-cards" id="lm-cards"></div>
  <div class="section"><div class="st">الغائبون الآن</div><div class="tw">
    <table><thead><tr><th>الطالب</th><th>الفصل</th><th>الحصة</th><th>المعلم</th></tr></thead>
    <tbody id="lm-table"></tbody></table></div></div>
</div>

<div id="tab-reg_absence">
  <h2 class="pt"><i class="fas fa-user-check"></i> تسجيل الغياب</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="ra-date"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="ra-class" onchange="loadClassStudentsForAbs()"><option value="">اختر فصلاً</option></select></div>
      <div class="fg"><label class="fl">الحصة</label><select id="ra-period">
        <option value="0">يوم كامل</option><option value="1">الحصة 1</option><option value="2">الحصة 2</option>
        <option value="3">الحصة 3</option><option value="4">الحصة 4</option><option value="5">الحصة 5</option>
        <option value="6">الحصة 6</option><option value="7">الحصة 7</option></select></div>
    </div>
    <div id="ra-students" class="sg"><p style="color:#9CA3AF">اختر فصلاً أولاً</p></div>
    <div class="bg-btn">
      <button class="btn bp3" onclick="submitAbsence()">💾 تسجيل الغياب</button>
      <button class="btn bp2" onclick="selAll('ra-students')">تحديد الكل</button>
      <button class="btn bp2" onclick="clrAll('ra-students')">إلغاء الكل</button>
    </div>
    <div id="ra-status" style="margin-top:10px"></div>
  </div>
</div>

<div id="tab-reg_tardiness">
  <h2 class="pt"><i class="fas fa-stopwatch"></i> تسجيل التأخر</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="rt-date"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="rt-class" onchange="loadClassStudentsForTard()"><option value="">اختر فصلاً</option></select></div>
    </div>
    <div id="rt-students" class="sg"><p style="color:#9CA3AF">اختر فصلاً أولاً</p></div>
    <div id="rt-status" style="margin-top:10px"></div>
  </div>
</div>

<div id="tab-new_permission">
  <h2 class="pt"><i class="fas fa-bell"></i> تسجيل طلب استئذان</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="np-date"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="np-class" onchange="loadClassForPerm()"><option value="">اختر فصلاً</option></select></div>
      <div class="fg"><label class="fl">الطالب</label><select id="np-student"><option value="">اختر طالباً</option></select></div>
      <div class="fg"><label class="fl">السبب</label><select id="np-reason">
        <option>مراجعة طبية</option><option>ظرف طارئ</option><option>موعد رسمي</option>
        <option>إجراءات حكومية</option><option>أخرى</option></select></div>
      <div class="fg"><label class="fl">جوال ولي الأمر</label><input type="tel" id="np-phone" placeholder="05xxxxxxxx"></div>
    </div>
    <div class="bg-btn">
      <button class="btn bp1" onclick="submitPermission(true)">📲 تسجيل وإرسال واتساب</button>
      <button class="btn bp2" onclick="submitPermission(false)">💾 تسجيل بدون إرسال</button>
    </div>
    <div id="np-status" style="margin-top:12px"></div>
  </div>
  <div class="section"><div class="st">استئذانات اليوم</div><div id="np-today-list" class="loading">...</div></div>
</div>

<div id="tab-absences">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-history"></i> سجل الغياب</h2>
    <input type="date" id="abs-date" style="width:auto">
    <select id="abs-class-filter" style="width:auto"><option value="">كل الفصول</option></select>
    <button class="btn bp1 bsm" onclick="loadAbsences()">تحميل</button>
    <button class="btn bp2 bsm" onclick="exportTbl('abs-table','غياب')">⬇️ تصدير</button>
  </div>
  <div class="section"><div class="tw"><table>
    <thead><tr><th>التاريخ</th><th>الفصل</th><th>الطالب</th><th>الحصة</th><th>المعلم</th><th>حذف</th></tr></thead>
    <tbody id="abs-table"></tbody></table></div></div>
</div>

<div id="tab-tardiness">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-clock"></i> سجل التأخر</h2>
    <input type="date" id="tard-date" style="width:auto">
    <button class="btn bp1 bsm" onclick="loadTardiness()">تحميل</button>
    <button class="btn bp2 bsm" onclick="exportTbl('tard-table','تأخر')">⬇️ تصدير</button>
  </div>
  <div class="section"><div class="tw"><table>
    <thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>الدقائق</th><th>المعلم</th><th>حذف</th></tr></thead>
    <tbody id="tard-table"></tbody></table></div></div>
</div>

<div id="tab-excuses">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-file-medical"></i> الأعذار</h2>
    <input type="date" id="exc-date" onchange="loadExcuses()" style="width:auto">
    <button class="btn bp1 bsm" onclick="showAddExc()">+ إضافة عذر</button>
  </div>
  <div id="add-exc-form" style="display:none" class="section">
    <div class="st">إضافة عذر جديد</div>
    <div class="fg2">
      <div class="fg"><label class="fl">الفصل</label><select id="exc-cls" onchange="loadClsForExc()"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">الطالب</label><select id="exc-stu"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="exc-date-new"></div>
      <div class="fg"><label class="fl">السبب</label><input type="text" id="exc-reason" placeholder="سبب الغياب"></div>
    </div>
    <div class="bg-btn">
      <button class="btn bp1" onclick="addExcuse()">💾 حفظ</button>
      <button class="btn bp2" onclick="document.getElementById('add-exc-form').style.display='none'">إلغاء</button>
    </div>
    <div id="exc-add-st" style="margin-top:8px"></div>
  </div>
  <div class="section"><div class="tw"><table>
    <thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>السبب</th><th>المصدر</th></tr></thead>
    <tbody id="exc-table"></tbody></table></div></div>
</div>

<div id="tab-permissions">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-door-open"></i> الاستئذان</h2>
    <input type="date" id="perm-date" onchange="loadPermissions()" style="width:auto">
  </div>
  <div id="perm-ind" style="margin-bottom:12px;display:flex;gap:8px;flex-wrap:wrap"></div>
  <div class="section"><div class="tw"><table>
    <thead><tr><th>الطالب</th><th>الفصل</th><th>السبب</th><th>الحالة</th><th>موافقة</th></tr></thead>
    <tbody id="perm-table"></tbody></table></div></div>
</div>

<div id="tab-logs">
  <h2 class="pt"><i class="fas fa-file-export"></i> السجلات والتصدير</h2>
  <div class="it">
    <button class="itb active" onclick="si('logs','lg-abs')">الغياب</button>
    <button class="itb" onclick="si('logs','lg-tard')">التأخر</button>
    <button class="itb" onclick="si('logs','lg-msgs')">الرسائل</button>
  </div>
  <div id="lg-abs" class="ip active">
    <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px;align-items:flex-end">
      <div class="fg"><label class="fl">من</label><input type="date" id="lg-from"></div>
      <div class="fg"><label class="fl">إلى</label><input type="date" id="lg-to"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="lg-cls"><option value="">الكل</option></select></div>
      <button class="btn bp1" onclick="loadLogsAbs()" style="align-self:flex-end">تحميل</button>
      <button class="btn bp4" onclick="exportTbl('lg-abs-tbl','سجل_غياب')" style="align-self:flex-end">⬇️ Excel</button>
    </div>
    <div class="section"><div class="tw"><table>
      <thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>الحصة</th><th>المعلم</th></tr></thead>
      <tbody id="lg-abs-tbl"></tbody></table></div></div>
  </div>
  <div id="lg-tard" class="ip">
    <div class="section"><div class="tw"><table>
      <thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>الدقائق</th></tr></thead>
      <tbody id="lg-tard-tbl"></tbody></table></div></div>
  </div>
  <div id="lg-msgs" class="ip">
    <div class="section"><div class="tw"><table>
      <thead><tr><th>التاريخ</th><th>الطالب</th><th>الجوال</th><th>الحالة</th><th>النوع</th></tr></thead>
      <tbody id="lg-msgs-tbl"></tbody></table></div></div>
  </div>
</div>

<div id="tab-absence_mgmt">
  <h2 class="pt"><i class="fas fa-users-cog"></i> إدارة الغياب</h2>
  <div class="it">
    <button class="itb active" onclick="si('absence_mgmt','am-srch')">بحث وتعديل</button>
    <button class="itb" onclick="si('absence_mgmt','am-bulk')">حذف مجمّع</button>
  </div>
  <div id="am-srch" class="ip active">
    <div class="section">
      <div class="fg2">
        <div class="fg"><label class="fl">بحث (اسم أو رقم)</label><input type="text" id="am-q" placeholder="..."></div>
        <div class="fg"><label class="fl">التاريخ</label><input type="date" id="am-date"></div>
        <div class="fg"><label class="fl">الفصل</label><select id="am-cls"><option value="">الكل</option></select></div>
      </div>
      <button class="btn bp1" onclick="loadAbsences()">🔍 بحث وعرض</button>
      <div id="am-res" style="margin-top:14px"></div>
    </div>
  </div>
  <div id="am-bulk" class="ip">
    <div class="section">
      <div class="ab ad">⚠️ الحذف المجمّع لا يمكن التراجع عنه</div>
      <div class="fg2">
        <div class="fg"><label class="fl">من تاريخ</label><input type="date" id="am-bf"></div>
        <div class="fg"><label class="fl">إلى تاريخ</label><input type="date" id="am-bt"></div>
        <div class="fg"><label class="fl">الفصل (اختياري)</label><select id="am-bc"><option value="">الكل</option></select></div>
      </div>
      <button class="btn bp3" onclick="alert('حذف مجمّع — يتطلب تأكيداً')">🗑️ حذف</button>
    </div>
  </div>
</div>

<div id="tab-reports_print">
  <h2 class="pt"><i class="fas fa-print"></i> التقارير والطباعة</h2>
  <div class="it">
    <button class="itb active" onclick="si('reports_print','rp-mon');arInit()">رصد الغياب والتأخر</button>
    <button class="itb" onclick="si('reports_print','rp-good');gdInit()">الطلاب المنضبطون</button>
    <button class="itb" onclick="si('reports_print','rp-det');dtInit()">التقرير التفصيلي</button>
  </div>

  <!-- ══ الرصد الشامل: غياب وتأخر ودقائق معاً ══
       التقارير الثلاثة أعلاه غيابٌ وحده، ووكيل شؤون الطلاب يرصد
       الاثنين معاً — ومجموعُهما يكشف من لا يبلغ عتبة أيٍّ منهما. -->
  <div id="rp-mon" class="ip active">
    <div class="section">
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
        <button class="btn bp2 bsm" onclick="arPreset('today')">اليوم</button>
        <button class="btn bp2 bsm" onclick="arPreset('yesterday')">أمس</button>
        <button class="btn bp2 bsm" onclick="arPreset('week')">هذا الأسبوع</button>
        <button class="btn bp2 bsm" onclick="arPreset('last_week')">الأسبوع الماضي</button>
        <button class="btn bp2 bsm" onclick="arPreset('month')">هذا الشهر</button>
        <button class="btn bp2 bsm" onclick="arPreset('last_month')">الشهر الماضي</button>
        <button class="btn bp2 bsm" onclick="arPreset('term')">الفصل الدراسي</button>
      </div>

      <div class="fg2">
        <div class="fg"><label class="fl">من تاريخ</label>
          <input type="date" id="ar-from"></div>
        <div class="fg"><label class="fl">إلى تاريخ</label>
          <input type="date" id="ar-to"></div>
        <!-- الصفّ ثم الشعبة: «ثاني ثانوي» كله، أو شعبة بعينها منه -->
        <div class="fg"><label class="fl">الصف</label>
          <select id="ar-lvl" onchange="fillSections('ar-lvl','ar-cls')">
            <option value="">كل الصفوف</option></select></div>
        <div class="fg"><label class="fl">الشعبة</label>
          <select id="ar-cls"><option value="">جميع الشعب</option></select></div>
        <div class="fg"><label class="fl">التجميع حسب</label>
          <select id="ar-grp">
            <option value="student">الطالب</option>
            <option value="class">الفصل</option>
            <option value="day">اليوم</option>
          </select></div>
        <div class="fg"><label class="fl">الترتيب</label>
          <select id="ar-sort">
            <option value="absence">الأكثر غياباً</option>
            <option value="tardy">الأكثر تأخراً</option>
            <option value="minutes">الأكثر دقائق</option>
            <option value="total">الأكثر إجمالاً</option>
            <option value="name">الاسم</option>
          </select></div>
        <div class="fg"><label class="fl">أعلى عدد صفوف (0 = الكل)</label>
          <input type="number" id="ar-limit" value="0" min="0"></div>
      </div>

      <div style="display:flex;gap:18px;flex-wrap:wrap;margin:10px 0 4px">
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="ar-abs" checked> الغياب</label>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="ar-tdy" checked> التأخر ودقائقه</label>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="ar-exc"> استبعاد الغياب بعذر</label>
      </div>

      <div class="fg2">
        <div class="fg"><label class="fl">لا يقل الغياب عن</label>
          <input type="number" id="ar-mina" value="0" min="0"></div>
        <div class="fg"><label class="fl">لا يقل التأخر عن</label>
          <input type="number" id="ar-mint" value="0" min="0"></div>
        <div class="fg"><label class="fl">لا تقل الدقائق عن</label>
          <input type="number" id="ar-minm" value="0" min="0"></div>
      </div>

      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
        <button class="btn bp1" onclick="arRun()">📊 إنشاء التقرير</button>
        <button class="btn bp2" onclick="arOpen('print')">🖨️ طباعة</button>
        <button class="btn bp2" onclick="arOpen('export')">⬇️ تصدير Excel</button>
      </div>
      <div id="ar-st" style="margin-top:10px;font-size:13px"></div>
    </div>
    <div id="ar-res"></div>
  </div>
  <!-- ══ المنضبطون: مرآة الرصد الشامل ══
       الرصد يُظهر من كثُر غيابه، وهذا يُظهر من لم يغب — وهما سؤالان
       مختلفان: الأول للمعالجة والثاني للتكريم. ولا يُستخرج الثاني من
       الأول بالقلب: من لا سجلّ له أصلاً لا يظهر في تقرير الغياب. -->
  <div id="rp-good" class="ip">
    <div class="section">
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
        <button class="btn bp2 bsm" onclick="gdPreset('week')">هذا الأسبوع</button>
        <button class="btn bp2 bsm" onclick="gdPreset('last_week')">الأسبوع الماضي</button>
        <button class="btn bp2 bsm" onclick="gdPreset('month')">هذا الشهر</button>
        <button class="btn bp2 bsm" onclick="gdPreset('last_month')">الشهر الماضي</button>
        <button class="btn bp2 bsm" onclick="gdPreset('term')">الفصل الدراسي</button>
      </div>

      <div class="fg2">
        <div class="fg"><label class="fl">من تاريخ</label>
          <input type="date" id="gd-from"></div>
        <div class="fg"><label class="fl">إلى تاريخ</label>
          <input type="date" id="gd-to"></div>
        <div class="fg"><label class="fl">الصف</label>
          <select id="gd-lvl" onchange="fillSections('gd-lvl','gd-cls')">
            <option value="">كل الصفوف</option></select></div>
        <div class="fg"><label class="fl">الشعبة</label>
          <select id="gd-cls"><option value="">جميع الشعب</option></select></div>
        <div class="fg"><label class="fl">الترتيب</label>
          <select id="gd-sort">
            <option value="name">الاسم</option>
            <option value="class">الفصل</option>
            <option value="clean">الأقلّ غياباً وتأخراً</option>
          </select></div>
      </div>

      <div style="display:flex;gap:18px;flex-wrap:wrap;margin:10px 0 4px">
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="gd-abs" checked> انضباط الحضور (لا غياب)</label>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="gd-tdy" checked> انضباط الوقت (لا تأخر)</label>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer">
          <input type="checkbox" id="gd-exc" checked> اعتبار الغياب بعذر انضباطاً</label>
      </div>

      <!-- التسامح: «لا غياب إطلاقاً» قد يُفرّغ القائمة في مدرسة كبيرة،
           فيُسمح بهامشٍ يختاره الوكيل. صفرٌ = الانضباط التام -->
      <div class="fg2">
        <div class="fg"><label class="fl">يُتسامح مع غياب حتى</label>
          <input type="number" id="gd-maxa" value="0" min="0"></div>
        <div class="fg"><label class="fl">يُتسامح مع تأخر حتى</label>
          <input type="number" id="gd-maxt" value="0" min="0"></div>
        <div class="fg"><label class="fl">أعلى عدد صفوف (0 = الكل)</label>
          <input type="number" id="gd-limit" value="0" min="0"></div>
      </div>

      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
        <button class="btn bp1" onclick="gdRun()">🏅 إنشاء القائمة</button>
        <button class="btn bp2" onclick="gdOpen('print')">🖨️ طباعة</button>
        <button class="btn bp2" onclick="gdOpen('export')">⬇️ تصدير Excel</button>
      </div>
      <div id="gd-st" style="margin-top:10px;font-size:13px"></div>
    </div>
    <div id="gd-res"></div>
  </div>
  <!-- ══ التقرير التفصيلي: سجلٌّ لكل فصل — الطالب صفّاً واليوم عموداً ══
       طلب ماهر: كشفٌ لكل فصل يعرض غياب كل طالب أو تأخره مع خانة المجموع،
       للغياب وحده أو التأخر وحده أو لهما، يُطبع ويُحفظ. -->
  <div id="rp-det" class="ip">
    <div class="section">
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
        <button class="btn bp2 bsm" onclick="dtPreset('week')">هذا الأسبوع</button>
        <button class="btn bp2 bsm" onclick="dtPreset('last_week')">الأسبوع الماضي</button>
        <button class="btn bp2 bsm" onclick="dtPreset('month')">هذا الشهر</button>
        <button class="btn bp2 bsm" onclick="dtPreset('last_month')">الشهر الماضي</button>
        <button class="btn bp2 bsm" onclick="dtPreset('term')">الفصل الدراسي</button>
      </div>
      <div class="fg2">
        <div class="fg"><label class="fl">من تاريخ</label>
          <input type="date" id="dt-from"></div>
        <div class="fg"><label class="fl">إلى تاريخ</label>
          <input type="date" id="dt-to"></div>
        <div class="fg"><label class="fl">الصف</label>
          <select id="dt-lvl" onchange="fillSections('dt-lvl','dt-cls')">
            <option value="">كل الصفوف</option></select></div>
        <div class="fg"><label class="fl">الشعبة</label>
          <select id="dt-cls"><option value="">جميع الشعب</option></select></div>
        <div class="fg"><label class="fl">نوع التقرير</label>
          <select id="dt-mode">
            <option value="both">الغياب والتأخر</option>
            <option value="absence">الغياب فقط</option>
            <option value="tardy">التأخر فقط</option>
          </select></div>
      </div>
      <div class="ab ai" style="margin-top:10px">📋 لكل فصل كشفٌ بطلابه: كل يومٍ دراسيٍّ عمود — «غ» غياب، و«ع» غياب بعذر، والرقم دقائق التأخر — ومعه خانة المجموع لكل طالب ولكل يوم. للطباعة الأوضح اختر شهراً واحداً.</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
        <button class="btn bp1" onclick="dtRun()">📊 إنشاء التقرير</button>
        <button class="btn bp2" onclick="dtOpen('print')">🖨️ طباعة أو حفظ PDF</button>
        <button class="btn bp2" onclick="dtOpen('export')">⬇️ تصدير Excel</button>
      </div>
      <div id="dt-st" style="margin-top:10px;font-size:13px"></div>
    </div>
    <div id="dt-res"></div>
  </div>
</div>

<div id="tab-term_report">
  <h2 class="pt"><i class="fas fa-file-alt"></i> تقرير الفصل الدراسي</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">الفصل الدراسي</label><select id="tr-sem"><option value="1">الأول</option><option value="2">الثاني</option></select></div>
      <div class="fg"><label class="fl">الصف</label><select id="tr-cls"><option value="">الكل</option></select></div>
    </div>
    <div class="bg-btn">
      <button class="btn bp1" onclick="loadClassReport()">إنشاء</button>
      <button class="btn bp2" onclick="printSec('tr-res')">🖨️ طباعة</button>
    </div>
    <div id="tr-st" style="margin-top:8px"></div>
    <div id="tr-res" style="margin-top:16px"></div>
  </div>
</div>

<div id="tab-grade_analysis">
  <h2 class="pt"><i class="fas fa-chart-bar"></i> تحليل نتائج الطلاب</h2>
  <div class="section">
    <div class="ab ai">📌 ارفع ملف نتائج الطلاب (PDF من نور / Excel / CSV) للحصول على تحليل تفصيلي بنفس محرّك التطبيق المكتبي</div>
    <div class="fg2">
      <div class="fg"><label class="fl">ملف النتائج</label><input type="file" id="ga-file" accept=".pdf,.xlsx,.xls,.csv"></div>
      <div class="fg" style="align-self:flex-end">
        <button class="btn bp1" onclick="analyzeGrades()">⚡ تحليل</button>
      </div>
    </div>
    <div id="ga-st" style="margin-top:10px"></div>
  </div>
  <div id="ga-summary" style="margin-top:14px"></div>
  <div id="ga-res" style="margin-top:14px">
    <div class="ab ai">📌 ارفع ملفاً وانقر «تحليل» لعرض التقرير الكامل</div>
  </div>
</div>

<div id="tab-admin_report">
  <h2 class="pt"><i class="fas fa-user-tie"></i> تقرير الإدارة اليومي</h2>
  <div class="section">
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:12px">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="ar-date" style="width:auto"></div>
      <button class="btn bp1" onclick="generateAdminReport()">إنشاء التقرير</button>
      <button class="btn bp2" onclick="sendAdminReport()">📨 إرسال للإدارة</button>
      <button class="btn bp2" onclick="printSec('ar-content')">🖨️ طباعة</button>
    </div>
    <div id="ar-status" style="margin-bottom:12px"></div>
    <div id="ar-content"></div>
  </div>
</div>

<div id="tab-student_analysis">
  <h2 class="pt"><i class="fas fa-chart-bar"></i> تحليل الطالب الشامل</h2>
  <div class="section">
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap">
      <div class="fg"><label class="fl">الفصل</label><select id="an-class" onchange="loadClsForAn()" style="min-width:180px"><option value="">اختر فصلاً</option></select></div>
      <div class="fg"><label class="fl">الطالب</label><select id="an-student" style="min-width:250px"><option value="">اختر طالباً</option></select></div>
      <button class="btn bp1" onclick="analyzeStudent()">🔍 بدء التحليل</button>
    </div>
  </div>

  <div id="an-result" style="display:none;margin-top:20px">
    <div class="section" id="an-header-name" style="background:var(--pr-lt); color:var(--pr); font-weight:900; font-size:20px; text-align:center; padding:15px; margin-bottom:20px; border:2px solid var(--pr); border-radius:12px"></div>
    
    <!-- Points & Portal Link Section -->
    <div style="display:grid; grid-template-columns: 1fr 1fr; gap:15px; margin-bottom:20px">
      <div class="section" style="background:linear-gradient(135deg, #FFD700, #FFA500); border:none; color:#fff">
        <div style="display:flex; align-items:center; gap:15px">
            <i class="fas fa-star" style="font-size:30px"></i>
            <div>
                <div style="font-size:14px; opacity:0.9">إجمالي نقاط التميز</div>
                <div id="an-total-points" style="font-size:28px; font-weight:900">0</div>
            </div>
        </div>
      </div>
      <div class="section" style="background:#fff; border:2px dashed #E2E8F0; display:flex; align-items:center; justify-content:space-between">
        <div style="display:flex; align-items:center; gap:12px">
            <i class="fas fa-user-shield" style="color:var(--pr); font-size:24px"></i>
            <div>
                <div style="font-size:13px; color:var(--mu)">بوابة ولي الأمر</div>
                <div style="font-size:11px; color:#94A3B8">رابط المتابعة المباشرة لولي الأمر</div>
            </div>
        </div>
        <div id="an-portal-st">
            <button class="btn bsm bp1" onclick="getPortalLink(document.getElementById('an-student').value)">توليد الرابط</button>
        </div>
      </div>
    </div>
    <!-- كروت الإحصائيات -->
    <div id="an-cards" class="stat-cards" style="margin-bottom:20px"></div>

    <!-- الرسوم البيانية -->
    <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(400px, 1fr));gap:20px;margin-bottom:20px">
      <div class="section">
        <div class="st">📈 اتجاه غياب الطالب (شهرياً)</div>
        <div style="height:320px; position:relative;">
          <canvas id="an-chart-line"></canvas>
        </div>
      </div>
      <div class="section">
        <div class="st">📊 توزيع السلوك والتأخر</div>
        <div style="height:320px; position:relative;">
          <canvas id="an-chart-pie"></canvas>
        </div>
      </div>
    </div>

    <!-- السجل الزمني -->
    <div class="section">
      <div class="st">📅 السجل الزمني لأحدث الإجراءات</div>
      <div class="tw">
        <table>
          <thead>
            <tr><th>التاريخ</th><th>النوع</th><th>التفاصيل</th><th>الحالة</th></tr>
          </thead>
          <tbody id="an-table-body"></tbody>
        </table>
      </div>
    </div>

    <!-- سجل نقاط التميز -->
    <div class="section" id="an-pts-section" style="display:none">
      <div class="st">⭐ سجل نقاط التميز التفصيلي</div>
      <div class="tw">
        <table>
          <thead>
            <tr><th>التاريخ</th><th>النقاط</th><th>السبب</th><th>بواسطة</th></tr>
          </thead>
          <tbody id="an-pts-table-body"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<div id="tab-top_absent">
  <h2 class="pt"><i class="fas fa-award"></i> أكثر الطلاب غياباً</h2>
  <div class="section"><div class="tw"><table>
    <thead><tr><th>#</th><th>الطالب</th><th>الفصل</th><th>أيام الغياب</th><th>آخر غياب</th></tr></thead>
    <tbody id="top-table"></tbody></table></div></div>
</div>

<div id="tab-alerts">
  <h2 class="pt"><i class="fas fa-exclamation-triangle"></i> الإشعارات الذكية</h2>
  <div class="it">
    <button class="itb active" onclick="si('alerts','al-abs');loadAlerts();">🔴 الغياب</button>
    <button class="itb" onclick="si('alerts','al-tard');loadAlertsTard();">🟠 التأخر</button>
    <button class="itb" onclick="si('alerts','al-escaped');loadAlertsEscaped();">🚨 الهاربون</button>
  </div>
  <div id="al-abs" class="ip active">
    <div id="alerts-info" style="margin:8px 0 12px"></div>
    <div class="bg-btn" style="margin-bottom:10px">
      <button class="btn bp2 bsm" onclick="alSelAll('alerts-table',true)">✓ تحديد الكل</button>
      <button class="btn bp2 bsm" onclick="alSelAll('alerts-table',false)">✗ إلغاء الكل</button>
      <button class="btn bp1" onclick="referToCounselor('غياب')">🧠 تحويل المحدد للموجّه الطلابي</button>
    </div>
    <div id="al-abs-st" style="margin-bottom:8px"></div>
    <div class="section"><div class="tw"><table>
      <thead><tr><th style="width:32px">☐</th><th>#</th><th>الطالب</th><th>الفصل</th><th>أيام الغياب</th><th>آخر غياب</th><th>الجوال</th></tr></thead>
      <tbody id="alerts-table"></tbody></table></div></div>
  </div>
  <div id="al-tard" class="ip">
    <div id="alerts-tard-info" style="margin:8px 0 12px"></div>
    <div class="bg-btn" style="margin-bottom:10px">
      <button class="btn bp2 bsm" onclick="alSelAll('alerts-tard-table',true)">✓ تحديد الكل</button>
      <button class="btn bp2 bsm" onclick="alSelAll('alerts-tard-table',false)">✗ إلغاء الكل</button>
      <button class="btn bp1" onclick="referToCounselor('تأخر')">🧠 تحويل المحدد للموجّه الطلابي</button>
    </div>
    <div id="al-tard-st" style="margin-bottom:8px"></div>
    <div class="section"><div class="tw"><table>
      <thead><tr><th style="width:32px">☐</th><th>#</th><th>الطالب</th><th>الفصل</th><th>مرات التأخر</th><th>آخر تأخر</th></tr></thead>
      <tbody id="alerts-tard-table"></tbody></table></div></div>
  </div>
  <div id="al-escaped" class="ip">
    <div style="margin:8px 0 12px;font-size:13px;color:#64748B">الطلاب الذين سُجِّلوا هاربين — مرتبون من الأحدث للأقدم</div>
    <div id="al-escaped-month" style="display:flex;gap:10px;align-items:center;margin-bottom:12px">
      <label class="fl" style="margin:0">الشهر:</label>
      <input type="month" id="al-esc-month" style="width:auto">
      <button class="btn bp2 bsm" onclick="loadAlertsEscaped()">🔄 تحديث</button>
      <button class="btn bp3 bsm" onclick="printSec('al-esc-tbl')">🖨️ طباعة</button>
    </div>
    <div class="bg-btn" style="margin-bottom:10px">
      <button class="btn bp2 bsm" onclick="alSelAll('al-esc-tbody',true)">✓ تحديد الكل</button>
      <button class="btn bp2 bsm" onclick="alSelAll('al-esc-tbody',false)">✗ إلغاء الكل</button>
      <button class="btn bp1" onclick="referEscapedToCounselor()">🧠 تحويل المحدد للموجّه الطلابي</button>
    </div>
    <div id="al-esc-st" style="margin-bottom:8px"></div>
    <div class="section" id="al-esc-tbl"><div class="tw"><table>
      <thead><tr><th style="width:32px">☐</th><th>#</th><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>الحصص الغائبة</th><th>حالة الإحالة</th></tr></thead>
      <tbody id="al-esc-tbody"></tbody></table></div></div>
  </div>
</div>

<div id="tab-send_absence">
  <h2 class="pt"><i class="fas fa-envelope-open-text"></i> إرسال رسائل الغياب</h2>
  <div class="section">
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:12px">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="sa-date" style="width:auto"></div>
      <button class="btn bp1" onclick="loadAbsencesForSend()">تحميل الغائبين</button>
    </div>
    <div id="sa-status" style="margin-bottom:12px"></div>
    <div id="sa-list"></div>
    <div id="sa-send-btn" style="margin-top:12px;display:none">
      <div class="bg-btn">
        <button class="btn bp1" onclick="sendAbsenceMessages()" id="sa-btn">📨 إرسال للمحددين</button>
        <button class="btn bp2" onclick="saAll(true)">تحديد الكل</button>
        <button class="btn bp2" onclick="saAll(false)">إلغاء الكل</button>
      </div>
      <span id="sa-progress" style="display:block;margin-top:8px;font-size:13px;color:var(--mu)"></span>
    </div>
  </div>
</div>

<div id="tab-send_tardiness">
  <h2 class="pt"><i class="fas fa-paper-plane"></i> إرسال رسائل التأخر</h2>
  <div class="section">
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:12px">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="st-date" style="width:auto"></div>
      <button class="btn bp1" onclick="loadTardinessForSend()">تحميل المتأخرين</button>
    </div>
    <div id="st-status" style="margin-bottom:12px"></div>
    <div id="st-list"></div>
    <div id="st-send-btn" style="margin-top:12px;display:none">
      <div class="bg-btn">
        <button class="btn bp1" onclick="sendTardinessMessages()" id="st-btn">📩 إرسال للمحددين</button>
        <button class="btn bp2" onclick="stAll(true)">تحديد الكل</button>
        <button class="btn bp2" onclick="stAll(false)">إلغاء الكل</button>
      </div>
      <span id="st-progress" style="display:block;margin-top:8px;font-size:13px;color:var(--mu)"></span>
    </div>
  </div>
</div>

<div id="tab-portal_links">
  <h2 class="pt"><i class="fas fa-user-shield"></i> روابط بوابة أولياء الأمور</h2>
  <div class="section">
    <p style="color:var(--mu);font-size:13px;margin-bottom:14px">
      اختر فصلاً لتوليد رابط المتابعة لكل طالب وإرساله لولي أمره عبر الواتساب.
    </p>
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:14px">
      <div class="fg">
        <label class="fl">الفصل</label>
        <select id="pl-class" style="min-width:200px">
          <option value="">-- اختر فصلاً --</option>
        </select>
      </div>
      <button class="btn bp2" onclick="plLoadClass()">📋 تحميل الطلاب</button>
    </div>
    <div id="pl-status" style="margin-bottom:10px"></div>
    <div id="pl-list"></div>
    <div id="pl-actions" style="display:none;margin-top:14px">
      <div class="bg-btn">
        <button class="btn bp1" onclick="plSend()" id="pl-send-btn">📤 إرسال الروابط للمحددين</button>
        <button class="btn bp2" onclick="plAll(true)">تحديد الكل</button>
        <button class="btn bp2" onclick="plAll(false)">إلغاء الكل</button>
      </div>
      <div id="pl-progress" style="margin-top:10px;font-size:13px;color:var(--mu)"></div>
    </div>
  </div>
</div>

<div id="tab-contact_confirm">
  <h2 class="pt"><i class="fas fa-address-book"></i> تأكيد أرقام أولياء الأمور</h2>
  <div class="section">
    <div class="ab ai">📌 تصل كل وليّ أمر رسالة واحدة من رقم المدرسة تطلب منه الرد بكلمة «تم» وحفظ الرقم في جهات الاتصال. حفظ أولياء الأمور للرقم هو أقوى حماية له من تجميد الواتساب.</div>
    <div class="st">نص الرسالة</div>
    <div id="cc-preview" style="white-space:pre-wrap;background:#F8FAFC;border:1px solid #E2E8F0;border-radius:10px;padding:14px;font-size:13.5px;line-height:1.9;margin-bottom:16px"></div>
    <div class="st">حالة الإرسال</div>
    <div id="cc-state" style="margin-bottom:12px"></div>
    <div id="cc-stats" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:14px"></div>
    <div id="cc-cap" style="font-size:12.5px;color:var(--mu);margin-bottom:12px;line-height:1.9"></div>
    <div class="bg-btn">
      <button class="btn bp1" id="cc-start" onclick="ccStart()">📤 بدء الإرسال</button>
      <button class="btn bp2" id="cc-stop" onclick="ccStop()" style="display:none">⏸ إيقاف الإرسال</button>
      <button class="btn bp2" onclick="ccLoad()">🔄 تحديث</button>
      <button class="btn bp2" id="cc-reset" onclick="ccReset()" style="display:none">↺ البدء من جديد</button>
    </div>
    <div id="cc-msg" style="margin-top:10px;display:none"></div>
    <div class="st" style="margin-top:18px">تجربة على رقمك قبل أولياء الأمور</div>
    <div class="ab ai" style="font-size:12.5px">تصل رقمك أنت الرسالة نفسها بأسماء طلاب حقيقيين، عبر خادم الواتساب نفسه وبالفواصل الزمنية نفسها. لا تُحتسب في الحملة، ولا تظهر في تقرير الرسائل، ولا تنتظر ساعات الإرسال.</div>
    <div style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;margin-top:8px">
      <div class="fg"><label class="fl">رقم جوالك</label><input type="tel" id="cc-test-phone" placeholder="05xxxxxxxx" dir="ltr" style="min-width:170px"></div>
      <div class="fg"><label class="fl">عدد الرسائل</label><select id="cc-test-count"><option value="1">رسالة واحدة</option><option value="3">3 رسائل — تجربة كاملة</option></select></div>
      <button class="btn bp1" id="cc-test-btn" onclick="ccTest()">🧪 إرسال التجربة</button>
      <button class="btn bp2" id="cc-test-stop" onclick="ccTestStop()" style="display:none">إلغاء التجربة</button>
    </div>
    <div id="cc-test-out" style="margin-top:10px"></div>
    <div style="margin-top:16px;font-size:12.5px;color:var(--mu);line-height:2">
      • رسالة واحدة لكل رقم؛ وليّ أمر أكثر من طالب تصله رسالة واحدة بأسمائهم.<br>
      • يجري الإرسال في الخلفية ولا يلزم إبقاء الصفحة مفتوحة، ويكمل في اليوم التالي تلقائياً.<br>
      • يلتزم بسقف الواتساب اليومي ويترك جزءاً منه لرسائل الغياب، فقد تستغرق الحملة عدة أيام.<br>
      • من عليه طلب استئذان أو عذر لم يُغلق يُؤجَّل حتى يُغلق طلبه، حتى لا يُحتسب ردّه موافقة.<br>
      • المستثنَون والمنقولون لا تصلهم الرسالة.<br>
      • ردود أولياء الأمور تصل جوال المدرسة مباشرة، ولا يسجّلها النظام.
    </div>
    <div id="cc-failed" style="margin-top:14px"></div>
  </div>
</div>

<div id="tab-circulars">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-scroll"></i> التعاميم والنشرات</h2>
    ''' + _circ_add_btn + '''
    <button class="btn bp2 bsm" onclick="loadCirculars()"><i class="fas fa-sync-alt"></i> تحديث</button>
  </div>
  
  <div id="circ-add" class="ip">
    <div class="section">
      <div class="st">إصدار تعميم جديد</div>
      <div class="fg2">
        <div class="fg"><label class="fl">العنوان</label><input type="text" id="ci-title" placeholder="..."></div>
        <div class="fg"><label class="fl">موجه إلى</label><select id="ci-target">
          <option value="all">الكل</option><option value="teacher">المعلمين</option>
          <option value="deputy">الوكلاء</option><option value="counselor">الموجهين</option></select></div>
        <div class="fg" style="grid-column:span 2"><label class="fl">نص التعميم / الملاحظات</label><textarea id="ci-content" rows="3" style="width:100%;padding:8px;border:1px solid #E2E8F0;border-radius:6px"></textarea></div>
        <div class="fg"><label class="fl">إرفاق ملف (PDF/صورة)</label><input type="file" id="ci-file"></div>
      </div>
      <div class="bg-btn">
        <button class="btn bp1" onclick="submitCircular()">🚀 إصدار ونشر</button>
        <button class="btn bp3" onclick="si(\'circulars\',\'circ-list\')">إلغاء</button>
      </div>
      <div id="ci-status" style="margin-top:10px"></div>
    </div>
  </div>

  <div id="circ-list" class="ip active">
    <div id="circ-container" class="loading">⏳ جارٍ التحميل...</div>
  </div>
</div>

<!-- ══ تبويب تقارير المعلمين (للمدير/الوكيل) ══ -->
<div id="tab-teacher_reports_admin">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-file-pdf"></i> تقارير المعلمين</h2>
    <span id="tra-badge" class="badge br" style="display:none;font-size:13px"></span>
    <button class="btn bp2 bsm" onclick="loadTeacherReportsAdmin()"><i class="fas fa-sync-alt"></i> تحديث</button>
  </div>
  <div class="section">
    <div class="tw">
      <table id="tra-table">
        <thead>
          <tr>
            <th>النوع</th>
            <th>العنوان</th>
            <th>المعلم</th>
            <th>التاريخ</th>
            <th>الحالة</th>
            <th>إجراء</th>
          </tr>
        </thead>
        <tbody id="tra-tbody">
          <tr><td colspan="6" style="text-align:center;color:var(--mu)">⏳ جارٍ التحميل...</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</div>



<div id="tab-partial_absence">
  <h2 class="pt"><i class="fas fa-running"></i> هروب واستئذان</h2>
  <div class="section">
    <p style="font-size:13px;color:#64748B;margin:0 0 14px">
      يعرض الطلاب الذين حضروا الحصص الأولى ثم غابوا في حصص لاحقة — قد يكونون هاربين أو مستأذنين.
    </p>
    <div style="display:flex;gap:12px;align-items:flex-end;flex-wrap:wrap;margin-bottom:14px">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="pa-date" style="width:auto"></div>
      <div class="fg">
        <label class="fl">اعتبر غائباً من الحصة</label>
        <select id="pa-min-period" style="width:auto">
          <option value="2">الثالثة فأكثر (حضر 1 و 2)</option>
          <option value="3">الرابعة فأكثر (حضر 1 و 2 و 3)</option>
          <option value="1">الثانية فأكثر (حضر 1 فقط)</option>
        </select>
      </div>
      <button class="btn bp1" onclick="loadPartialAbsences()">🔍 بحث</button>
    </div>
    <div id="pa-st" style="margin-bottom:10px"></div>
    <div id="pa-list"></div>
  </div>

  <div class="section" style="margin-top:16px;border-right:4px solid #dc2626">
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">
      <div class="st" style="color:#dc2626;margin:0">🏃 تقرير الهاربين — الشهر الحالي</div>
      <button class="btn bp3 bsm" onclick="printSec('pa-escaped-report')">🖨️ طباعة</button>
    </div>
    <div id="pa-escaped-report"><div class="ab ai" style="font-size:13px">⏳ جارٍ التحميل...</div></div>
  </div>
</div>



<!-- ══ تبويب تقارير المدرسة ══ -->
<div id="tab-school_reports">
  <div style="display:flex;align-items:center;gap:12px;margin-bottom:4px;flex-wrap:wrap">
    <h2 class="pt" style="margin:0"><i class="fas fa-folder-open"></i> تقارير المدرسة</h2>
    <button class="btn bp1 bsm" id="sr-refresh-btn" onclick="loadSchoolReports()"><i class="fas fa-sync-alt"></i> تحديث</button>
  </div>

  <!-- شبكة المجلدات -->
  <div id="sr-grid" class="section" style="margin-top:12px">
    <div id="sr-folders" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:18px;padding:4px"></div>
  </div>

  <!-- عرض الفئة -->
  <div id="sr-cat-view" style="display:none">
    <div style="display:flex;align-items:center;gap:10px;margin-bottom:14px;flex-wrap:wrap">
      <button class="btn bp1 bsm" onclick="srBack()"><i class="fas fa-arrow-right"></i> رجوع</button>
      <h2 class="pt" id="sr-cat-title" style="margin:0;font-size:18px"></h2>
      <span id="sr-cat-badge" style="font-size:12px;padding:3px 12px;border-radius:20px;font-weight:700;color:#fff"></span>
    </div>

    <!-- نموذج رفع تقرير -->
    <div id="sr-upload-section" class="section" style="border:2px dashed #93c5fd;background:#eff6ff;display:none">
      <h4 style="margin:0 0 12px;color:#1d4ed8"><i class="fas fa-cloud-upload-alt"></i> رفع تقرير جديد</h4>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
        <div>
          <label style="font-size:13px;font-weight:600;display:block;margin-bottom:4px">عنوان التقرير *</label>
          <input id="sr-title" class="inp" type="text" placeholder="مثال: تقرير الغياب الشهري">
        </div>
        <div>
          <label style="font-size:13px;font-weight:600;display:block;margin-bottom:4px">تاريخ التقرير *</label>
          <input id="sr-rdate" class="inp" type="date">
        </div>
      </div>
      <div style="margin-top:10px">
        <label style="font-size:13px;font-weight:600;display:block;margin-bottom:4px">وصف التقرير</label>
        <textarea id="sr-desc" class="inp" rows="2" placeholder="وصف مختصر للتقرير..."></textarea>
      </div>
      <div style="margin-top:10px">
        <label style="font-size:13px;font-weight:600;display:block;margin-bottom:4px">الملف *</label>
        <input id="sr-file" type="file" accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.jpg,.jpeg,.png">
        <div style="font-size:11px;color:#64748b;margin-top:3px">PDF, Word, Excel, PowerPoint, صور — الحد الأقصى 20MB</div>
      </div>
      <div style="margin-top:14px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <button class="btn bp2" onclick="srUpload()"><i class="fas fa-upload"></i> رفع التقرير</button>
        <span id="sr-upload-st" style="font-size:13px"></span>
      </div>
    </div>

    <!-- قائمة التقارير -->
    <div class="section" style="margin-top:14px">
      <div id="sr-list"><div style="text-align:center;color:var(--mu);padding:40px">جاري التحميل...</div></div>
    </div>
  </div>
</div>



<div id="tab-tardiness_recipients">
  <h2 class="pt"><i class="fas fa-users"></i> مستلمو رسائل التأخر</h2>
  <div class="section">
    <div id="recipients-list"><div class="loading">⏳</div></div>
    <div style="margin-top:14px" class="fg2">
      <div class="fg"><label class="fl">الاسم</label><input type="text" id="rec-name" placeholder="اسم المستلم"></div>
      <div class="fg"><label class="fl">الجوال</label><input type="tel" id="rec-phone" placeholder="05xxxxxxxx"></div>
      <div class="fg"><label class="fl">الدور</label><select id="rec-role"><option>مدير</option><option>وكيل</option><option>مشرف</option></select></div>
    </div>
    <button class="btn bp1" onclick="addRecipient()">+ إضافة مستلم</button>
    <div id="rec-st" style="margin-top:10px"></div>
  </div>
</div>

<div id="tab-teacher_gradebook">
  <h2 class="pt"><i class="fas fa-table"></i> دفتر المتابعة</h2>
  <div class="ab ai">💡 عمود الحضور يُحسب من سجل غياب المدرسة تلقائياً — لا تُعِد رصده هنا.</div>
  <div class="section">
    <div class="tt-bar">
      <div class="fg" style="min-width:220px">
        <label class="fl">المادة والفصل</label>
        <select id="tt-subj" onchange="ttLoad()"><option value="">— اختر —</option></select>
      </div>
      <div class="fg">
        <label class="fl">الفترة</label>
        <select id="tt-period" onchange="ttLoad()"></select>
      </div>
      <button class="tt-ico" onclick="ttWheel()" title="عجلة الأسماء — اختيار طالب عشوائياً">🎯</button>
      <button class="btn bp2 bsm" onclick="ttDistribution()"><i class="fas fa-sliders-h"></i> توزيع الدرجات</button>
      <button class="btn bp2 bsm" onclick="ttOptions()"><i class="fas fa-user-check"></i> الحضور والسلوك</button>
      <button class="btn bp2 bsm" onclick="ttPrint()"><i class="fas fa-print"></i> طباعة</button>
      <span style="flex:1"></span>
      <button class="btn bp1 bsm" onclick="ttSetupWizard()"><i class="fas fa-wand-magic-sparkles"></i> تجهيز الدفتر</button>
      <button class="btn bsm" onclick="ttResetDialog()" style="background:#FEF3C7;color:#92400E">تصفير الأرقام</button>
      <button class="btn bsm" onclick="ttDeleteSubject()" style="background:#FEE2E2;color:#991B1B">حذف المادة</button>
    </div>
    <div class="tt-views">
      <button class="tt-vb active" data-v="grid" onclick="ttSetView('grid')"><i class="fas fa-table-cells"></i> سجل المتابعة</button>
      <button class="tt-vb" data-v="students" onclick="ttSetView('students')"><i class="fas fa-users"></i> الطلاب</button>
      <button class="tt-vb" data-v="analysis" onclick="ttSetView('analysis')"><i class="fas fa-brain"></i> التحليل والمعالجة</button>
    </div>
    <div id="tt-body"><div class="tt-empty">اختر مادة، أو أسند مادةً جديدة للبدء.</div></div>
  </div>
</div>

<div id="tab-schedule_links">
  <h2 class="pt"><i class="fas fa-calendar-alt"></i> جدولة الروابط التلقائية</h2>
  <div class="ab ai">💡 الروابط تُرسل تلقائياً للمعلمين في بداية كل حصة</div>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">الفصل</label><select id="sch-cls"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">اليوم</label><select id="sch-day"><option value="0">الأحد</option><option value="1">الاثنين</option><option value="2">الثلاثاء</option><option value="3">الأربعاء</option><option value="4">الخميس</option></select></div>
      <div class="fg"><label class="fl">الحصة</label><select id="sch-per"><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5</option><option value="6">6</option><option value="7">7</option></select></div>
      <div class="fg"><label class="fl">المعلم</label><input type="text" id="sch-tch" placeholder="اسم المعلم"></div>
    </div>
    <button class="btn bp1" onclick="addScheduleItem()">+ إضافة</button>
    <div id="sch-st" style="margin-top:10px"></div>
  </div>
  <div class="section"><div class="st">الجدول الحالي</div><div id="sch-tbl"><div class="loading">⏳</div></div></div>
</div>

<div id="tab-student_mgmt">
  <h2 class="pt"><i class="fas fa-graduation-cap"></i> إدارة الطلاب</h2>
  <!-- الأسماء المشتركة بين الجنسين: تظهر وحدها عند وجودها، وتختفي
       تماماً في المدارس التي لا يعنيها الأمر. الحسم يُحفظ في
       gender_names.json فيبقى بعد كل استيراد — بخلاف نقلٍ يدوي يضيع. -->
  <div class="section" id="gn-box" style="display:none;border-right:4px solid #B45309">
    <div class="st" style="margin-bottom:6px">⚖️ أسماء تحتاج تحديد الجنس</div>
    <div style="font-size:12.5px;color:var(--mu);margin-bottom:12px;line-height:1.8">
      هذه أسماء يتسمّى بها الجنسان، فلم يُخمّنها النظام ووضع أصحابها مع جنس المدرسة.
      حدّد الجنس مرّة واحدة — <b>يبقى محفوظاً بعد كل استيراد</b>.
    </div>
    <div id="gn-list"></div>
    <div id="gn-st" style="margin-top:10px;font-size:13px"></div>
  </div>
  <div class="section">
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:14px">
      <div class="fg" style="flex:1;min-width:200px"><label class="fl">بحث</label><input type="text" id="sm-q" placeholder="اسم أو رقم الطالب..." oninput="filterStudents()"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="sm-cls" onchange="filterStudents()"><option value="">الكل</option></select></div>
    </div>
    <div id="sm-sum" style="margin-bottom:10px"></div>
    <div class="tw"><table>
      <thead><tr><th>رقم الهوية</th><th>الرقم الأكاديمي</th><th>الاسم</th><th>الصف / الفصل</th><th>الجوال</th><th>تعديل</th></tr></thead>
      <tbody id="sm-table"></tbody></table></div>
  </div>
</div>

<div id="tab-messages_report">
  <h2 class="pt"><i class="fas fa-comment-dots"></i> تقرير الرسائل المُرسَلة</h2>
  <div class="section">
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end">
      <div class="fg"><label class="fl">من تاريخ</label><input type="date" id="mr-from"></div>
      <div class="fg"><label class="fl">إلى تاريخ</label><input type="date" id="mr-to"></div>
      <div class="fg"><label class="fl">النوع</label><select id="mr-type">
        <option value="">الكل</option><option value="absence">الغياب</option>
        <option value="tardiness">التأخر</option><option value="contact_confirm">تأكيد الرقم</option></select></div>
      <div class="fg"><label class="fl">الحالة</label><select id="mr-status">
        <option value="">الكل</option><option value="success">ناجحة</option>
        <option value="failed">فاشلة</option></select></div>
      <div class="fg"><label class="fl">الفصل</label><select id="mr-cls"><option value="">الكل</option></select></div>
      <button class="btn bp1" onclick="loadMsgReport()">🔍 عرض</button>
      <button class="btn bp2" onclick="printMsgReport()">🖨️ طباعة</button>
      <!-- الرقم المعطوب يتكرّر في التقرير كل يوم ويختلط بمئات الناجحة،
           فتُطارده المدرسة ولا تُصلحه. هنا يُجمَع مرّةً ليُصحَّح في نور. -->
      <button class="btn bp2" onclick="loadBadNumbers()">🔧 أرقام تحتاج تصحيح</button>
    </div>
    <div style="margin-top:8px;font-size:12px;color:#6B7280">
      اختصارات: <a href="#" onclick="mrQuick(0);return false">اليوم</a> ·
      <a href="#" onclick="mrQuick(6);return false">آخر ٧ أيام</a> ·
      <a href="#" onclick="mrQuick(29);return false">آخر ٣٠ يوماً</a>
    </div>
    <!-- بلا هذه الملاحظة كان الرقمان يبدوان متناقضَين: التقرير ١٣ رسالة
         وعدّاد اللوحة ١٣٧. الأول رسائل أولياء الأمور وحدها، والثاني كل
         ما خرج من رقم الواتساب. التفصيل في بطاقة الواتساب باللوحة. -->
    <div style="margin-top:10px;font-size:12px;color:#6B7280;
                background:#F8FAFC;border-right:3px solid #0C2E56;
                padding:8px 10px;border-radius:6px;line-height:1.7">
      هذا التقرير يعرض <b>رسائل أولياء الأمور</b> (الغياب والتأخر) وحدها.
      أما عدّاد «أُرسل اليوم» في لوحة المراقبة فيشمل <b>كل</b> ما يخرج من
      رقم الواتساب — روابط الحصص والإشعارات والتحويلات وغيرها — ولذلك
      يكون أكبر. توزيعه بالتفصيل في بطاقة الواتساب بلوحة المراقبة.
    </div>
    <div id="mr-st" style="margin-top:10px"></div>
  </div>
  <div id="mr-out"></div>
</div>

<div id="tab-teachers_mgmt">
  <h2 class="pt"><i class="fas fa-chalkboard-teacher"></i> إدارة الطاقم</h2>
  <!-- ‏tm-screen شاشة واحدة يتشارك فيها تبويبا المعلمين والإداريين،
       ينقلها JS بين الحاويتين. نسختان متطابقتان كانتا ستفترقان عند
       أول تعديل فيصير لكل تبويب سلوك مختلف بلا سبب. -->
  <div id="tm-screen">
  <div class="section">
    <h3 style="margin:0 0 10px;color:#0C2E56;font-size:15px">📥 استيراد من نور</h3>
    <div class="ab ai">📌 ارفع ملفات نور واحداً بعد الآخر — المعلمين والإداريين والموجهين.
      كل ملف <b>يُضاف ولا يمحو ما قبله</b>، وكلٌّ تذهب لوظيفتها تلقائياً.</div>
    <input type="file" id="tm-file" accept=".xlsx,.xls">
    <button class="btn bp1" style="margin-top:12px" onclick="importStaffFile()">📥 استيراد</button>
    <div id="tm-imp-st" style="margin-top:10px"></div>
  </div>
  <div class="section">
    <h3 style="margin:0 0 10px;color:#0C2E56;font-size:15px">➕ إضافة عضو للطاقم / تعديل بياناته</h3>
    <div class="fg2">
      <div class="fg"><label class="fl">اسم المعلم</label><input type="text" id="tm-name" placeholder="الاسم الكامل"></div>
      <div class="fg"><label class="fl">رقم الجوال</label><input type="tel" id="tm-phone" placeholder="05xxxxxxxx"></div>
      <div class="fg"><label class="fl">التخصص</label><input type="text" id="tm-subject" placeholder="رياضيات"></div>
      <div class="fg"><label class="fl">رقم الهوية (اختياري)</label><input type="text" id="tm-nid" placeholder="10xxxxxxxx"></div>
      <div class="fg"><label class="fl">الوظيفة</label>
        <select id="tm-job">
          <option value="teacher">معلم</option>
          <option value="staff">إداري</option>
          <option value="counselor">موجه طلابي</option>
        </select></div>
    </div>
    <input type="hidden" id="tm-orig">
    <button class="btn bp1" onclick="saveTeacherRec()">💾 حفظ</button>
    <button class="btn bp2" onclick="resetTeacherForm()">مسح الحقول</button>
    <div id="tm-st" style="margin-top:10px"></div>
  </div>
  <div class="section">
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:12px">
      <div class="fg" style="flex:1;min-width:200px"><label class="fl">بحث</label><input type="text" id="tm-q" placeholder="اسم أو تخصص..." oninput="renderTeachersTbl()"></div>
      <div id="tm-sum"></div>
    </div>
    <div id="tm-jobs" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
      <button class="btn bsm bp1" data-j="" onclick="tmSetJob('')">الكل</button>
      <button class="btn bsm bp2" data-j="teacher" onclick="tmSetJob('teacher')">المعلمين</button>
      <button class="btn bsm bp2" data-j="staff" onclick="tmSetJob('staff')">الإداريين</button>
      <button class="btn bsm bp2" data-j="counselor" onclick="tmSetJob('counselor')">الموجهين</button>
    </div>
    <div class="tw"><table>
      <thead><tr><th>#</th><th>الاسم</th><th>الوظيفة</th><th>الجوال</th><th>التخصص</th><th>إجراءات</th></tr></thead>
      <tbody id="tm-table"></tbody></table></div>
  </div>
  </div>
</div>

<div id="tab-admins_mgmt">
  <h2 class="pt"><i class="fas fa-user-tie"></i> إدارة الإداريين</h2>
  <div class="ab ai">📌 بعض الإداريين يؤدّون أدواراً على النظام (رصد الغياب وغيره) —
    أنشئ لهم حسابات من <b>المستخدمون</b> بعد إضافتهم هنا.</div>
  <!-- شاشة الطاقم تُنقل إلى هنا عند فتح التبويب، مُرشَّحةً على الإداريين -->
</div>

<div id="tab-add_student">
  <h2 class="pt"><i class="fas fa-user-plus"></i> إضافة طالب</h2>
  <div class="it">
    <button class="itb active" onclick="si('add_student','as-man')">يدوي</button>
    <button class="itb" onclick="si('add_student','as-xl')">Excel</button>
    <button class="itb" onclick="si('add_student','as-noor')">نور</button>
  </div>
  <div id="as-man" class="ip active">
    <div class="section">
      <div class="fg2">
        <div class="fg"><label class="fl">رقم الهوية</label><input type="text" id="as-id" placeholder="10xxxxxxxxx"></div>
        <div class="fg"><label class="fl">الاسم الكامل</label><input type="text" id="as-name"></div>
        <div class="fg"><label class="fl">الصف</label><select id="as-level"><option>أول ثانوي</option><option>ثاني ثانوي</option><option>ثالث ثانوي</option></select></div>
        <div class="fg"><label class="fl">الفصل</label><select id="as-cls"><option value="">اختر</option></select></div>
        <div class="fg"><label class="fl">جوال ولي الأمر</label><input type="tel" id="as-phone" placeholder="05xxxxxxxx"></div>
      </div>
      <button class="btn bp1" onclick="addStudentManual()">+ إضافة</button>
      <div id="as-st" style="margin-top:10px"></div>
    </div>
  </div>
  <div id="as-xl" class="ip">
    <div class="section">
      <div class="ab ai">📌 Excel بأعمدة: رقم الهوية، الاسم، الصف، الفصل، جوال ولي الأمر</div>
      <input type="file" id="as-xl-file" accept=".xlsx,.xls">
      <button class="btn bp1" style="margin-top:12px" onclick="importExcel()">📥 استيراد</button>
      <div id="as-xl-st" style="margin-top:10px"></div>
    </div>
  </div>
  <div id="as-noor" class="ip">
    <div class="section">
      <div class="ab ai">📌 صدّر ملف الطلاب من نظام نور ثم ارفعه هنا</div>
      <input type="file" id="as-noor-file" accept=".xlsx,.xls">
      <button class="btn bp1" style="margin-top:12px" onclick="previewNoor()">🔍 معاينة التغييرات قبل الاستيراد</button>
      <div id="as-noor-st" style="margin-top:10px"></div>
    </div>
    <div id="np-wrap" class="section" style="display:none">
      <h3 style="margin:0 0 10px;color:#0C2E56;font-size:15px">📋 التغييرات المتوقّعة</h3>
      <div id="np-sum" style="display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px"></div>
      <div class="ab ai" style="margin-bottom:12px">
        🔒 <b>الأرقام الأكاديمية المولّدة سابقاً لا تُمَس.</b> كل طالب يحتفظ برقمه أينما نُقل،
        فتبقى بصمات جهاز الحضور مرتبطة به. التوليد يقع على <b>الطلاب الجدد فقط</b>.
      </div>
      <div id="np-lists"></div>
      <div style="margin-top:14px;padding-top:12px;border-top:1px solid #E5E9F0">
        <label style="display:block;margin-bottom:7px;font-size:13px">
          <input type="checkbox" id="np-moves" checked style="vertical-align:middle"> نقل الطلاب إلى صفوفهم الجديدة</label>
        <label style="display:block;margin-bottom:7px;font-size:13px">
          <input type="checkbox" id="np-add" checked style="vertical-align:middle"> إضافة الطلاب الجدد</label>
        <label style="display:block;margin-bottom:7px;font-size:13px">
          <input type="checkbox" id="np-gen" checked style="vertical-align:middle"> توليد أرقام أكاديمية <b>للجدد فقط</b></label>
        <label style="display:block;margin-bottom:10px;font-size:13px;color:#B91C1C">
          <input type="checkbox" id="np-rm" style="vertical-align:middle"> حذف من ليسوا في الملف (غير موصى به)</label>
        <button class="btn bp1" onclick="applyNoorImport()">✅ تطبيق الاستيراد</button>
        <button class="btn bp2" onclick="cancelNoorImport()">إلغاء</button>
        <div id="np-st" style="margin-top:10px"></div>
      </div>
    </div>
  </div>
</div>

<div id="tab-class_naming">
  <h2 class="pt"><i class="fas fa-school"></i> إدارة الفصول</h2>
  <div class="section"><div id="cn-list"><div class="loading">⏳</div></div></div>
</div>

<div id="tab-phones">
  <h2 class="pt"><i class="fas fa-mobile-alt"></i> إدارة أرقام الجوالات</h2>
  <div class="section" id="phup">
    <div class="st">📥 تحديث الجوالات من ملف نور</div>
    <div class="ab ai" style="margin-bottom:10px">يطابق كل طالب برقم هويته ويغيّر <b>الجوال وحده</b> — لا يضيف ولا يحذف ولا ينقل، والرقم الأكاديمي والبصمة كما هي. والجوال الفارغ في الملف لا يمحو جوالاً قائماً.</div>
    <input type="file" id="phup-file" accept=".xlsx,.xls">
    <button class="btn bp1" style="margin-top:10px" onclick="previewPhones()">🔍 معاينة التغييرات</button>
    <div id="phup-st" style="margin-top:10px"></div>
    <div id="phup-wrap" style="display:none;margin-top:12px">
      <div id="phup-sum" style="display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px"></div>
      <div id="phup-list"></div>
      <button class="btn bp1" style="margin-top:10px" onclick="applyPhones()">✅ تطبيق التحديث</button>
      <button class="btn bp2" style="margin-top:10px" onclick="cancelPhones()">إلغاء</button>
    </div>
  </div>
  <div class="section">
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:14px">
      <div class="fg" style="flex:1"><label class="fl">بحث</label><input type="text" id="ph-q" placeholder="اسم أو جوال..." oninput="filterStudents()"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="ph-cls" onchange="filterStudents()"><option value="">الكل</option></select></div>
    </div>
    <div class="tw"><table>
      <thead><tr><th>الطالب</th><th>الفصل</th><th>رقم الجوال</th><th>تعديل</th></tr></thead>
      <tbody id="ph-table"></tbody></table></div>
  </div>
</div>

<div id="tab-parent_calls_board">
  <h2 class="pt"><i class="fas fa-bell"></i> مناداة أولياء الأمور</h2>

  <div class="section">
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end">
      <div class="fg" style="max-width:200px"><label class="fl">التاريخ</label>
        <input type="date" id="pcb-date"></div>
      <div class="fg" style="max-width:220px"><label class="fl">الفصل</label>
        <select id="pcb-cls"><option value="">كل الفصول</option></select></div>
      <div class="fg" style="max-width:260px"><label class="fl">بحث باسم الطالب</label>
        <input type="text" id="pcb-q" placeholder="اكتب جزءاً من الاسم" oninput="pcbRender()"></div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <button class="btn bp4" onclick="pcbLoad()"><i class="fas fa-sync"></i> تحديث</button>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:13px">
          <input type="checkbox" id="pcb-auto" checked> تحديث تلقائي
        </label>
        <label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:13px">
          <input type="checkbox" id="pcb-sound" onchange="pcbSoundToggle()"> تنبيه صوتي
        </label>
        <button class="btn bp3" style="padding:4px 10px;font-size:12px" onclick="pcbTestSound()">
          اختبار الصوت</button>
        <span id="pcb-sound-hint" style="font-size:11.5px;color:#ef6c00"></span>
      </div>
    </div>
    <div id="pcb-counts" style="margin-top:12px"></div>
  </div>

  <div class="section">
    <div id="pcb-orphan"></div>
    <div id="pcb-table"></div>
  </div>

  <div class="section">
    <div class="st">الأكثر استفادة من الخدمة</div>
    <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;margin-bottom:10px">
      <div class="fg" style="max-width:180px"><label class="fl">من</label><input type="date" id="pcb-from"></div>
      <div class="fg" style="max-width:180px"><label class="fl">إلى</label><input type="date" id="pcb-to"></div>
      <button class="btn bp3" onclick="pcbStats()">عرض</button>
    </div>
    <div id="pcb-stats"></div>
  </div>
</div>

<div id="tab-noor_export">
  <h2 class="pt"><i class="fas fa-cloud-upload-alt"></i> تصدير نور</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="noor-date"></div>
      <div class="fg"><label class="fl">الفصل</label><select id="noor-cls"><option value="">كل الفصول</option></select></div>
    </div>
    <div class="bg-btn">
      <button class="btn bp4" onclick="exportNoor()"><i class="fas fa-file-download"></i> تصدير Excel لنور</button>
    </div>
    <div id="noor-st" style="margin-top:10px"></div>
  </div>
  <div class="section">
    <div class="st">التصدير التلقائي</div>
    <div class="fg2">
      <div class="fg"><label class="fl">وقت التصدير</label><input type="time" id="noor-time" value="13:00"></div>
      <div class="fg" style="justify-content:flex-end;align-items:flex-end">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer"><input type="checkbox" id="noor-auto"> تفعيل التصدير التلقائي</label>
      </div>
    </div>
    <button class="btn bp1" onclick="saveNoorCfg()">💾 حفظ</button>
  </div>
</div>

<div id="tab-madrasati_sync">
  <h2 class="pt"><i class="fas fa-graduation-cap"></i> الترحيل الآلي إلى منصة مدرستي</h2>
  <div class="section">
    <div class="fg2">
      <div class="fg"><label class="fl">التاريخ</label><input type="date" id="mad-date"></div>
      <div class="fg"><label class="fl">الحصة</label>
        <select id="mad-period">
          <option value="1">الحصة الأولى</option>
          <option value="2">الحصة الثانية</option>
          <option value="3">الحصة الثالثة</option>
          <option value="4">الحصة الرابعة</option>
          <option value="5">الحصة الخامسة</option>
          <option value="6">الحصة السادسة</option>
          <option value="7">الحصة السابعة</option>
        </select>
      </div>
    </div>
    <div style="margin:10px 0;display:flex;gap:14px;flex-wrap:wrap;align-items:center">
      <strong style="font-size:13px">حالة الغياب:</strong>
      <label style="cursor:pointer"><input type="radio" name="mad-excuse" value="excused" checked> بعذر (الافتراضي)</label>
      <label style="cursor:pointer"><input type="radio" name="mad-excuse" value="unexcused"> بدون عذر</label>
      <label style="cursor:pointer"><input type="radio" name="mad-excuse" value="auto"> حسب سجل الأعذار في درب الطلاب</label>
    </div>
    <div style="font-size:12px;color:#64748b;margin-bottom:10px">
      المصدر الأساسي: الغياب الصباحي أو البصمة (وإدخال المعلم كبديل). الأصل: الجميع حاضر والترحيل للغائبين فقط.
    </div>
    <div class="bg-btn" style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn bp4" onclick="madrasatiPreview()"><i class="fas fa-search"></i> معاينة الحصة</button>
      <button class="btn bp1" onclick="madrasatiRun(null)"><i class="fas fa-paper-plane"></i> ترحيل غياب الحصة إلى مدرستي</button>
      <button class="btn bp3" onclick="madrasatiRetryFailed()"><i class="fas fa-redo"></i> إعادة المحاولة للفاشلين</button>
    </div>
    <div id="mad-st" style="margin-top:10px"></div>
    <div class="tw" style="margin-top:12px">
      <table>
        <thead><tr><th>المعلم</th><th>الفصل</th><th>الغائبون</th><th>المصدر</th><th>حساب مدرستي</th><th>نتيجة الترحيل</th></tr></thead>
        <tbody id="mad-table"></tbody>
      </table>
    </div>
  </div>
  <div class="section">
    <div class="st">ربط حساب معلم في مدرستي (مرة واحدة)</div>
    <div class="fg2">
      <div class="fg"><label class="fl">اسم المعلم</label><select id="mad-tch-sel"></select></div>
      <div class="fg"><label class="fl">إيميل مدرستي</label><input type="email" id="mad-tch-email" placeholder="example@moe.edu.sa"></div>
      <div class="fg"><label class="fl">كلمة المرور</label><input type="password" id="mad-tch-pw" placeholder="••••••••"></div>
    </div>
    <button class="btn bp1" onclick="madrasatiSaveTeacher()">💾 حفظ بيانات المعلم (مشفّرة)</button>
    <div id="mad-acc-st" style="margin-top:8px"></div>
  </div>
</div>

<div id="tab-madrasati_my_account">
  <h2 class="pt"><i class="fas fa-key"></i> ربط حساب منصة مدرستي</h2>
  <div class="section">
    <p style="font-size:13px;color:#475569;margin-bottom:12px">
      أدخل بيانات دخولك لمنصة مدرستي مرة واحدة فقط؛ تُشفّر محلياً على جهاز المدرسة لتتولى المدرسة رصد غياب حصصك نيابةً عنك.
    </p>
    <div id="mad-my-info" style="margin-bottom:12px"></div>
    <div class="fg2">
      <div class="fg"><label class="fl">إيميل مدرستي</label><input type="email" id="mad-my-email" placeholder="example@moe.edu.sa"></div>
      <div class="fg"><label class="fl">كلمة المرور</label><input type="password" id="mad-my-pw" placeholder="••••••••"></div>
    </div>
    <div class="bg-btn" style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn bp1" onclick="madrasatiSaveMyAccount()">💾 حفظ وربط الحساب</button>
      <button class="btn bp4" onclick="madrasatiTestMyAccount()">🔐 اختبار الدخول وحفظ الجلسة</button>
    </div>
    <div id="mad-my-st" style="margin-top:10px"></div>
  </div>
</div>

<div id="tab-results">
  <h2 class="pt"><i class="fas fa-medal"></i> نشر نتائج الطلاب</h2>
  <div class="it">
    <button class="itb active" onclick="si('results','res-up')">رفع النتائج</button>
    <button class="itb" onclick="si('results','res-ls');loadResults()">قائمة النتائج</button>
  </div>
  <div id="res-up" class="ip active">
    <div class="section">
      <div class="fg2">
        <div class="fg"><label class="fl">العام الدراسي</label><input type="text" id="res-year" placeholder="1446"></div>
        <div class="fg"><label class="fl">ملف PDF</label><input type="file" id="res-pdf" accept=".pdf"></div>
      </div>
      <button class="btn bp1" onclick="uploadResults()">📤 رفع</button>
      <div id="res-up-st" style="margin-top:10px"></div>
    </div>
  </div>
  <div id="res-ls" class="ip">
    <div class="section">
      <div class="fg"><label class="fl">بحث</label><input type="text" id="res-q" placeholder="اسم أو رقم هوية..."></div>
      <div class="tw" style="margin-top:14px"><table>
        <thead><tr><th>رقم الهوية</th><th>الطالب</th><th>الصف</th><th>العام</th><th>المعدل</th><th>عرض</th></tr></thead>
        <tbody id="res-table"></tbody></table></div>
    </div>
  </div>
</div>

<div id="tab-counselor">
  <h2 class="pt"><i class="fas fa-brain"></i> الموجّه الطلابي</h2>
  <div class="it">
    <button class="itb active" onclick="si('counselor','co-main');loadCounselorList();">📋 قائمة المحوّلين</button>
    <button class="itb" onclick="si('counselor','co-ses')">📝 تسجيل جلسة</button>
    <button class="itb" onclick="si('counselor','co-add')">➕ إضافة يدوية</button>
    <button class="itb" onclick="si('counselor','co-inq');loadCounselorInquiries()">📬 خطابات الاستفسار</button>
  </div>

  <!-- ── قائمة المحوّلين الموحَّدة (مرآة للتطبيق المكتبي) ── -->
  <div id="co-main" class="ip active">
    <div class="section">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px">
        <input type="text" id="co-search" placeholder="🔍 ابحث باسم/فصل/رقم..." oninput="filterCounselorList()" style="flex:1;min-width:200px">
        <button class="btn bp1 bsm" onclick="loadCounselorList()"><i class="fas fa-sync-alt"></i> تحديث</button>
        <button class="btn bp4 bsm" onclick="exportTbl('co-main-tbl','الموجّه_الطلابي')"><i class="fas fa-file-download"></i> Excel</button>
      </div>
      <div id="co-main-info" style="margin-bottom:10px"></div>
      <div id="co-main-st" style="margin-bottom:8px"></div>
      <div class="tw"><table>
        <thead><tr>
          <th>الرقم</th><th>اسم الطالب</th><th>الفصل</th>
          <th>الغياب</th><th>التأخر</th><th>آخر إجراء</th><th>إجراءات</th>
        </tr></thead>
        <tbody id="co-main-tbl"></tbody>
      </table></div>
    </div>
  </div>

  <!-- ── تسجيل جلسة إرشادية ── -->
  <div id="co-ses" class="ip">
    <div class="section">
      <div class="st">📝 تسجيل جلسة إرشادية</div>
      <div class="fg2">
        <div class="fg"><label class="fl">التاريخ</label><input type="date" id="co-date"></div>
        <div class="fg"><label class="fl">الفصل</label><select id="co-cls" onchange="loadClsForCo()"><option value="">اختر</option></select></div>
        <div class="fg"><label class="fl">الطالب</label><select id="co-stu"><option value="">اختر</option></select></div>
        <div class="fg"><label class="fl">السبب</label><select id="co-reason"><option>غياب</option><option>تأخر</option><option>سلوك</option><option>أكاديمي</option><option>أخرى</option></select></div>
        <div class="fg" style="grid-column:1/-1"><label class="fl">الملاحظات</label><textarea id="co-notes" placeholder="تفاصيل الجلسة..."></textarea></div>
        <div class="fg"><label class="fl">الإجراء المتخذ</label><input type="text" id="co-action"></div>
      </div>
      <button class="btn bp1" onclick="saveCouSession()">💾 حفظ الجلسة</button>
      <div id="co-st" style="margin-top:10px"></div>
    </div>
    <div class="section"><div class="st">آخر الجلسات</div><div class="tw">
      <table><thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>السبب</th><th>الإجراء</th></tr></thead>
      <tbody id="co-ses-tbl"></tbody></table></div></div>
  </div>

  <!-- ── إضافة طالب يدوياً للموجّه ── -->
  <div id="co-add" class="ip">
    <div class="section">
      <div class="st">➕ إضافة طالب لقائمة الموجّه يدوياً</div>
      <div class="fg2">
        <div class="fg"><label class="fl">الفصل</label><select id="coa-cls" onchange="loadClsForCoAdd()"><option value="">اختر</option></select></div>
        <div class="fg"><label class="fl">الطالب</label><select id="coa-stu"><option value="">اختر</option></select></div>
        <div class="fg"><label class="fl">سبب الإضافة</label><select id="coa-reason"><option>غياب</option><option>تأخر</option><option>سلوك</option><option>أكاديمي</option><option>أخرى</option></select></div>
        <div class="fg" style="grid-column:1/-1"><label class="fl">ملاحظات</label><textarea id="coa-notes" placeholder="ملاحظات إضافية..."></textarea></div>
      </div>
      <button class="btn bp1" onclick="addCounselorManual(false)">✅ إضافة للموجّه</button>
      <div id="coa-st" style="margin-top:10px"></div>
    </div>
  </div>
  <!-- ── خطابات الاستفسار الأكاديمي ── -->
  <div id="co-inq" class="ip">
    <div class="section">
      <div class="st">📩 توجيه خطاب استفسار لمعلم</div>
      <div class="fg2">
        <div class="fg"><label class="fl">التاريخ</label><input type="date" id="coinq-date"></div>
        <div class="fg"><label class="fl">المعلم</label><select id="coinq-teacher"><option value="">اختر المعلم</option></select></div>
        <div class="fg"><label class="fl">الفصل</label><input type="text" id="coinq-class" placeholder="مثال: الأول ثانوي - أ"></div>
        <div class="fg"><label class="fl">المادة</label><input type="text" id="coinq-subject"></div>
        <div class="fg"><label class="fl">الطالب (أو "الكل")</label><input type="text" id="coinq-student" value="الكل"></div>
      </div>
      <button class="btn bp1" onclick="sendCounselorInquiry()">📤 إرسال الخطاب</button>
      <div id="coinq-st" style="margin-top:10px"></div>
    </div>
    <div class="section">
      <div class="st">📜 سجل الخطابات والردود</div>
      <div class="tw"><table>
        <thead><tr><th>التاريخ</th><th>المعلم</th><th>الفصل</th><th>المادة</th><th>الحالة</th><th>التفاصيل</th></tr></thead>
        <tbody id="coinq-tbl"></tbody>
      </table></div>
    </div>
  </div>
</div>

<div id="tab-school_settings">
  <h2 class="pt"><i class="fas fa-university"></i> إعدادات المدرسة</h2>
  <div class="it">
    <button class="itb active" onclick="si('school_settings','ss-gen')">عام</button>
    <button class="itb" onclick="si('school_settings','ss-day')">الدوام والتأخر</button>
    <button class="itb" onclick="si('school_settings','ss-msg')">الرسائل</button>
    <button class="itb" onclick="si('school_settings','ss-wa')">واتساب</button>
    <button class="itb" onclick="si('school_settings','ss-adv')">متقدم</button>
  </div>
  <div id="ss-gen" class="ip active">
    <div class="section">
      <div class="fg2">
        <div class="fg"><label class="fl">اسم المدرسة</label><input type="text" id="ss-name"></div>
        <div class="fg"><label class="fl">نوع المدرسة</label><select id="ss-gender"><option value="boys">بنين</option><option value="girls">بنات</option></select></div>
        <div class="fg"><label class="fl">عتبة الإشعارات (أيام)</label><input type="number" id="ss-thr" value="5" min="1"></div>
        <!-- ابتدائية البنات تضمّ أولاداً في الصفوف الأولى ولكلٍّ فصله،
             لكن نور يُصدّرهم في فصل واحد ولا يُصدّر الجنس. مطفأ
             افتراضياً: مدرسةٌ خالصة الجنس تشغيلُه يشطر فصولها بلا سبب. -->
        <div class="fg" style="grid-column:1/-1">
          <label class="fl" style="display:flex;align-items:center;gap:8px;cursor:pointer">
            <input type="checkbox" id="ss-splitgen" style="width:16px;height:16px;cursor:pointer">
            <!-- لا تُستعمل «الطلاب» هنا: وسيط التأنيث يحوّلها إلى
                 «الطالبات» فتصير الجملة متناقضة في مدرسة بنات -->
            <span>فصل الأولاد عن البنات في فصول مستقلة عند استيراد كشف نور</span>
          </label>
          <div style="font-size:12px;color:var(--mu);margin-top:5px;line-height:1.7">
            للابتدائيات التي تضمّ أولاداً في الصفوف الأولى. يُستنتج الجنس من الاسم،
            والفصل الخالص لا يُشطر. الاسم الذي لا يُعرف جنسه يبقى مع جنس المدرسة
            ويُسجَّل في <code>data/gender_names.json</code> لتصحيحه.
          </div>
        </div>
        <div class="fg"><label class="fl">عدد الحصص اليومية</label><input type="number" id="ss-per" value="7" min="1" max="10"></div>
      </div>
      <button class="btn bp1" onclick="saveSchoolSettings()">💾 حفظ</button>
      <div id="ss-st" style="margin-top:10px"></div>
    </div>
    <!-- ── مراحل الجهاز — يظهر فقط في كيان بمرحلتين ── -->
    <div class="section" id="ss-stages-box" style="display:none">
      <div class="st">🏫 مراحل هذا الجهاز</div>
      <div class="ab ai">📌 لكل مرحلة بياناتها ورابطها ومستخدموها — معزولة تماماً عن الأخرى.</div>
      <div id="ss-stages"></div>
    </div>
  </div>
  <div id="ss-day" class="ip">
    <div class="section">
      <div class="st">⏰ بداية الدوام واحتساب التأخر</div>
      <div class="ab ai">📌 على بداية الدوام (للتوقيت المختار) ودقائق السماح يُحسب التأخر — في التسجيل اليدوي وفي جهاز البصمة معاً، ومنها تذكر رسالة التأخر بداية الدوام.</div>
      <div class="fg" style="margin-bottom:6px"><label class="fl">التوقيت الحالي</label>
        <div style="display:flex;gap:22px;align-items:center;padding:6px 0">
          <label style="display:flex;gap:6px;align-items:center;cursor:pointer;font-weight:600"><input type="radio" name="sd-season" value="summer" onchange="sdSeason()"> ☀️ صيفي</label>
          <label style="display:flex;gap:6px;align-items:center;cursor:pointer;font-weight:600"><input type="radio" name="sd-season" value="winter" onchange="sdSeason()"> ❄️ شتوي</label>
        </div></div>
      <div class="fg2">
        <div class="fg"><label class="fl">بداية الدوام — الصيفي</label>
          <input type="time" id="sd-start-summer" onchange="sdSeason()"></div>
        <div class="fg"><label class="fl">بداية الدوام — الشتوي</label>
          <input type="time" id="sd-start-winter" onchange="sdSeason()"></div>
        <div class="fg"><label class="fl">دقائق السماح بعد البداية</label>
          <input type="number" id="sd-grace" min="0" max="60" value="0" onchange="sdPreview()"></div>
      </div>
      <input type="hidden" id="sd-start">
      <div id="sd-preview" style="margin:10px 0;font-size:13.5px"></div>
      <div class="st" style="margin-top:16px">أوقات الحصص</div>
      <div class="fg" style="max-width:220px"><label class="fl">عدد الحصص اليومية</label>
        <input type="number" id="sd-count" min="1" max="12" onchange="sdBuildPeriods()"></div>
      <div id="sd-periods" style="display:flex;gap:10px;flex-wrap:wrap;margin-top:10px"></div>
      <button class="btn bp1" style="margin-top:14px" onclick="saveDaySettings()">💾 حفظ</button>
      <div id="sd-st" style="margin-top:10px"></div>
    </div>
  </div>
  <div id="ss-msg" class="ip">
    <div class="section">
      <div class="st">قالب رسالة الغياب</div>
      <textarea id="ss-abs-tpl" rows="4" placeholder="{school_name} {student_name} {date} {guardian} {son}"></textarea>
      <div class="st" style="margin-top:14px">قالب رسالة التأخر</div>
      <textarea id="ss-tard-tpl" rows="4" placeholder="{student_name} {minutes_late} {date} {start_time}"></textarea>
      <div style="font-size:12px;color:#64748b;margin-top:6px;line-height:1.9">المتغيّرات: {student_name} اسم الطالب · {minutes_late} دقائق التأخر من بداية الدوام الرسمية · {date} التاريخ · <b>{start_time}</b> بداية الدوام الرسمية من «بداية الدوام واحتساب التأخر» — تتغيّر وحدها مع التوقيت الشتوي والصيفي، ولا يدخلها السماح · <b>{arrival_time}</b> وقت الحضور</div>
      <button class="btn bp1" style="margin-top:12px" onclick="saveMsgTemplates()">💾 حفظ القوالب</button>
    </div>
  </div>
  <div id="ss-wa" class="ip">
    <div class="section">
      <div class="st">إعدادات خادم واتساب</div>
      <div id="wa-ind" class="ab ai">🔄 جارٍ الفحص...</div>
      <div class="fg2"><div class="fg"><label class="fl">المنفذ (Port)</label><input type="number" id="wa-port" value="3000"></div></div>
      <div class="bg-btn">
        <button class="btn bp1" onclick="checkWA()">🔍 فحص</button>
        <button class="btn bp4" onclick="alert('تشغيل الخادم — يعمل محلياً فقط')">▶️ تشغيل</button>
      </div>
      <p style="margin:14px 0 8px;font-size:13px;color:var(--mu)">الإرسال من جهاز المدرسة أو من الخادم السحابي، ورمز الربط: في صفحة «ربط واتساب».</p>
      <a class="btn bp1" href="/web/whatsapp-connect" target="_blank" style="text-decoration:none">☁️ مزوّد الواتساب وربطه</a>
    </div>
  </div>
  <div id="ss-adv" class="ip">
    <div class="section">
      <div class="fg2">
        <div class="fg"><label class="fl">الرابط العام</label><input type="text" id="ss-url" placeholder="https://..."></div>
        <div class="fg"><label class="fl">جوال مستلم التقرير اليومي</label><input type="tel" id="ss-rpt-phone"></div>
        <div class="fg"><label class="fl">وقت إرسال التقرير</label><input type="time" id="ss-rpt-time" value="14:00"></div>
      </div>
      <button class="btn bp1" onclick="saveAdvSettings()">💾 حفظ</button>
    </div>
    <div class="section" style="border:2px solid #dc2626;border-radius:10px;margin-top:16px">
      <div class="st" style="color:#dc2626">تحديث طارئ فوري</div>
      <p style="color:#555;font-size:13px;margin:8px 0 14px">يُنزِّل آخر إصدار من الخادم ويُعيد تشغيل البرنامج فوراً. استخدمه فقط عند الضرورة.</p>
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <button class="btn" style="background:#dc2626;color:#fff;font-size:14px;padding:10px 22px" onclick="triggerEmergencyUpdate()">تحديث فوري الآن</button>
        <span id="eu-status" style="font-size:13px;color:#555"></span>
      </div>
    </div>
  </div>
</div>

<div id="tab-users">
  <h2 class="pt"><i class="fas fa-user-shield"></i> إدارة المستخدمين وصلاحيات التبويبات</h2>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">

    <!-- ══ قائمة المستخدمين ══ -->
    <div class="section" style="padding:14px">
      <div class="st" style="margin-bottom:10px">قائمة المستخدمين</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
        <button class="btn bp1 bsm" onclick="usOpenAdd()">➕ جديد</button>
        <!-- التوليد كان في البرنامج المكتبي وحده، ومن يدير عن بُعد لا يبلغه -->
        <button class="btn bp2 bsm" onclick="usGenerate()">⚙️ توليد حسابات الطاقم</button>
        <!-- الإرسال كان في المكتبي وحده كذلك. زرّان لا زرّ: نسيان
             معلّمٍ واحد لا يستدعي تبديل كلمات أربعين -->
        <button class="btn bp2 bsm" onclick="usSendCreds('one')">📤 إرسال للمحدَّد</button>
        <button class="btn bp2 bsm" onclick="usSendCreds('all')">📨 إرسال للجميع</button>
        <button class="btn bp2 bsm" onclick="usToggle()">🔄 تفعيل/تعطيل</button>
        <button class="btn bp2 bsm" onclick="usChangePw()">🔑 كلمة المرور</button>
        <button class="btn bp3 bsm" onclick="usDelete()">🗑 حذف</button>
      </div>
      <div class="tw">
        <table id="us-tbl" style="width:100%;font-size:12px">
          <thead><tr>
            <th>ID</th><th>اسم المستخدم</th><th>الاسم الكامل</th>
            <th>الدور</th><th>الحالة</th><th>آخر ظهور</th>
          </tr></thead>
          <tbody id="us-tbody"></tbody>
        </table>
      </div>
      <div id="us-st" style="margin-top:8px;font-size:13px"></div>
    </div>

    <!-- ══ صلاحيات التبويبات ══ -->
    <div class="section" style="padding:14px">
      <div class="st" style="margin-bottom:6px">صلاحيات التبويبات</div>
      <div id="us-perm-title" style="font-size:13px;font-weight:700;color:var(--pr);margin-bottom:10px">← اختر مستخدماً من القائمة</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
        <button class="btn bp1 bsm" onclick="usSaveTabs()">💾 حفظ الصلاحيات</button>
        <button class="btn bp2 bsm" onclick="usResetTabs()">↩ افتراضي للدور</button>
        <button class="btn bp2 bsm" onclick="usSelAll(true)">تحديد الكل</button>
        <button class="btn bp2 bsm" onclick="usSelAll(false)">إلغاء الكل</button>
      </div>
      <div id="us-tabs-grid" style="display:grid;grid-template-columns:1fr 1fr;gap:4px;max-height:420px;overflow-y:auto"></div>
    </div>
  </div>

  <!-- مودال إضافة مستخدم -->
  <div id="us-add-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9999;align-items:center;justify-content:center">
    <div style="background:white;border-radius:14px;padding:28px;width:360px;direction:rtl">
      <div style="font-size:16px;font-weight:700;margin-bottom:16px;color:var(--pr)">➕ إضافة مستخدم جديد</div>
      <div class="fg" style="margin-bottom:10px"><label class="fl">اسم المستخدم</label><input type="text" id="us-new-uname" style="width:100%"></div>
      <div class="fg" style="margin-bottom:10px"><label class="fl">الاسم الكامل</label><input type="text" id="us-new-fname" style="width:100%"></div>
      <div class="fg" style="margin-bottom:10px"><label class="fl">كلمة المرور</label><input type="text" id="us-new-pw" style="width:100%"></div>
      <div class="fg" style="margin-bottom:16px"><label class="fl">الدور</label>
        <select id="us-new-role" style="width:100%">
          <option value="admin">مدير</option>
          <option value="deputy">وكيل</option>
          <option value="staff">إداري</option>
          <option value="counselor">موجه طلابي</option>
          <option value="health">موجه صحي</option>
          <option value="activity_leader">رائد نشاط</option>
          <option value="teacher" selected>معلم</option>
          <option value="lab">محضر</option>
          <option value="guard">حارس</option>
        </select>
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button class="btn bp1" onclick="usAddConfirm()">حفظ</button>
        <button class="btn bp2" onclick="document.getElementById('us-add-modal').style.display='none'">إلغاء</button>
      </div>
      <div id="us-add-st" style="margin-top:8px;font-size:13px"></div>
    </div>
  </div>
</div>

<div id="tab-backup">
  <h2 class="pt"><i class="fas fa-hdd"></i> النسخ الاحتياطية</h2>
  <div class="section">
    <div class="bg-btn" style="margin-bottom:16px">
      <button class="btn bp1" onclick="createBackup()">💾 إنشاء نسخة الآن</button>
      <button class="btn bp2" onclick="loadBackups()">🔄 تحديث</button>
    </div>
    <div id="bk-st" style="margin-bottom:10px"></div>
    <div class="tw"><table>
      <thead><tr><th>الملف</th><th>الحجم</th><th>التاريخ</th><th>تنزيل</th><th>استعادة</th></tr></thead>
      <tbody id="bk-table"></tbody></table></div>
  </div>
</div>

<div id="bk-restore-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9999;align-items:center;justify-content:center">
  <div style="background:#fff;border-radius:14px;padding:28px;width:360px;max-width:95vw;box-shadow:0 8px 32px rgba(0,0,0,.25)">
    <h3 style="margin:0 0 6px;font-size:16px;color:#1e293b">↩️ استعادة نسخة احتياطية</h3>
    <p id="bk-restore-fname" style="font-size:12px;color:#64748b;margin:0 0 14px;word-break:break-all;direction:ltr;text-align:right"></p>
    <div class="ab ae" style="margin-bottom:14px;font-size:13px">⚠️ سيتم استبدال جميع البيانات الحالية. سيُنشأ backup تلقائي من وضعك الحالي قبل الاستعادة.</div>
    <div class="fg"><label class="fl">كلمة مرور حسابك</label><input type="password" id="bk-restore-pw" placeholder="أدخل كلمة المرور للتأكيد" onkeydown="if(event.key==='Enter')doRestore()"></div>
    <div id="bk-restore-st" style="margin:10px 0;min-height:22px"></div>
    <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:4px">
      <button class="btn bp2" onclick="closeBkModal()">إلغاء</button>
      <button class="btn bp3" onclick="doRestore()">↩️ استعادة</button>
    </div>
  </div>
</div>

<div id="tab-end_period">
  <h2 class="pt"><i class="fas fa-calendar-check"></i> إنهاء الفصل أو السنة</h2>

  <div class="section">
    <div class="ab ae" style="margin-bottom:16px;font-size:13px">
      ⚠️ إجراء للمدير وحده. تُؤخذ نسخة احتياطية تلقائياً قبل أي حذف،
      ويُطلب تأكيد بكلمة مرورك.
    </div>

    <h3 style="font-size:15px;margin:18px 0 8px;color:#0f6e56">
      📘 إنهاء الفصل الدراسي
    </h3>
    <p style="font-size:13.5px;color:#64748b;margin:0 0 12px">
      تُصفَّر سجلات الغياب والتأخر والأعذار والاستئذان والتحويلات.
      <b>ويبقى الطلاب والفصول والمعلمون والمستخدمون كما هم.</b>
    </p>
    <button class="btn bp1" onclick="openEndModal('term')">
      إنهاء الفصل الدراسي
    </button>

    <hr style="margin:26px 0;border:none;border-top:1px solid #e2e8f0">

    <h3 style="font-size:15px;margin:0 0 8px;color:#b45309">
      🎓 إنهاء السنة وترحيل الطلاب
    </h3>
    <p style="font-size:13.5px;color:#64748b;margin:0 0 12px">
      يُرقّي كل صف إلى الأعلى ويُخرّج صف النهاية، ثم يُصفّر سجلات العام.
      راجع الخطة قبل التنفيذ.
    </p>
    <button class="btn bp2" onclick="loadPromoPlan()">
      🔍 اعرض خطة الترحيل
    </button>
    <div id="promo-plan" style="margin-top:16px"></div>
  </div>
</div>

<div id="end-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:9999;align-items:center;justify-content:center">
  <div style="background:#fff;border-radius:14px;padding:28px;width:400px;max-width:95vw;box-shadow:0 8px 32px rgba(0,0,0,.25)">
    <h3 id="end-title" style="margin:0 0 8px;font-size:16px;color:#1e293b"></h3>
    <div id="end-warn" class="ab ae" style="margin-bottom:14px;font-size:13px"></div>
    <div class="fg">
      <label class="fl">كلمة مرور حسابك</label>
      <input type="password" id="end-pw" placeholder="للتأكيد"
             onkeydown="if(event.key==='Enter')doEndPeriod()">
    </div>
    <div id="end-st" style="margin:10px 0;min-height:22px"></div>
    <div style="display:flex;gap:10px;justify-content:flex-end">
      <button class="btn bp2" onclick="closeEndModal()">إلغاء</button>
      <button class="btn bp3" id="end-go" onclick="doEndPeriod()">تنفيذ</button>
    </div>
  </div>
</div>


<script>
var _endMode = null;

function openEndModal(mode){
  _endMode = mode;
  document.getElementById('end-title').textContent =
    mode === 'term' ? '📘 إنهاء الفصل الدراسي' : '🎓 إنهاء السنة وترحيل الطلاب';
  document.getElementById('end-warn').innerHTML = mode === 'term'
    ? '⚠️ ستُحذف سجلات الغياب والتأخر والأعذار والتحويلات. الطلاب والفصول والمعلمون يبقون.'
    : '⚠️ سيُرحَّل الطلاب للصف الأعلى، ويُخرَّج صف النهاية، وتُحذف سجلات العام كاملة.';
  document.getElementById('end-pw').value = '';
  document.getElementById('end-st').innerHTML = '';
  document.getElementById('end-go').disabled = false;
  document.getElementById('end-go').textContent = 'تنفيذ';
  document.getElementById('end-modal').style.display = 'flex';
  setTimeout(function(){ document.getElementById('end-pw').focus(); }, 60);
}
function closeEndModal(){ document.getElementById('end-modal').style.display='none'; }

function loadPromoPlan(){
  var box = document.getElementById('promo-plan');
  box.innerHTML = '<div style="color:#64748b;font-size:13px">جارٍ بناء الخطة...</div>';
  fetch('/web/api/promotion-plan').then(function(r){return r.json();}).then(function(d){
    if(!d.ok){ box.innerHTML = '<div class="ab ae">'+(d.msg||'تعذّر')+'</div>'; return; }
    if(!d.moves.length && !d.graduate.length){
      box.innerHTML = '<div class="ab ae">لا توجد فصول قابلة للترحيل.</div>'; return;
    }
    var h = '<div class="ab ai" style="margin-bottom:12px;font-size:13px">'+
            'المستويات الموجودة: '+d.levels.join(' · ')+
            ' — الخطة مبنية على فصول مدرستك الفعلية.</div>';
    h += '<div class="tw"><table><thead><tr><th>من</th><th>إلى</th><th>الطلاب</th></tr></thead><tbody>';
    d.moves.forEach(function(m){
      h += '<tr><td>'+m.from_name+'</td><td>'+m.to_name+
           (m.target_exists?'':' <span style="color:#0f6e56">(يُنشأ)</span>')+
           '</td><td>'+m.count+'</td></tr>';
    });
    d.graduate.forEach(function(g){
      h += '<tr style="background:#fef3e2"><td>'+g.name+
           '</td><td><b>يتخرّجون</b></td><td>'+g.count+'</td></tr>';
    });
    h += '</tbody></table></div>';
    h += '<label style="display:flex;gap:8px;align-items:center;margin:14px 0;font-size:13.5px">'+
         '<input type="checkbox" id="promo-grad" checked> '+
         'تخريج طلاب الصف الأعلى وحذفهم من النظام</label>';
    h += '<button class="btn bp3" id="promo-run">تنفيذ الترحيل وإنهاء السنة</button>';
    box.innerHTML = h;
    document.getElementById('promo-run').onclick = function(){ openEndModal('year'); };
  }).catch(function(){ box.innerHTML = '<div class="ab ae">تعذّر الاتصال</div>'; });
}

function doEndPeriod(){
  var pw = document.getElementById('end-pw').value;
  var st = document.getElementById('end-st');
  var go = document.getElementById('end-go');
  if(!pw){ st.innerHTML='<span style="color:#c0451b">أدخل كلمة المرور</span>'; return; }
  go.disabled = true; go.textContent = 'جارٍ التنفيذ...';
  st.innerHTML = '<span style="color:#64748b">تُؤخذ نسخة احتياطية أولاً...</span>';

  var gradEl = document.getElementById('promo-grad');
  var body = { password: pw };
  if(_endMode === 'year') body.graduate_top = gradEl ? gradEl.checked : true;

  fetch(_endMode === 'term' ? '/web/api/end-term' : '/web/api/end-year', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body)
  }).then(function(r){return r.json();}).then(function(d){
    if(d.ok){
      var m = _endMode === 'term'
        ? 'تم إنهاء الفصل الدراسي.'
        : ('تم: رُحِّل '+d.moved+' طالباً · تخرّج '+d.graduated+
           (d.created ? ' · أُنشئ '+d.created+' فصل' : ''));
      st.innerHTML = '<span style="color:#0f6e56">✅ '+m+'<br>'+
                     'النسخة الاحتياطية: '+(d.backup||'')+'</span>';
      go.textContent = 'تم';
      setTimeout(function(){ location.reload(); }, 2600);
    } else {
      st.innerHTML = '<span style="color:#c0451b">'+(d.msg||'فشل')+'</span>';
      go.disabled = false; go.textContent = 'تنفيذ';
    }
  }).catch(function(){
    st.innerHTML = '<span style="color:#c0451b">تعذّر الاتصال</span>';
    go.disabled = false; go.textContent = 'تنفيذ';
  });
}
</script>
<div id="tab-quick_notes">
  <h2 class="pt"><i class="fas fa-sticky-note"></i> ملاحظات سريعة</h2>
  <div class="section">
    <textarea id="qn-text" rows="3" placeholder="اكتب ملاحظتك هنا..." style="width:100%;margin-bottom:8px"></textarea>
    <div class="bg-btn" style="margin-bottom:16px">
      <select id="qn-type"><option value="info">ℹ️ معلومة</option><option value="warning">⚠️ تنبيه</option><option value="task">✅ مهمة</option></select>
      <button class="btn bp1" onclick="addNote()">+ إضافة</button>
    </div>
    <div id="qn-list"></div>
  </div>
</div>

<div id="tab-referral_teacher">
  <h2 class="pt"><i class="fas fa-exchange-alt"></i> تحويل طالب إلى الوكيل</h2>
  <div class="it">
    <button class="itb active" onclick="si('referral_teacher','rt-new');loadRefStudents()">➕ تحويل جديد</button>
    <button class="itb" onclick="si('referral_teacher','rt-hist');loadRefHistory()">📜 سجل تحويلاتي</button>
  </div>
  <div id="rt-new" class="ip active">
    <div class="section">
      <div class="st">بيانات الطالب والمخالفة</div>
      <div class="fg2">
        <div class="fg"><label class="fl">الطالب</label><select id="rt-stu" onchange="rtAutoClass()"><option value="">اختر طالباً</option></select></div>
        <div class="fg"><label class="fl">الفصل</label><input type="text" id="rt-cls" readonly style="background:#f9f9f9"></div>
        <div class="fg"><label class="fl">المادة</label><input type="text" id="rt-subj"></div>
        <div class="fg"><label class="fl">الحصة</label><select id="rt-per"><option>1</option><option>2</option><option>3</option><option>4</option><option>5</option><option>6</option><option>7</option><option>8</option></select></div>
        <div class="fg"><label class="fl">الوقت</label><div style="display:flex;gap:4px"><input type="time" id="rt-time" style="width:100%"></div></div>
        <div class="fg"><label class="fl">نوع المخالفة</label><select id="rt-vtype"><option>سلوكية</option><option>تربوية</option><option>أخرى</option></select></div>
        <div class="fg" style="grid-column:1/-1"><label class="fl">وصف المخالفة</label><input type="text" id="rt-violation"></div>
        <div class="fg" style="grid-column:1/-1"><label class="fl">أسباب التحويل</label><textarea id="rt-causes" rows="2"></textarea></div>
        <div class="fg"><label class="fl">تكرار المشكلة</label><select id="rt-repeat"><option>الأول</option><option>الثاني</option><option>الثالث</option><option>الرابع</option></select></div>
      </div>
      <div class="st" style="margin-top:14px">الإجراءات المتخذة</div>
      <div class="fg"><input type="text" id="rt-act1" placeholder="1. "></div>
      <div class="fg"><input type="text" id="rt-act2" placeholder="2. "></div>
      <button class="btn bp1" style="margin-top:12px" onclick="submitTeacherReferral()">📤 إرسال التحويل</button>
      <div id="rt-st" style="margin-top:10px"></div>
    </div>
  </div>
  <div id="rt-hist" class="ip">
    <div class="section"><div class="tw"><table>
      <thead><tr><th>رقم</th><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>الحالة</th><th>التفاصيل</th></tr></thead>
      <tbody id="rt-hist-tbl"></tbody>
    </table></div></div>
  </div>
</div>

<div id="tab-referral_deputy">
  <h2 class="pt"><i class="fas fa-inbox"></i> إدارة تحويلات الطلاب</h2>
  <div class="section">
    <div style="display:flex;gap:8px;margin-bottom:12px">
      <select id="rd-filter" onchange="loadDeputyReferrals()"><option value="all">الكل</option><option value="pending">بانتظار الوكيل</option><option value="with_deputy">مع الوكيل</option><option value="with_counselor">مع الموجه</option><option value="resolved">مغلق</option></select>
      <button class="btn bp1 bsm" onclick="loadDeputyReferrals()">🔄 تحديث</button>
    </div>
    <div class="tw"><table>
      <thead><tr><th>رقم</th><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>المعلم</th><th>الحالة</th><th>إجراء</th></tr></thead>
      <tbody id="rd-tbl"></tbody>
    </table></div>
  </div>
</div>

<div id="tab-parent_visits">
  <h2 class="pt"><i class="fas fa-users"></i> سجل زيارات أولياء الأمور</h2>

  <!-- ── شريط التحكم ── -->
  <div class="section" style="padding:12px 16px">
    <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
      <label class="fl" style="white-space:nowrap">من:</label>
      <input type="date" id="pv-from" style="width:130px">
      <label class="fl" style="white-space:nowrap">إلى:</label>
      <input type="date" id="pv-to" style="width:130px">
      <button class="btn bp1 bsm" onclick="pvLoad()"><i class="fas fa-sync-alt"></i> عرض</button>
      <button class="btn bp4 bsm" onclick="pvOpenAdd()"><i class="fas fa-plus"></i> تسجيل زيارة</button>
      <button class="btn bsm" style="background:#f1f5f9;color:#475569" onclick="exportTbl('pv-tbl','زيارات_أولياء_الأمور')"><i class="fas fa-file-download"></i> Excel</button>
      <button class="btn bsm" style="background:#0d47a1;color:#fff" onclick="pvPrintReport()"><i class="fas fa-print"></i> طباعة التقرير</button>
      <input type="text" id="pv-search" placeholder="🔍 بحث..." oninput="pvFilter()"
             style="width:160px;margin-right:auto">
    </div>
  </div>

  <!-- ── إحصائيات سريعة ── -->
  <div class="stat-cards" id="pv-stats" style="margin-bottom:10px"></div>

  <!-- ── جدول السجلات ── -->
  <div class="section">
    <div class="tw"><table>
      <thead><tr>
        <th>#</th><th>التاريخ</th><th>الوقت</th><th>الطالب</th><th>الفصل</th>
        <th>اسم ولي الأمر</th><th>سبب الزيارة</th><th>الجهة المستقبلة</th>
        <th>نتيجة الزيارة</th><th>ملاحظات</th><th>إجراء</th>
      </tr></thead>
      <tbody id="pv-tbl"></tbody>
    </table></div>
    <div id="pv-empty" style="text-align:center;padding:30px;color:#94a3b8;display:none">
      <i class="fas fa-users fa-2x" style="margin-bottom:8px;display:block"></i>
      لا توجد زيارات في هذه الفترة
    </div>
  </div>

  <!-- ── مودال إضافة زيارة ── -->
  <div id="pv-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:900;align-items:center;justify-content:center">
    <div style="background:#fff;border-radius:14px;padding:28px 32px;width:min(560px,96vw);max-height:90vh;overflow-y:auto;box-shadow:0 8px 40px rgba(0,0,0,.2)">
      <h3 style="margin:0 0 20px;color:#1565C0;font-size:1.1rem">
        <i class="fas fa-user-plus"></i> تسجيل زيارة ولي أمر
      </h3>
      <div class="fg2">
        <div class="fg">
          <label class="fl">التاريخ <span style="color:red">*</span></label>
          <input type="date" id="pv-add-date">
        </div>
        <div class="fg">
          <label class="fl">الوقت <span style="color:red">*</span></label>
          <select id="pv-add-time"></select>
        </div>
        <div class="fg">
          <label class="fl">الفصل <span style="color:red">*</span></label>
          <select id="pv-add-cls" onchange="pvLoadStudents()"><option value="">اختر الفصل</option></select>
        </div>
        <div class="fg">
          <label class="fl">الطالب <span style="color:red">*</span></label>
          <select id="pv-add-stu" onchange="pvFillGuardian()"><option value="">اختر الطالب</option></select>
        </div>
        <div class="fg">
          <label class="fl">اسم ولي الأمر</label>
          <input type="text" id="pv-add-grd" readonly
                 style="background:#f8fafc;color:#475569;cursor:default"
                 placeholder="يملأ تلقائياً">
        </div>
        <div class="fg">
          <label class="fl">سبب الزيارة <span style="color:red">*</span></label>
          <select id="pv-add-reason">
            <option value="">اختر السبب</option>
            <option>غياب الطالب</option>
            <option>التأخر المتكرر</option>
            <option>السلوك والانضباط</option>
            <option>المتابعة الأكاديمية</option>
            <option>طلب إجازة</option>
            <option>استفسار عام</option>
            <option>تسليم وثيقة</option>
            <option>أخرى</option>
          </select>
        </div>
        <div class="fg">
          <label class="fl">الجهة المستقبلة <span style="color:red">*</span></label>
          <select id="pv-add-rcv">
            <option value="">اختر الجهة</option>
            <option>المدير</option>
            <option>الوكيل</option>
            <option>الموجّه الطلابي</option>
            <option>الموجّه الصحي</option>
            <option>الإداري</option>
            <option>المعلم</option>
            <option>أخرى</option>
          </select>
        </div>
        <div class="fg">
          <label class="fl">نتيجة الزيارة <span style="color:red">*</span></label>
          <select id="pv-add-result">
            <option value="">اختر النتيجة</option>
            <option>تم التوجيه والإرشاد</option>
            <option>تم الإشعار والتنبيه</option>
            <option>اتخذ إجراء رسمي</option>
            <option>تم الاستلام وقيد الدراسة</option>
            <option>لم يُتخذ إجراء</option>
            <option>أخرى</option>
          </select>
        </div>
        <div class="fg" style="grid-column:1/-1">
          <label class="fl">ملاحظات</label>
          <textarea id="pv-add-notes" rows="3"
                    placeholder="أي تفاصيل أو ملاحظات إضافية..."></textarea>
        </div>
      </div>
      <div id="pv-add-st" style="margin:10px 0;min-height:20px"></div>
      <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:8px">
        <button class="btn bp1" onclick="pvSave()"><i class="fas fa-save"></i> حفظ</button>
        <button class="btn" style="background:#f1f5f9;color:#475569"
                onclick="document.getElementById('pv-modal').style.display='none'">إلغاء</button>
      </div>
    </div>
  </div>
</div>

<div id="tab-teacher_forms">
  <h2 class="pt"><i class="fas fa-file-contract"></i> نماذج المعلم</h2>
  <div class="ab ai">اختر النموذج المراد تعبئته، وسيقوم النظام بتوليد ملف PDF وإرساله للمدير. (يتطلب اتصال واتساب للرسائل)</div>
  <div class="stat-cards">
    <div class="sc" onclick="si('teacher_forms','tf-lesson')" style="cursor:pointer;background:#F0FDF4;border-color:#BBF7D0">
      <div class="v" style="color:#166534"><i class="fas fa-book"></i></div><div class="l">نموذج تحضير الدرس</div>
    </div>
    <div class="sc" onclick="si('teacher_forms','tf-prog')" style="cursor:pointer;background:#EFF6FF;border-color:#BFDBFE">
      <div class="v" style="color:#1D4ED8"><i class="fas fa-chart-line"></i></div><div class="l">تقرير تنفيذ البرنامج</div>
    </div>
    <div class="sc" onclick="si('teacher_forms','tf-inq');loadTeacherInquiries()" style="cursor:pointer;background:#FAF5FF;border-color:#E9D5FF">
      <div class="v" style="color:#7E22CE"><i class="fas fa-envelope-open-text"></i></div><div class="l">استفسارات الموجّه</div>
    </div>
  </div>
  
  <div id="tf-lesson" class="ip" style="margin-top:16px">
    <div class="section"><div class="st">📘 نموذج تحضير الدرس</div>
      <div class="fg2">
        <div class="fg"><label class="fl">المرحلة الدراسية</label><select id="tfl-grade"><option>الأول ثانوي</option><option>الثاني ثانوي</option><option>الثالث ثانوي</option></select></div>
        <div class="fg"><label class="fl">الفصل</label><input type="text" id="tfl-cls" value="جميع الفصول"></div>
        <div class="fg"><label class="fl">عدد الطلاب</label><input type="number" id="tfl-count" value="30"></div>
        <div class="fg"><label class="fl">المادة</label><input type="text" id="tfl-subj"></div>
        <div class="fg"><label class="fl">التاريخ</label><input type="date" id="tfl-date"></div>
        <div class="fg"><label class="fl">عنوان الدرس</label><input type="text" id="tfl-lesson"></div>
        <div class="fg"><label class="fl">الاستراتيجية</label><input type="text" id="tfl-strat" placeholder="اكتب الاستراتيجية..."></div>
      </div>
      <div class="st" style="margin-top:14px">الأدوات والوسائل التعليمية</div>
      <div id="tfl-tools" style="display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:13px;margin-bottom:10px">
        <label><input type="checkbox" value="سبورة تقليدية" checked> سبورة تقليدية</label>
        <label><input type="checkbox" value="جهاز عرض"> جهاز عرض</label>
        <label><input type="checkbox" value="سبورة ذكية"> سبورة ذكية</label>
        <label><input type="checkbox" value="جهاز الحاسب"> جهاز الحاسب</label>
        <label><input type="checkbox" value="بطاقات تعليمية"> بطاقات تعليمية</label>
        <label><input type="checkbox" value="أوراق عمل"> أوراق عمل</label>
      </div>
      <div class="st" style="margin-top:14px">الأهداف (كل هدف بسطر)</div>
      <textarea id="tfl-goals" rows="4"></textarea>
      <div class="st" style="margin-top:14px">الشواهد (نصي)</div>
      <textarea id="tfl-evidence" rows="3"></textarea>
      <div class="fg" style="margin-top:8px"><label class="fl">صورة شاهد (اختياري)</label><input type="file" id="tfl-ev-img" accept="image/*"></div>
      <div class="section" style="margin-top:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px">
        <div class="st" style="margin-bottom:8px">التواقيع</div>
        <div class="fg2">
          <div class="fg"><label class="fl">اسم المنفذ</label><input type="text" id="tfl-executor" placeholder="يُملأ تلقائياً من حسابك"></div>
          <div class="fg"><label class="fl">مدير المدرسة</label><input type="text" id="tfl-principal" value="{principal_name}"></div>
        </div>
      </div>
      <div class="bg-btn" style="margin-top:12px">
        <button class="btn bp1" onclick="submitTeacherForm('lesson', false)">تحميل PDF</button>
        <button class="btn bp4" onclick="submitTeacherForm('lesson', true)">📲 واتساب</button>
        <button class="btn" style="background:#7c3aed;color:#fff" onclick="submitTeacherFormPortal('lesson')">📤 إرسال للإدارة</button>
      </div><div id="tfl-st"></div>
    </div>
  </div>
  
  <div id="tf-prog" class="ip" style="margin-top:16px">
    <div class="section"><div class="st">📊 تقرير التنفيذ</div>
      <div class="fg2">
        <div class="fg"><label class="fl">تاريخ التنفيذ</label><input type="date" id="tfp-date"></div>
        <div class="fg"><label class="fl">المنفذ</label><input type="text" id="tfp-exec"></div>
        <div class="fg"><label class="fl">مكان التنفيذ</label><input type="text" id="tfp-place"></div>
        <div class="fg"><label class="fl">المستهدفون</label><input type="text" id="tfp-target"></div>
        <div class="fg"><label class="fl">عدد المستفيدين</label><input type="number" id="tfp-count" value="30"></div>
      </div>
      <div class="st" style="margin-top:14px">الأهداف (كل هدف بسطر)</div>
      <textarea id="tfp-goals" rows="4"></textarea>
      <div class="fg2" style="margin-top:8px">
        <div class="fg"><label class="fl">صورة الشاهد 1 (اختياري)</label><input type="file" id="tfp-img1" accept="image/*"></div>
        <div class="fg"><label class="fl">صورة الشاهد 2 (اختياري)</label><input type="file" id="tfp-img2" accept="image/*"></div>
      </div>
      <div class="section" style="margin-top:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px">
        <div class="st" style="margin-bottom:8px">التواقيع</div>
        <div class="fg2">
          <div class="fg"><label class="fl">اسم المنفذ</label><input type="text" id="tfp-executor" placeholder="يُملأ تلقائياً من حسابك"></div>
          <div class="fg"><label class="fl">مدير المدرسة</label><input type="text" id="tfp-principal" value="{principal_name}"></div>
        </div>
      </div>
      <div class="bg-btn" style="margin-top:12px">
        <button class="btn bp1" onclick="submitTeacherForm('program', false)">تحميل PDF</button>
        <button class="btn bp4" onclick="submitTeacherForm('program', true)">📲 واتساب</button>
        <button class="btn" style="background:#7c3aed;color:#fff" onclick="submitTeacherFormPortal('program')">📤 إرسال للإدارة</button>
      </div><div id="tfp-st"></div>
    </div>
  </div>
  
  <div id="tf-inq" class="ip" style="margin-top:16px">
    <div class="section"><div class="st">📬 استفسارات الموجّه الطلابي</div>
      <div class="tw"><table>
        <thead><tr><th>التاريخ</th><th>الفصل</th><th>المادة</th><th>الطالب</th><th>الحالة</th><th>إجراء</th></tr></thead>
        <tbody id="tfinq-tbl"></tbody>
      </table></div>
    </div>
    <div id="tfinq-reply-form" class="section" style="display:none;background:#F8FAFC;border:2px solid #E2E8F0">
      <div class="st" id="tfinq-reply-title">رد على استفسار</div>
      <input type="hidden" id="tfinq-id">
      <div class="fg" style="margin-bottom:12px">
        <label class="fl">إفادة المعلم (الأسباب)</label>
        <textarea id="tfinq-reasons" rows="4" placeholder="اكتب أسباب تدني المستوى..."></textarea>
      </div>
      <div class="fg" style="margin-bottom:12px">
        <label class="fl">شواهد المعلم (نص)</label>
        <textarea id="tfinq-evidence" rows="3" placeholder="الشواهد والإشعارات..."></textarea>
      </div>
      <div class="fg" style="margin-bottom:12px">
        <label class="fl">ملف شواهد (اختياري - صورة)</label>
        <input type="file" id="tfinq-file" accept="image/*">
      </div>
      <div class="bg-btn">
        <button class="btn bp1" onclick="submitTeacherInquiryReply()">📤 إرسال الإفادة</button>
        <button class="btn bp2" onclick="document.getElementById('tfinq-reply-form').style.display='none'">❌ إلغاء</button>
      </div>
      <div id="tfinq-st" style="margin-top:10px"></div>
    </div>
  </div>
</div>

<!-- Modal for Deputy Actions -->
<div id="rd-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:200;padding:20px;overflow-y:auto">
  <div style="background:#fff;max-width:600px;margin:30px auto;border-radius:12px;padding:20px;position:relative;box-shadow:var(--sh)">
    <button onclick="document.getElementById('rd-modal').style.display='none'" style="position:absolute;left:15px;top:15px;background:none;border:none;font-size:20px;cursor:pointer">✖</button>
    <div class="pt">تفاصيل التحويل <span id="rd-m-id" class="badge bg"></span></div>
    <div id="rd-m-details" style="font-size:13px;line-height:1.6;margin-bottom:16px;background:#f8fafc;padding:12px;border-radius:8px"></div>
    <div class="st">إجراءات الوكيل</div>
    <div class="fg2" style="background:#fff;padding:10px;border:1px solid var(--bd);border-radius:8px">
      <div class="fg"><label class="fl">تاريخ المقابلة</label><input type="date" id="rd-m-date"></div>
      <div class="fg"><label class="fl">عمل رئيسي</label><select id="rd-m-act1"><option>التوجيه والإرشاد</option><option>الاتصال بولي الأمر</option><option>أخرى</option></select></div>
      <div class="fg" style="grid-column:1/-1"><label class="fl">إجراءات أخرى (اختياري)</label><input type="text" id="rd-m-act2"></div>
    </div>
    <div id="rd-m-st"></div>
    <div class="bg-btn" style="margin-top:16px;border-top:1px solid var(--bd);padding-top:14px">
      <button class="btn bp1" onclick="saveDeputyAction(false)">💾 حفظ</button>
      <button class="btn bp4" onclick="saveDeputyAction(true)">🧠 تحويل للموجّه</button>
      <button class="btn bp3" onclick="closeDeputyReferral()">✅ حل وإغلاق</button>
    </div>
  </div>
</div>
<!-- ── تبويب تعزيز الحضور الأسبوعي ────────────────── -->
<div id="tab-weekly_reward">
  <h2 class="pt"><i class="fas fa-medal"></i> تعزيز الحضور الأسبوعي</h2>
  <div class="cards" style="margin-bottom:20px">
    <div class="card g"><div class="v" id="wr-count">0</div><div>طالباً ملتزماً</div></div>
    <div class="card"><div class="v" id="wr-sent">0</div><div>تم الإرسال</div></div>
    <div class="card r"><div class="v" id="wr-failed">0</div><div>فشل الإرسال</div></div>
  </div>

  <div class="section">
    <div class="st">التحقق من طلاب الأسبوع</div>
    <div class="fg2">
      <div class="fg"><label class="fl">من تاريخ</label><input type="date" id="wr-from"></div>
      <div class="fg"><label class="fl">إلى تاريخ</label><input type="date" id="wr-to"></div>
      <button class="btn bp2" onclick="loadPerfectStudents()" style="margin-top:24px">🔎 فحص الطلاب</button>
    </div>
    <div class="ab ai" style="margin-top:10px">هذه الميزة تحصر الطلاب الذين لم يسجلوا أي غياب طوال الفترة المحددة (الأسبوع الدراسي).</div>
    <div class="tw" style="margin-top:14px"><table>
      <thead><tr><th>الطالب</th><th>الفصل</th><th>الجوال</th></tr></thead>
      <tbody id="wr-table"></tbody></table></div>
    <div class="bg-btn" style="margin-top:16px">
      <button class="btn bp4" id="wr-send-btn" onclick="runManualRewards()" style="display:none">🚀 إرسال رسائل التعزيز الآن</button>
    </div>
    <div id="wr-status" style="margin-top:10px"></div>
  </div>

  <div class="section">
    <div class="st">إعدادات الجدولة والرسالة</div>
    <div class="fg2">
      <div class="fg"><label class="fl">تفعيل التعزيز التلقائي</label>
        <select id="wr-cfg-enabled"><option value="1">مفعّل</option><option value="0">معطّل</option></select>
      </div>
      <div class="fg"><label class="fl">يوم التنفيذ</label>
        <select id="wr-cfg-day">
          <option value="0">الأحد</option><option value="1">الاثنين</option><option value="2">الثلاثاء</option>
          <option value="3">الأربعاء</option><option value="4" selected>الخميس</option>
        </select>
      </div>
      <div class="fg"><label class="fl">وقت التنفيذ (ساعة:دقيقة)</label>
        <div style="display:flex;gap:5px">
          <input type="number" id="wr-cfg-hour" min="0" max="23" placeholder="ساعة" style="width:70px">
          <input type="number" id="wr-cfg-min" min="0" max="59" placeholder="دقيقة" style="width:70px">
        </div>
      </div>
    </div>
    <div class="fg" style="margin-top:14px">
      <label class="fl">قالب رسالة التعزيز</label>
      <textarea id="wr-cfg-tpl" rows="5" style="width:100%;font-family:inherit;padding:10px"></textarea>
      <div style="font-size:11px;color:var(--mu);margin-top:4px">الوسوم المتاحة: {student_name}, {school_name}, {guardian}, {son}, {his}</div>
    </div>
    <button class="btn bp1" style="margin-top:14px" onclick="saveRewardSettings()">💾 حفظ الإعدادات</button>
    <div id="wr-cfg-st" style="margin-top:10px"></div>
  </div>
</div>

<!-- ── تبويب لوحة الصدارة (النقاط) ────────────────── -->
<div id="tab-leaderboard">
  <h2 class="pt"><i class="fas fa-trophy" style="color:#D97706"></i> لوحة صدارة فرسان الانضباط</h2>
  <div class="section">
    <div class="st">أعلى الطلاب نقاطاً (تراكمي)</div>
    <div class="tw"><table>
      <thead><tr><th>المركز</th><th>الطالب</th><th>الفصل</th><th>إجمالي النقاط</th><th>إجراء</th></tr></thead>
      <tbody id="lb-table"></tbody></table></div>
  </div>

  <!-- بطاقة رصيد النقاط المتبقي -->
  <div id="lb-balance-card" style="display:none; background:linear-gradient(135deg,#1e40af,#3b82f6); color:#fff; border-radius:14px; padding:16px 20px; margin-bottom:18px; align-items:center; gap:18px; flex-wrap:wrap; box-shadow:0 4px 14px rgba(59,130,246,.35)">
    <i class="fas fa-coins" style="font-size:32px; opacity:.9"></i>
    <div>
      <div style="font-size:12px; opacity:.85; margin-bottom:4px">رصيدك المتبقي من النقاط هذا الشهر</div>
      <div style="display:flex; align-items:baseline; gap:8px">
        <span id="lb-remaining" style="font-size:34px; font-weight:900; line-height:1">—</span>
        <span style="font-size:14px; opacity:.8">/ <span id="lb-limit-val">100</span> نقطة</span>
      </div>
      <div style="margin-top:6px; background:rgba(255,255,255,.25); border-radius:20px; height:8px; overflow:hidden">
        <div id="lb-balance-bar" style="height:100%; background:#fff; border-radius:20px; width:0%; transition:width .6s ease"></div>
      </div>
    </div>
    <div id="lb-balance-note" style="margin-right:auto; font-size:12px; opacity:.85; text-align:left"></div>
  </div>

  <!-- إضافة نقاط يدوية -->
  <div class="section" style="background:#FFFBEB; border: 1px solid #FEF3C7">
    <div class="st">منح نقاط تميز (يدوي)</div>
    <div class="fg2">
      <div class="fg"><label class="fl">الفصل</label><select id="lb-cls" onchange="loadLbStus()"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">الطالب</label><select id="lb-stu"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">عدد النقاط</label><input type="number" id="lb-pts" value="5"></div>
      <div class="fg"><label class="fl">السبب</label><input type="text" id="lb-reason" placeholder="مثال: مشاركة متميزة"></div>
    </div>
    <button class="btn bp1" onclick="addPointsManual()">✨ منح النقاط</button>
    <div id="lb-st" style="margin-top:10px"></div>
  </div>
</div>

<!-- ── تبويب الطلاب المستثنون (جديد) ────────────────── -->
<div id="tab-exempted_students">
  <h2 class="pt"><i class="fas fa-user-slash"></i> الطلاب المستثنون (ظروف خاصة)</h2>
  <div class="section">
    <div class="st">إضافة طالب للاستثناء</div>
    <div class="ab ai">📌 الطالب المستثنى لن يظهر في أي رصد للغياب أو التأخر أو التقارير والرسائل.</div>
    <div class="fg2">
      <div class="fg"><label class="fl">الفصل</label><select id="ex-cls" onchange="loadClsForEx()"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">الطالب</label><select id="ex-stu"><option value="">اختر</option></select></div>
      <div class="fg"><label class="fl">سبب الاستثناء</label><input type="text" id="ex-reason" placeholder="مثال: ظروف صحية خاصة"></div>
    </div>
    <button class="btn bp1" onclick="addExemptedStudent()">+ إضافة للقائمة</button>
    <div id="ex-st" style="margin-top:10px"></div>
  </div>
  <div class="section">
    <div class="st">القائمة الحالية للطلاب المستثنين</div>
    <div class="tw"><table>
      <thead><tr><th>الطالب</th><th>الفصل</th><th>السبب</th><th>تاريخ الإضافة</th><th>حذف</th></tr></thead>
      <tbody id="ex-table"></tbody></table></div>
  </div>
</div>

<!-- ── تبويب قصص المدرسة (جديد) ────────────────── -->
<div id="tab-school_stories">
  <h2 class="pt"><i class="fas fa-camera-retro" style="color:#E91E63"></i> قصص المدرسة (أنشطة الطلاب)</h2>
  <div class="section">
    <div class="st">إضافة قصة جديدة</div>
    <div class="ab ai">💡 الصور المرفوعة هنا ستظهر كـ "سناب" أو "كاروسيل" في بوابة ولي الأمر لتبرز أنشطة المدرسة.</div>
    <div class="fg2">
      <div class="fg"><label class="fl">عنوان النشاط (اختياري)</label><input type="text" id="ss-title" placeholder="مثال: تكريم المتفوقين"></div>
      <div class="fg"><label class="fl">الصور <span style="font-weight:400;color:var(--mu);font-size:12px">(يمكن اختيار أكثر من صورة)</span></label><input type="file" id="ss-file" accept="image/*" multiple></div>
    </div>
    <button class="btn bp1" onclick="uploadStory()" style="margin-top:10px">📤 رفع ونشر القصة</button>
    <div id="ss-upload-st" style="margin-top:10px"></div>
  </div>
  
  <div class="section">
    <div class="st">القصص المنشورة حالياً</div>
    <div id="ss-list" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:15px;margin-top:10px">
      <!-- ستُملأ بالجافا سكريبت -->
    </div>
  </div>
</div>

<!-- ── تبويب إدارة النقاط (إداري) ────────────────── -->
<div id="tab-points_control">
  <div class="top-header" style="margin-bottom:20px">
    <h2 class="pt" style="margin:0"><i class="fas fa-coins" style="color:#f59e0b"></i> إدارة أرصدة وسياسات النقاط</h2>
    <p style="color:var(--mu); font-size:14px">تحكم في أرصدة المعلمين الشهرية وراقب استهلاكهم لنقاط التميز.</p>
  </div>

  <!-- بطاقات التحكم السريع -->
  <div class="fg2" style="margin-bottom:24px">
    <!-- بطاقة الإعدادات -->
    <div class="section" style="flex:1; border-top:4px solid #3b82f6">
      <div class="st"><i class="fas fa-cog"></i> سياسة النقاط الشهرية</div>
      <p style="font-size:13px; color:var(--mu); margin:8px 0">حدد عدد النقاط الافتراضي الذي يحصل عليه كل معلم شهرياً.</p>
      <div class="fg" style="margin-top:15px">
        <label class="fl">الحد الشهري الافتراضي</label>
        <div style="display:flex; gap:8px">
          <input type="number" id="pc-limit-cfg" placeholder="مثال: 100" style="flex:1; font-weight:700; text-align:center; font-size:18px">
          <button class="btn bp1" onclick="savePointsSettings()"><i class="fas fa-save"></i> حفظ</button>
        </div>
      </div>
    </div>
    
    <!-- بطاقة زيادة الرصيد -->
    <div class="section" style="flex:1.5; border-top:4px solid #10b981; background:linear-gradient(to bottom, #f0fdf4, #fff)">
      <div class="st" style="color:#15803d"><i class="fas fa-plus-circle"></i> منح رصيد إضافي (استثنائي)</div>
      <div class="fg2" style="margin-top:12px">
        <div class="fg" style="flex:1.5"><label class="fl">المستخدم (المعلم/الموظف)</label>
          <select id="pc-adj-user" style="font-weight:600"><option value="">جاري التحميل...</option></select></div>
        <div class="fg" style="flex:0.8"><label class="fl">عدد النقاط</label>
          <input type="number" id="pc-adj-pts" value="50" style="font-weight:700; color:#16a34a; text-align:center"></div>
      </div>
      <div class="fg" style="margin-top:10px">
        <label class="fl">السبب (يظهر في سجلات الإدارة)</label>
        <div style="display:flex; gap:8px">
          <input type="text" id="pc-adj-reason" placeholder="مثال: مكافأة لنشاط مدرسي محدد" style="flex:1">
          <button class="btn bp1" style="background:#16a34a" onclick="adjustUserPoints()"><i class="fas fa-check"></i> تنفيذ المنح</button>
        </div>
      </div>
    </div>
  </div>

  <!-- جداول البيانات -->
  <div class="fg2">
    <!-- استهلاك المعلمين -->
    <div class="section" style="flex:1">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px">
        <div class="st"><i class="fas fa-chart-pie"></i> استهلاك المعلمين</div>
        <input type="month" id="pc-month" onchange="loadTeachersUsage()" class="bsm" style="width:auto; padding:4px 8px">
      </div>
      <div class="tw" style="max-height:450px">
        <table>
          <thead>
            <tr><th>المعلم</th><th>المستهلك</th><th>إضافي</th><th>المتبقي</th><th>الحالة</th></tr>
          </thead>
          <tbody id="pc-usage-table-v2"></tbody>
        </table>
      </div>
    </div>

    <!-- السجل العام -->
    <div class="section" style="flex:1.5">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px">
        <div class="st"><i class="fas fa-list-ul"></i> سجل عمليات المنح (الأخيرة)</div>
        <button class="btn bp2 bsm" onclick="loadPointsAdminLogs()"><i class="fas fa-sync"></i> تحديث</button>
      </div>
      <div class="tw" style="max-height:450px">
        <table>
          <thead>
            <tr><th>التاريخ</th><th>بواسطة</th><th>للطالب</th><th>النقاط</th><th>السبب</th><th>إجراء</th></tr>
          </thead>
          <tbody id="pc-logs-table-v2"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<!-- ══════════ تبويب إدارة الباصات ══════════ -->
<div id="tab-buses">
  <h2 class="pt"><i class="fas fa-bus"></i> إدارة الباصات</h2>
  <div class="it">
    <button class="itb active" onclick="si('buses','bus-panel-list');loadBusesList()">🚌 الباصات</button>
    <button class="itb" onclick="si('buses','bus-panel-today');loadBusTodayView()">📅 رحلات اليوم</button>
    <button class="itb" onclick="si('buses','bus-panel-schedule');loadBusSchedCfg()">⏰ الجدولة</button>
    <button class="itb" onclick="si('buses','bus-panel-holidays');loadHolidaysList()">🏖️ الإجازات</button>
  </div>

  <div id="bus-panel-list" class="ip active">
    <div class="section">
      <div class="st" style="display:flex;justify-content:space-between;align-items:center">
        <span>قائمة الباصات</span>
        <button class="btn bp1 bsm" onclick="openBusModal()">+ إضافة باص</button>
      </div>
      <div class="tw">
        <table>
          <thead><tr><th>اسم الباص</th><th>السائق</th><th>الجوال</th><th>المسار</th><th>عدد الطلاب</th><th style="width:180px">إجراء</th></tr></thead>
          <tbody id="buses-tbody"></tbody>
        </table>
      </div>
    </div>
  </div>

  <div id="bus-panel-today" class="ip">
    <div class="section">
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:14px;flex-wrap:wrap">
        <span class="st" style="margin:0">رحلات يوم:</span>
        <input type="date" id="bus-trip-date" style="border:1px solid #ddd;border-radius:6px;padding:6px 10px;font-size:13px">
        <button class="btn bp1 bsm" onclick="loadBusTodayView()">🔄 تحديث</button>
        <span id="bus-day-badge" style="font-size:12px;padding:3px 10px;border-radius:20px;background:#f1f5f9;color:#64748b"></span>
      </div>
      <div id="bus-today-grid"></div>
    </div>
  </div>

  <div id="bus-panel-schedule" class="ip">
    <div class="section">
      <div class="st">إعدادات الإرسال التلقائي للروابط</div>
      <div class="fg2">
        <div class="fg">
          <label class="fl">تفعيل الإرسال التلقائي</label>
          <select id="bus-sched-enabled"><option value="1">✅ مفعّل</option><option value="0">⛔ معطّل</option></select>
        </div>
        <div class="fg">
          <label class="fl">⏰ وقت إرسال رابط الذهاب الصباحي</label>
          <input type="time" id="bus-morning-time">
        </div>
        <div class="fg">
          <label class="fl">⏰ وقت إرسال رابط الإياب الظهري</label>
          <input type="time" id="bus-afternoon-time">
        </div>
      </div>
      <div style="margin:16px 0 8px;border-top:1px solid #e2e8f0;padding-top:14px">
        <div class="st" style="margin-bottom:10px">إشعارات أولياء الأمور</div>
        <div class="fg2">
          <div class="fg">
            <label class="fl">📲 إشعار ولي الأمر عند صعود الطالب</label>
            <select id="bus-notify-parent">
              <option value="1">✅ مفعّل — إرسال رسالة عند كل صعود</option>
              <option value="0">⛔ معطّل</option>
            </select>
          </div>
        </div>
        <div style="padding:10px 12px;background:#f0fdf4;border-radius:8px;font-size:12px;color:#166534;border:1px solid #bbf7d0;margin-top:8px">
          📩 عند التفعيل: يُرسَل واتساب لولي الأمر فور ضغط السائق على ✅ صعد يُعلمه بصعود ابنه/ابنته للباص.
        </div>
      </div>
      <div style="margin:12px 0;padding:12px;background:#fffbeb;border-radius:8px;font-size:13px;color:#92400e;border:1px solid #fde68a;line-height:1.8">
        ℹ️ <strong>ملاحظة:</strong> يُرسل الرابط تلقائياً لجميع السائقين في الوقت المحدد — <strong>ما عدا</strong> أيام الجمعة والسبت والإجازات المسجّلة.
      </div>
      <button class="btn bp1" onclick="saveBusSchedCfg()">💾 حفظ الإعدادات</button>
      <span id="bus-sched-msg" style="margin-right:10px;font-size:13px"></span>
    </div>
  </div>

  <div id="bus-panel-holidays" class="ip">
    <div class="section">
      <div class="st">إضافة إجازة رسمية</div>
      <div class="fg2">
        <div class="fg"><label class="fl">📅 تاريخ الإجازة</label><input type="date" id="holiday-date"></div>
        <div class="fg"><label class="fl">📝 اسم / وصف الإجازة</label><input type="text" id="holiday-label" placeholder="مثل: اليوم الوطني، إجازة عيد الفطر..."></div>
      </div>
      <div style="display:flex;gap:8px;margin-top:8px;align-items:center">
        <button class="btn bp1 bsm" onclick="addHolidayEntry()">➕ إضافة</button>
        <span id="holiday-msg" style="font-size:13px"></span>
      </div>
      <div class="st" style="margin-top:18px">الإجازات المسجّلة</div>
      <div class="tw">
        <table><thead><tr><th>التاريخ</th><th>اليوم</th><th>الوصف</th><th>إجراء</th></tr></thead>
        <tbody id="holidays-tbody"></tbody></table>
      </div>
    </div>
  </div>

  <!-- Modal: إضافة / تعديل باص -->
  <div id="bus-modal-ov" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:9998;align-items:center;justify-content:center">
    <div style="background:#fff;border-radius:14px;padding:24px;width:min(500px,95vw);max-height:90vh;overflow-y:auto;direction:rtl;margin:auto;margin-top:60px">
      <h3 style="margin-bottom:16px;color:#1e3a5f" id="bus-modal-ttl">إضافة باص</h3>
      <input type="hidden" id="bus-edit-id">
      <div class="fg2">
        <div class="fg"><label class="fl">اسم الباص *</label><input type="text" id="bus-f-name"></div>
        <div class="fg"><label class="fl">اسم السائق *</label><input type="text" id="bus-f-driver"></div>
        <div class="fg"><label class="fl">جوال السائق *</label><input type="text" id="bus-f-phone" placeholder="05xxxxxxxx"></div>
        <div class="fg"><label class="fl">المسار (اختياري)</label><input type="text" id="bus-f-route" placeholder="مثل: حي السلام — المدرسة"></div>
      </div>
      <div style="display:flex;gap:10px;margin-top:16px;justify-content:flex-end">
        <button class="btn" onclick="closeBusModal()" style="background:#f1f5f9;color:#475569;min-width:80px">إلغاء</button>
        <button class="btn bp1" onclick="saveBusForm()">💾 حفظ</button>
      </div>
      <div id="bus-form-msg" style="margin-top:8px;font-size:13px"></div>
    </div>
  </div>

  <!-- Modal: تعيين الطلاب -->
  <div id="assign-modal-ov" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:9998;align-items:center;justify-content:center">
    <div style="background:#fff;border-radius:14px;padding:24px;width:min(600px,95vw);max-height:88vh;overflow-y:auto;direction:rtl;margin:auto;margin-top:40px">
      <h3 style="margin-bottom:4px;color:#1e3a5f">تعيين الطلاب للباص</h3>
      <p style="font-size:13px;color:#64748b;margin-bottom:12px" id="assign-bus-lbl"></p>
      <input type="text" id="assign-search" placeholder="🔍 بحث باسم الطالب أو الفصل..."
             oninput="filterAssignStudents()"
             style="width:100%;border:1px solid #ddd;border-radius:8px;padding:8px 12px;margin-bottom:10px;font-size:13px;box-sizing:border-box">
      <div style="display:flex;gap:6px;margin-bottom:8px">
        <button class="btn bsm" onclick="selectAllAssign(true)" style="background:#dcfce7;color:#166534;font-size:12px">✅ تحديد الكل</button>
        <button class="btn bsm" onclick="selectAllAssign(false)" style="background:#fee2e2;color:#991b1b;font-size:12px">❌ إلغاء الكل</button>
        <span style="flex:1"></span>
        <span id="assign-cnt" style="font-size:13px;color:#64748b;line-height:2"></span>
      </div>
      <div style="max-height:50vh;overflow-y:auto;border:1px solid #e2e8f0;border-radius:8px;padding:6px" id="assign-list"></div>
      <div style="display:flex;gap:10px;margin-top:14px;justify-content:flex-end">
        <button class="btn" onclick="closeAssignModal()" style="background:#f1f5f9;color:#475569;min-width:80px">إلغاء</button>
        <button class="btn bp1" onclick="saveAssignStudents()">💾 حفظ التعيين</button>
      </div>
      <input type="hidden" id="assign-bus-id">
    </div>
  </div>
</div>
'''


    # ── JavaScript الكامل المضغوط ─────────────────────────────
    js = r"""
window.onerror = function(msg, url, line, col, error) {
    alert("❌ حصل خطأ في المتصفح:\n" + msg + "\n\nالمكان: " + url + ":" + line);
    return false;
};
var today=new Date().toISOString().split('T')[0];
var _gender='boys', _me=null, _notes=[];
try{_notes=JSON.parse(localStorage.getItem('darb_notes')||'[]');}catch(e){}

/* التبويب المطلوب من الرابط: /web/dashboard?tab=absences
   يفتح الشاشة مباشرةً بدل «لوحة المراقبة» دائماً — يفيد في مشاركة رابط
   شاشة بعينها، وفي بقاء التبويب بعد إعادة تحميل الصفحة. */
function _wantedTab(){
  try{
    var t=new URLSearchParams(location.search).get('tab')||
          (location.hash||'').replace(/^#/,'');
    if(t&&document.getElementById('tab-'+t))return t;
  }catch(e){}
  /* كان يسقط على 'dashboard' ثابتاً. ومنذ أن حُجبت «لوحة المراقبة» عن
     المعلّم صار ذلك يُهبطه على تبويبٍ لا يملكه — شاشةٌ فارغة عند كل
     دخول. فالسقوط الآن على أول تبويبٍ ظاهرٍ له فعلاً. */
  try{
    if(document.getElementById('tab-dashboard') &&
       document.querySelector('.tab-btn[data-key="dashboard"]')) return 'dashboard';
    var b=document.querySelector('.tab-btn[data-key]');
    if(b) return b.getAttribute('data-key');
  }catch(e){}
  return 'dashboard';
}
window.onload=function(){
  console.log("🚀 DarbStu Web Dashboard Loaded - Version Update Applied");
  setDates();loadMe();showTab(_wantedTab());checkUnreadCirculars();setTimeout(checkUnreadTeacherReports,2000);
};

function setDates(){
  ['dash-date','abs-date','tard-date','exc-date','perm-date','sa-date','st-date','ar-date',
   'np-date','lm-date','exc-date-new','noor-date','co-date','lg-from','lg-to','wr-from','wr-to'].forEach(function(id){
    var el=document.getElementById(id);if(el)el.value=today;});
  // ضبط تواريخ الأسبوع للتعزيز
  var d = new Date();
  var day = d.getDay(); // 0=Sun, 4=Thu
  var sun = new Date(d); sun.setDate(d.getDate() - day);
  var thu = new Date(sun); thu.setDate(sun.getDate() + 4);
  var f1 = document.getElementById('wr-from'); if(f1) f1.value = sun.toISOString().split('T')[0];
  var f2 = document.getElementById('wr-to'); if(f2) f2.value = thu.toISOString().split('T')[0];
  
  // ضبط حقل شهر إدارة النقاط
  var pcm = document.getElementById('pc-month'); if(pcm) pcm.value = today.slice(0,7);
}

async function api(url,opts){
  const controller = new AbortController();
  const id = setTimeout(() => controller.abort(), 15000); 
  try{
    // إضافة قيمة عشوائية لمنع التخزين المؤقت (Cache Busting)
    var sep = url.indexOf('?') >= 0 ? '&' : '?';
    var finalUrl = url + sep + '_t=' + Date.now();
    
    var r = await fetch(finalUrl,{...opts, signal: controller.signal});
    clearTimeout(id);
    if(r.status===401){location.href='/web/login';return null;}
    return r.json();
  } catch(e){
    console.warn('API Error/Timeout:', url, e);
    return null;
  }
}

async function loadMe(){
  var d=await api('/web/api/me');if(!d)return;
  _me=d;
  if(d.school)document.getElementById('sc-name').textContent=d.school;
  if(d.name)document.getElementById('user-name').textContent='أهلاً بعودتك، ' + d.name;
  else if(d.username)document.getElementById('user-name').textContent='أهلاً بعودتك، ' + d.username;
  if(d.gender)_gender=d.gender;
  if(d.is_girls)document.documentElement.style.setProperty('--pr','#7C3AED');
  
  // تحميل إعدادات النقاط للمدير
  if(d.role === 'admin'){
      api('/web/api/config').then(cfg => {
          if(cfg && cfg.monthly_points_limit){
              var el = document.getElementById('pc-limit-cfg');
              if(el) el.value = cfg.monthly_points_limit;
          }
      });
  }
  loadClasses();
}

/* ── TAB SWITCHING ── */
function showTab(key){
  document.querySelectorAll('#tc>div').forEach(function(d){d.classList.remove('active');});
  document.querySelectorAll('.tab-btn').forEach(function(b){b.classList.remove('active');});
  var tab=document.getElementById('tab-'+key);if(tab)tab.classList.add('active');
  document.querySelectorAll('.tab-btn[data-key="'+key+'"]').forEach(function(b){b.classList.add('active');});
  var L={
    'dashboard':loadDashboard,'links':loadLinks,'live_monitor':loadLiveMonitor,
    'reg_absence':loadClasses,'reg_tardiness':loadClasses,
    'absences':function(){loadAbsences();fillSel('abs-class-filter');},
    'tardiness':loadTardiness,'excuses':loadExcuses,'permissions':loadPermissions,
    'logs':function(){fillSel('lg-cls');},
    'absence_mgmt':function(){fillSel('am-cls');fillSel('am-bc');},
    'reports_print':function(){arInit();},
    'admin_report':generateAdminReport,
    'student_analysis':function(){fillSel('an-class');},
    'top_absent':loadTopAbsent,'alerts':loadAlerts,
    'messages_report':function(){fillSel('mr-cls');mrQuick(6);},
    'new_permission':function(){loadClasses();loadTodayPerms();},
    'student_mgmt':function(){loadStudents();fillSel('sm-cls');},
    'teachers_mgmt':loadTeachersMgmt,
    'admins_mgmt':loadAdminsMgmt,
    'add_student':function(){fillSel('as-cls');},
    'class_naming':loadClassList,
    'phones':function(){loadStudents();fillSel('ph-cls');},
    'parent_calls_board':pcbInit,
    'noor_export':function(){fillSel('noor-cls');},
    'madrasati_sync':madrasatiInit,
    'madrasati_my_account':madrasatiMyInit,
    'results':function(){},
    'counselor':function(){fillSel('co-cls');fillSel('coa-cls');loadCoSessions();loadCounselorList();},
    'circulars': loadCirculars,
    'school_settings':loadSettings,
    'users':loadUsers,'backup':loadBackups,
    'quick_notes':renderNotes,
    'schedule_links':function(){fillSel('sch-cls');loadSchedule();},
    'tardiness_recipients':loadRecipients,
    'grade_analysis':function(){fillSel('ga-cls');},
    'term_report':function(){fillSel('tr-cls');},
    'weekly_reward':loadWeeklyReward,
    'leaderboard':function(){fillSel('lb-cls');loadLeaderboard();loadTeacherBalance();},
    'exempted_students':function(){fillSel('ex-cls');loadExemptedStudents();},
    'points_control': function(){ loadPointsAdminLogs(); loadTeachersUsage(); loadUsersForAdj(); },
    'school_stories':loadStories,
    'teacher_gradebook':ttInit,
    'referral_teacher':function(){loadRefStudents();loadRefHistory();},
    'referral_deputy':loadDeputyReferrals,
    'teacher_forms':function(){
      var uname = (_me&&_me.name)?_me.name:'';
      var eL=document.getElementById('tfl-executor');var eP=document.getElementById('tfp-executor');
      if(eL&&!eL.value)eL.value=uname;
      if(eP&&!eP.value)eP.value=uname;
    },
    'teacher_reports_admin': loadTeacherReportsAdmin,
    'school_reports': loadSchoolReports,
    'partial_absence':function(){document.getElementById('pa-date').value=today;loadEscapedReport();},
    'send_absence':function(){},
    'send_tardiness':function(){},
    'parent_visits':pvInit,
    'contact_confirm':ccLoad,
  };
  if(L[key])L[key]();
  if(window.innerWidth<=768)closeSidebar();
}

/* ── INNER TABS ── */
function si(tabKey,panelId){
  var par=document.getElementById('tab-'+tabKey);if(!par)return;
  par.querySelectorAll('.ip').forEach(function(p){p.classList.remove('active');});
  par.querySelectorAll('.itb').forEach(function(b){b.classList.remove('active');});
  var p=document.getElementById(panelId);if(p)p.classList.add('active');
  // تفعيل الزر المطابق: إما الحدث الحالي أو بالبحث عن onclick
  var ev=(typeof event!=='undefined')?event:null;
  if(ev&&ev.target&&ev.target.classList&&ev.target.classList.contains('itb')){
    ev.target.classList.add('active');
  } else {
    par.querySelectorAll('.itb').forEach(function(b){
      var oc=b.getAttribute('onclick')||'';
      if(oc.indexOf("'"+panelId+"'")>=0) b.classList.add('active');
    });
  }
}

/* ── SIDEBAR ── */
function toggleSidebar(){var sb=document.getElementById('sb');var ov=document.getElementById('ov');var mt=document.getElementById('mt');
  if(sb.classList.contains('open')){closeSidebar();}
  else{sb.classList.add('open');ov.classList.add('show');mt.classList.add('open');document.body.style.overflow='hidden';}}
function closeSidebar(){document.getElementById('sb').classList.remove('open');document.getElementById('ov').classList.remove('show');
  document.getElementById('mt').classList.remove('open');document.body.style.overflow='';}

/* ── CIRCULARS ── */
async function loadCirculars(){
  try {
    var cont=document.getElementById('circ-list'); if(!cont)return;
    if(!_me || !_me.username) {
       var me_data = await api('/web/api/me');
       if(me_data && me_data.ok) { _me = me_data; }
    }
    console.log('loadCirculars: fetching list...');
    var d = await api('/web/api/circulars/list');
    if(!d || !d.ok){
      console.error('loadCirculars: API failed', d);
      cont.innerHTML='<div class="section" style="color:#b91c1c;text-align:center;padding:30px">❌ فشل تحميل القائمة: '+(d?d.msg:'انقطع الاتصال بالسيرفر')+'</div>';
      return;
    }
    
    var circs = d.rows || [];
    if(circs.length===0){
      cont.innerHTML='<div class="section" style="color:var(--mu);text-align:center;padding:80px 0;background:rgba(255,255,255,0.5)">' + 
                     '<div style="font-size:48px;margin-bottom:15px">📭</div>' +
                     '<div style="font-size:18px;font-weight:bold;color:#64748b">لا توجد تعاميم أو نشرات حالياً</div>' +
                     '<div style="font-size:13px;margin-top:5px">سيظهر هنا ما يتم نشره من قبل الإدارة</div></div>';
      return;
    }
    
    var html = '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:24px;animation:slideUp 0.5s ease-out">';
    for (var i = 0; i < circs.length; i++) {
        var c = circs[i];
        try {
          var myRole = (_me && _me.role) ? _me.role : 'teacher';
          var isAdmin = (myRole === 'admin');
          var isRead = isAdmin ? true : (c.is_read > 0);
          
          var statusBadge = isRead ? 
              '<span style="background:#f1f5f9;color:#64748b;font-size:11px;padding:3px 10px;border-radius:20px;font-weight:600">مقروء</span>' : 
              '<span style="background:#fff7ed;color:#ea580c;border:1px solid #ffedd5;font-size:11px;padding:3px 10px;border-radius:20px;font-weight:700">جديد ✨</span>';
          
          if(isAdmin) statusBadge = '<span style="background:#f0f9ff;color:#0369a1;font-size:11px;padding:3px 10px;border-radius:20px;font-weight:600">📊 '+ (c.read_count||0) +' قراءات</span>';
  
          var attBtn = c.attachment_path ? 
              '<a href="/data/'+c.attachment_path+'" target="_blank" class="btn" style="background:#f8fafc;color:#1e293b;border:1px solid #e2e8f0;margin-top:16px;display:flex;align-items:center;justify-content:center;gap:8px;font-weight:bold;width:100%;transition:0.2s;text-decoration:none"><i class="fas fa-paperclip"></i> فتح المرفق</a>' : '';
          
          var delBtn = isAdmin ? 
              '<button class="btn" style="background:transparent;color:#ef4444;padding:4px;border:none;cursor:pointer;opacity:0.6" onclick="deleteCirc('+c.id+')" title="حذف التعميم"><i class="fas fa-trash-alt"></i></button>' : '';
  
          html += '<div class="section" style="border:none;border-top:5px solid '+(isRead?'#e2e8f0':'#f97316')+';display:flex;flex-direction:column;min-height:220px;transition:transform 0.2s;box-shadow:0 4px 12px rgba(0,0,0,0.05)">'+
            '<div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px">'+
              '<div><div style="font-size:10px;color:var(--mu);margin-bottom:4px;display:flex;align-items:center;gap:4px"><i class="fas fa-calendar-day"></i> '+ (c.date||'---') +'</div>'+
              '<strong style="font-size:17px;color:#1e293b;line-height:1.4">'+(c.title||'بدون عنوان')+'</strong></div>'+
              '<div style="display:flex;align-items:center;gap:10px">'+delBtn+statusBadge+'</div>'+
            '</div>'+
            '<div style="flex-grow:1;font-size:14px;line-height:1.7;color:#475569;margin-bottom:15px;white-space:pre-wrap">'+ (c.content||'') +'</div>'+
            '<div style="border-top:1px solid #f1f5f9;margin:0 -15px;padding:0 15px">' + attBtn + '</div>' + 
            (!isRead && !isAdmin ? '<button class="btn" style="background:#f97316;color:#fff;margin-top:10px;width:100%;border:none;font-weight:bold" onclick="markCircRead('+c.id+')">تحديد كمقروء ✅</button>' : '')+
            '</div>';
        } catch(err) { console.error('Render error:', err); }
    }
    html += '</div>';
    cont.innerHTML = html;
    console.log('loadCirculars: Render complete');
  } catch(e) {
    console.error('loadCirculars EXCEPTION:', e);
    cont.innerHTML='<div class="section" style="color:#b91c1c">❌ خطأ تقني في معالجة القائمة. يرجى تحديث الصفحة.</div>';
  }
}

async function deleteCirc(id){
  if(!confirm('هل أنت متأكد من حذف هذا التعميم نهائياً؟')) return;
  try {
    var r = await fetch('/web/api/circulars/delete/'+id, {method:'POST'});
    var d = await r.json();
    if(d.ok) { loadCirculars(); } else { alert('❌ فشل الحذف: ' + d.msg); }
  } catch(e) { alert('❌ خطأ في الاتصال بالسيرفر'); }
}

async function submitCircular(){
  var title=document.getElementById('ci-title').value.trim();
  var target=document.getElementById('ci-target').value;
  var content=document.getElementById('ci-content').value.trim();
  var fileInput=document.getElementById('ci-file');
  if(!title){ss('ci-status','أدخل عنوان التعميم أو النشرة','er');return;}
  ss('ci-status','⏳ جارٍ النشر...','in');
  var fd=new FormData();fd.append('title',title);fd.append('target_role',target);fd.append('content',content);
  if(fileInput.files.length)fd.append('file',fileInput.files[0]);
  try{
    var r=await fetch('/web/api/circulars/create',{method:'POST',body:fd});
    var d=await r.json();
    if(d.ok){ss('ci-status','✅ تم النشر بنجاح','ok');loadCirculars();si('circulars','circ-list');}
    else ss('ci-status','❌ '+(d.msg||'فشل'),'er');
  }catch(e){ss('ci-status','❌ خطأ اتصال بالسيرفر','er');}
}

async function markCircRead(id){
  try {
    var r=await fetch('/web/api/circulars/mark-read',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:id})});
    var d=await r.json();if(d.ok){loadCirculars(); if(_me) loadMe();}
  } catch(e) { console.error('markCircRead error:', e); }
}

/* ── STATUS ── */
function ss(id,msg,type){var el=document.getElementById(id);if(!el)return;
  el.className='sm s'+(type||'in');el.textContent=msg;el.style.display='block';}

/* ── تأكيد أرقام أولياء الأمور ── */
var _ccTimer=null;
function _ccEsc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function _ccTime(s){
  if(!s)return '';
  var d=new Date(s); if(isNaN(d.getTime()))return s;
  var days=['الأحد','الاثنين','الثلاثاء','الأربعاء','الخميس','الجمعة','السبت'];
  var same=(new Date()).toDateString()===d.toDateString();
  return (same?'اليوم':days[d.getDay()])+' الساعة '+d.getHours()+':'+('0'+d.getMinutes()).slice(-2);
}
function _ccCard(label,val,color){
  return '<div style="background:#fff;border:1px solid #E2E8F0;border-radius:10px;padding:10px 12px">'+
    '<div style="font-size:12px;color:var(--mu)">'+label+'</div>'+
    '<div style="font-size:20px;font-weight:700;color:'+(color||'inherit')+'">'+(val==null?0:val)+'</div></div>';
}
async function ccLoad(){
  clearTimeout(_ccTimer);
  var d=null;
  try{ var r=await fetch('/web/api/contact-confirm/status'); d=await r.json(); }
  catch(e){ ss('cc-msg','تعذّر الاتصال بالخادم','er'); return; }
  if(!d||!d.ok){ ss('cc-msg',(d&&d.msg)||'تعذّر تحميل الحالة','er'); return; }
  document.getElementById('cc-preview').textContent=d.preview||'';
  var st=d.status, running=(st==='running'), waiting=(running&&d.wait_until);
  var label=running?(waiting?'⏳ متوقّفة مؤقتاً حتى '+_ccTime(d.wait_until):'📤 جارٍ الإرسال')
           :st==='done'?'✅ اكتمل الإرسال':st==='stopped'?'⏸ موقوفة':'لم يبدأ الإرسال بعد';
  var h='<b>'+label+'</b>';
  if(d.reason)h+='<div style="color:var(--mu);font-size:12.5px;margin-top:4px">'+_ccEsc(d.reason)+'</div>';
  if(running&&!d.server_ready&&(d.reason||'').indexOf('خادم الواتساب')<0)
    h+='<div class="ab aw" style="margin-top:8px">خادم الواتساب غير متصل الآن — تنتظر الحملة حتى يعود.</div>';
  document.getElementById('cc-state').innerHTML=h;
  var sk=d.skipped||{}, bad=(sk.no_phone||0)+(sk.invalid||0), fail=(d.failed||0)+(d.unsure||0);
  document.getElementById('cc-stats').innerHTML=
    _ccCard('أرقام أولياء الأمور',d.total)+
    _ccCard('وصلتهم الرسالة',d.sent,'#059669')+
    _ccCard('المتبقي',d.remaining)+
    (d.deferred?_ccCard('مؤجَّلة لطلب معلّق',d.deferred,'#B45309'):'')+
    (fail?_ccCard('تعذّر الإرسال',fail,'#DC2626'):'')+
    (bad?_ccCard('طلاب بلا رقم صالح',bad,'#64748B'):'');
  var c=d.capacity||{}, hr=d.hours||{}, t='';
  if(c.new_limit!=null)t='رصيد الأرقام الجديدة اليوم: '+c.new_remaining+' من '+c.new_limit+'، ويبقى منه '+c.reserve+' لرسائل الغياب.';
  if(hr.from!=null)t+=(t?'<br>':'')+'ساعات الإرسال من '+hr.from+':00 إلى '+hr.to+':00، والأرقام التي لم تُراسَل من قبل بعد '+hr.new_from+':00.';
  document.getElementById('cc-cap').innerHTML=t;
  var bs=document.getElementById('cc-start');
  bs.style.display=running?'none':'';
  bs.textContent=st==='stopped'?'▶ متابعة الإرسال':(st==='done'?'📤 إرسال للأرقام الجديدة':'📤 بدء الإرسال');
  document.getElementById('cc-stop').style.display=running?'':'none';
  document.getElementById('cc-reset').style.display=(!running&&d.started_at)?'':'none';
  var f=d.failed_list||[], fh='';
  if(f.length){
    fh='<div class="st">تعذّر الإرسال إلى هذه الأرقام — صحّحها في إدارة الجوالات</div><div class="tw"><table><thead><tr><th>الطالب</th><th>الفصل</th><th>السبب</th></tr></thead><tbody>';
    f.forEach(function(x){fh+='<tr><td>'+_ccEsc(x.names)+'</td><td>'+_ccEsc(x.class)+'</td><td>'+_ccEsc(x.why)+'</td></tr>';});
    fh+='</tbody></table></div>';
  }
  document.getElementById('cc-failed').innerHTML=fh;
  var T=d.test||{}, tr=(T.status==='running'), to='';
  if(T.rows&&T.rows.length){
    var tl=tr?'⏳ التجربة جارية':(T.status==='done'?'✅ انتهت التجربة':'⏸ أُلغيت التجربة');
    to='<b>'+tl+'</b> — إلى الرقم المنتهي بـ '+_ccEsc(T.phone_tail);
    if(tr&&T.reason)to+='<div style="color:var(--mu);font-size:12.5px;margin-top:4px">'+_ccEsc(T.reason)+'</div>';
    to+='<div class="tw" style="margin-top:6px"><table><thead><tr><th>الرسالة باسم</th><th>النتيجة</th></tr></thead><tbody>';
    T.rows.forEach(function(x){
      var res=x.st==='sent'?'✅ أُرسلت':((x.st==='failed'||x.st==='unsure')?'❌ '+_ccEsc(x.why):'⏳ بانتظار دورها');
      to+='<tr><td>'+_ccEsc(x.names)+'</td><td>'+res+'</td></tr>';
    });
    to+='</tbody></table></div>';
    if(T.status==='done')to+='<div class="ab as" style="margin-top:8px;font-size:12.5px">افتح الواتساب في جوالك وراجع نص الرسالة، ثم ردّ عليها بكلمة «تم» وتأكد أنه لا يصلك ردّ آلي من البوت.</div>';
  }
  document.getElementById('cc-test-out').innerHTML=to;
  document.getElementById('cc-test-btn').style.display=tr?'none':'';
  document.getElementById('cc-test-stop').style.display=tr?'':'none';
  var tab=document.getElementById('tab-contact_confirm');
  if(tab&&tab.classList.contains('active'))_ccTimer=setTimeout(ccLoad,tr?4000:(running?15000:60000));
}
async function _ccPost(path){
  try{
    var r=await fetch('/web/api/contact-confirm/'+path,{method:'POST'}); var d=await r.json();
    if(!d.ok)ss('cc-msg',d.msg||'تعذّر تنفيذ الطلب','er');
    else document.getElementById('cc-msg').style.display='none';
  }catch(e){ss('cc-msg','تعذّر الاتصال بالخادم','er');}
  ccLoad();
}
function ccStart(){
  if(!confirm('ستُرسل رسالة التأكيد لأولياء الأمور على دفعات حسب سقف الواتساب اليومي، وقد يستغرق ذلك عدة أيام. هل تريد البدء؟'))return;
  _ccPost('start');
}
function ccStop(){_ccPost('stop');}
function ccReset(){
  if(!confirm('سيُعاد الإرسال لكل أولياء الأمور من البداية، حتى من وصلتهم الرسالة. هل أنت متأكد؟'))return;
  _ccPost('reset');
}
function ccTest(){
  var ph=(document.getElementById('cc-test-phone').value||'').trim();
  if(!ph){ss('cc-msg','اكتب رقم جوالك أولاً','er');return;}
  var n=document.getElementById('cc-test-count').value;
  if(!confirm('ستُرسل '+n+' رسالة تجربة إلى الرقم '+ph+' الآن. متابعة؟'))return;
  _ccTestStart(ph,parseInt(n,10));
}
async function _ccTestStart(ph,n){
  try{
    var r=await fetch('/web/api/contact-confirm/test',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({phone:ph,count:n})});
    var d=await r.json();
    if(!d.ok)ss('cc-msg',d.msg||'تعذّرت التجربة','er');
    else document.getElementById('cc-msg').style.display='none';
  }catch(e){ss('cc-msg','تعذّر الاتصال بالخادم','er');}
  ccLoad();
}
function ccTestStop(){_ccPost('test/stop');}

/* ── DASHBOARD ── */
/* تسمية مصادر رسائل الواتساب. المفاتيح **لاتينية** لأنها تصل من JSON
   وهو لا يُؤنَّث، والقيم عربية في المصدر ليُؤنّثها الوسيط في مدارس
   البنات. عكسُ ذلك يكسر المطابقة في البنات وحدها بلا رسالة خطأ. */
var _WA_SRC={
  absence:'رسائل الغياب', tardiness:'رسائل التأخر',
  tardiness_link:'رابط التأخر للإدارة', smart_alert:'الإشعارات الذكية',
  daily_report:'التقرير اليومي', permission:'الاستئذان',
  /* «روابط حصص المعلمين» لا «للمعلمين»: قاعدة التأنيث تطابق «المعلمين»
     بأداة التعريف، و«لل» تبتلع الألف فلا تُطابَق وتبقى مذكّرة في البنات */
  class_links:'روابط حصص المعلمين', portal_link:'روابط بوابة أولياء الأمور',
  referral:'التحويلات', counselor:'الموجه الطلابي',
  certificate:'شهادات التميز', reward:'التعزيز الأسبوعي',
  circular:'التعاميم', credentials:'حسابات المستخدمين',
  teacher_form:'نماذج المعلمين', bus:'الحافلات',
  biometric:'جهاز البصمة', test:'رسائل تجريبية',
  contact_confirm:'تأكيد أرقام أولياء الأمور', other:'مصادر أخرى'
};
function monEsc(s){
  return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function monRow(k,v,dot){
  return '<div class="mon-row"><span class="k">'+monEsc(k)+'</span>'+
         '<span class="v">'+(dot?'<span class="mon-dot '+dot+'"></span>':'')+monEsc(v)+'</span></div>';
}
function monSet(id,html){
  var e=document.getElementById(id);if(!e)return;
  /* الحاوية نفسها تبدأ بصنف loading (حشوة ٤٠px ولون باهت) — إزالته
     بعد وصول البيانات، وإلا بقي المحتوى رمادياً ومزاحاً عن مكانه. */
  e.classList.remove('loading');
  e.innerHTML=html;
}

async function loadDashboard(){
  var date=document.getElementById('dash-date').value||today;
  var d=await api('/web/api/monitor?date='+date);
  if(!d||!d.ok){
    monSet('dash-cards',demoCrd());
    monSet('dash-classes','<tr><td colspan="4" style="color:#9CA3AF">لا يوجد بيانات</td></tr>');
    return;
  }

  var al=d.alerts||[];
  monSet('mon-alerts', al.length
    ? al.map(function(a){
        var ic=a.level==='err'?'\u26d4':(a.level==='warn'?'\u26a0\ufe0f':'\u2139\ufe0f');
        return '<div class="mon-al al-'+a.level+'">'+ic+' <span>'+monEsc(a.text)+'</span></div>';
      }).join('')
    : '<div class="mon-al al-info">\u2705 <span>لا يوجد ما يستدعي الانتباه الآن</span></div>');

  var t=(d.today&&d.today.totals)||{};
  monSet('dash-cards',
    crd(t.students||0,'#1565C0','إجمالي الطلاب','<i class="fas fa-graduation-cap"></i>')+
    crd(t.present||0,'#2E7D32','الحضور ('+(t.attendance_pct||0)+'%)','<i class="fas fa-check-circle"></i>')+
    crd(t.absent||0,'#C62828','الغياب','<i class="fas fa-user-times"></i>')+
    crd(t.tardiness||0,'#E65100','التأخر','<i class="fas fa-clock"></i>')+
    crd(t.excused||0,'#0277BD','الأعذار','<i class="fas fa-file-medical"></i>')+
    crd(t.permissions||0,'#7C3AED','الاستئذان','<i class="fas fa-door-open"></i>'));

  var lv=d.live||{};var pr=lv.periods||[];
  monSet('mon-periods', pr.length
    ? '<div class="mon-per">'+pr.map(function(p){
        var col=p.done===0?'#94a3b8':(p.done>=p.total?'#16a34a':'#d97706');
        var ttl=p.missing_count?('لم يُسجَّل: '+p.missing.join('، ')+
                 (p.missing_count>p.missing.length?' …':'')):'كل الفصول سُجّلت';
        return '<div class="p" title="'+monEsc(ttl)+'">'+
               '<div class="n">الحصة '+p.period+'</div>'+
               '<div class="f" style="color:'+col+'">'+p.done+
               '<span style="font-size:11px;color:var(--mu)">/'+p.total+'</span></div></div>';
      }).join('')+'</div>'
    : '<p style="color:var(--mu)">لا توجد فصول</p>');

  var w=d.whatsapp;
  if(w){
    var lim=w.limit||0;var used=w.sent_today||0;
    var pctu=lim?Math.min(100,Math.round(used/lim*100)):0;
    var barc=pctu>=100?'#dc2626':(pctu>=80?'#d97706':'#16a34a');
    var html=monRow('الاتصال', w.connected?'متصل':'غير متصل', w.connected?'dot-ok':'dot-err');
    html+=monRow('بوت استقبال الأعذار',
                 (w.reply_bot===null||w.reply_bot===undefined)?'—':(w.reply_bot?'يعمل':'موقوف'),
                 (w.reply_bot===null||w.reply_bot===undefined)?'dot-off':(w.reply_bot?'dot-ok':'dot-warn'));
    if(w.pending!==null&&w.pending!==undefined) html+=monRow('ردود منتظَرة', w.pending);
    html+=monRow('أولياء الأمور اليوم', used);
    /* القيد الحقيقي هو **الأرقام الجديدة** لا عدد الرسائل: واتساب يعاقب
       مراسلة أرقام لا تحفظك، وقائمة أولياء الأمور مغلقة — فبعد أسبوعين
       لا يبقى فيها جديد وتصير الرسائل بلا سقف عملي. الشريط يعرض هذا. */
    var nlim=w.new_limit||0;var nnew=w.new_today||0;
    if(nlim){
      var pctn=Math.min(100,Math.round(nnew/nlim*100));
      var nbc=pctn>=100?'#dc2626':(pctn>=80?'#d97706':'#16a34a');
      html+=monRow('منهم أرقام جديدة', nnew+' من '+nlim);
      html+='<div class="mon-bar"><i style="width:'+pctn+'%;background:'+nbc+'"></i></div>';
    }
    /* دفتر الطاقم مستقل: أرقام المعلمين والإدارة محفوظة ويردّون على
       الرسائل، فليست ناقل الحظر. كان دفتراً واحداً فتبتلع روابط الحصص
       رصيدَ أولياء الأمور قبل أن تُرسَل رسالة غياب واحدة. */
    var slim=w.staff_limit||0;var sused=w.staff_today||0;
    if(slim){
      var pcts=Math.min(100,Math.round(sused/slim*100));
      html+=monRow('الطاقم اليوم', sused+' من '+slim);
      html+='<div class="mon-bar"><i style="width:'+pcts+'%;background:#64748B"></i></div>';
    }
    /* تفصيل السقف حسب المصدر — «أُرسل اليوم» يعدّ كل ما يخرج من الرقم،
       بينما تقرير الرسائل لا يعرض إلا الغياب والتأخر. الفارق بين الرقمين
       كان يبدو عطلاً وهو مصادرُ أخرى لم تكن ظاهرة في أي مكان. */
    var bs=w.by_source||{};var ks=Object.keys(bs);
    if(ks.length){
      ks.sort(function(a,b){return (bs[b]||0)-(bs[a]||0);});
      html+='<div style="margin-top:9px;padding-top:8px;border-top:1px dashed var(--bd)">'+
            '<div style="font-size:11.5px;color:var(--mu);margin-bottom:5px">توزيع رسائل اليوم</div>'+
            ks.map(function(k){
              return '<div style="display:flex;justify-content:space-between;'+
                     'font-size:12px;padding:2px 0">'+
                     '<span>'+monEsc(_WA_SRC[k]||k)+'</span>'+
                     '<b style="color:var(--pr)">'+(bs[k]||0)+'</b></div>';
            }).join('')+'</div>';
    }
    if(w.warming_up) html+='<div style="font-size:12px;color:var(--mu);margin-top:7px">الرقم في فترة الإحماء (عمره '+(w.age_days||0)+' يوم) — حدّ الأرقام الجديدة يرتفع تدريجياً حتى '+(w.max_daily||150)+' يومياً</div>';
    else html+='<div style="font-size:11.5px;color:var(--mu);margin-top:7px">المحدود هو عدد الأرقام <b>الجديدة</b> يومياً. الرسائل لمن سبق التواصل معهم ('+(w.known_contacts||0)+' رقماً) بلا سقف عملي، ورسائل الطاقم دفتر مستقل.</div>';
    monSet('mon-wa',html);
  } else { monSet('mon-wa','<p style="color:var(--mu)">للمدير والوكيل</p>'); }

  var tk=d.tasks;
  if(tk){
    var head=tk.master
      ? '<div style="font-size:13px;margin-bottom:9px"><span class="mon-dot dot-ok"></span> الإرسال لأولياء الأمور مُشغَّل</div>'
      : '<div style="font-size:13px;margin-bottom:9px"><span class="mon-dot dot-warn"></span> الإرسال لأولياء الأمور موقوف</div>';
    monSet('mon-tasks', head+(tk.items||[]).map(function(i){
      return '<span class="mon-chip '+(i.on?'chip-on':'chip-off')+'">'+
             (i.on?'\u25b6':'\u25a0')+' '+monEsc(i.name)+
             '<span style="opacity:.6;font-size:10.5px">'+monEsc(i.audience)+'</span></span>';
    }).join(''));
  } else { monSet('mon-tasks','<p style="color:var(--mu)">للمدير والوكيل</p>'); }

  var da=d.data;
  if(da){
    var age=da.backup_age_days;
    var noAge=(age===null||age===undefined);
    var bdot=noAge?'dot-off':(age<=7?'dot-ok':(age<=14?'dot-warn':'dot-err'));
    monSet('mon-data',
      monRow('الفصول', da.classes)+monRow('الطلاب', da.students)+
      monRow('المعلمون', da.teachers)+monRow('المستخدمون', da.users)+
      monRow('حجم قاعدة البيانات', da.db_mb+' م.ب')+
      monRow('النسخ الاحتياطية', da.backups)+
      monRow('آخر نسخة', noAge?'—':(age===0?'اليوم':'قبل '+age+' يوم'), bdot));
  } else { monSet('mon-data','<p style="color:var(--mu)">للمدير والوكيل</p>'); }

  var wf=d.workflow||{};
  monSet('mon-work',
    monRow('استئذان بانتظار الرد (اليوم)', (wf.pending_permissions||0)+
      (wf.pending_wait_min?' — منذ '+wf.pending_wait_min+' د':''),
      (wf.pending_wait_min>=30?'dot-warn':''))+
    (wf.stale_permissions?monRow('طلبات أيام سابقة لم تُحسم',
      wf.stale_permissions):'')+
    monRow('تحويلات مفتوحة', wf.open_referrals||0)+
    monRow('إحالات الموجّه المفتوحة', wf.counselor_open||0)+
    monRow('تقارير معلمين لم تُقرأ', wf.unread_reports||0)+
    monRow('زيارات أولياء أمور اليوم', wf.visits_today||0)+
    monRow('جلسات إرشاد هذا الأسبوع', wf.sessions_week||0));

  var tr=d.trend||[];
  var mx=1;tr.forEach(function(x){if(x.absent>mx)mx=x.absent;});
  monSet('mon-trend', tr.length
    ? '<div class="mon-spark">'+tr.map(function(x){
        var h=Math.round(x.absent/mx*100);
        return '<div class="b"><span class="vv">'+x.absent+'</span>'+
               '<i style="height:'+Math.max(3,h)+'%"></i>'+
               '<span class="lb">'+monEsc(x.label)+'</span></div>';
      }).join('')+'</div>'
    : '<p style="color:var(--mu)">لا يوجد</p>');

  var sy=d.system;
  if(sy){
    var noLic=(sy.license_days===null||sy.license_days===undefined);
    var lic=noLic?(sy.license_ok?'سارٍ':'غير سارٍ'):(sy.license_days+' يوم متبقٍ');
    monSet('mon-sys',
      '<div class="mon-per" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">'+
      '<div class="p"><div class="n">الإصدار</div><div class="f" style="font-size:15px">'+monEsc(sy.version)+'</div></div>'+
      '<div class="p"><div class="n">المرحلة</div><div class="f" style="font-size:15px">'+monEsc(sy.stage||'—')+'</div></div>'+
      '<div class="p"><div class="n">الاشتراك</div><div class="f" style="font-size:15px;color:'+(sy.license_ok?'#16a34a':'#dc2626')+'">'+monEsc(lic)+'</div></div>'+
      '<div class="p"><div class="n">الدومين</div><div class="f" style="font-size:13px">'+monEsc(sy.domain||'محلي فقط')+'</div></div>'+
      '</div><div style="font-size:11.5px;color:var(--mu);margin-top:10px">آخر تحديث للّوحة: '+monEsc(d.generated_at||'')+'</div>');
  } else { monSet('mon-sys','<p style="color:var(--mu)">للمدير والوكيل</p>'); }

  var cls=(d.today&&d.today.by_class)||[];
  monSet('dash-classes',
    cls.sort(function(a,b){return b.absent-a.absent;}).slice(0,10).map(function(c){
      var p=c.total>0?(c.absent/c.total*100).toFixed(1):0;
      return '<tr><td>'+monEsc(c.class_name)+'</td><td><span class="badge br">'+c.absent+
             '</span></td><td>'+c.present+'</td><td>'+p+'%</td></tr>';
    }).join('')||'<tr><td colspan="4" style="color:#9CA3AF">لا يوجد</td></tr>');
}
function crd(v,c,l,ic){return '<div class="sc"><div class="v" style="color:'+c+'">'+ic+'<br>'+v+'</div><div class="l">'+l+'</div></div>';}
function demoCrd(){return crd(0,'#1565C0','إجمالي الطلاب','<i class="fas fa-graduation-cap"></i>')+crd(0,'#2E7D32','الحضور','<i class="fas fa-check-circle"></i>')+crd(0,'#C62828','الغياب','<i class="fas fa-user-times"></i>')+crd(0,'#E65100','التأخر','<i class="fas fa-clock"></i>');}

/* ── LINKS ── */
async function loadLinks(){
  var d=await api('/web/api/classes');if(!d||!d.ok){document.getElementById('links-list').innerHTML='<p style="color:var(--mu)">لا توجد فصول</p>';return;}
  var base=window.location.origin;
  document.getElementById('links-list').innerHTML=d.classes.map(function(c){
    var url=base+'/c/'+c.id+(c.k?('?k='+c.k):'');
    return '<div class="lc"><div><strong>'+c.name+'</strong><br><span class="badge bb" style="margin-top:5px">'+c.count+' طالب</span></div>'+
      '<div class="lu">'+url+'</div>'+
      '<div style="display:flex;gap:6px"><button class="btn bp1 bsm" onclick="copyL(\''+url+'\')">نسخ</button>'+
      '<button class="btn bp2 bsm" onclick="window.open(\''+url+'\',\'_blank\')">فتح</button></div></div>';
  }).join('')||'<p style="color:var(--mu)">لا توجد فصول</p>';
}
function copyL(url){navigator.clipboard&&navigator.clipboard.writeText(url).then(function(){alert('✅ تم نسخ الرابط');});}

/* ── LIVE MONITOR ── */
async function loadLiveMonitor(){
  var date=document.getElementById('lm-date').value||today;
  var d=await api('/web/api/absences?date='+date);if(!d||!d.ok)return;
  document.getElementById('lm-cards').innerHTML=crd(d.rows.length,'#C62828','غياب اليوم','🔴');
  document.getElementById('lm-table').innerHTML=d.rows.map(function(r){
    return '<tr><td>'+r.student_name+'</td><td>'+r.class_name+'</td><td>'+(r.period||'-')+'</td><td>'+(r.teacher_name||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="4" style="color:#9CA3AF">لا يوجد غياب</td></tr>';
}

/* ── CLASSES ── */
var _classes=[];
async function loadClasses(){
  var d=await api('/web/api/classes');if(!d||!d.ok)return;
  _classes=d.classes;
  var opts='<option value="">اختر فصلاً</option>'+d.classes.map(function(c){return '<option value="'+c.id+'" data-name="'+c.name+'">'+c.name+' ('+c.count+')</option>';}).join('');
  ['ra-class','rt-class','np-class','an-class','lb-cls','ex-cls','co-cls'].forEach(function(id){var el=document.getElementById(id);if(el)el.innerHTML=opts;});
  // الفصول تصل بعد رسم الصفحة — وعبر النفق تتأخر. فتُحدَّث قوائم
  // الصفّ والشعبة فور وصولها، وإلا بقيت فارغة بلا سبب ظاهر.
  [['ar-lvl','ar-cls'],['gd-lvl','gd-cls']].forEach(function(pair){
    if(document.getElementById(pair[0])){
      fillLevels(pair[0]); fillSections(pair[0],pair[1]);
    }
  });
}
function fillSel(id){
  var el=document.getElementById(id);if(!el)return;
  var cur=el.value;
  el.innerHTML='<option value="">الكل</option>'+_classes.map(function(c){return '<option value="'+c.id+'">'+c.name+'</option>';}).join('');
  if(cur)el.value=cur;
}

async function loadClassStudentsForAbs(){
  var sel=document.getElementById('ra-class');var cid=sel?sel.value:'';if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('ra-students').innerHTML=d.students.map(function(s){
    return '<label class="sk"><input type="checkbox" value="'+s.id+'" data-name="'+s.name+'"><span style="font-size:13px">'+s.name+'</span></label>';
  }).join('');
}
function selAll(cid){document.querySelectorAll('#'+cid+' input[type=checkbox]').forEach(function(c){c.checked=true;});}
function clrAll(cid){document.querySelectorAll('#'+cid+' input[type=checkbox]').forEach(function(c){c.checked=false;});}
async function submitAbsence(){
  var date=document.getElementById('ra-date').value;
  var sel=document.getElementById('ra-class');var cid=sel?sel.value:'';
  var cname=sel&&sel.options[sel.selectedIndex]?sel.options[sel.selectedIndex].dataset.name||'':'';
  var period=document.getElementById('ra-period').value;
  var checked=Array.from(document.querySelectorAll('#ra-students input:checked'));
  if(!date||!cid||!checked.length){ss('ra-status','اختر التاريخ والفصل والطلاب','er');return;}
  var students=checked.map(function(c){return {id:c.value,name:c.dataset.name};});
  var r=await fetch('/web/api/add-absence',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:date,class_id:cid,class_name:cname,students:students,period:parseInt(period)})});
  var d=await r.json();
  ss('ra-status',d.ok?'✅ تم تسجيل غياب '+d.count+' طالب':'❌ '+d.msg,d.ok?'ok':'er');
  if(d.ok)clrAll('ra-students');
}
async function loadAbsences(){
  var date=document.getElementById('abs-date')?document.getElementById('abs-date').value||today:today;
  var d=await api('/web/api/absences?date='+date);if(!d||!d.ok)return;
  var tb=document.getElementById('abs-table');if(!tb)return;
  tb.innerHTML=d.rows.map(function(r){
    return '<tr><td>'+r.date+'</td><td>'+r.class_name+'</td><td>'+r.student_name+'</td><td>'+(r.period||'-')+'</td><td>'+(r.teacher_name||'-')+'</td>'+
           '<td><button class="btn bp3 bsm" onclick="delAbs('+r.id+')">حذف</button></td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function delAbs(id){if(!confirm('حذف هذا الغياب؟'))return;
  var r=await fetch('/web/api/delete-absence/'+id,{method:'DELETE'});
  var d=await r.json();if(d.ok)loadAbsences();}

/* ── TARDINESS ── */
async function loadClassStudentsForTard(){
  var sel=document.getElementById('rt-class');var cid=sel?sel.value:'';if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('rt-students').innerHTML=d.students.map(function(s){
    return '<div class="sk" style="justify-content:space-between">'+
      '<span style="font-size:13px">'+s.name+'</span>'+
      '<div style="display:flex;gap:6px;align-items:center">'+
      '<input type="number" min="1" max="60" placeholder="دق" id="td-'+s.id+'" data-name="'+s.name+'" style="width:65px;padding:5px">'+
      '<button onclick="recTard(\''+s.id+'\',\''+encodeURIComponent(s.name)+'\',\''+cid+'\',\''+encodeURIComponent(d.name)+'\')" class="btn bp5 bsm">تسجيل</button>'+
      '</div></div>';
  }).join('');
}
async function recTard(sid,sname,cid,cname){
  sname=decodeURIComponent(sname);cname=decodeURIComponent(cname);
  var date=document.getElementById('rt-date').value;
  var el=document.getElementById('td-'+sid);var mins=el?parseInt(el.value||0):0;
  if(!date||!mins){ss('rt-status','أدخل التاريخ والدقائق','er');return;}
  var r=await fetch('/web/api/add-tardiness',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:date,student_id:sid,student_name:sname,class_id:cid,class_name:cname,minutes_late:mins})});
  var d=await r.json();
  ss('rt-status',d.ok?'✅ تم تسجيل تأخر '+sname:'❌ '+d.msg,d.ok?'ok':'er');
}
async function loadTardiness(){
  var date=document.getElementById('tard-date')?document.getElementById('tard-date').value||today:today;
  var d=await api('/web/api/tardiness?date='+date);if(!d||!d.ok)return;
  var tb=document.getElementById('tard-table');if(!tb)return;
  tb.innerHTML=d.rows.map(function(r){
    var cls=r.minutes_late>=15?'br':'bo';
    return '<tr><td>'+r.date+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge '+cls+'">'+r.minutes_late+' د</span></td><td>'+(r.teacher_name||'-')+'</td>'+
           '<td><button class="btn bp3 bsm" onclick="delTard('+r.id+')">حذف</button></td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function delTard(id){if(!confirm('حذف؟'))return;
  var r=await fetch('/web/api/delete-tardiness/'+id,{method:'DELETE'});
  var d=await r.json();if(d.ok)loadTardiness();}

/* ── EXCUSES ── */
function showAddExc(){document.getElementById('add-exc-form').style.display='block';}
async function loadClsForExc(){
  var cid=document.getElementById('exc-cls').value;if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('exc-stu').innerHTML='<option value="">اختر طالباً</option>'+
    d.students.map(function(s){return '<option value="'+s.id+'" data-name="'+s.name+'">'+s.name+'</option>';}).join('');
}
async function addExcuse(){
  var clsSel=document.getElementById('exc-cls');var stuSel=document.getElementById('exc-stu');
  var cid=clsSel?clsSel.value:'';var cname=clsSel?clsSel.options[clsSel.selectedIndex].text:'';
  var sid=stuSel?stuSel.value:'';var sname=stuSel?stuSel.options[stuSel.selectedIndex].dataset.name||stuSel.options[stuSel.selectedIndex].text:'';
  var date=document.getElementById('exc-date-new').value;var reason=document.getElementById('exc-reason').value;
  if(!cid||!sid||!date||!reason){ss('exc-add-st','اكمل جميع الحقول','er');return;}
  var r=await fetch('/web/api/add-excuse',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:date,student_id:sid,student_name:sname,class_id:cid,class_name:cname,reason:reason})});
  var d=await r.json();ss('exc-add-st',d.ok?'✅ تم حفظ العذر':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
  if(d.ok)loadExcuses();
}
async function loadExcuses(){
  var date=document.getElementById('exc-date')?document.getElementById('exc-date').value||today:today;
  var d=await api('/web/api/excuses?date='+date);if(!d||!d.ok)return;
  var tb=document.getElementById('exc-table');if(!tb)return;
  tb.innerHTML=d.rows.map(function(r){
    return '<tr><td>'+r.date+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td><td>'+(r.reason||'-')+'</td>'+
           '<td>'+(r.source==='whatsapp'?'واتساب':'إداري')+'</td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا يوجد</td></tr>';
}

/* ── PERMISSIONS ── */
async function loadPermissions(){
  var date=document.getElementById('perm-date')?document.getElementById('perm-date').value||today:today;
  var d=await api('/web/api/permissions?date='+date);if(!d||!d.ok)return;
  var w=d.rows.filter(function(r){return r.status==='انتظار';}).length;
  var a=d.rows.filter(function(r){return r.status==='موافق';}).length;
  document.getElementById('perm-ind').innerHTML=
    (w?'<span class="badge bo">انتظار: '+w+'</span>':'')+
    (a?'<span class="badge bg">وافق وخرج: '+a+'</span>':'');
  var cols={'انتظار':'bo','موافق':'bg','مرفوض':'br'};
  document.getElementById('perm-table').innerHTML=d.rows.map(function(r){
    return '<tr><td>'+r.student_name+'</td><td>'+r.class_name+'</td><td>'+(r.reason||'-')+'</td>'+
           '<td><span class="badge '+(cols[r.status]||'')+'">'+r.status+'</span></td>'+
           '<td><button class="btn bp4 bsm" onclick="approvePerm('+r.id+')">✅ موافقة</button></td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا يوجد</td></tr>';
}

async function loadClsForAn(){
  var cid = document.getElementById('an-class').value; if(!cid) return;
  var d = await api('/web/api/class-students/'+cid); if(!d||!d.ok) return;
  document.getElementById('an-student').innerHTML = '<option value="">اختر طالباً</option>' +
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}

function renderAnCharts(data){
  if(anCharts.line) anCharts.line.destroy();
  if(anCharts.pie) anCharts.pie.destroy();
  var lineCtx = document.getElementById('an-chart-line').getContext('2d');
  var trend = data.absence_trend || {};
  var labels = Object.keys(trend).sort();
  var points = labels.map(function(l){ return trend[l]; });
  anCharts.line = new Chart(lineCtx, {
    type: 'line',
    data: {
      labels: labels,
      datasets: [{
        label: 'حالات الغياب',
        data: points,
        borderColor: '#1565C0',
        backgroundColor: 'rgba(21, 101, 192, 0.1)',
        tension: 0.3, fill: true
      }]
    },
    options: { responsive: true, maintainAspectRatio: false }
  });
  var pieCtx = document.getElementById('an-chart-pie').getContext('2d');
  anCharts.pie = new Chart(pieCtx, {
    type: 'doughnut',
    data: {
      labels: ['تأخر', 'مخالفات سلوكية', 'جلسات إرشادية'],
      datasets: [{
        data: [data.total_tardiness, data.behavior_referrals, data.counselor_sessions],
        backgroundColor: ['#f59e0b', '#ef4444', '#10b981']
      }]
    },
    options: { responsive: true, maintainAspectRatio: false }
  });
}

async function approvePerm(id){
  var r=await fetch('/web/api/approve-permission/'+id,{method:'POST'});
  var d=await r.json();if(d.ok)loadPermissions();}
async function loadClassForPerm(){
  var cid=document.getElementById('np-class').value;if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('np-student').innerHTML='<option value="">اختر طالباً</option>'+
    d.students.map(function(s){return '<option value="'+s.id+'" data-phone="'+(s.phone||'')+'">'+s.name+'</option>';}).join('');
  document.getElementById('np-student').onchange=function(){
    var opt=this.options[this.selectedIndex];if(opt)document.getElementById('np-phone').value=opt.dataset.phone||'';};
}
async function loadTodayPerms(){
  var date=document.getElementById('np-date')?document.getElementById('np-date').value||today:today;
  var d=await api('/web/api/permissions?date='+date);if(!d||!d.ok)return;
  var cols={'انتظار':'bo','موافق':'bg','مرفوض':'br'};
  document.getElementById('np-today-list').innerHTML=d.rows.length
    ?'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:8px">'+
      d.rows.map(function(r){return '<div class="section" style="padding:10px">'+
        '<strong style="font-size:13px">'+r.student_name+'</strong>'+
        '<div style="font-size:11px;color:var(--mu)">'+r.class_name+' — '+(r.reason||'-')+'</div>'+
        '<span class="badge '+(cols[r.status]||'')+'" style="margin-top:6px">'+r.status+'</span></div>';}).join('')+'</div>'
    :'<p style="color:#94A3B8;text-align:center;padding:20px">لا توجد طلبات</p>';
}
async function submitPermission(sendWA){
  var date=document.getElementById('np-date').value;
  var clsSel=document.getElementById('np-class');var stuSel=document.getElementById('np-student');
  var cid=clsSel?clsSel.value:'';
  var cname=clsSel&&clsSel.options[clsSel.selectedIndex]?clsSel.options[clsSel.selectedIndex].text.split(' (')[0]:'';
  var sid=stuSel?stuSel.value:'';var sname=stuSel&&stuSel.options[stuSel.selectedIndex]?stuSel.options[stuSel.selectedIndex].text:'';
  var reason=document.getElementById('np-reason').value;var phone=document.getElementById('np-phone').value.trim();
  if(!date||!cid||!sid){ss('np-status','اختر التاريخ والفصل والطالب','er');return;}
  ss('np-status','جارٍ التسجيل...','in');
  var r=await fetch('/web/api/add-permission',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:date,student_id:sid,student_name:sname,class_id:cid,class_name:cname,parent_phone:phone,reason:reason,send_wa:sendWA})});
  var d=await r.json();ss('np-status',d.ok?'✅ '+d.msg:'❌ '+d.msg,d.ok?'ok':'er');
  if(d.ok)loadTodayPerms();
}

/* ── MESSAGES ── */
async function loadAbsencesForSend(){
  var date=document.getElementById('sa-date').value;if(!date){alert('اختر التاريخ');return;}
  ss('sa-status','جارٍ التحميل...','in');
  var d=await api('/web/api/absences?date='+date);if(!d||!d.ok)return;
  if(!d.rows.length){ss('sa-status','لا يوجد غياب','ok');document.getElementById('sa-list').innerHTML='';document.getElementById('sa-send-btn').style.display='none';return;}
  var seen=new Set();var students=d.rows.filter(function(r){if(seen.has(r.student_id))return false;seen.add(r.student_id);return true;});
  document.getElementById('sa-status').innerHTML='<span class="badge br">'+students.length+' طالب غائب</span>';
  document.getElementById('sa-list').innerHTML='<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:6px;margin-top:8px">'+
    students.map(function(s){return '<label class="sk"><input type="checkbox" value="'+s.student_id+'" data-name="'+s.student_name+'" data-class="'+s.class_name+'" data-classid="'+s.class_id+'" checked>'+
      '<div><div style="font-size:13px;font-weight:600">'+s.student_name+'</div><div style="font-size:11px;color:var(--mu)">'+s.class_name+'</div></div></label>';}).join('')+'</div>';
  document.getElementById('sa-send-btn').style.display='block';
  await _markSentToday('absence','#sa-list',date,'sa-status');
  _batchPoll('absence',true);
}
function saAll(v){document.querySelectorAll('#sa-list input[type=checkbox]').forEach(function(c){c.checked=v;});}
function stAll(v){document.querySelectorAll('#st-list input[type=checkbox]').forEach(function(c){c.checked=v;});}
/* دفعة الغياب أو التأخر تبدأ في الخادم وتعود فوراً، والصفحة تتابع التقدّم.
   كانت داخل طلبٍ واحد يمتدّ دقائق، فإن قطعه الاتصال لم يظهر شيء وضُغط الزرّ
   ثانيةً فدارت حلقتان معاً — ووصلت أولياء الأمور رسالتان. والخادم يتخطّى من
   أُرسلت له رسالة النوع نفسه اليوم، أياً كان المسار الذي أرسلها. */
var _BATCH_UI={absence:{btn:'sa-btn',out:'sa-progress',label:'📨 إرسال للمحددين'},
  tardiness:{btn:'st-btn',out:'st-progress',label:'📩 إرسال للمحددين'}};
function _batchLine(b){
  var t='أُرسلت '+(b.sent||0)+' من '+(b.total||0);
  if(b.skipped)t+=' · تُخطّي '+b.skipped+' أُرسلت لهم اليوم';
  if(b.unsure)t+=' · لم يُتأكد '+b.unsure;
  if(b.failed)t+=' · فشلت '+b.failed;
  return t;
}
async function _batchPoll(kind,quiet){
  var u=_BATCH_UI[kind],btn=document.getElementById(u.btn),out=document.getElementById(u.out);
  if(!btn||!out)return;
  var b=null;
  try{var r=await fetch('/web/api/send-batch-status?kind='+kind);b=await r.json();}catch(e){b=null;}
  if(!b||!b.ok){
    if(quiet)return;
    out.textContent='⚠️ تعذّر الاتصال بالخادم — الإرسال مستمر فيه، أُعيد المحاولة...';
    setTimeout(function(){_batchPoll(kind);},6000);return;
  }
  if(b.running){
    btn.disabled=true;btn.textContent='جارٍ الإرسال...';
    out.textContent='⏳ '+_batchLine(b)+' — يجري في الخادم ولو أغلقت الصفحة';
    setTimeout(function(){_batchPoll(kind);},4000);return;
  }
  btn.disabled=false;btn.textContent=u.label;
  if(quiet)return;
  var at=(b.started_at||'').slice(11,16);
  out.textContent=b.total?((b.failed||b.error?'⚠️ ':'✅ ')+'اكتمل'+(at?' (بدأ '+at+')':'')+': '+
    _batchLine(b)+(b.error?' — '+b.error:'')):'';
}
async function _batchStart(kind,url,date,students){
  var u=_BATCH_UI[kind],btn=document.getElementById(u.btn),out=document.getElementById(u.out);
  btn.disabled=true;btn.textContent='جارٍ الإرسال...';out.textContent='⏳ جارٍ البدء...';
  var d=null;
  try{var r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:date,students:students})});d=await r.json();}catch(e){d=null;}
  if(d&&!d.ok&&!d.running){btn.disabled=false;btn.textContent=u.label;
    out.textContent='❌ '+(d.msg||'تعذّر بدء الإرسال');return;}
  _batchPoll(kind);
}
/* من سبقت له رسالة النوع نفسه اليوم (من أي مسار، ومنه جهاز البصمة) يُعلَّم ويُلغى
   تحديده — الخادم يتخطّاه على كل حال، فيطابق التحديدُ ما سيُرسَل فعلاً. */
async function _markSentToday(kind,listSel,date,statusId){
  var d=null;
  try{var r=await fetch('/web/api/messages-sent-today?kind='+kind+'&date='+encodeURIComponent(date));d=await r.json();}catch(e){d=null;}
  if(!d||!d.ok||!d.sent)return 0;
  var n=0;
  document.querySelectorAll(listSel+' input[type=checkbox]').forEach(function(c){
    var o=d.sent[c.value];if(!o)return;
    c.checked=false;n++;
    var name=c.parentNode.querySelector('div div');if(!name)return;
    var tag=document.createElement('span');
    tag.className='badge '+(o==='sent'?'bg':'bo');
    tag.style.cssText='margin-right:6px;font-size:10px';
    tag.textContent=o==='sent'?'✓ أُرسلت اليوم':'لم يُتأكد اليوم';
    name.appendChild(tag);
  });
  var st=document.getElementById(statusId);
  if(n&&st)st.insertAdjacentHTML('beforeend',' <span class="badge bg">'+n+' سبقت لهم رسالة اليوم</span>');
  return n;
}
async function sendAbsenceMessages(){
  var date=document.getElementById('sa-date').value;
  var checked=Array.from(document.querySelectorAll('#sa-list input:checked'));
  if(!checked.length){alert('حدد طالباً');return;}
  var students=checked.map(function(c){return {student_id:c.value,student_name:c.dataset.name,class_id:c.dataset.classid,class_name:c.dataset.class};});
  _batchStart('absence','/web/api/send-absence-messages',date,students);
}
async function loadTardinessForSend(){
  var date=document.getElementById('st-date').value;if(!date){alert('اختر التاريخ');return;}
  var d=await api('/web/api/tardiness?date='+date);if(!d||!d.ok)return;
  // الطالب مرة واحدة في القائمة — كما في قائمة الغياب
  var seen=new Set();var rows=d.rows.filter(function(r){if(seen.has(r.student_id))return false;seen.add(r.student_id);return true;});
  if(!rows.length){ss('st-status','لا يوجد تأخر','ok');document.getElementById('st-list').innerHTML='';document.getElementById('st-send-btn').style.display='none';return;}
  document.getElementById('st-status').innerHTML='<span class="badge bo">'+rows.length+' حالة تأخر</span>';
  document.getElementById('st-list').innerHTML='<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:6px;margin-top:8px">'+
    rows.map(function(s){return '<label class="sk" style="background:#FFF8F0;border-color:#FED7AA"><input type="checkbox" value="'+s.student_id+'" data-name="'+s.student_name+'" data-class="'+s.class_name+'" data-mins="'+s.minutes_late+'" checked>'+
      '<div><div style="font-size:13px;font-weight:600">'+s.student_name+'</div><div style="font-size:11px;color:#92400E">'+s.class_name+' - '+s.minutes_late+' دقيقة</div></div></label>';}).join('')+'</div>';
  document.getElementById('st-send-btn').style.display='block';
  await _markSentToday('tardiness','#st-list',date,'st-status');
  _batchPoll('tardiness',true);
}
async function sendTardinessMessages(){
  var date=document.getElementById('st-date').value;
  var checked=Array.from(document.querySelectorAll('#st-list input:checked'));if(!checked.length){alert('حدد طالباً');return;}
  var students=checked.map(function(c){return {student_id:c.value,student_name:c.dataset.name,class_name:c.dataset.class,minutes_late:c.dataset.mins};});
  _batchStart('tardiness','/web/api/send-tardiness-messages',date,students);
}

/* ── PORTAL LINKS ── */
(function(){
  // تحميل قائمة الفصول عند فتح التبويب
  var _plLoaded = false;
  var _origShow = window.showTab;
  window.showTab = function(key){
    if(typeof _origShow==='function') _origShow(key);
    if(key==='portal_links' && !_plLoaded){ _plLoaded=true; plInitClasses(); }
  };
})();

async function plInitClasses(){
  var d = await api('/web/api/students');
  if(!d||!d.ok) return;
  var sel = document.getElementById('pl-class');
  if(!sel) return;
  sel.innerHTML = '<option value="">-- اختر فصلاً --</option>';
  (d.classes||[]).forEach(function(c){
    sel.innerHTML += '<option value="'+c.id+'">'+c.name+'</option>';
  });
}

var _plStudents = [];
async function plLoadClass(){
  var cid = document.getElementById('pl-class').value;
  if(!cid){ alert('اختر فصلاً أولاً'); return; }
  ss('pl-status','⏳ جارٍ التحميل...','in');
  var d = await api('/web/api/class-students/'+cid);
  if(!d||!d.ok){ ss('pl-status','❌ فشل التحميل','er'); return; }
  _plStudents = d.students||[];
  if(!_plStudents.length){ ss('pl-status','لا يوجد طلاب في هذا الفصل','wn'); return; }
  ss('pl-status','','in');
  var html = '<table style="width:100%;border-collapse:collapse">'
    +'<thead><tr style="background:var(--pr-lt)">'
    +'<th style="padding:8px;text-align:right;font-size:13px">تحديد</th>'
    +'<th style="padding:8px;text-align:right;font-size:13px">اسم الطالب</th>'
    +'<th style="padding:8px;text-align:right;font-size:13px">رقم الجوال</th>'
    +'<th style="padding:8px;text-align:right;font-size:13px">الحالة</th>'
    +'</tr></thead><tbody>';
  _plStudents.forEach(function(s,i){
    var hasPhone = s.phone && s.phone.trim();
    html += '<tr id="pl-row-'+i+'" style="border-bottom:1px solid #e5e7eb">'
      +'<td style="padding:8px;text-align:center">'
      +'<input type="checkbox" class="pl-chk" value="'+s.id+'" data-idx="'+i+'" '+(hasPhone?'checked':'disabled')+'>'
      +'</td>'
      +'<td style="padding:8px;font-size:13px">'+s.name+'</td>'
      +'<td style="padding:8px;font-size:13px;direction:ltr;text-align:right">'+(hasPhone?s.phone:'<span style="color:#aaa">لا يوجد</span>')+'</td>'
      +'<td style="padding:8px;font-size:12px" id="pl-st-'+i+'">'+(!hasPhone?'<span style="color:#aaa">لا يوجد جوال</span>':'')+'</td>'
      +'</tr>';
  });
  html += '</tbody></table>';
  document.getElementById('pl-list').innerHTML = html;
  document.getElementById('pl-actions').style.display = '';
}

function plAll(v){
  document.querySelectorAll('.pl-chk:not(:disabled)').forEach(function(c){ c.checked=v; });
}

async function plSend(){
  var checks = Array.from(document.querySelectorAll('.pl-chk:checked'));
  if(!checks.length){ alert('حدد طالباً واحداً على الأقل'); return; }
  var btn = document.getElementById('pl-send-btn');
  btn.disabled = true;
  var prog = document.getElementById('pl-progress');
  var sent=0, failed=0, total=checks.length;
  prog.textContent = 'جارٍ الإرسال... 0 / '+total;
  for(var i=0;i<checks.length;i++){
    var idx = parseInt(checks[i].dataset.idx);
    var stu = _plStudents[idx];
    var stEl = document.getElementById('pl-st-'+idx);
    if(stEl) stEl.innerHTML = '⏳';
    var r = await fetch('/web/api/send-portal-link',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({student_id:stu.id, student_name:stu.name, phone:stu.phone})
    });
    var d = await r.json();
    if(d.ok){ sent++; if(stEl) stEl.innerHTML='<span style="color:green">✅ أُرسل</span>'; }
    else { failed++; if(stEl) stEl.innerHTML='<span style="color:red">❌ '+(d.msg||'فشل')+'</span>'; }
    prog.textContent = 'جارٍ الإرسال... '+(sent+failed)+' / '+total;
  }
  prog.innerHTML = '✅ أُرسل: <b>'+sent+'</b> &nbsp;|&nbsp; ❌ فشل: <b>'+failed+'</b>';
  btn.disabled = false;
}

/* ── ADMIN REPORT ── */
async function generateAdminReport(){
  var date=document.getElementById('ar-date')?document.getElementById('ar-date').value||today:today;
  ss('ar-status','جارٍ الإنشاء...','in');
  var d=await api('/web/api/daily-report?date='+date);
  if(!d||!d.ok){ss('ar-status','❌ خطأ','er');return;}
  ss('ar-status','✅ التقرير جاهز','ok');
  document.getElementById('ar-content').innerHTML='<div class="section"><pre style="font-family:Tajawal,Arial;font-size:13px;direction:rtl;white-space:pre-wrap;line-height:1.7">'+
    (d.report||'').replace(/</g,'&lt;')+'</pre></div>';
}
async function sendAdminReport(){
  var date=document.getElementById('ar-date').value||today;
  var r=await fetch('/web/api/send-daily-report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:date})});
  var d=await r.json();ss('ar-status',d.ok?'✅ تم الإرسال':'❌ '+d.msg,d.ok?'ok':'er');
}

/* ── STUDENT ANALYSIS ── */
var anCharts = {};
async function loadClsForAn(){
  var cid = document.getElementById('an-class').value; if(!cid) return;
  var d = await api('/web/api/class-students/'+cid); if(!d||!d.ok) return;
  document.getElementById('an-student').innerHTML = '<option value="">اختر طالباً</option>' +
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}

async function analyzeStudent(){
  var sid = document.getElementById('an-student').value;
  if(!sid){ alert('يرجى اختيار طالب أولاً'); return; }
  
  document.getElementById('an-cards').innerHTML = '<div class="loading">⏳ جارٍ التحميل...</div>';
  
  // إضافة زر بوابة ولي الأمر
  var actionArea = document.getElementById('an-action-area');
  if(!actionArea) {
      actionArea = document.createElement('div');
      actionArea.id = 'an-action-area';
      actionArea.style.marginBottom = '15px';
      document.getElementById('an-result').insertBefore(actionArea, document.getElementById('an-cards'));
  }
  actionArea.innerHTML = '<button class="btn bp2" onclick="getPortalLink(\''+sid+'\')"><i class="fas fa-share-alt"></i> مشاركة رابط بوابة ولي الأمر</button> <span id="an-portal-st"></span>';
  try {
    var res = await fetch('/web/api/student-analytics/' + sid);
    var d = await res.json();
    if(!d.ok){ alert('❌ فشل جلب البيانات: ' + d.msg); return; }
    
    var data = d.data;
    
    // (1) تحديث الكروت
    var cardsHtml = 
      crd(data.total_absences, (data.total_absences >= 5 ? '#C62828' : '#1565C0'), 'إجمالي الغياب', '<i class="fas fa-user-times"></i>') +
      crd(data.total_tardiness, '#E65100', 'دقائق التأخر', '<i class="fas fa-clock"></i>') +
      crd(data.behavior_referrals, '#C62828', 'المخالفات السلوكية', '<i class="fas fa-user-shield"></i>') +
      crd(data.academic_results, '#2E7D32', 'المعدل / التقدير', '<i class="fas fa-graduation-cap"></i>');
    document.getElementById('an-cards').innerHTML = cardsHtml;
    
    // (2) تحديث الجدول
    var tableHtml = (data.recent_events || []).map(function(ev){
      var color = ev.type==='غياب'?'#ef4444':(ev.type==='تأخر'?'#f59e0b':'#3b82f6');
      return '<tr>' +
        '<td>'+ev.date+'</td>' +
        '<td><span class="badge" style="background:'+color+';color:white">'+ev.type+'</span></td>' +
        '<td>'+(ev.details || '-')+'</td>' +
        '<td><span class="badge bg">'+(ev.status || '-')+'</span></td>' +
      '</tr>';
    }).join('') || '<tr><td colspan="4" style="color:#94A3B8;text-align:center">لا يوجد سجلات حالية</td></tr>';
    document.getElementById('an-table-body').innerHTML = tableHtml;
    
    // (3) الرسوم البيانية
    renderAnCharts(data);
    
  } catch(e) {
    console.error('analyzeStudent Error:', e);
    alert('❌ حدث خطأ أثناء التحليل');
  }
}

function renderAnCharts(data){
  // تدمير الرسوم السابقة إن وجدت
  if(anCharts.line) anCharts.line.destroy();
  if(anCharts.pie) anCharts.pie.destroy();
  
  // -- Line Chart (Absence Trend) --
  var lineCtx = document.getElementById('an-chart-line').getContext('2d');
  var trend = data.absence_trend || {};
  var labels = Object.keys(trend).sort();
  var points = labels.map(function(l){ return trend[l]; });
  
  anCharts.line = new Chart(lineCtx, {
    type: 'line',
    data: {
      labels: labels,
      datasets: [{
        label: 'حالات الغياب',
        data: points,
        borderColor: '#1565C0',
        backgroundColor: 'rgba(21, 101, 192, 0.1)',
        tension: 0.3,
        fill: true
      }]
    },
    options: { responsive: true, maintainAspectRatio: false }
  });
  
  // -- Pie Chart (Behavior/Tardiness) --
  var pieCtx = document.getElementById('an-chart-pie').getContext('2d');
  anCharts.pie = new Chart(pieCtx, {
    type: 'doughnut',
    data: {
      labels: ['تأخر', 'مخالفات سلوكية', 'جلسات إرشادية'],
      datasets: [{
        data: [data.total_tardiness, data.behavior_referrals, data.counselor_sessions],
        backgroundColor: ['#f59e0b', '#ef4444', '#10b981']
      }]
    },
    options: { responsive: true, maintainAspectRatio: false }
  });
}

/* ── REPORTS ── */
async function loadTopAbsent(){
  var d=await api('/web/api/top-absent');if(!d||!d.ok)return;
  document.getElementById('top-table').innerHTML=d.rows.map(function(r,i){
    return '<tr><td>'+(i+1)+'</td><td>'+(r.student_name||r.name)+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge br">'+(r.days||r.count)+'</span></td><td>'+(r.last_date||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function loadAlerts(){
  var d=await api('/web/api/alerts-students');if(!d||!d.ok)return;
  document.getElementById('alerts-info').innerHTML='<span class="badge br">'+d.rows.length+' طالب تجاوزوا '+d.threshold+' أيام غياب هذا الشهر</span>';
  document.getElementById('alerts-table').innerHTML=d.rows.map(function(r,i){
    var sid=String(r.student_id);
    return '<tr data-sid="'+sid+'" data-name="'+r.student_name+'" data-cls="'+r.class_name+'" data-cnt="'+r.absence_count+'">'+
           '<td><input type="checkbox" class="al-chk" value="'+sid+'"></td>'+
           '<td>'+(i+1)+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge br">'+r.absence_count+' يوم</span></td>'+
           '<td>'+(r.last_date||'-')+'</td><td>'+(r.parent_phone||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="7" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function loadAlertsTard(){
  var d=await api('/web/api/alerts-tardiness');if(!d||!d.ok)return;
  document.getElementById('alerts-tard-info').innerHTML='<span class="badge bo">'+d.rows.length+' طالب تجاوزوا '+d.threshold+' مرات تأخر هذا الشهر</span>';
  document.getElementById('alerts-tard-table').innerHTML=d.rows.map(function(r,i){
    var sid=String(r.student_id);
    var ref=r.already_referred?' style="background:#EDE9FE"':'';
    return '<tr'+ref+' data-sid="'+sid+'" data-name="'+r.student_name+'" data-cls="'+r.class_name+'" data-cnt="'+r.tardiness_count+'">'+
           '<td><input type="checkbox" class="al-chk-tard" value="'+sid+'"'+(r.already_referred?' disabled':'')+'></td>'+
           '<td>'+(i+1)+'</td><td>'+r.student_name+(r.already_referred?' ✅':'')+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge bo">'+r.tardiness_count+'</span></td>'+
           '<td>'+(r.last_date||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد</td></tr>';
}
function alSelAll(tblId,checked){
  document.querySelectorAll('#'+tblId+' input[type=checkbox]:not(:disabled)').forEach(function(c){c.checked=checked;});
}
async function referToCounselor(type){
  var tblId=type==='غياب'?'alerts-table':'alerts-tard-table';
  var stId=type==='غياب'?'al-abs-st':'al-tard-st';
  var rows=document.querySelectorAll('#'+tblId+' tr');
  var students=[];
  rows.forEach(function(tr){
    var chk=tr.querySelector('input[type=checkbox]');
    if(chk&&chk.checked){
      students.push({
        id:tr.getAttribute('data-sid'),
        name:tr.getAttribute('data-name'),
        class_name:tr.getAttribute('data-cls'),
        count:parseInt(tr.getAttribute('data-cnt'))||0
      });
    }
  });
  if(!students.length){ss(stId,'حدد طلاباً أولاً','er');return;}
  if(!confirm('تحويل '+students.length+' طالب للموجّه الطلابي كـ "'+type+'"؟'))return;
  ss(stId,'⏳ جارٍ التحويل...','ai');
  try{
    var r=await fetch('/web/api/refer-to-counselor',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({type:type,students:students})});
    var d=await r.json();
    if(d.ok){
      var msg='✅ تم تحويل '+d.added+' طالب';
      if(d.skipped)msg+=' (تجاهل '+d.skipped+' محوّل مسبقاً)';
      ss(stId,msg,'ok');
      if(type==='غياب')loadAlerts();else loadAlertsTard();
    }else ss(stId,'❌ '+(d.msg||'فشل'),'er');
  }catch(e){ss(stId,'❌ خطأ في الاتصال','er');}
}

/* ── STUDENTS ── */
async function loadStudents(){
  var d=await api('/web/api/students');if(!d||!d.ok)return;
  var all=[];d.classes.forEach(function(c){c.students.forEach(function(s){all.push(Object.assign({},s,{class_name:c.name,class_id:c.id}));});});
  window._students=all;renderStuTbl(all);renderPhoTbl(all);
  var sm=document.getElementById('sm-sum');if(sm)sm.innerHTML='<span class="badge bb">'+all.length+' طالب إجمالاً</span>';
  loadGenderNames();
}

/* ── الأسماء المشتركة بين الجنسين ── */
function gnEsc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
async function loadGenderNames(){
  var box=document.getElementById('gn-box');if(!box)return;
  var d=await api('/web/api/gender-names');
  if(!d||!d.ok||!(d.pending||[]).length){box.style.display='none';return;}
  box.style.display='block';
  var h='';
  d.pending.forEach(function(p){
    var who=p.students.map(function(s){
      return gnEsc(s.full_name)+' <span style="color:var(--mu)">('+gnEsc(s.class_name)+')</span>';
    }).join('، ');
    var n=gnEsc(p.name), nj=p.name.replace(/'/g,"\\'");
    h+='<div style="border:1px solid var(--line);border-radius:10px;padding:11px 13px;margin-bottom:9px">'+
       '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">'+
       '<b style="font-size:15px">'+n+'</b>'+
       '<span class="badge bb">'+p.count+'</span>'+
       '<span style="flex:1"></span>'+
       '<button class="btn bp1 bsm" onclick="gnSet(\''+nj+'\',\'male\')">👦 ولد</button>'+
       '<button class="btn bp2 bsm" onclick="gnSet(\''+nj+'\',\'female\')">👧 بنت</button>'+
       '</div>'+
       '<div style="font-size:12px;color:#475569;margin-top:7px;line-height:1.9">'+who+'</div>'+
       '</div>';
  });
  document.getElementById('gn-list').innerHTML=h;
}
async function gnSet(name,gender){
  var lbl=(gender==='male')?'ولد':'بنت';
  if(!confirm('سيُحفظ «'+name+'» كـ'+lbl+' نهائياً، ويُنقل حاملوه إلى الفصل المناسب إن وُجد.\n\nهل تريد المتابعة؟')) return;
  ss('gn-st','⏳ جارٍ الحفظ...','ai');
  try{
    var r=await fetch('/web/api/gender-names',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name:name,gender:gender,apply:true})});
    var d=await r.json();
    if(!d.ok){ss('gn-st','❌ '+(d.msg||'خطأ'),'er');return;}
    ss('gn-st','✅ حُفظ «'+name+'» كـ'+lbl+
       (d.moved?(' · نُقل '+d.moved+' طالباً إلى الفصل المناسب'):' · لا نقل مطلوب'),'ok');
    loadStudents();
  }catch(e){ss('gn-st','❌ خطأ في الاتصال','er');}
}
function filterStudents(){
  var phTab=document.getElementById('tab-phones');
  var phActive=phTab&&phTab.classList.contains('active');
  var q=(phActive?document.getElementById('ph-q'):document.getElementById('sm-q')||document.getElementById('ph-q'));
  var cls=(phActive?document.getElementById('ph-cls'):document.getElementById('sm-cls')||document.getElementById('ph-cls'));
  var qv=(q&&q.value||'').toLowerCase();
  var clsv=cls&&cls.value||'';
  var f=(window._students||[]).filter(function(s){
    return(!qv||(s.name||'').toLowerCase().includes(qv)||(s.id||'').includes(qv)||(s.phone||'').includes(qv))
        &&(!clsv||s.class_id===clsv);
  });
  renderStuTbl(f);renderPhoTbl(f);
}
function renderStuTbl(arr){
  var tb=document.getElementById('sm-table');if(!tb)return;
  tb.innerHTML=arr.slice(0,200).map(function(s){
    var sid=String(s.id).replace(/'/g,"\\'");
    return '<tr><td>'+s.id+'</td>'+
           '<td>'+(s.academic_no?('<b>'+s.academic_no+'</b>'):'—')+'</td>'+
           '<td>'+s.name+'</td><td>'+s.class_name+'</td>'+
           '<td>'+(s.phone||'—')+'</td>'+
           '<td><button class="btn bp2 bsm" onclick="editStudent(\''+sid+'\')">✏️ تعديل</button> '+
             '<button class="btn bsm" style="background:#DC2626;color:#fff" '+
             'onclick="deleteStudent(\''+sid+'\')">🗑️ حذف</button></td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد</td></tr>';
}
/* حذف الطالب من كشف المدرسة.
   سجلّاته السابقة (غياب/تأخر) تبقى عمداً: حذفها يُغيّر تقارير شهور مضت
   بأثر رجعي. ويُدرَج في «الطلاب المحوَّلون» فلا يختفي أثره بلا بيان. */
async function deleteStudent(id){
  var s=null,all=window._students||[];
  for(var i=0;i<all.length;i++){if(String(all[i].id)===String(id)){s=all[i];break;}}
  if(!s){alert('الطالب غير موجود');return;}
  /* الصياغة تجعل «الاسم» هو الفاعل عمداً: وسيط التأنيث يبدّل الأسماء
     (الطالب←الطالبة) ولا يصرّف الأفعال ولا الضمائر، فجملةٌ مثل «لن
     يظهر… غيابه» تبقى بالمذكّر في مدارس البنات. وبإسناد الفعل إلى
     «الاسم» يستقيم النصّ في المدرستين بلا استثناء. */
  if(!confirm('حذف الطالب «'+s.name+'» من '+(s.class_name||'')+'؟\n\n'+
              '• يُرفع الاسم من كشف المدرسة، فلا يظهر في التحضير ولا الرسائل\n'+
              '• سجلّ الغياب والتأخر السابق يبقى كما هو\n'+
              '• يُضاف الاسم إلى قائمة المحوَّلين\n'+
              '• تُؤخذ نسخة احتياطية تلقائياً قبل الحذف\n\n'+
              'متابعة؟')) return;
  try{
    var r=await fetch('/web/api/students/'+encodeURIComponent(id),{method:'DELETE'});
    var d=await r.json();
    if(!d.ok){ss('sm-sum','❌ '+(d.msg||'تعذّر الحذف'),'er');return;}
    loadStudents();
  }catch(e){ ss('sm-sum','❌ خطأ في الاتصال','er'); }
}
/* تعديل بيانات الطالب ونقله بين الصفوف — الرقم الأكاديمي يرافقه ولا يتغيّر */
async function editStudent(id){
  var s=null,all=window._students||[];
  for(var i=0;i<all.length;i++){if(String(all[i].id)===String(id)){s=all[i];break;}}
  if(!s){alert('الطالب غير موجود');return;}
  var d=await api('/web/api/classes');
  var classes=(d&&d.ok)?(d.classes||[]):[];
  var opts=classes.map(function(c){
    return '<option value="'+c.id+'"'+(String(c.id)===String(s.class_id)?' selected':'')+'>'+c.name+'</option>';
  }).join('');
  var old=document.getElementById('se-modal');if(old)old.remove();
  var ov=document.createElement('div');
  ov.id='se-modal';
  ov.style.cssText='position:fixed;inset:0;background:rgba(12,46,86,.55);z-index:9999;'+
    'display:flex;align-items:center;justify-content:center;padding:16px';
  ov.innerHTML='<div style="background:#fff;border-radius:14px;max-width:440px;width:100%;'+
    'padding:20px;box-shadow:0 20px 50px rgba(0,0,0,.3);max-height:90vh;overflow:auto">'+
    '<h3 style="margin:0 0 14px;color:#0C2E56;font-size:16px">✏️ تعديل بيانات الطالب</h3>'+
    '<div class="fg"><label class="fl">الاسم</label>'+
      '<input type="text" id="se-name" value="'+String(s.name||'').replace(/"/g,'&quot;')+'"></div>'+
    '<div class="fg" style="margin-top:9px"><label class="fl">الصف / الفصل</label>'+
      '<select id="se-cls">'+opts+'</select></div>'+
    '<div class="fg" style="margin-top:9px"><label class="fl">جوال ولي الأمر</label>'+
      '<input type="tel" id="se-phone" value="'+String(s.phone||'')+'"></div>'+
    '<div style="margin-top:12px;font-size:12px;color:#475569;background:#F1F5F9;'+
      'padding:9px 11px;border-radius:8px">🔒 الرقم الأكاديمي <b>'+(s.academic_no||'—')+
      '</b> يبقى كما هو ولا يُعاد توليده — بصمة الجهاز مربوطة به.</div>'+
    '<div id="se-st" style="margin-top:10px;font-size:13px"></div>'+
    '<div style="display:flex;gap:8px;margin-top:14px">'+
      '<button class="btn bp1" onclick="saveStudentEdit(\''+String(id).replace(/'/g,"\\'")+'\')">💾 حفظ</button>'+
      '<button class="btn bp2" onclick="document.getElementById(\'se-modal\').remove()">إلغاء</button>'+
    '</div></div>';
  ov.addEventListener('click',function(e){if(e.target===ov)ov.remove();});
  document.body.appendChild(ov);
}
async function saveStudentEdit(id){
  var st=document.getElementById('se-st');
  st.textContent='⏳ جارٍ الحفظ...';
  try{
    var r=await fetch('/web/api/students/update',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({student_id:id,
        name:document.getElementById('se-name').value,
        class_id:document.getElementById('se-cls').value,
        phone:document.getElementById('se-phone').value})});
    var d=await r.json();
    if(!d.ok){st.textContent='❌ '+(d.msg||'خطأ');return;}
    var m=document.getElementById('se-modal');if(m)m.remove();
    loadStudents();
  }catch(e){st.textContent='❌ خطأ في الاتصال';}
}
function renderPhoTbl(arr){
  var tb=document.getElementById('ph-table');if(!tb)return;
  tb.innerHTML=arr.slice(0,200).map(function(s){
    return '<tr><td>'+s.name+'</td><td>'+s.class_name+'</td><td>'+(s.phone||'—')+'</td>'+
           '<td><button class="btn bp2 bsm" onclick="editPhone(\''+s.id+'\')">✏️</button></td></tr>';
  }).join('')||'<tr><td colspan="4" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function editPhone(id){
  var phone=prompt('رقم الجوال الجديد (05xxxxxxxx):');if(!phone)return;
  var r=await fetch('/web/api/update-student-phone',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({student_id:id,phone:phone})});
  var d=await r.json();alert(d.ok?'✅ تم التحديث':'❌ '+(d.msg||'خطأ'));if(d.ok)loadStudents();
}

/* ── USERS ── */
var _usSelected = null;
var _usData = [];
var _US_ROLES = {admin:'مدير',deputy:'وكيل',staff:'إداري',counselor:'موجه طلابي',
                 activity_leader:'رائد نشاط',teacher:'معلم',lab:'محضر',guard:'حارس'};
var _US_ALL_TABS = [
  'لوحة المراقبة','المراقبة الحية','روابط الفصول','تسجيل الغياب','تسجيل التأخر',
  'طلب استئذان','سجل الغياب','سجل التأخر','الأعذار','الاستئذان','إدارة الغياب',
  'الموجّه الطلابي','استلام تحويلات','التقارير / الطباعة','تقرير الفصل','تقرير الإدارة',
  'تحليل طالب','أكثر الطلاب غياباً','تقرير الرسائل','الإشعارات الذكية','إرسال رسائل الغياب',
  'إرسال رسائل التأخر','روابط بوابة أولياء الأمور','التعاميم والنشرات','قصص المدرسة',
  'تعزيز الحضور الأسبوعي','لوحة الصدارة (النقاط)','إدارة الطلاب','إدارة المعلمين','إدارة الإداريين','إضافة طالب',
  'إدارة الفصول','إدارة الجوالات','الطلاب المستثنون','نشر النتائج','تصدير نور','ترحيل مدرستي',
  'زيارات أولياء الأمور','تحويل طالب','نماذج المعلم','حساب مدرستي','تحليل النتائج',
  'إعدادات المدرسة','المستخدمون','النسخ الاحتياطية','شواهد الأداء'
];
var _US_ROLE_DEFAULTS = {
  deputy:['لوحة المراقبة','المراقبة الحية','روابط الفصول','تسجيل الغياب','تسجيل التأخر',
          'طلب استئذان','سجل الغياب','سجل التأخر','الأعذار','الاستئذان','إدارة الغياب',
          'الموجّه الطلابي','استلام تحويلات','التقارير / الطباعة','تقرير الفصل','تقرير الإدارة',
          'تحليل طالب','أكثر الطلاب غياباً','تقرير الرسائل','الإشعارات الذكية','إرسال رسائل الغياب',
          'إرسال رسائل التأخر','روابط بوابة أولياء الأمور','التعاميم والنشرات','قصص المدرسة',
          'تعزيز الحضور الأسبوعي','لوحة الصدارة (النقاط)','إدارة الطلاب','إدارة المعلمين','إدارة الإداريين','إضافة طالب',
          'إدارة الفصول','إدارة الجوالات','الطلاب المستثنون','نشر النتائج','تصدير نور','ترحيل مدرستي',
          'زيارات أولياء الأمور'],
  staff:['لوحة المراقبة','المراقبة الحية','روابط الفصول','تسجيل الغياب','تسجيل التأخر',
         'طلب استئذان','سجل الغياب','سجل التأخر','الأعذار','الاستئذان','التعاميم والنشرات',
         'إدارة الطلاب','إضافة طالب','إدارة الجوالات','الطلاب المستثنون','قصص المدرسة',
         'لوحة الصدارة (النقاط)','تحليل طالب','زيارات أولياء الأمور'],
  counselor:['لوحة المراقبة','المراقبة الحية','روابط الفصول','سجل الغياب','سجل التأخر',
             'الأعذار','الموجّه الطلابي','تحليل طالب','أكثر الطلاب غياباً','الإشعارات الذكية',
             'التعاميم والنشرات','قصص المدرسة','تعزيز الحضور الأسبوعي','لوحة الصدارة (النقاط)',
             'زيارات أولياء الأمور'],
  activity_leader:['لوحة المراقبة','التعاميم والنشرات','قصص المدرسة','لوحة الصدارة (النقاط)','تحليل طالب','نماذج المعلم'],
  teacher:['لوحة المراقبة','تحويل طالب','نماذج المعلم','حساب مدرستي','تحليل النتائج','التعاميم والنشرات','لوحة الصدارة (النقاط)','تحليل طالب'],
  lab:['لوحة المراقبة','نماذج المعلم','التعاميم والنشرات','لوحة الصدارة (النقاط)','تحليل طالب','شواهد الأداء'],
  guard:['لوحة المراقبة','تسجيل التأخر','المراقبة الحية','لوحة الصدارة (النقاط)','تحليل طالب']
};

async function loadUsers(){
  var d=await api('/web/api/users');
  if(!d||!d.ok){document.getElementById('us-tbody').innerHTML='';return;}
  _usData=d.users||[];
  _usRenderTable();
  _usBuildTabsGrid();
}
function _usRenderTable(){
  document.getElementById('us-tbody').innerHTML=_usData.map(function(u){
    var isAdm=u.role==='admin';
    var tabsInfo=isAdm?'كل التبويبات':(u.allowed_tabs?(JSON.parse(u.allowed_tabs||'[]').length+' تبويب'):'افتراضي');
    var sel=_usSelected&&_usSelected.id===u.id;
    return '<tr onclick="usSelect('+u.id+')" style="cursor:pointer;'+(sel?'background:var(--pr-lt)':'')+
           (isAdm?';color:#7C3AED;font-weight:700':'')+(!u.active?';color:#9CA3AF':'')+'">'+
           '<td>'+u.id+'</td><td>'+u.username+'</td><td>'+(u.full_name||'-')+'</td>'+
           '<td>'+(_US_ROLES[u.role]||u.role)+'</td>'+
           '<td>'+(u.active?'<span style="color:green">✅ نشط</span>':'<span style="color:#aaa">⛔ معطل</span>')+'</td>'+
           '<td style="font-size:11px;color:#888">'+(u.last_login||'-')+'</td>'+
           '</tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF;text-align:center">لا يوجد مستخدمون</td></tr>';
}
/* توليد حسابات الطاقم — لا يمسّ حساباً قائماً ولا يُرسل شيئاً */
var _US_ROLE_AR={teacher:'معلم',staff:'إداري',counselor:'موجه طلابي',
                 health:'موجه صحي',deputy:'وكيل',admin:'مدير'};
async function usGenerate(){
  if(!confirm('سيُنشأ حساب بكلمة مرور عشوائية لكل عضو طاقم لا حساب له، '+
              'ودورُه حسب وظيفته في ملف نور.\n\n'+
              'الحسابات القائمة لا تُمَس، ولن تُرسل أي رسالة.\n\nهل تريد المتابعة؟')) return;
  ss('us-st','⏳ جارٍ التوليد...','ai');
  try{
    var r=await fetch('/web/api/users/generate',{method:'POST',
      headers:{'Content-Type':'application/json'},body:'{}'});
    var d=await r.json();
    if(!d.ok){ ss('us-st','❌ '+(d.msg||'تعذّر التوليد'),'er'); return; }
    var det=[];
    for(var k in (d.per_role||{})) det.push((_US_ROLE_AR[k]||k)+': '+d.per_role[k]);
    ss('us-st','✅ أُنشئ '+d.created+' حساباً'+
       (det.length?' ('+det.join(' · ')+')':'')+
       ' · تُخطّي '+d.skipped+' (موجود أو بياناته ناقصة)','ok');
    loadUsers();
  }catch(e){ ss('us-st','❌ خطأ في الاتصال','er'); }
}
/* ══ الصفّ والشعبة ══
   معرّف الفصل «صفّ-شعبة» (1-101)، واسمه «أول ثانوي / 101». فالصفّ هو
   الجزء قبل الشرطة، وعنوانه ما قبل «/» في الاسم. */
function _lvlOf(id){ var s=String(id||''); var i=s.indexOf('-');
                     return i<0?s:s.slice(0,i); }
function _lvlLabel(name){ return String(name||'').split('/')[0].trim(); }

function fillLevels(lvlId){
  var el=document.getElementById(lvlId); if(!el) return;
  var seen={}, opts='<option value="">كل الصفوف</option>';
  (_classes||[]).forEach(function(c){
    var L=_lvlOf(c.id);
    if(L && !seen[L]){ seen[L]=1;
      opts+='<option value="'+L+'">'+(_lvlLabel(c.name)||L)+'</option>'; }
  });
  var cur=el.value; el.innerHTML=opts; if(cur) el.value=cur;
}

function fillSections(lvlId, clsId){
  var lv=document.getElementById(lvlId), el=document.getElementById(clsId);
  if(!el) return;
  var L=lv?lv.value:'';
  // بلا صفٍّ مختار تبقى القائمة كل الفصول — فلا يُحجب شيء عمّن لا يستعمل الصفّ
  var list=(_classes||[]).filter(function(c){ return !L || _lvlOf(c.id)===L; });
  el.innerHTML='<option value="">'+(L?'جميع الشعب':'جميع الفصول')+'</option>'
    + list.map(function(c){
        return '<option value="'+c.id+'">'+c.name+'</option>'; }).join('');
}

/* ══ الرصد الشامل: غياب + تأخر + دقائق ══ */
var _arPreset='month';

async function arInit(){
  // التبويب قد يُفتح قبل وصول الفصول، فننتظرها بدل أن نرسم قوائم فارغة
  if(!(_classes||[]).length){ try{ await loadClasses(); }catch(e){} }
  fillLevels('ar-lvl'); fillSections('ar-lvl','ar-cls');
  if(!document.getElementById('ar-from').value) arPreset('month');
}

function arQuery(){
  function v(id){var e=document.getElementById(id);return e?e.value:'';}
  function c(id){var e=document.getElementById(id);return e&&e.checked?'1':'0';}
  var q='preset='+encodeURIComponent(_arPreset);
  // التواريخ تُرسَل دائماً: المستخدم قد يعدّلها يدوياً بعد اختصارٍ،
  // و`custom` وحده يقرؤها فنُبدّل الاختصار عند أي تعديل يدوي
  q+='&from='+encodeURIComponent(v('ar-from'))+'&to='+encodeURIComponent(v('ar-to'));
  q+='&absence='+c('ar-abs')+'&tardy='+c('ar-tdy')+'&exclude_excused='+c('ar-exc');
  q+='&class_id='+encodeURIComponent(v('ar-cls'))
     +'&level='+encodeURIComponent(v('ar-lvl'));
  q+='&group_by='+encodeURIComponent(v('ar-grp'))+'&sort='+encodeURIComponent(v('ar-sort'));
  q+='&min_absence='+(v('ar-mina')||0)+'&min_tardy='+(v('ar-mint')||0);
  q+='&min_minutes='+(v('ar-minm')||0)+'&limit='+(v('ar-limit')||0);
  return q;
}

function arPreset(p){ _arPreset=p; arRun(); }

// تعديل تاريخٍ يدوياً يعني «مخصص» — وإلا تجاهله الخادم وبقي الاختصار
document.addEventListener('change',function(e){
  if(e.target&&(e.target.id==='ar-from'||e.target.id==='ar-to')) _arPreset='custom';
});

async function arRun(){
  ss('ar-st','⏳ جارٍ الحساب...','ai');
  try{
    var d=await api('/web/api/reports/attendance?'+arQuery());
    if(!d||!d.ok){ ss('ar-st','❌ '+((d&&d.msg)||'تعذّر إنشاء التقرير'),'er'); return; }
    // التواريخ من الخادم لا من المتصفح: ساعتُه قد تكون مضبوطة خطأً
    document.getElementById('ar-from').value=d.from;
    document.getElementById('ar-to').value=d.to;
    ss('ar-st','','');
    arRender(d);
  }catch(e){ ss('ar-st','❌ خطأ في الاتصال','er'); }
}

function arFmtMin(m){
  m=parseInt(m||0,10);
  return m<60?(m+' د'):(Math.floor(m/60)+' س '+(m%60)+' د');
}

function arRender(d){
  var box=document.getElementById('ar-res');
  var GRP={student:'الطالب',"class":'الفصل',day:'اليوم'};
  var h='<div class="stat-cards">';
  if(d.include_absence) h+=crd(d.totals.absence,'#C62828','إجمالي أيام الغياب','🔴');
  if(d.include_tardy){
    h+=crd(d.totals.tardy,'#E65100','إجمالي أيام التأخر','⏰');
    h+=crd(arFmtMin(d.totals.minutes),'#7c3aed','مجموع دقائق التأخر','⏳');
  }
  h+=crd(d.school_days,'#1565C0','أيام الدراسة في المدى','📅');
  // جمعٌ لا مفرد: «12 الطالب» كانت تقرأ خطأً، ووسيط التأنيث يجعلها
  // «12 الطالبة» في مدارس البنات فتزداد سوءاً
  var CNT={student:'عدد الطلاب',"class":'عدد الفصول',day:'عدد الأيام'};
  h+=crd(d.totals.rows,'#0f766e',CNT[d.group_by]||'عدد البنود','👥');
  h+='</div>';

  var cols=[['#','idx'],[GRP[d.group_by]||'البند','name']];
  if(d.group_by==='student') cols.push(['الفصل','class_name']);
  if(d.include_absence){
    cols.push(['أيام الغياب','absence']);
    // بلا مقام لا نسبة — وعمودٌ من الشُّرَط أسوأ من غيابه
    if(d.has_pct) cols.push(['النسبة','pct']);
    if(d.exclude_excused) cols.push(['بعذر','excused']);
    if(d.group_by!=='day') cols.push(['آخر غياب','last_absence']);
  }
  if(d.include_tardy){
    cols.push(['أيام التأخر','tardy'],['مجموع الدقائق','minutes'],
              ['متوسط الدقائق','avg_minutes']);
    if(d.group_by!=='day') cols.push(['آخر تأخر','last_tardy']);
  }
  if(d.include_absence&&d.include_tardy) cols.push(['المجموع','total']);

  h+='<div class="section"><div class="st">النتائج — من '+d.from+' إلى '+d.to+'</div>';
  if(!d.rows.length){
    h+='<p class="muted" style="padding:18px 4px">لا توجد سجلات مطابقة لهذه الخيارات.</p></div>';
    box.innerHTML=h; return;
  }
  h+='<div class="tw"><table><thead><tr>'+
     cols.map(function(c){return '<th>'+c[0]+'</th>';}).join('')+
     '</tr></thead><tbody>';
  d.rows.forEach(function(r,i){
    h+='<tr>'+cols.map(function(c){
      var k=c[1];
      if(k==='idx') return '<td>'+(i+1)+'</td>';
      if(k==='minutes') return '<td>'+arFmtMin(r.minutes)+'</td>';
      if(k==='pct') return '<td>'+(r.pct==null?'—':r.pct.toFixed(1)+'%')+'</td>';
      var val=r[k];
      return '<td>'+gnEsc(val===null||val===undefined?'':val)+'</td>';
    }).join('')+'</tr>';
  });
  h+='</tbody></table></div></div>';
  box.innerHTML=h;
}

function arOpen(kind){
  var path=(kind==='print')?'attendance-print':'attendance-export';
  window.open('/web/api/reports/'+path+'?'+arQuery(),'_blank');
}

/* ══ التقرير التفصيلي: سجلٌّ لكل فصل — الطالب صفّاً واليوم عموداً ══ */
var _dtPreset='month';
var _DT_WD=['أحد','اثنين','ثلاثاء','أربعاء','خميس','جمعة','سبت'];   // getUTCDay: الأحد=0

async function dtInit(){
  if(!(_classes||[]).length){ try{ await loadClasses(); }catch(e){} }
  fillLevels('dt-lvl'); fillSections('dt-lvl','dt-cls');
  if(!document.getElementById('dt-from').value) dtPreset('month');
}

function dtQuery(){
  function v(id){var e=document.getElementById(id);return e?e.value:'';}
  var q='preset='+encodeURIComponent(_dtPreset);
  q+='&from='+encodeURIComponent(v('dt-from'))+'&to='+encodeURIComponent(v('dt-to'));
  q+='&mode='+encodeURIComponent(v('dt-mode'))
     +'&class_id='+encodeURIComponent(v('dt-cls'))+'&level='+encodeURIComponent(v('dt-lvl'));
  return q;
}

function dtPreset(p){ _dtPreset=p; dtRun(); }

// تعديل تاريخٍ يدوياً يعني «مخصص» — وإلا تجاهله الخادم وبقي الاختصار
document.addEventListener('change',function(e){
  if(e.target&&(e.target.id==='dt-from'||e.target.id==='dt-to')) _dtPreset='custom';
});

async function dtRun(){
  ss('dt-st','⏳ جارٍ إعداد الكشوف...','ai');
  try{
    var d=await api('/web/api/reports/detailed?'+dtQuery());
    if(!d||!d.ok){ ss('dt-st','❌ '+((d&&d.msg)||'تعذّر إنشاء التقرير'),'er'); return; }
    // التواريخ من الخادم لا من المتصفح: ساعتُه قد تكون مضبوطة خطأً
    document.getElementById('dt-from').value=d.from;
    document.getElementById('dt-to').value=d.to;
    ss('dt-st','','');
    dtRender(d);
  }catch(e){ ss('dt-st','❌ خطأ في الاتصال','er'); }
}

function dtEsc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

// غ غياب · ع غياب بعذر · الرقم دقائق التأخر (ت بلا دقائق) — كالطباعة حرفاً
function dtCell(c){
  if(!c) return '';
  var p=[];
  if(c.a) p.push(c.a==='x'?'ع':'غ');
  if(c.t!==undefined) p.push(c.t?String(c.t):'ت');
  return p.join('/');
}

function dtRender(d){
  var box=document.getElementById('dt-res');
  var cols=[];
  if(d.include_absence) cols.push(['الغياب','absence'],['منها بعذر','excused']);
  if(d.include_tardy) cols.push(['التأخر','tardy'],['دقائق التأخر','minutes']);
  var h='<div class="stat-cards">'+crd(d.classes.length,'#1565C0','عدد الفصول','🏫')
       +crd(d.school_days,'#15616D','أيام الدراسة','📅');
  if(d.include_absence) h+=crd(d.totals.absence,'#C62828','إجمالي الغياب','🔴');
  if(d.include_tardy) h+=crd(d.totals.tardy,'#E06A0C','إجمالي التأخر','⏱');
  h+='</div>';
  if(!d.classes.length){ box.innerHTML=h+'<div class="ab ai">لا فصول مطابقة لهذه الخيارات.</div>'; return; }
  var dh=d.days.map(function(x){
    var dt=new Date(x+'T00:00:00Z');
    return '<th style="min-width:30px">'+dt.getUTCDate()+'<br><small>'+_DT_WD[dt.getUTCDay()]+'</small></th>';
  }).join('');
  d.classes.forEach(function(c){
    h+='<div class="section" style="margin-top:12px"><div class="st">'+dtEsc(c.class_name)
      +' <span style="color:var(--mu);font-weight:400;font-size:13px">('+c.students.length+')</span></div>';
    h+='<div class="tw" style="overflow-x:auto"><table><thead><tr><th>م</th><th style="text-align:right">الاسم</th>'
      +dh+cols.map(function(k){return '<th>'+k[0]+'</th>';}).join('')+'</tr></thead><tbody>';
    c.students.forEach(function(r,i){
      h+='<tr><td>'+(i+1)+'</td><td style="text-align:right;white-space:nowrap">'+dtEsc(r.name)+'</td>';
      d.days.forEach(function(x){
        var cl=r.cells[x];
        var col=cl?(cl.a?'#B42318':'#1849A9'):'';
        h+='<td style="color:'+col+';font-weight:700">'+dtCell(cl)+'</td>';
      });
      cols.forEach(function(k){ h+='<td style="background:#F1F5F3;font-weight:700">'+r[k[1]]+'</td>'; });
      h+='</tr>';
    });
    h+='<tr style="background:#E8F0EC;font-weight:700"><td colspan="2">المجموع</td>';
    d.days.forEach(function(x){
      var p=[];
      if(d.include_absence) p.push(c.day_absence[x]);
      if(d.include_tardy) p.push(c.day_tardy[x]);
      h+='<td>'+p.join(' / ')+'</td>';
    });
    cols.forEach(function(k){ h+='<td>'+c.totals[k[1]]+'</td>'; });
    h+='</tr></tbody></table></div></div>';
  });
  box.innerHTML=h;
}

function dtOpen(kind){
  var path=(kind==='print')?'detailed-print':'detailed-export';
  window.open('/web/api/reports/'+path+'?'+dtQuery(),'_blank');
}

/* ══ الطلاب المنضبطون ══ */
var _gdPreset='month';

async function gdInit(){
  if(!(_classes||[]).length){ try{ await loadClasses(); }catch(e){} }
  fillLevels('gd-lvl'); fillSections('gd-lvl','gd-cls');
  if(!document.getElementById('gd-from').value) gdPreset('month');
}

function gdQuery(){
  function v(id){var e=document.getElementById(id);return e?e.value:'';}
  function c(id){var e=document.getElementById(id);return e&&e.checked?'1':'0';}
  var q='kind=good&preset='+encodeURIComponent(_gdPreset);
  q+='&from='+encodeURIComponent(v('gd-from'))+'&to='+encodeURIComponent(v('gd-to'));
  q+='&absence='+c('gd-abs')+'&tardy='+c('gd-tdy')+'&excused_ok='+c('gd-exc');
  q+='&class_id='+encodeURIComponent(v('gd-cls'))
     +'&level='+encodeURIComponent(v('gd-lvl'))
     +'&sort='+encodeURIComponent(v('gd-sort'));
  q+='&max_absence='+(v('gd-maxa')||0)+'&max_tardy='+(v('gd-maxt')||0);
  q+='&limit='+(v('gd-limit')||0);
  return q;
}

function gdPreset(p){ _gdPreset=p; gdRun(); }

document.addEventListener('change',function(e){
  if(e.target&&(e.target.id==='gd-from'||e.target.id==='gd-to')) _gdPreset='custom';
});

async function gdRun(){
  ss('gd-st','⏳ جارٍ الحساب...','ai');
  try{
    var d=await api('/web/api/reports/good-standing?'+gdQuery());
    if(!d||!d.ok){ ss('gd-st','❌ '+((d&&d.msg)||'تعذّر إنشاء القائمة'),'er'); return; }
    document.getElementById('gd-from').value=d.from;
    document.getElementById('gd-to').value=d.to;
    ss('gd-st','','');
    gdRender(d);
  }catch(e){ ss('gd-st','❌ خطأ في الاتصال','er'); }
}

function gdRender(d){
  var box=document.getElementById('gd-res'), t=d.totals;
  var pct=t.scanned?Math.round(t.rows*100/t.scanned):0;
  var h='<div class="stat-cards">'+
    crd(t.rows,'#15803d','عدد المنضبطين','🏅')+
    crd(t.perfect,'#0f766e','بلا غياب ولا تأخر','✨')+
    crd(t.scanned,'#1565C0','من أصل','👥')+
    crd(pct+'%','#7c3aed','نسبة الانضباط','📊')+
    crd(d.school_days,'#E65100','أيام الدراسة في المدى','📅')+
    '</div>';

  // الأعمدة الرقمية تظهر فقط حين يُسمح بهامش — وإلا كانت أصفاراً
  var f=d.filters||{};
  var cols=[['#','idx'],['الطالب','name'],['الفصل','class_name']];
  if(d.include_absence&&f.max_absence) cols.push(['أيام الغياب','absence']);
  if(d.include_tardy&&f.max_tardy) cols.push(['أيام التأخر','tardy'],['مجموع الدقائق','minutes']);
  if(d.excused_ok) cols.push(['غياب بعذر','excused']);

  h+='<div class="section"><div class="st">المنضبطون — من '+d.from+' إلى '+d.to+'</div>';
  if(!d.rows.length){
    h+='<p class="muted" style="padding:18px 4px">لا يوجد طالب مطابق. '
      +'جرّب رفع هامش التسامح أو توسيع المدة.</p></div>';
    box.innerHTML=h; return;
  }
  h+='<div class="tw"><table><thead><tr>'+
     cols.map(function(c){return '<th>'+c[0]+'</th>';}).join('')+
     '</tr></thead><tbody>';
  d.rows.forEach(function(r,i){
    h+='<tr>'+cols.map(function(c){
      var k=c[1];
      if(k==='idx') return '<td>'+(i+1)+'</td>';
      if(k==='minutes') return '<td>'+arFmtMin(r.minutes)+'</td>';
      // نجمةٌ لمن لا غياب له ولا تأخر — تُميّزه عمّن دخل بالهامش
      if(k==='name') return '<td>'+(r.perfect?'✨ ':'')+gnEsc(r.name)+'</td>';
      return '<td>'+gnEsc(r[k]==null?'':r[k])+'</td>';
    }).join('')+'</tr>';
  });
  h+='</tbody></table></div></div>';
  box.innerHTML=h;
}

function gdOpen(kind){
  var path=(kind==='print')?'attendance-print':'attendance-export';
  window.open('/web/api/reports/'+path+'?'+gdQuery()
              +'&title='+encodeURIComponent('قائمة الطلاب المنضبطين'),'_blank');
}

async function usSendCreds(scope){
  var body={scope:scope};
  if(scope==='one'){
    if(!_usSelected){ ss('us-st','اختر مستخدماً من القائمة أولاً','er'); return; }
    body.username=_usSelected.username;
    if(!confirm('سيُولَّد كلمة مرور جديدة لـ«'+_usSelected.full_name+'» '+
                'وتُرسَل له عبر الواتساب.\n\n'+
                'كلمته الحالية لن تعمل بعدها.\n\nهل تريد المتابعة؟')) return;
  } else {
    if(!confirm('سيُولَّد كلمة مرور جديدة لكل عضو في الطاقم وتُرسَل عبر '+
                'الواتساب.\n\n'+
                '⚠️ كلمات المرور الحالية كلها لن تعمل بعدها، ومن غيّر '+
                'كلمته سيفقدها.\n\nهل أنت متأكد؟')) return;
  }
  ss('us-st','⏳ جارٍ الإرسال... قد يستغرق دقائق','ai');
  try{
    var r=await fetch('/web/api/users/send-credentials',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    var d=await r.json();
    if(!d.ok){ ss('us-st','❌ '+(d.msg||'تعذّر الإرسال'),'er'); return; }
    var m='✅ أُرسل لـ'+d.sent+(d.skipped?(' · تُخطّي '+d.skipped):'');
    // الأسباب تُعرض لا تُبتلع: «بُدّلت ولم تُرسَل» تعني معلّماً عاجزاً
    // عن الدخول ولا يدري
    if(d.reasons && d.reasons.length) m+='<br><span style="font-size:12px">'+
      d.reasons.join(' · ')+'</span>';
    ss('us-st',m, d.sent?'ok':'er');
  }catch(e){ ss('us-st','❌ خطأ في الاتصال','er'); }
}

function _usBuildTabsGrid(){
  var grid=document.getElementById('us-tabs-grid');
  grid.innerHTML=_US_ALL_TABS.map(function(t){
    return '<label style="display:flex;align-items:center;gap:6px;font-size:12px;padding:4px 6px;border-radius:6px;cursor:pointer;border:1px solid #e5e7eb">'+
           '<input type="checkbox" class="us-tab-chk" value="'+t+'"> '+t+'</label>';
  }).join('');
}
function usSelect(id){
  _usSelected=_usData.find(function(u){return u.id===id;})||null;
  _usRenderTable();
  if(!_usSelected)return;
  var u=_usSelected;
  document.getElementById('us-perm-title').textContent='تبويبات المستخدم: '+u.full_name+' — '+('' +_US_ROLES[u.role]||u.role);
  if(u.role==='admin'){
    document.querySelectorAll('.us-tab-chk').forEach(function(c){c.checked=true;c.disabled=true;});
    return;
  }
  var allowed=[];
  try{allowed=JSON.parse(u.allowed_tabs||'null')||_US_ROLE_DEFAULTS[u.role]||[];}catch(e){allowed=_US_ROLE_DEFAULTS[u.role]||[];}
  document.querySelectorAll('.us-tab-chk').forEach(function(c){c.disabled=false;c.checked=allowed.indexOf(c.value)>-1;});
}
function usSelAll(v){document.querySelectorAll('.us-tab-chk:not(:disabled)').forEach(function(c){c.checked=v;});}
async function usSaveTabs(){
  if(!_usSelected){ss('us-st','اختر مستخدماً أولاً','er');return;}
  var tabs=Array.from(document.querySelectorAll('.us-tab-chk:checked')).map(function(c){return c.value;});
  var r=await fetch('/web/api/users/allowed-tabs',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({username:_usSelected.username,tabs:tabs})});
  var d=await r.json();
  ss('us-st',d.ok?'✅ تم حفظ الصلاحيات':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
  if(d.ok){_usSelected.allowed_tabs=JSON.stringify(tabs);_usRenderTable();}
}
function usResetTabs(){
  if(!_usSelected){ss('us-st','اختر مستخدماً أولاً','er');return;}
  var defs=_US_ROLE_DEFAULTS[_usSelected.role]||[];
  document.querySelectorAll('.us-tab-chk').forEach(function(c){c.checked=defs.indexOf(c.value)>-1;});
}
async function usToggle(){
  if(!_usSelected){ss('us-st','اختر مستخدماً أولاً','er');return;}
  var newActive=!_usSelected.active;
  var r=await fetch('/web/api/users/toggle-active',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({user_id:_usSelected.id,active:newActive})});
  var d=await r.json();
  ss('us-st',d.ok?'✅ تم التحديث':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
  if(d.ok){_usSelected.active=newActive;_usRenderTable();}
}
async function usChangePw(){
  if(!_usSelected){ss('us-st','اختر مستخدماً أولاً','er');return;}
  var pw=prompt('كلمة المرور الجديدة لـ '+_usSelected.username+':');
  if(!pw)return;
  var r=await fetch('/web/api/users/update-password',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({username:_usSelected.username,password:pw})});
  var d=await r.json();ss('us-st',d.ok?'✅ تم تغيير كلمة المرور':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
}
async function usDelete(){
  if(!_usSelected){ss('us-st','اختر مستخدماً أولاً','er');return;}
  if(!confirm('حذف المستخدم '+_usSelected.username+'؟'))return;
  var r=await fetch('/web/api/users/'+_usSelected.id,{method:'DELETE'});
  var d=await r.json();
  if(d.ok){_usSelected=null;ss('us-st','✅ تم الحذف','ok');loadUsers();}
  else ss('us-st','❌ '+(d.msg||'خطأ'),'er');
}
function usOpenAdd(){document.getElementById('us-add-modal').style.display='flex';}
async function usAddConfirm(){
  var un=document.getElementById('us-new-uname').value.trim();
  var fn=document.getElementById('us-new-fname').value.trim();
  var pw=document.getElementById('us-new-pw').value;
  var rl=document.getElementById('us-new-role').value;
  if(!un||!pw){document.getElementById('us-add-st').textContent='❌ اكمل الحقول المطلوبة';return;}
  var r=await fetch('/web/api/users/create',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({username:un,full_name:fn,password:pw,role:rl})});
  var d=await r.json();
  document.getElementById('us-add-st').textContent=d.ok?'✅ تم الإضافة':'❌ '+(d.msg||'خطأ');
  if(d.ok){setTimeout(function(){document.getElementById('us-add-modal').style.display='none';loadUsers();},800);}
}
/* دوال قديمة للتوافق */
async function addUser(){usOpenAdd();}
async function delUser(id){_usSelected=_usData.find(function(u){return u.id===id;})||null;usDelete();}

/* ── BACKUP ── */
var _bkRestoreFile='';
async function loadBackups(){
  var d=await api('/web/api/backups');if(!d||!d.ok){document.getElementById('bk-table').innerHTML='';return;}
  document.getElementById('bk-table').innerHTML=(d.backups||[]).map(function(b){
    var fname=b.filename.split('/').pop().split('\\').pop();
    var dt=b.created_at?b.created_at.substring(0,16).replace('T',' '):'—';
    return '<tr><td style="font-size:12px">'+fname+'</td><td>'+(b.size_kb||0)+' KB</td>'+
           '<td style="font-size:12px">'+dt+'</td>'+
           '<td><a href="/web/api/download-backup/'+encodeURIComponent(b.filename)+'" class="btn bp1 bsm">⬇️</a></td>'+
           '<td><button class="btn bp5 bsm" onclick="openBkModal(\''+b.filename.replace(/\\/g,'\\\\').replace(/'/g,"\\'")+'\')" >↩️</button></td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا توجد نسخ</td></tr>';
}
function openBkModal(filename){
  _bkRestoreFile=filename;
  document.getElementById('bk-restore-fname').textContent=filename.split('/').pop().split('\\').pop();
  document.getElementById('bk-restore-pw').value='';
  document.getElementById('bk-restore-st').innerHTML='';
  document.getElementById('bk-restore-modal').style.display='flex';
  setTimeout(function(){document.getElementById('bk-restore-pw').focus();},100);
}
function closeBkModal(){document.getElementById('bk-restore-modal').style.display='none';}
async function doRestore(){
  var pw=document.getElementById('bk-restore-pw').value.trim();
  if(!pw){ss('bk-restore-st','أدخل كلمة المرور','er');return;}
  ss('bk-restore-st','⏳ جارٍ الاستعادة...','in');
  document.querySelector('#bk-restore-modal .btn.bp3').disabled=true;
  var r=await fetch('/web/api/restore-backup',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({filename:_bkRestoreFile,password:pw})});
  var d=await r.json();
  document.querySelector('#bk-restore-modal .btn.bp3').disabled=false;
  if(d.ok){
    ss('bk-restore-st','✅ تمت الاستعادة — أعد تحميل الصفحة لتطبيق التغييرات','ok');
    setTimeout(function(){closeBkModal();location.reload();},2000);
  } else {
    ss('bk-restore-st','❌ '+(d.msg||'فشل'),'er');
  }
}
async function createBackup(){
  ss('bk-st','⏳ جارٍ الإنشاء...','in');
  var r=await fetch('/web/api/create-backup',{method:'POST'});var d=await r.json();
  ss('bk-st',d.ok?'✅ تم إنشاء النسخة':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');if(d.ok)loadBackups();
}

/* ── SETTINGS ── */
/* مراحل الجهاز — القسم كلّه مخفيّ في مدرسة بمرحلة واحدة */
async function loadStages(){
  var box=document.getElementById('ss-stages-box');
  if(!box)return;
  var d=await api('/web/api/stages');
  if(!d||!d.ok||!(d.stages||[]).length){box.style.display='none';return;}
  box.style.display='';
  document.getElementById('ss-stages').innerHTML=d.stages.map(function(s){
    var cur=s.current;
    var link=s.url?('<a href="'+s.url+'" target="_blank">'+s.url+'</a>')
                   :'<span style="color:#B91C1C">لم يُربط بعد</span>';
    return '<div style="border:1px solid '+(cur?'#059669':'#E5E7EB')+';border-radius:9px;'+
      'padding:12px 15px;margin-bottom:9px;background:'+(cur?'#F0FDF4':'#fff')+'">'+
      '<div style="font-weight:700;color:#0C2E56">'+s.name+
      (cur?' <span style="color:#059669;font-size:12px">● المعروضة الآن</span>':'')+'</div>'+
      '<div style="color:#4B5563;font-size:13px;margin-top:3px">'+(s.school_name||'')+'</div>'+
      '<div style="font-size:12.5px;margin-top:5px">'+link+
      ' <span style="color:#9CA3AF">· منفذ محلي '+s.port+'</span>'+
      (s.ready?'':' <span style="color:#B45309">· لم تُجهَّز بياناتها</span>')+'</div></div>';
  }).join('')+
   '<div style="font-size:12px;color:#6B7280;margin-top:4px">'+
   'للتبديل بين المرحلتين: افتح رابط المرحلة الأخرى، أو شغّل اختصارها على سطح المكتب.'+
   ' إضافة مرحلة جديدة تحتاج نطاقاً ومفتاحاً من مزوّد النظام.</div>';
}
async function loadSettings(){
  loadStages();
  var d=await api('/web/api/config');if(!d)return;
  if(d.school_name)document.getElementById('ss-name').value=d.school_name;
  if(d.school_gender)document.getElementById('ss-gender').value=d.school_gender;
  var _sg=document.getElementById('ss-splitgen');
  if(_sg) _sg.checked = !!d.split_classes_by_gender;
  if(d.alert_absence_threshold)document.getElementById('ss-thr').value=d.alert_absence_threshold;
  if(d.message_template)document.getElementById('ss-abs-tpl').value=d.message_template;
  if(d.tardiness_message_template)document.getElementById('ss-tard-tpl').value=d.tardiness_message_template;
  if(d.admin_report_phone)document.getElementById('ss-rpt-phone').value=d.admin_report_phone;

  /* الدوام والتأخر */
  /* التوقيت الصيفي والشتوي: وقتٌ لكلٍّ منهما، والمختار هو بداية الدوام (sd-start مخفيّ) */
  var _ss=(d.school_timing==='winter')?'winter':'summer';
  document.getElementById('sd-start-summer').value = d.school_start_time_summer||'06:45';
  document.getElementById('sd-start-winter').value = d.school_start_time_winter||'07:00';
  var _rb=document.querySelector('input[name="sd-season"][value="'+_ss+'"]'); if(_rb)_rb.checked=true;
  document.getElementById('sd-start').value = d.school_start_time||document.getElementById('sd-start-'+_ss).value;
  document.getElementById('sd-grace').value = (d.biometric_grace_min!=null)?d.biometric_grace_min:0;
  _sdTimes = (d.period_times&&d.period_times.length)?d.period_times.slice()
             :['07:00','07:50','08:40','09:50','10:40','11:30','12:20'];
  document.getElementById('sd-count').value = _sdTimes.length;
  /* حقل «عدد الحصص» في تبويب «عام» كان معروضاً ولا يُحفظ — نُبقيه
     متوافقاً مع أوقات الحصص الحقيقية بدل أن يعرض رقماً لا أثر له */
  var per=document.getElementById('ss-per'); if(per) per.value=_sdTimes.length;
  sdBuildPeriods(); sdPreview();
}
async function saveSchoolSettings(){
  var r=await fetch('/web/api/save-config',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({school_name:document.getElementById('ss-name').value,
      school_gender:document.getElementById('ss-gender').value,
      split_classes_by_gender:!!(document.getElementById('ss-splitgen')||{}).checked,
      alert_absence_threshold:parseInt(document.getElementById('ss-thr').value)||5})});
  var d=await r.json();ss('ss-st',d.ok?'✅ تم الحفظ':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
}
/* ── الدوام والتأخر ── */
var _sdTimes = [];
function _hm(s){var p=String(s||'').split(':');return (parseInt(p[0])||0)*60+(parseInt(p[1])||0);}
function _mh(m){m=((m%1440)+1440)%1440;return ('0'+Math.floor(m/60)).slice(-2)+':'+('0'+(m%60)).slice(-2);}
function sdSeasonSel(){
  var r=document.querySelector('input[name="sd-season"]:checked');return r?r.value:'summer';}
function sdSeason(){
  /* بداية الدوام = وقت التوقيت المختار */
  var v=document.getElementById('sd-start-'+sdSeasonSel()).value;
  document.getElementById('sd-start').value=v||'';
  sdPreview();
}
function sdPreview(){
  var el=document.getElementById('sd-preview');if(!el)return;
  var st=document.getElementById('sd-start').value||'07:00';
  var g=parseInt(document.getElementById('sd-grace').value)||0;
  var cut=_mh(_hm(st)+g);
  var sn=(sdSeasonSel()==='winter')?'❄️ التوقيت الشتوي':'☀️ التوقيت الصيفي';
  el.innerHTML= sn+': '+(g>0
    ? 'الدوام يبدأ <b>'+st+'</b>، ومن تصل بعد <b>'+cut+'</b> تُحتسب متأخرة ('+g+' دقيقة سماح)، '
      +'وتُعدّ دقائق تأخرها من <b>'+st+'</b> — وهي بداية الدوام التي تذكرها رسالة التأخر.'
    : 'الدوام يبدأ <b>'+st+'</b>، ومن تصل بعده تُحتسب متأخرة (بلا سماح).');
}
function sdBuildPeriods(){
  var n=parseInt(document.getElementById('sd-count').value)||7;
  if(n<1)n=1; if(n>12)n=12;
  var box=document.getElementById('sd-periods');if(!box)return;
  var start=document.getElementById('sd-start').value||'07:00';
  var h='';
  for(var i=0;i<n;i++){
    /* الافتراضي لحصة جديدة: خمسون دقيقة بعد سابقتها — تقدير يُعدَّل لا يُفرض */
    var v=_sdTimes[i]|| (i===0?start:_mh(_hm(_sdTimes[i-1]||start)+50*i));
    h+='<div class="fg" style="max-width:120px"><label class="fl">الحصة '+(i+1)+'</label>'+
       '<input type="time" class="sd-p" data-i="'+i+'" value="'+v+'"></div>';
  }
  box.innerHTML=h;
}
function sdCollect(){
  var out=[];
  Array.prototype.forEach.call(document.querySelectorAll('.sd-p'),function(e){
    out.push(e.value||'');});
  return out.filter(function(x){return x;});
}
async function saveDaySettings(){
  sdSeason();
  var sum=document.getElementById('sd-start-summer').value,
      win=document.getElementById('sd-start-winter').value, season=sdSeasonSel();
  if(!sum||!win){ss('sd-st','حدّد بداية الدوام للتوقيتين الصيفي والشتوي','er');return;}
  var st=document.getElementById('sd-start').value;
  if(!st){ss('sd-st','حدّد بداية الدوام','er');return;}
  var times=sdCollect();
  if(!times.length){ss('sd-st','حدّد أوقات الحصص','er');return;}
  /* ترتيب تصاعدي: حصةٌ قبل سابقتها تعني تأخراً محسوباً على حصة خاطئة */
  for(var i=1;i<times.length;i++){
    if(_hm(times[i])<=_hm(times[i-1])){
      ss('sd-st','وقت الحصة '+(i+1)+' يجب أن يكون بعد الحصة '+i,'er');return;}
  }
  ss('sd-st','⏳ جارٍ الحفظ...','ai');
  var r=await fetch('/web/api/save-config',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({school_timing:season,school_start_time_summer:sum,
      school_start_time_winter:win,school_start_time:st,
      biometric_grace_min:parseInt(document.getElementById('sd-grace').value)||0,
      period_times:times})});
  var d=await r.json();
  if(d.ok){_sdTimes=times;ss('sd-st','✅ حُفظ — '+(season==='winter'?'التوقيت الشتوي':'التوقيت الصيفي')
    +'، بداية الدوام '+st+' — يسري على التسجيل اليدوي وجهاز البصمة ورسالة التأخر','ok');}
  else ss('sd-st','❌ '+(d.msg||'خطأ'),'er');
}
async function saveMsgTemplates(){
  var r=await fetch('/web/api/save-config',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({message_template:document.getElementById('ss-abs-tpl').value,
      tardiness_message_template:document.getElementById('ss-tard-tpl').value})});
  var d=await r.json();alert(d.ok?'✅ تم حفظ القوالب':'❌ '+(d.msg||'خطأ'));
}
async function saveAdvSettings(){
  var r=await fetch('/web/api/save-config',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({public_url:document.getElementById('ss-url').value,
      admin_report_phone:document.getElementById('ss-rpt-phone').value})});
  var d=await r.json();alert(d.ok?'✅ تم الحفظ':'❌ '+(d.msg||'خطأ'));
}
async function triggerEmergencyUpdate(){
  var st=document.getElementById('eu-status');
  if(!confirm('سيتم تحديث البرنامج على السيرفر وإعادة تشغيله فوراً. هل أنت متأكد؟')) return;
  st.textContent='جارٍ التحديث...';st.style.color='#1565C0';
  try{
    var r=await fetch('/web/api/admin/trigger-update',{method:'POST'});
    var d=await r.json();
    if(d.ok){st.textContent='تم التحديث إلى '+d.msg+' — البرنامج يُعاد تشغيله الآن';st.style.color='#16a34a';}
    else{st.textContent=d.msg||'لا يوجد تحديث جديد';st.style.color='#555';}
  }catch(e){st.textContent='انقطع الاتصال — البرنامج يُعاد تشغيله';st.style.color='#d97706';}
}
async function checkWA(){
  var el=document.getElementById('wa-ind');
  el.className='ab ai';el.textContent='🔄 جارٍ الفحص...';
  try{
    var d=await api('/web/api/check-whatsapp');
    if(d&&d.ok){el.className='ab as';el.textContent='✅ خادم واتساب متصل ويعمل';}
    else{el.className='ab ae';el.textContent='❌ خادم واتساب غير متصل — '+(d&&d.msg?d.msg:'');}
  }catch(e){el.className='ab ae';el.textContent='❌ خطأ في الفحص';}
}

/* ── SCHEDULE ── */
async function loadSchedule(){
  var d=await api('/web/api/schedule');if(!d||!d.ok){document.getElementById('sch-tbl').innerHTML='<p style="color:var(--mu)">لا يوجد جدول</p>';return;}
  var days=['الأحد','الاثنين','الثلاثاء','الأربعاء','الخميس'];
  document.getElementById('sch-tbl').innerHTML=(d.items||[]).map(function(it){
    return '<div class="sci"><div><strong>'+it.class_name+'</strong><br><span style="font-size:12px;color:var(--mu)">'+(days[it.day_of_week]||'')+' — الحصة '+it.period+'</span></div>'+
           '<div style="font-size:12px">'+(it.teacher_name||'—')+'</div></div>';
  }).join('')||'<p style="color:var(--mu)">لا يوجد</p>';
}
async function addScheduleItem(){
  var cls=document.getElementById('sch-cls').value;if(!cls){ss('sch-st','اختر فصلاً','er');return;}
  var cname=document.getElementById('sch-cls').options[document.getElementById('sch-cls').selectedIndex].text;
  var r=await fetch('/web/api/save-schedule',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({class_id:cls,class_name:cname,day_of_week:parseInt(document.getElementById('sch-day').value),
      period:parseInt(document.getElementById('sch-per').value),teacher_name:document.getElementById('sch-tch').value})});
  var d=await r.json();ss('sch-st',d.ok?'✅ تمت الإضافة':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');if(d.ok)loadSchedule();
}

/* ── RECIPIENTS ── */
async function loadRecipients(){
  var d=await api('/web/api/tardiness-recipients');if(!d||!d.ok){document.getElementById('recipients-list').innerHTML='<p style="color:var(--mu)">لا يوجد مستلمون</p>';return;}
  document.getElementById('recipients-list').innerHTML='<div class="tw"><table><thead><tr><th>الاسم</th><th>الجوال</th><th>الدور</th><th>حذف</th></tr></thead><tbody>'+
    (d.recipients||[]).map(function(r){return '<tr><td>'+r.name+'</td><td>'+r.phone+'</td><td>'+(r.role||'-')+'</td>'+
      '<td><button class="btn bp3 bsm">حذف</button></td></tr>';}).join('')+'</tbody></table></div>';
}
async function addRecipient(){
  var name=document.getElementById('rec-name').value.trim();var phone=document.getElementById('rec-phone').value.trim();
  var role=document.getElementById('rec-role').value;if(!name||!phone){ss('rec-st','اكمل الاسم والجوال','er');return;}
  var r=await fetch('/web/api/add-tardiness-recipient',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name,phone:phone,role:role})});
  var d=await r.json();ss('rec-st',d.ok?'✅ تمت الإضافة':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');if(d.ok)loadRecipients();
}

/* ── COUNSELOR ── */
async function loadClsForCo(){
  var cid=document.getElementById('co-cls').value;if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('co-stu').innerHTML='<option value="">اختر طالباً</option>'+
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}
async function loadCoSessions(){
  var d=await api('/web/api/counselor-sessions');if(!d||!d.ok)return;
  document.getElementById('co-ses-tbl').innerHTML=(d.sessions||[]).map(function(s){
    return '<tr><td>'+s.date+'</td><td>'+s.student_name+'</td><td>'+s.class_name+'</td><td>'+(s.reason||'-')+'</td><td>'+(s.action_taken||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا يوجد</td></tr>';
}
async function saveCouSession(){
  var stuSel=document.getElementById('co-stu');var clsSel=document.getElementById('co-cls');
  var r=await fetch('/web/api/add-counselor-session',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({date:document.getElementById('co-date').value,
      student_id:stuSel.value,student_name:stuSel.options[stuSel.selectedIndex]?stuSel.options[stuSel.selectedIndex].text:'',
      class_name:clsSel.options[clsSel.selectedIndex]?clsSel.options[clsSel.selectedIndex].text:'',
      reason:document.getElementById('co-reason').value,notes:document.getElementById('co-notes').value,
      action_taken:document.getElementById('co-action').value})});
  var d=await r.json();ss('co-st',d.ok?'✅ تم حفظ الجلسة':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');if(d.ok)loadCoSessions();
}

/* ── COUNSELOR — قائمة المحوّلين الموحَّدة (مرآة للتطبيق المكتبي) ── */
var _coRows=[];
async function loadCounselorList(){
  var d=await api('/web/api/counselor-list');
  var tbl=document.getElementById('co-main-tbl');
  if(!d||!d.ok){
    if(tbl)tbl.innerHTML='<tr><td colspan="7" style="color:#9CA3AF">خطأ في التحميل</td></tr>';
    return;
  }
  _coRows=d.rows||[];
  document.getElementById('co-main-info').innerHTML='<span class="badge bb">'+_coRows.length+' طالب محوَّل للموجّه</span>';
  renderCounselorList(_coRows);
}
function renderCounselorList(rows){
  var tbl=document.getElementById('co-main-tbl');
  if(!rows||!rows.length){
    tbl.innerHTML='<tr><td colspan="7" style="color:#9CA3AF">لا يوجد محوّلون</td></tr>';
    return;
  }
  tbl.innerHTML=rows.map(function(r){
/* ملاحظة: القيمة مكتوبة بترميز يونيكود لا بالعربية عمداً.
   وسيط التأنيث يُعيد كتابة نصّ الصفحة والشيفرة المضمّنة فيها، فكانت
   المقارنة تصير 'تحويل معلمة' بينما تبقى قيمة referral_type في
   البيانات كما هي — فيفقد التحويل لونَه وزرَّ إجراءاته في مدارس
   البنات. الترميز لا تراه قواعد التأنيث. */
var T_REF_TEACHER = '\u062a\u062d\u0648\u064a\u0644 \u0645\u0639\u0644\u0645';
    var bg = 'background:#FFF7ED';
    if(r.referral_type === 'غياب') bg = 'background:#FFF0F0';
    else if(r.referral_type === T_REF_TEACHER) bg = 'background:#EDE7F6';
    var sid=String(r.student_id).replace(/'/g,"\\'");
    var sn=String(r.student_name).replace(/'/g,"\\'");
    var cn=String(r.class_name).replace(/'/g,"\\'");
    
    var buttons = '';
    if (r.referral_type === T_REF_TEACHER) {
      buttons = `<button class="btn bp4 bsm" onclick="openCounselorReferralForm('${r.ref_id}')">📋 إجراءات التحويل</button>`;
    } else {
      buttons = `<button class="btn bp1 bsm" onclick="viewCounselorHistory('${sid}','${sn}')" title="السجل الإرشادي">📄</button> `+
        `<div style="display:inline-block;position:relative" onmouseleave="this.querySelector('.drp').style.display='none'">`+
          `<button class="btn bp3 bsm" onclick="var d=this.nextElementSibling;d.style.display=d.style.display==='block'?'none':'block'" title="جلسة إرشادية">✏️ جلسة ▾</button>`+
          `<div class="drp" style="display:none;position:absolute;top:100%;right:0;background:#fff;border:1px solid var(--bd);border-radius:6px;z-index:100;min-width:120px;box-shadow:var(--sh);overflow:hidden;text-align:right">`+
            `<div style="padding:8px 12px;cursor:pointer;font-size:12px;border-bottom:1px solid var(--bd)" onclick="openSessionDialog('${sid}','${sn}','${cn}','discipline');this.parentNode.style.display='none'" onmouseover="this.style.background='var(--bg)'" onmouseout="this.style.background='#fff'">انضباط مدرسي</div>`+
            `<div style="padding:8px 12px;cursor:pointer;font-size:12px" onclick="openSessionDialog('${sid}','${sn}','${cn}','behavior');this.parentNode.style.display='none'" onmouseover="this.style.background='var(--bg)'" onmouseout="this.style.background='#fff'">سلوك</div>`+
          `</div>`+
        `</div> `+
        `<button class="btn bp4 bsm" onclick="openContractDialog('${sid}','${sn}','${cn}')" title="عقد سلوكي">📝</button> `+
        `<button class="btn bp2 bsm" onclick="openAlertDialog('${sid}','${sn}')" title="تنبيه/استدعاء">🔔</button> `+
        `<button class="btn bp5 bsm" onclick="delCounselorStudent('${sid}','${sn}')" title="حذف">🗑️</button>`;
    }
    
    var typeBadge = '';
    if(r.referral_type === 'هروب') typeBadge = ' <span style="background:#7f1d1d;color:#fca5a5;font-size:11px;padding:2px 7px;border-radius:10px;font-weight:bold">🏃 هروب</span>';
    else if(r.referral_type === 'غياب') typeBadge = ' <span style="background:#fef2f2;color:#dc2626;font-size:11px;padding:2px 7px;border-radius:10px;border:1px solid #fca5a5">غياب</span>';
    else if(r.referral_type === 'تأخر') typeBadge = ' <span style="background:#fff7ed;color:#ea580c;font-size:11px;padding:2px 7px;border-radius:10px;border:1px solid #fed7aa">تأخر</span>';
    else if(r.referral_type === T_REF_TEACHER) typeBadge = ' <span style="background:#ede9fe;color:#7c3aed;font-size:11px;padding:2px 7px;border-radius:10px;border:1px solid #c4b5fd">تحويل معلم</span>';
    else if(r.referral_type) typeBadge = ' <span style="background:#f3f4f6;color:#374151;font-size:11px;padding:2px 7px;border-radius:10px">'+r.referral_type+'</span>';
    return '<tr style="'+bg+'">'+
      '<td>'+r.student_id+'</td>'+
      '<td><strong>'+r.student_name+'</strong>'+typeBadge+'</td>'+
      '<td>'+r.class_name+'</td>'+
      '<td><span class="badge br">'+r.absences+'</span></td>'+
      '<td><span class="badge bo">'+r.tardiness+'</span></td>'+
      '<td style="font-size:11px">'+(r.last_action||'—')+'</td>'+
      '<td style="white-space:nowrap">'+buttons+'</td>'+
    '</tr>';
  }).join('');
}
function filterCounselorList(){
  var q=(document.getElementById('co-search').value||'').toLowerCase().trim();
  if(!q){renderCounselorList(_coRows);return;}
  var filtered=_coRows.filter(function(r){
    return String(r.student_name).toLowerCase().indexOf(q)>=0 ||
           String(r.class_name).toLowerCase().indexOf(q)>=0 ||
           String(r.student_id).toLowerCase().indexOf(q)>=0;
  });
  renderCounselorList(filtered);
}
async function delCounselorStudent(sid,sname){
  if(!confirm('هل أنت متأكد من حذف الطالب «'+sname+'» من قائمة الموجّه؟\n(سيُحذف فقط من قائمة المحوّلين، ولن يُحذف من بيانات المدرسة)'))return;
  try{
    var r=await fetch('/web/api/counselor-delete-student/'+encodeURIComponent(sid),{method:'DELETE'});
    var d=await r.json();
    if(d.ok){ss('co-main-st','✅ تم حذف الطالب من قائمة الموجّه','ok');loadCounselorList();}
    else ss('co-main-st','❌ '+(d.msg||'فشل الحذف'),'er');
  }catch(e){ss('co-main-st','❌ خطأ في الاتصال','er');}
}

/* ── إضافة طالب يدوياً للموجّه ── */
async function loadClsForCoAdd(){
  var cid=document.getElementById('coa-cls').value;if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('coa-stu').innerHTML='<option value="">اختر طالباً</option>'+
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}
async function addCounselorManual(force){
  var clsSel=document.getElementById('coa-cls');
  var stuSel=document.getElementById('coa-stu');
  if(!stuSel.value){ss('coa-st','اختر الفصل والطالب','er');return;}
  var payload={
    student_id:stuSel.value,
    student_name:stuSel.options[stuSel.selectedIndex].text,
    class_name:clsSel.options[clsSel.selectedIndex]?clsSel.options[clsSel.selectedIndex].text:'',
    reason:document.getElementById('coa-reason').value,
    notes:document.getElementById('coa-notes').value,
    force:!!force
  };
  try{
    var r=await fetch('/web/api/counselor-add-manual',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload)});
    var d=await r.json();
    if(d.ok){
      ss('coa-st','✅ تمت إضافة الطالب لقائمة الموجّه','ok');
      document.getElementById('coa-notes').value='';
      // تحديث القائمة الرئيسية
      loadCounselorList();
    } else if(d.duplicate){
      if(confirm(d.msg+'\n\nهل تريد إضافته مرة أخرى؟')){
        addCounselorManual(true);
      }else ss('coa-st','تم الإلغاء','ai');
    } else ss('coa-st','❌ '+(d.msg||'فشل'),'er');
  }catch(e){ss('coa-st','❌ خطأ في الاتصال','er');}
}

/* ── السجل الإرشادي الكامل (modal) ── */
async function viewCounselorHistory(sid,sname){
  showCoModal('السجل الإرشادي: '+sname,'<div class="loading">⏳ جارٍ التحميل...</div>');
  var d=await api('/web/api/counselor-history/'+encodeURIComponent(sid));
  if(!d||!d.ok){setCoModalBody('<div class="ab ae">❌ فشل التحميل</div>');return;}
  var html='<div class="it">'+
    '<button class="itb active" onclick="coModalTab(\'cm-ses\')">📝 الجلسات ('+(d.sessions||[]).length+')</button>'+
    '<button class="itb" onclick="coModalTab(\'cm-alr\')">🔔 التنبيهات ('+(d.alerts||[]).length+')</button>'+
    '<button class="itb" onclick="coModalTab(\'cm-ct\')">📄 العقود ('+(d.contracts||[]).length+')</button>'+
    '</div>';
  // الجلسات
  html+='<div id="cm-ses" class="ip active"><div class="tw"><table>'+
    '<thead><tr><th>التاريخ</th><th>السبب</th><th>الإجراء</th><th>الملاحظات</th></tr></thead><tbody>';
  if((d.sessions||[]).length){
    d.sessions.forEach(function(s){
      html+='<tr><td>'+s.date+'</td><td>'+(s.reason||'—')+'</td><td>'+(s.action_taken||'—')+'</td><td style="font-size:11px">'+(s.notes||'—')+'</td></tr>';
    });
  }else html+='<tr><td colspan="4" style="color:#9CA3AF">لا توجد جلسات</td></tr>';
  html+='</tbody></table></div></div>';
  // التنبيهات
  html+='<div id="cm-alr" class="ip"><div class="tw"><table>'+
    '<thead><tr><th>التاريخ</th><th>النوع</th><th>الطريقة</th><th>الحالة</th></tr></thead><tbody>';
  if((d.alerts||[]).length){
    d.alerts.forEach(function(a){
      html+='<tr><td>'+a.date+'</td><td>'+(a.type||'—')+'</td><td>'+(a.method||'—')+'</td><td>'+(a.status||'—')+'</td></tr>';
    });
  }else html+='<tr><td colspan="4" style="color:#9CA3AF">لا توجد تنبيهات</td></tr>';
  html+='</tbody></table></div></div>';
  // العقود
  html+='<div id="cm-ct" class="ip"><div class="tw"><table>'+
    '<thead><tr><th>التاريخ</th><th>المادة</th><th>من</th><th>إلى</th><th>الملاحظات</th></tr></thead><tbody>';
  if((d.contracts||[]).length){
    d.contracts.forEach(function(c){
      html+='<tr><td>'+c.date+'</td><td>'+(c.subject||'—')+'</td><td>'+(c.period_from||'—')+'</td><td>'+(c.period_to||'—')+'</td><td style="font-size:11px">'+(c.notes||'—')+'</td></tr>';
    });
  }else html+='<tr><td colspan="5" style="color:#9CA3AF">لا توجد عقود</td></tr>';
  html+='</tbody></table></div></div>';
  setCoModalBody(html);
}
function coModalTab(panelId){
  var modal=document.getElementById('co-modal');if(!modal)return;
  modal.querySelectorAll('.ip').forEach(function(p){p.classList.remove('active');});
  modal.querySelectorAll('.itb').forEach(function(b){b.classList.remove('active');});
  var p=document.getElementById(panelId);if(p)p.classList.add('active');
  if(typeof event!=='undefined'&&event.target&&event.target.classList)event.target.classList.add('active');
}

/* ── إضافة تنبيه/استدعاء ── */
function openAlertDialog(sid,sname){
  var t=prompt('نوع التنبيه (اتصال/استدعاء/رسالة):','اتصال هاتفي');
  if(!t)return;
  var st=prompt('الحالة (تم/في الانتظار/لم يرد):','تم');
  if(!st)return;
  fetch('/web/api/counselor-alert',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:sid,student_name:sname,type:t,method:t,status:st})})
    .then(function(r){return r.json();})
    .then(function(d){
      if(d.ok){ss('co-main-st','✅ تم تسجيل التنبيه','ok');loadCounselorList();}
      else ss('co-main-st','❌ '+(d.msg||'فشل'),'er');
    });
}

/* ──────────────────────────────────────────────────────────
   جلسة إرشادية كاملة — مرآة لـ _open_session_dialog المكتبية
   ────────────────────────────────────────────────────────── */
async function openSessionDialog(sid,sname,sclass, sessionType){
  sessionType = sessionType || 'discipline';
  // جلب البنود الافتراضية + معلومات المدير/الوكيل من الـ backend
  var defs=await api('/web/api/counselor-session-defaults');
  if(!defs||!defs.ok){alert('فشل جلب البيانات');return;}
  var goals=defs.goals||[],discs=defs.discussions||[],recs=defs.recommendations||[];

  if (sessionType === 'behavior') {
      goals = [
          "التعرف على المشكلة وأسبابها",
          "توضيح دور الطالب ومسؤولياته في المدرسة",
          "الالتزام بقوانين وأنظمة المدرسة",
          "اخد التعهد على الطالب بعدم تكرار المخالفة"
      ];
      discs = [
          "تمت مناقشة الطالب عن السلوك الذي قام به ( الهروب من المدرسـة وعدم حضور الحصص )",
          "تمت مناقشة الطالب عن أسباب هذا السلوك والدافع له"
      ];
      recs = [
          "توضيح سلبيات هذا السلوك ومخالفته للائحة السلوك وأنظمة المدرسة",
          "متابعة الطالب دراسياً ومتابعة حضوره للحصص",
          "تحويل الطالب (          ) للوكيل (          )"
      ];
  }
  var c1=(defs.counselor1_name||'').trim();
  var c2=(defs.counselor2_name||'').trim();
  var activeC=(defs.active_counselor||'1');
  var counselor=defs.counselor_name||'الموجّه الطلابي';
  var school=defs.school_name||'';
  var hasPrincipal=!!defs.principal_phone, hasDeputy=!!defs.deputy_phone;
  var today=new Date().toISOString().split('T')[0].replace(/-/g,'/');

  // بناء قائمة اختيار الموجّه (تظهر فقط إن وُجد موجّهان مسجّلان)
  var counselorPicker='';
  if(c1 && c2){
    counselorPicker='<div class="fg" style="grid-column:1/-1"><label class="fl">الموجّه الطلابي</label>'+
      '<select id="sd-counselor" onchange="var t=this.options[this.selectedIndex].text;document.getElementById(\'sd-counselor-lbl\').innerText=t;var l2=document.getElementById(\'sd-counselor-lbl2\');if(l2)l2.innerText=t;">'+
        '<option value="1"'+(activeC==='1'?' selected':'')+'>'+c1+'</option>'+
        '<option value="2"'+(activeC==='2'?' selected':'')+'>'+c2+'</option>'+
      '</select></div>';
  } else {
    // موجّه واحد فقط — نخزّنه في حقل مخفي
    counselorPicker='<input type="hidden" id="sd-counselor" value="'+(c2&&!c1?'2':'1')+'">';
  }

  // بناء HTML الفورم — مطابق لتصميم النافذة المكتبية
  var html='';
  // بيانات الطالب
  html+='<div style="background:#f5f3ff;border:1px solid #ddd6fe;border-radius:8px;padding:12px;margin-bottom:12px">'+
    '<div style="font-weight:bold;color:#7c3aed;margin-bottom:8px">📋 بيانات الطالب</div>'+
    '<div class="fg2">'+
      '<div class="fg"><label class="fl">اسم الطالب</label><input type="text" value="'+sname+'" disabled></div>'+
      '<div class="fg"><label class="fl">الفصل</label><input type="text" value="'+sclass+'" disabled></div>'+
      '<div class="fg"><label class="fl">عنوان الجلسة</label><input type="text" id="sd-title" value="'+(sessionType==='behavior' ? 'سلوك' : 'الانضباط المدرسي')+'"></div>'+
      '<div class="fg"><label class="fl">التاريخ</label><input type="text" id="sd-date" value="'+today+'"></div>'+
      counselorPicker+
    '</div>'+
    '<div style="margin-top:8px;font-size:11px;color:#7c3aed"><strong>الموجّه الطلابي:</strong> <span id="sd-counselor-lbl">'+counselor+'</span> &nbsp;|&nbsp; <strong>المدرسة:</strong> '+school+'</div>'+
  '</div>';

  // الأهداف
  html+='<div style="background:#fff;border:1px solid #ddd6fe;border-radius:8px;padding:12px;margin-bottom:10px">'+
    '<div style="font-weight:bold;color:#7c3aed;margin-bottom:8px">🎯 الهدف من الجلسة</div>';
  goals.forEach(function(g,i){
    html+='<label style="display:flex;gap:8px;align-items:flex-start;margin-bottom:6px;cursor:pointer">'+
      '<input type="checkbox" class="sd-goal" value="'+g.replace(/"/g,'&quot;')+'" checked>'+
      '<span style="font-size:13px">'+(i+1)+'. '+g+'</span></label>';
  });
  html+='<div style="margin-top:6px"><input type="text" id="sd-goal-extra" placeholder="هدف إضافي (اختياري)" style="width:100%"></div>'+
  '</div>';

  // المداولات
  html+='<div style="background:#fff;border:1px solid #ddd6fe;border-radius:8px;padding:12px;margin-bottom:10px">'+
    '<div style="font-weight:bold;color:#7c3aed;margin-bottom:8px">🗣️ المداولات</div>';
  discs.forEach(function(d,i){
    html+='<label style="display:flex;gap:8px;align-items:flex-start;margin-bottom:6px;cursor:pointer">'+
      '<input type="checkbox" class="sd-disc" value="'+d.replace(/"/g,'&quot;')+'" checked>'+
      '<span style="font-size:13px">'+(i+1)+'. '+d+'</span></label>';
  });
  html+='<div style="margin-top:6px"><input type="text" id="sd-disc-extra" placeholder="مداولة إضافية (اختياري)" style="width:100%"></div>'+
  '</div>';

  // التوصيات
  html+='<div style="background:#fff;border:1px solid #ddd6fe;border-radius:8px;padding:12px;margin-bottom:10px">'+
    '<div style="font-weight:bold;color:#7c3aed;margin-bottom:8px">✅ التوصيات</div>';
  recs.forEach(function(r,i){
    html+='<label style="display:flex;gap:8px;align-items:flex-start;margin-bottom:6px;cursor:pointer">'+
      '<input type="checkbox" class="sd-rec" value="'+r.replace(/"/g,'&quot;')+'" checked>'+
      '<span style="font-size:12px">'+(i+1)+'. '+r+'</span></label>';
  });
  html+='<div style="margin-top:6px"><input type="text" id="sd-rec-extra" placeholder="توصية إضافية (اختياري)" style="width:100%"></div>'+
  '</div>';

  // ملاحظات
  html+='<div style="background:#fff;border:1px solid #ddd6fe;border-radius:8px;padding:12px;margin-bottom:12px">'+
    '<div style="font-weight:bold;color:#7c3aed;margin-bottom:6px">📝 ملاحظات إضافية</div>'+
    '<textarea id="sd-notes" rows="3" style="width:100%" placeholder="ملاحظات الجلسة..."></textarea>'+
  '</div>';

  // التواقيع
  html+='<div style="background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;padding:10px;margin-bottom:12px;display:flex;justify-content:space-between;font-size:12px">'+
    '<div><strong>قائد المدرسة</strong></div>'+
    '<div style="color:#7c3aed"><strong>الموجّه الطلابي:</strong> <span id="sd-counselor-lbl2">'+counselor+'</span></div>'+
  '</div>';

  // أزرار الإجراءات
  html+='<div id="sd-st" style="margin-bottom:8px"></div>'+
    '<div class="bg-btn" style="flex-wrap:wrap;gap:6px">'+
    '<button class="btn bp1" onclick="submitSession(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'save\')">💾 حفظ</button>'+
    (hasPrincipal?'<button class="btn bp3" onclick="submitSession(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_principal\')">📨 إرسال للمدير</button>':'')+
    (hasDeputy?'<button class="btn bp3" onclick="submitSession(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_deputy\')">📨 إرسال للوكيل</button>':'')+
    ((hasPrincipal&&hasDeputy)?'<button class="btn bp4" onclick="submitSession(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_both\')">📨📨 إرسال للاثنين</button>':'')+
    '<button class="btn bp2" onclick="printSession(\''+sid+'\',\''+sname+'\',\''+sclass+'\')">🖨️ طباعة PDF</button>'+
    '</div>';

  showCoModal('📝 جلسة إرشاد فردي — '+sname+(sessionType==='behavior'?' (سلوك)':' (انضباط)'),html,'#7c3aed','#5b21b6');
}

function _collectSessionData(sid,sname,sclass){
  var goals=[],discs=[],recs=[];
  document.querySelectorAll('.sd-goal:checked').forEach(function(c){goals.push(c.value);});
  document.querySelectorAll('.sd-disc:checked').forEach(function(c){discs.push(c.value);});
  document.querySelectorAll('.sd-rec:checked' ).forEach(function(c){recs.push(c.value);});
  var ge=(document.getElementById('sd-goal-extra').value||'').trim();if(ge)goals.push(ge);
  var de=(document.getElementById('sd-disc-extra').value||'').trim();if(de)discs.push(de);
  var re=(document.getElementById('sd-rec-extra').value ||'').trim();if(re)recs.push(re);
  var cEl=document.getElementById('sd-counselor');
  var cChoice=cEl?cEl.value:'1';
  var cName='';
  if(cEl && cEl.tagName==='SELECT'){
    cName=cEl.options[cEl.selectedIndex].text;
  }
  return {
    student_id:sid,student_name:sname,class_name:sclass,
    title:document.getElementById('sd-title').value,
    date:document.getElementById('sd-date').value,
    goals:goals,discussions:discs,recommendations:recs,
    notes:document.getElementById('sd-notes').value,
    counselor_choice:cChoice,
    counselor_name:cName
  };
}

async function submitSession(sid,sname,sclass,action){
  var payload=_collectSessionData(sid,sname,sclass);
  payload.action=action;
  ss('sd-st','⏳ جارٍ المعالجة...','ai');
  try{
    var r=await fetch('/web/api/counselor-session-full',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload)});
    var d=await r.json();
    if(d.ok){
      var msg='✅ تم الحفظ';
      if(action!=='save') msg+=' وأُرسلت لـ '+d.sent+'/'+d.total;
      ss('sd-st',msg,'ok');
      if(action==='save'){
        setTimeout(function(){document.getElementById('co-modal').remove();},900);
      }
      loadCounselorList();
    } else {
      var errDetail=d.msg||(d.results&&d.results.length?d.results[0].msg:'')||'فشل الإرسال';
      ss('sd-st','❌ '+errDetail,'er');
    }
  }catch(e){ss('sd-st','❌ خطأ في الاتصال: '+(e.message||e),'er');}
}

function printSession(sid,sname,sclass){
  var payload=_collectSessionData(sid,sname,sclass);
  // افتح النافذة فوراً بشكل متزامن لتجاوز حاجب النوافذ المنبثقة
  var w=window.open('','_blank');
  if(w){
    try{
      w.document.write('<!doctype html><html dir="rtl"><head><meta charset="utf-8"><title>جارٍ تحضير PDF...</title></head><body style="font-family:Tahoma,Arial;text-align:center;padding:40px;color:#555">⏳ جارٍ إنشاء ملف PDF...</body></html>');
    }catch(e){}
  }
  fetch('/web/api/counselor-session-pdf',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload)})
    .then(function(r){
      if(!r.ok){
        if(w)try{w.close();}catch(e){}
        return r.text().then(function(t){throw new Error(t||'فشل إنشاء PDF');});
      }
      return r.blob();
    })
    .then(function(blob){
      if(!blob)return;
      var url=URL.createObjectURL(blob);
      if(w && !w.closed){
        // وجّه النافذة المفتوحة مسبقاً إلى ملف PDF
        w.location.href=url;
        setTimeout(function(){try{w.focus();w.print();}catch(e){}},900);
      } else {
        // النوافذ المنبثقة محجوبة — نزّل الملف بدلاً من ذلك
        var a=document.createElement('a');
        a.href=url;
        a.download='جلسة_ارشادية_'+(payload.student_name||'طالب')+'.pdf';
        document.body.appendChild(a);a.click();
        setTimeout(function(){document.body.removeChild(a);URL.revokeObjectURL(url);},1500);
      }
    })
    .catch(function(err){
      if(w)try{w.close();}catch(e){}
      alert('خطأ في إنشاء PDF: '+(err&&err.message?err.message:''));
    });
}

/* ──────────────────────────────────────────────────────────
   نموذج إجراءات الموجّه لتحويلات المعلمين
   ────────────────────────────────────────────────────────── */
async function openCounselorReferralForm(refId){
  var d=await api('/web/api/referral/'+refId);
  if(!d||!d.ok||!d.referral){alert('❌ فشل تحميل بيانات التحويل');return;}
  var ref=d.referral;
  var defs=await api('/web/api/counselor-session-defaults');
  var today=new Date().toISOString().split('T')[0];
  var cName=(defs&&defs.counselor_name)||'الموجّه الطلابي';
  var html='<div style="background:#f3e5f5;padding:12px;border-radius:8px;margin-bottom:12px;font-size:13px">'+
    '<div style="margin-bottom:4px"><strong>الطالب:</strong> '+ref.student_name+'</div>'+
    '<div style="margin-bottom:4px"><strong>الفصل:</strong> '+(ref.class_name||'—')+'</div>'+
    '<div style="margin-bottom:4px"><strong>المخالفة:</strong> '+(ref.violation_type||'')+' — '+(ref.violation||'')+'</div>'+
    '<div><strong>المعلم:</strong> '+(ref.teacher_name||'—')+'</div>'+
    '</div>'+
    '<div class="fg2">'+
      '<div class="fg"><label class="fl">تاريخ المقابلة</label><input type="date" id="crf-date" value="'+(ref.counselor_meeting_date||today)+'" class="fc"></div>'+
      '<div class="fg"><label class="fl">الحصة</label><select id="crf-period" class="fc">'+[1,2,3,4,5,6,7,8].map(function(i){return '<option value="'+i+'"'+(ref.counselor_meeting_period==i?' selected':'')+'>'+i+'</option>'}).join('')+'</select></div>'+
    '</div>'+
    '<div class="fg"><label class="fl">الإجراء 1 (التوجيه والإرشاد)</label><input type="text" id="crf-a1" class="fc" value="'+(ref.counselor_action1||'')+'"></div>'+
    '<div class="fg"><label class="fl">الإجراء 2 (التواصل مع ولي الأمر)</label><input type="text" id="crf-a2" class="fc" value="'+(ref.counselor_action2||'')+'"></div>'+
    '<div class="fg"><label class="fl">الإجراء 3 (الإحالة لجهة أخرى)</label><input type="text" id="crf-a3" class="fc" value="'+(ref.counselor_action3||'')+'"></div>'+
    '<div class="fg"><label class="fl">الإجراء 4 (أخرى)</label><input type="text" id="crf-a4" class="fc" value="'+(ref.counselor_action4||'')+'"></div>'+
    '<div class="fg2">'+
      '<div class="fg"><label class="fl">اسم الموجّه</label><input type="text" id="crf-name" class="fc" value="'+(ref.counselor_name||cName)+'"></div>'+
      '<div class="fg"><label class="fl">تاريخ الإعادة للوكيل</label><input type="date" id="crf-back" class="fc" value="'+(ref.counselor_referred_back_date||'')+'"></div>'+
    '</div>'+
    '<div id="crf-st" style="margin-bottom:8px"></div>'+
    '<div class="bg-btn" style="margin-top:8px">'+
      '<button class="btn bp1" onclick="submitCounselorReferralForm('+refId+',false)">💾 حفظ الإجراءات</button>'+
      '<button class="btn bp3" onclick="submitCounselorReferralForm('+refId+',true)">✅ حفظ وإغلاق التحويل</button>'+
    '</div>';
  showCoModal('📋 إجراءات الموجّه الطلابي', html, '#6a1b9a', '#4a148c');
}

async function submitCounselorReferralForm(refId, closeIt){
  var payload={
    counselor_meeting_date:document.getElementById('crf-date').value.trim(),
    counselor_meeting_period:document.getElementById('crf-period').value.trim(),
    counselor_action1:document.getElementById('crf-a1').value.trim(),
    counselor_action2:document.getElementById('crf-a2').value.trim(),
    counselor_action3:document.getElementById('crf-a3').value.trim(),
    counselor_action4:document.getElementById('crf-a4').value.trim(),
    counselor_name:document.getElementById('crf-name').value.trim(),
    counselor_referred_back_date:document.getElementById('crf-back').value.trim(),
    close_it: closeIt
  };
  if(!payload.counselor_name){ss('crf-st','أدخل اسم الموجّه','er');return;}
  ss('crf-st','⏳ جارٍ الحفظ...','ai');
  try{
    var r=await fetch('/web/api/update-counselor-referral/'+refId,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    var d=await r.json();
    if(d.ok){
      ss('crf-st','✅ تم الحفظ','ok');
      if(closeIt) setTimeout(function(){var m=document.getElementById('co-modal');if(m)m.remove();},800);
      loadCounselorList();
    }else ss('crf-st','❌ '+(d.msg||'فشل'),'er');
  }catch(e){ss('crf-st','❌ خطأ اتصال','er');}
}

/* ──────────────────────────────────────────────────────────
   عقد سلوكي كامل — مرآة لـ _open_behavioral_contract_dialog
   ────────────────────────────────────────────────────────── */
async function openContractDialog(sid,sname,sclass){
  var defs=await api('/web/api/counselor-session-defaults');
  var counselor=(defs&&defs.counselor_name)||'الموجّه الطلابي';
  var c1=(defs&&defs.counselor1_name||'').trim();
  var c2=(defs&&defs.counselor2_name||'').trim();
  var activeC=(defs&&defs.active_counselor)||'1';
  var school=(defs&&defs.school_name)||'';
  var hasPrincipal=defs&&defs.principal_phone, hasDeputy=defs&&defs.deputy_phone;
  var today=new Date().toISOString().split('T')[0];

  var counselorPicker='';
  if(c1 && c2){
    counselorPicker='<div class="fg" style="grid-column:1/-1"><label class="fl">الموجّه الطلابي</label>'+
      '<select id="cd-counselor" onchange="var t=this.options[this.selectedIndex].text;document.getElementById(\'cd-counselor-lbl\').innerText=t;">'+
        '<option value="1"'+(activeC==='1'?' selected':'')+'>'+c1+'</option>'+
        '<option value="2"'+(activeC==='2'?' selected':'')+'>'+c2+'</option>'+
      '</select></div>';
  } else {
    counselorPicker='<input type="hidden" id="cd-counselor" value="'+(c2&&!c1?'2':'1')+'">';
  }

  var html='';
  // بيانات الطالب
  html+='<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:8px;padding:12px;margin-bottom:12px">'+
    '<div style="font-weight:bold;color:#92400e;margin-bottom:8px">📋 بيانات الطالب</div>'+
    '<div class="fg2">'+
      '<div class="fg"><label class="fl">اسم الطالب</label><input type="text" value="'+sname+'" disabled></div>'+
      '<div class="fg"><label class="fl">الفصل</label><input type="text" value="'+sclass+'" disabled></div>'+
      '<div class="fg"><label class="fl">موضوع العقد</label><input type="text" id="cd-subject" value="الانضباط السلوكي"></div>'+
      '<div class="fg"><label class="fl">تاريخ العقد</label><input type="date" id="cd-date" value="'+today+'"></div>'+
      counselorPicker+
    '</div>'+
    '<div style="margin-top:8px;font-size:11px;color:#92400e"><strong>المدرسة:</strong> '+school+' &nbsp;|&nbsp; <strong>الموجّه:</strong> <span id="cd-counselor-lbl">'+counselor+'</span></div>'+
  '</div>';

  // الفترة الزمنية
  html+='<div style="background:#fff;border:1px solid #fcd34d;border-radius:8px;padding:12px;margin-bottom:10px">'+
    '<div style="font-weight:bold;color:#92400e;margin-bottom:8px">📅 الفترة الزمنية للعقد (هجري)</div>'+
    '<div class="fg2">'+
      '<div class="fg"><label class="fl">من</label><input type="text" id="cd-from" placeholder="مثال: 01/09/1446"></div>'+
      '<div class="fg"><label class="fl">إلى</label><input type="text" id="cd-to" placeholder="مثال: 30/09/1446"></div>'+
    '</div>'+
  '</div>';

  // ملاحظات
  html+='<div style="background:#fff;border:1px solid #fcd34d;border-radius:8px;padding:12px;margin-bottom:10px">'+
    '<div style="font-weight:bold;color:#92400e;margin-bottom:6px">📝 ملاحظات إضافية</div>'+
    '<textarea id="cd-notes" rows="3" style="width:100%" placeholder="ملاحظات اختيارية..."></textarea>'+
  '</div>';

  // معاينة بنود العقد (نفس البنود الثابتة في التطبيق المكتبي)
  html+='<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:8px;padding:12px;margin-bottom:12px">'+
    '<div style="font-weight:bold;color:#92400e;margin-bottom:8px">📋 بنود العقد (تُطبع تلقائياً في PDF)</div>'+
    '<div style="font-size:12px;line-height:1.8;color:#451a03">'+
      '<strong>المسؤوليات على الطالب:</strong><br>'+
      '&nbsp;&nbsp;1 - الحضور للمدرسة بانتظام.<br>'+
      '&nbsp;&nbsp;2 - القيام بالواجبات المنزلية المُكلَّف بها.<br>'+
      '&nbsp;&nbsp;3 - عدم الاعتداء على أي طالب بالمدرسة.<br>'+
      '&nbsp;&nbsp;4 - عدم القيام بأي مخالفات داخل المدرسة.<br><br>'+
      '<strong>المزايا والتدعيمات:</strong><br>'+
      '&nbsp;&nbsp;1 - سوف يضاف له درجات في السلوك.<br>'+
      '&nbsp;&nbsp;2 - سوف يذكر اسمه في الإذاعة المدرسية كطالب متميز.<br>'+
      '&nbsp;&nbsp;3 - سوف يسلم شهادة تميز سلوكي.<br>'+
      '&nbsp;&nbsp;4 - يُكرَّم في نهاية العام الدراسي.<br>'+
      '&nbsp;&nbsp;5 - يتم مساعدته في المواد الدراسية من قبل المعلمين.<br><br>'+
      '<strong>مكافآت إضافية:</strong> عند الاستمرار في هذا التميز السلوكي حتى نهاية العام.<br>'+
      '<strong>عقوبات:</strong> في حالة عدم الالتزام تُلغى المزايا ويُتخذ الإجراء المناسب.'+
    '</div>'+
  '</div>';

  // الأزرار
  html+='<div id="cd-st" style="margin-bottom:8px"></div>'+
    '<div class="bg-btn" style="flex-wrap:wrap;gap:6px">'+
    '<button class="btn bp1" onclick="submitContract(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'save\')">💾 حفظ</button>'+
    (hasPrincipal?'<button class="btn bp3" onclick="submitContract(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_principal\')">📨 إرسال للمدير</button>':'')+
    (hasDeputy?'<button class="btn bp3" onclick="submitContract(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_deputy\')">📨 إرسال للوكيل</button>':'')+
    ((hasPrincipal&&hasDeputy)?'<button class="btn bp4" onclick="submitContract(\''+sid+'\',\''+sname+'\',\''+sclass+'\',\'send_both\')">📨📨 إرسال للاثنين</button>':'')+
    '<button class="btn bp2" onclick="printContract(\''+sid+'\',\''+sname+'\',\''+sclass+'\')">🖨️ طباعة PDF</button>'+
    '</div>';

  showCoModal('📋 عقد سلوكي — '+sname,html,'#d97706','#92400e');
}

function _collectContractData(sid,sname,sclass){
  var cEl=document.getElementById('cd-counselor');
  var cChoice=cEl?cEl.value:'1';
  var cName='';
  if(cEl && cEl.tagName==='SELECT'){
    cName=cEl.options[cEl.selectedIndex].text;
  }
  return {
    student_id:sid,student_name:sname,class_name:sclass,
    subject:document.getElementById('cd-subject').value,
    date:document.getElementById('cd-date').value,
    period_from:document.getElementById('cd-from').value,
    period_to:document.getElementById('cd-to').value,
    notes:document.getElementById('cd-notes').value,
    counselor_choice:cChoice,
    counselor_name:cName
  };
}

async function submitContract(sid,sname,sclass,action){
  var payload=_collectContractData(sid,sname,sclass);
  payload.action=action;
  ss('cd-st','⏳ جارٍ المعالجة...','ai');
  try{
    var r=await fetch('/web/api/counselor-contract-full',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(payload)});
    var d=await r.json();
    if(d.ok){
      var msg='✅ تم الحفظ';
      if(action!=='save') msg+=' وأُرسل لـ '+d.sent+'/'+d.total;
      ss('cd-st',msg,'ok');
      if(action==='save'){
        setTimeout(function(){document.getElementById('co-modal').remove();},900);
      }
    } else {
      ss('cd-st','❌ '+(d.msg||'فشل'),'er');
    }
  }catch(e){ss('cd-st','❌ خطأ في الاتصال','er');}
}

function printContract(sid,sname,sclass){
  var payload=_collectContractData(sid,sname,sclass);
  var w=window.open('','_blank');
  if(w){
    try{
      w.document.write('<!doctype html><html dir="rtl"><head><meta charset="utf-8"><title>جارٍ تحضير PDF...</title></head><body style="font-family:Tahoma,Arial;text-align:center;padding:40px;color:#555">⏳ جارٍ إنشاء ملف PDF...</body></html>');
    }catch(e){}
  }
  fetch('/web/api/counselor-contract-pdf',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload)})
    .then(function(r){
      if(!r.ok){
        if(w)try{w.close();}catch(e){}
        return r.text().then(function(t){throw new Error(t||'فشل إنشاء PDF');});
      }
      return r.blob();
    })
    .then(function(blob){
      if(!blob)return;
      var url=URL.createObjectURL(blob);
      if(w && !w.closed){
        w.location.href=url;
        setTimeout(function(){try{w.focus();w.print();}catch(e){}},900);
      } else {
        var a=document.createElement('a');
        a.href=url;
        a.download='عقد_سلوكي_'+(payload.student_name||'طالب')+'.pdf';
        document.body.appendChild(a);a.click();
        setTimeout(function(){document.body.removeChild(a);URL.revokeObjectURL(url);},1500);
      }
    })
    .catch(function(err){
      if(w)try{w.close();}catch(e){}
      alert('خطأ في إنشاء PDF: '+(err&&err.message?err.message:''));
    });
}

/* ── Modal بسيط متعدّد الاستخدام ── */
function showCoModal(title,bodyHtml,hdrColor,hdrColorDark){
  var existing=document.getElementById('co-modal');
  if(existing)existing.remove();
  hdrColor=hdrColor||'#7c3aed';
  hdrColorDark=hdrColorDark||'#5b21b6';
  var modal=document.createElement('div');
  modal.id='co-modal';
  modal.style.cssText='position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:9999;display:flex;align-items:center;justify-content:center;padding:20px';
  modal.innerHTML='<div style="background:#fff;border-radius:12px;max-width:900px;width:100%;max-height:92vh;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.3)">'+
    '<div style="background:linear-gradient(135deg,'+hdrColor+','+hdrColorDark+');color:#fff;padding:14px 20px;display:flex;justify-content:space-between;align-items:center">'+
      '<strong>'+title+'</strong>'+
      '<button onclick="document.getElementById(\'co-modal\').remove()" style="background:rgba(255,255,255,.2);color:#fff;border:none;border-radius:50%;width:32px;height:32px;cursor:pointer;font-size:18px;font-weight:bold">×</button>'+
    '</div>'+
    '<div id="co-modal-body" style="padding:20px;overflow-y:auto;flex:1">'+bodyHtml+'</div>'+
    '</div>';
  document.body.appendChild(modal);
  modal.addEventListener('click',function(e){if(e.target===modal)modal.remove();});
}
function setCoModalBody(html){
  var body=document.getElementById('co-modal-body');
  if(body)body.innerHTML=html;
}

/* ══ دفتر المتابعة (أدوات المعلم) ══════════════════════════ */
var _ttData=null, _ttSaveTimer=null, _ttPending=0;

function ttEsc(s){var d=document.createElement('div');d.textContent=(s==null?'':s);return d.innerHTML;}
function ttNum(v){return (v==null)?'':(Math.round(v*100)/100);}

/* api() تُرجع null للانقطاع وللجلسة المنتهية معاً، فكانت كل الأخطاء تظهر
   «تعذّر الحفظ» — وهي رسالة تُوهم بعطبٍ في البيانات بينما الخادم متوقف.
   يُرجع true إذا كان الرد سليماً. */
function ttOk(r, what){
  if(r===null||r===undefined){
    alert('تعذّر الاتصال بالخادم.\n\nتأكد أن برنامج DarbStu يعمل، ثم أعد المحاولة.\n'+
          'إن كنت قد تركت الصفحة مفتوحةً طويلاً فأعد تحميلها.');
    return false;
  }
  if(!r.ok){ alert(r.msg||('تعذّر '+(what||'التنفيذ'))); return false; }
  return true;
}

var _ttClasses=[], _ttSetup=null;

async function ttInit(){
  var st=await api('/web/api/tt/setup');
  if(st&&st.ok){ _ttSetup=st; ttFillPeriods(st.periods||2); }
  var d=await api('/web/api/tt/subjects'); if(!d||!d.ok) return;
  var sel=document.getElementById('tt-subj'); if(!sel) return;
  var prev=sel.value;
  var h='<option value="">— اختر —</option>';
  (d.subjects||[]).forEach(function(s){
    h+='<option value="'+s.id+'">'+ttEsc(s.subject)+' — '+ttEsc(s.class_name)+'</option>';
  });
  sel.innerHTML=h;
  _ttClasses=d.classes||[];
  // المعلّم الجديد يُستقبل بالمعالج لا بشبكة فارغة
  if(!(d.subjects||[]).length){ ttSetupWizard(); return; }
  sel.value = (prev && sel.querySelector('option[value="'+prev+'"]')) ? prev
            : String(d.subjects[0].id);
  ttLoad();
}

function ttFillPeriods(n){
  var ord=['','الأولى','الثانية','الثالثة','الرابعة','الخامسة','السادسة'];
  var sel=document.getElementById('tt-period'); if(!sel) return;
  var prev=sel.value, h='';
  for(var i=1;i<=(n||2);i++) h+='<option value="'+i+'">الفترة '+ord[i]+'</option>';
  sel.innerHTML=h;
  if(prev && prev<=(n||2)) sel.value=prev;
}

/* ── معالج تجهيز الدفتر ── */
function ttSetupWizard(){
  api('/web/api/tt/setup').then(function(d){
    if(!d||!d.ok){alert('تعذّر تحميل بيانات التجهيز');return;}
    _ttSetup=d;
    var done={}; (d.existing||[]).forEach(function(e){done[e.class_id+'|'+e.subject]=1;});
    var h='<div class="tt-step">مرحلة المدرسة <b>'+ttEsc(d.stage)+'</b> — '+
          'الصفوف المعروضة هي صفوف هذه المرحلة وحدها.</div>';

    h+='<div class="st" style="margin-bottom:6px">١) الفصول التي تُدرّسها</div>';
    (d.levels||[]).forEach(function(l){
      h+='<div class="tt-lvl"><b>'+ttEsc(l.name)+'</b>';
      l.classes.forEach(function(c){
        h+='<label class="tt-chk"><input type="checkbox" class="tt-cls" value="'+ttEsc(c.id)+'" '+
           'onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+
           ttEsc(c.name)+' <span style="color:#94A3B8">('+c.count+')</span></label>';
      });
      h+='</div>';
    });
    if(!(d.levels||[]).length)
      h+='<div class="ab aw">لا توجد فصول في النظام بعد — استورد الطلاب أولاً.</div>';

    h+='<div class="st" style="margin:14px 0 6px">٢) المواد التي تُدرّسها</div><div>';
    (d.suggested||[]).forEach(function(s){
      h+='<label class="tt-chk"><input type="checkbox" class="tt-sub" value="'+ttEsc(s)+'" '+
         'onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+ttEsc(s)+'</label>';
    });
    h+='</div><div class="fg" style="margin-top:8px"><label class="fl">مواد أخرى (افصل بفاصلة)</label>'+
       '<input type="text" id="tt-extra" placeholder="مثال: علم البيئة، الأنشطة"></div>';

    h+='<div class="st" style="margin:14px 0 6px">٣) عدد الفترات في الفصل الدراسي</div>'+
       '<select id="tt-nper" style="width:100%">';
    for(var i=1;i<=6;i++) h+='<option value="'+i+'"'+(i===(d.periods||2)?' selected':'')+'>'+i+'</option>';
    h+='</select>';

    if(Object.keys(done).length)
      h+='<div class="tt-step" style="margin-top:10px">لديك '+Object.keys(done).length+
         ' دفتراً مُنشأً — ما تختاره هنا يُضاف إليها ولا يحذف شيئاً.</div>';

    h+='<button class="btn bp1" style="width:100%;margin-top:14px" onclick="ttApplySetup()">'+
       'إنشاء الدفاتر</button>';
    showCoModal('تجهيز دفتر المتابعة',h,'#1565C0','#0D47A1');
  });
}

async function ttApplySetup(){
  var cls=[].slice.call(document.querySelectorAll('.tt-cls:checked')).map(function(x){return x.value;});
  var subs=[].slice.call(document.querySelectorAll('.tt-sub:checked')).map(function(x){return x.value;});
  var extra=(document.getElementById('tt-extra').value||'').split(/[,،]/);
  extra.forEach(function(s){ s=s.trim(); if(s) subs.push(s); });
  if(!cls.length){alert('اختر فصلاً واحداً على الأقل');return;}
  if(!subs.length){alert('اختر مادةً واحدة على الأقل');return;}
  var per=parseInt(document.getElementById('tt-nper').value)||2;
  var r=await api('/web/api/tt/setup/apply',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({classes:cls,subjects:subs,periods:per})});
  if(!ttOk(r,'التجهيز')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  alert('تم إنشاء '+r.created+' دفتراً'+(r.skipped?' (و'+r.skipped+' كان موجوداً)':''));
  ttFillPeriods(per);
  await ttInit();
}

async function ttLoad(){
  var sid=document.getElementById('tt-subj').value;
  var per=document.getElementById('tt-period').value||1;
  var box=document.getElementById('tt-body');
  if(!sid){box.innerHTML='<div class="tt-empty">اختر مادة، أو أسند مادةً جديدة للبدء.</div>';_ttData=null;return;}
  box.innerHTML='<div class="loading">⏳</div>';
  var d=await api('/web/api/tt/gradebook?subject_id='+sid+'&period='+per);
  if(!d||!d.ok){box.innerHTML='<div class="tt-empty">'+ttEsc((d&&d.msg)||'تعذّر تحميل الدفتر')+'</div>';return;}
  _ttData=d;
  if(_ttView==='grid') ttRender(); else ttLoadAnalysis();
}

/* ── تبديل العرض: الشبكة / الطلاب / التحليل ── */
var _ttView='grid', _ttAn=null, _ttQ='';

function ttSetView(v){
  _ttView=v;
  document.querySelectorAll('.tt-vb').forEach(function(b){
    b.classList.toggle('active', b.getAttribute('data-v')===v);
  });
  if(v==='grid'){ ttRender(); return; }
  if(!_ttData){ document.getElementById('tt-body').innerHTML=
    '<div class="tt-empty">اختر مادةً أولاً.</div>'; return; }
  ttLoadAnalysis();
}

async function ttLoadAnalysis(){
  var box=document.getElementById('tt-body');
  box.innerHTML='<div class="loading">⏳</div>';
  var d=await api('/web/api/tt/analyze?subject_id='+_ttData.subject.id+
                  '&period='+_ttData.period);
  if(!d||!d.ok){ box.innerHTML='<div class="tt-empty">'+
    ttEsc((d&&d.msg)||'تعذّر التحليل')+'</div>'; return; }
  _ttAn=d;
  if(_ttView==='students') ttRenderStudents(); else ttRenderAnalysis();
}

function ttSearch(v){ _ttQ=(v||'').trim();
  if(_ttView==='students') ttRenderStudents(); else ttRenderAnalysis(); }

function ttMatch(s){ return !_ttQ || s.name.indexOf(_ttQ)>=0 || String(s.id).indexOf(_ttQ)>=0; }

function ttSearchBox(){
  return '<div class="fg" style="margin-bottom:12px"><input type="text" id="tt-q" '+
    'placeholder="ابحث باسم الطالب أو رقمه…" value="'+ttEsc(_ttQ)+'" '+
    'oninput="ttSearch(this.value)"></div>';
}

function ttTierChip(s){
  return '<span class="tt-tier" style="background:'+s.tier_bg+';color:'+s.tier_color+'">'+
         ttEsc(s.tier)+'</span>';
}

/* الطلاب: قائمة المادة بأرقامها — بديل التمرير الأفقي في الشبكة */
function ttRenderStudents(){
  var d=_ttAn; if(!d) return;
  var rows=(d.students||[]).filter(ttMatch);
  var h=ttSearchBox()+
    '<div class="tt-step">'+rows.length+' من '+d.students.length+' طالباً · '+
    'اضغط الطالب لتحليله ومعالجته.</div>'+
    '<div class="tw"><table><thead><tr><th>#</th><th>الطالب</th><th>الدرجة</th>'+
    '<th>التصنيف</th><th>الحضور</th><th>السلوك</th><th>ما رُصد له</th></tr></thead><tbody>';
  rows.forEach(function(s){
    h+='<tr style="cursor:pointer" onclick="ttStudentCard(\''+s.id+'\')">'+
       '<td>'+(s.rank||'—')+'</td>'+
       '<td style="text-align:right">'+ttEsc(s.name)+'</td>'+
       '<td><b>'+(s.total==null?'—':s.total)+'</b></td>'+
       '<td>'+ttTierChip(s)+'</td>'+
       '<td'+(s.attendance!=null&&s.attendance<75?' class="tt-low"':'')+'>'+
       (s.attendance==null?'—':s.attendance+'٪')+'</td>'+
       '<td'+(s.behavior?' class="tt-low"':'')+'>'+(s.behavior||0)+'</td>'+
       '<td><div class="tt-bar2" title="'+s.graded+' من '+s.cells+'"><i style="width:'+
       s.coverage+'%;background:'+(s.coverage<50?'#F59E0B':'#10B981')+'"></i></div></td></tr>';
  });
  h+='</tbody></table></div>';
  document.getElementById('tt-body').innerHTML=h;
}

/* التحليل: توزيع الفصل على المستويات ثم من يحتاج معالجة أولاً */
function ttRenderAnalysis(){
  var d=_ttAn; if(!d) return;
  var h='<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px">'+
    '<div class="sc" style="flex:1;min-width:110px"><div class="v">'+
    (d.class_avg==null?'—':d.class_avg)+'</div><div class="l">متوسط الفصل</div></div>'+
    '<div class="sc" style="flex:1;min-width:110px"><div class="v" style="color:#B91C1C">'+
    d.needs_help+'</div><div class="l">يحتاجون معالجة</div></div>'+
    '<div class="sc" style="flex:1;min-width:110px"><div class="v">'+
    d.students.length+'</div><div class="l">إجمالي الطلاب</div></div></div>';

  h+='<div class="st" style="margin-bottom:8px">توزيع المستويات</div>'+
     '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:16px">';
  (d.tiers||[]).forEach(function(t){
    var n=d.summary[t]||0; if(!n) return;
    var one=(d.students.filter(function(s){return s.tier===t;})[0])||{};
    h+='<div style="flex:1;min-width:92px;text-align:center;padding:9px;border-radius:9px;'+
       'background:'+(one.tier_bg||'#F1F5F9')+';color:'+(one.tier_color||'#334155')+'">'+
       '<div style="font-size:21px;font-weight:900">'+n+'</div>'+
       '<div style="font-size:11px;font-weight:700">'+ttEsc(t)+'</div></div>';
  });
  h+='</div>';

  var rows=(d.students||[]).filter(ttMatch)
            .filter(function(s){return s.flags.length||s.tier_rank>=3;})
            .sort(function(a,b){return (b.tier_rank-a.tier_rank)||
                                       ((a.total==null?0:a.total)-(b.total==null?0:b.total));});
  h+=ttSearchBox()+'<div class="st" style="margin-bottom:8px">من يحتاج وقفة ('+rows.length+')</div>';
  if(!rows.length)
    h+='<div class="ab ai">لا توجد حالات تستدعي معالجة في هذه الفترة.</div>';
  rows.forEach(function(s){
    h+='<div class="tt-scard" onclick="ttStudentCard(\''+s.id+'\')">'+
       '<div style="flex:1;min-width:150px"><b>'+ttEsc(s.name)+'</b> '+ttTierChip(s)+
       '<div style="font-size:12px;color:#64748B;margin-top:3px">'+
       ttEsc(s.flags[0]||'')+(s.flags.length>1?(' · و'+(s.flags.length-1)+' غيرها'):'')+'</div></div>'+
       '<div style="font-size:19px;font-weight:900;color:'+s.tier_color+'">'+
       (s.total==null?'—':s.total)+'</div></div>';
  });
  document.getElementById('tt-body').innerHTML=h;
}

/* بطاقة الطالب: ما رُصد، وما لوحظ، وما يُقترح عمله */
function ttStudentCard(sid){
  var s=(_ttAn.students||[]).filter(function(x){return x.id===sid;})[0];
  if(!s) return;
  var h='<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px">'+
    '<div class="sc" style="flex:1;min-width:100px"><div class="v" style="color:'+s.tier_color+'">'+
    (s.total==null?'—':s.total)+'</div><div class="l">من ١٠٠</div></div>'+
    '<div class="sc" style="flex:1;min-width:100px"><div class="v">'+(s.rank||'—')+
    '</div><div class="l">ترتيبه</div></div>'+
    '<div class="sc" style="flex:1;min-width:100px"><div class="v">'+
    (s.attendance==null?'—':s.attendance+'٪')+'</div><div class="l">الحضور</div></div>'+
    '<div class="sc" style="flex:1;min-width:100px"><div class="v">'+(s.behavior||0)+
    '</div><div class="l">مخالفات</div></div></div>'+
    '<div style="text-align:center;margin-bottom:14px">'+ttTierChip(s)+
    (s.trend?(' <span class="tt-tier" style="background:#F1F5F9;color:#334155">'+
    ttEsc(s.trend)+'</span>'):'')+
    ' <span class="tt-tier" style="background:#F1F5F9;color:#334155">رُصد له '+
    s.graded+' من '+s.cells+'</span></div>';

  h+='<div class="st" style="margin-bottom:8px">ما لوحظ</div>';
  h+= s.flags.length ? s.flags.map(function(f){
        return '<span class="tt-flag">'+ttEsc(f)+'</span>'; }).join('')
      : '<div class="ab ai">لا ملاحظات — المستوى مستقر.</div>';

  h+='<div class="st" style="margin:14px 0 8px">المعالجة المقترحة</div>';
  /* المعالجة التي يقابلها إجراء في النظام يُلحَق بها زرّه.
     التعرّف بـaction_kinds اللاتينية لا بنصّ المعالجة: وسيط التأنيث
     يُعيد كتابة النصّ في مدارس البنات فتنكسر أي مطابقة عربية. */
  var _kinds = s.action_kinds || [];
  h+= s.actions.length ? s.actions.map(function(a,i){
        var btn='';
        if(_kinds[i]==='counselor')
          btn='<button class="btn bsm bp1" style="margin-right:8px;vertical-align:middle"'+
              ' onclick="ttQuickRefer(\''+String(s.id).replace(/'/g,"\\'")+'\')">'+
              '↗ تحويل الآن</button>';
        return '<span class="tt-act">'+ttEsc(a)+'</span>'+btn; }).join('')
      : '<div class="ab ai">لا إجراء مطلوب.</div>';

  h+='<div id="tt-refer-st" style="margin-top:10px;font-size:13px"></div>';
  h+='<div style="display:grid;gap:8px;margin-top:16px">'+
     '<button class="btn bp2" onclick="showTab(\'student_analysis\');'+
     'document.getElementById(\'co-modal\').remove()">فتح صفحة الطالب الكاملة</button></div>';
  showCoModal('تحليل ومعالجة — '+ttEsc(s.name),h,'#7C3AED','#5B21B6');
}

/* تحويلٌ سريع للموجّه الطلابي من بطاقة المعالجة — بدل أن ينتقل المعلّم
   لنموذج التحويل ويُعيد إدخال ما يعرفه النظام أصلاً. سببُ التحويل
   وأسبابه تُملأ من تحليل الطالب نفسه. */
async function ttQuickRefer(sid){
  var s=(_ttAn.students||[]).filter(function(x){return x.id===sid;})[0];
  if(!s){ alert('الطالب غير موجود'); return; }
  var subj=(_ttData&&_ttData.subject)||{};
  var cls = subj.class_name || subj.class_id || '';
  if(!confirm('تحويل «'+s.name+'» للموجّه الطلابي؟\n\n'+
              'الفصل: '+cls+'\nالسبب: ضعف الحضور ('+
              (s.attendance==null?'—':s.attendance+'٪')+')\n\n'+
              'يصل التحويل للموجّه ويُشعَر الوكيل.')) return;
  var st=document.getElementById('tt-refer-st');
  if(st) st.innerHTML='<span class="ab ai">⏳ جارٍ التحويل...</span>';
  try{
    var r=await fetch('/web/api/create-referral',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        student_id:s.id, student_name:s.name,
        class_id:subj.class_id||'', class_name:cls,
        subject:subj.subject||'',
        violation_type:'تربوية',
        violation:'ضعف الحضور — نسبة الحضور '+(s.attendance==null?'—':s.attendance+'٪'),
        problem_causes:(s.flags||[]).join(' · '),
        teacher_action1:(s.actions||[])[0]||'',
        teacher_action2:(s.actions||[])[1]||''})});
    var d=await r.json();
    if(st) st.innerHTML = d.ok
      ? '<span class="ab ao">✅ حُوِّل للموجّه الطلابي.</span>'
      : '<span class="ab ae">❌ '+((d&&d.msg)||'تعذّر التحويل')+'</span>';
  }catch(e){
    if(st) st.innerHTML='<span class="ab ae">❌ خطأ في الاتصال</span>';
  }
}

function ttRender(){
  if(_ttView!=='grid') return;
  var d=_ttData; if(!d) return;
  var comps=d.components||[], studs=d.students||[];
  if(!comps.length){
    document.getElementById('tt-body').innerHTML=
      '<div class="tt-empty">لا توجد مكوّنات في هذه الفترة.<br><br>'+
      '<button class="btn bp1" onclick="ttDistribution()">فتح توزيع الدرجات</button></div>';
    return;
  }
  var h='<div class="tt-wrap"><table class="tt"><thead><tr>';
  h+='<th class="tt-nm" rowspan="2">الطالب</th>';
  comps.forEach(function(c){
    var n=(c.assessments||[]).length+1;
    h+='<th colspan="'+n+'" class="tt-hd" onclick="ttCompMenu('+c.id+')" title="اضغط لخيارات المكوّن">'+
       ttEsc(c.name)+' <span style="opacity:.75;font-weight:400">('+ttNum(c.max_score)+')</span></th>';
  });
  var sub='<br><span style="font-weight:400;font-size:11px">';
  h+= (d.att_max>0)
      ? '<th rowspan="2">الحضور'+sub+'من '+ttNum(d.att_max)+
        (d.att_mode==='manual'?' · يدوي':' · آلي')+'</span></th>'
      : '<th rowspan="2">الحضور'+sub+'نسبة</span></th>';
  if(d.beh_max>0) h+='<th rowspan="2">السلوك'+sub+'من '+ttNum(d.beh_max)+'</span></th>';
  h+='<th rowspan="2">الدرجة'+sub+'من ١٠٠</span></th></tr><tr>';
  comps.forEach(function(c){
    (c.assessments||[]).forEach(function(a,i){
      h+='<th class="tt-hd" onclick="ttAsmtMenu('+a.id+','+c.id+')" title="'+ttEsc(a.title)+'">'+(i+1)+'</th>';
    });
    h+='<th><button class="tt-plus" onclick="ttAddAssessment('+c.id+')" title="إضافة تقييم">+</button></th>';
  });
  h+='</tr></thead><tbody>';

  studs.forEach(function(s){
    h+='<tr><td class="tt-nm" onclick="ttStudent(\''+s.id+'\')" title="فتح ملف الطالب">'+ttEsc(s.name)+'</td>';
    comps.forEach(function(c){
      (c.assessments||[]).forEach(function(a){
        h+='<td>'+ttDot(s.id,a,c)+'</td>';
      });
      var sc=s.components[String(c.id)];
      h+='<td class="tt-sc">'+(sc==null?'—':ttNum(sc))+'</td>';
    });
    var att=s.attendance;
    if(d.att_max>0){
      var ttl=(d.att_mode==='manual')?'اضغط لرصد درجة الحضور'
              :('محسوبة من سجل المدرسة — نسبة الحضور '+(att==null?'—':att+'٪'));
      h+='<td class="tt-att'+(d.att_mode==='manual'?'':' ')+'" title="'+ttl+'"'+
         (d.att_mode==='manual'?(' onclick="ttAttCell(\''+s.id+'\')"'):'')+'>'+
         (s.att_score==null?'<span class="tt-d tt-na">+</span>':ttNum(s.att_score))+'</td>';
    }else{
      h+='<td'+(att!=null&&att<75?' class="tt-low"':'')+'>'+(att==null?'—':att+'٪')+'</td>';
    }
    if(d.beh_max>0){
      h+='<td class="tt-beh" onclick="ttBehavior(\''+s.id+'\')" title="اضغط لتسجيل مخالفة">'+
         ttNum(s.beh_score)+(s.behavior? ' <span style="background:#EF4444;color:#fff;'+
         'border-radius:999px;padding:0 6px;font-size:10px">'+s.behavior+'</span>':'')+'</td>';
    }
    h+='<td class="tt-tot'+(s.total!=null&&s.total<60?' tt-low':'')+'">'+(s.total==null?'—':s.total)+'</td></tr>';
  });
  h+='</tbody></table></div>';
  h+='<div style="margin-top:8px;font-size:12px;color:#64748B">'+
     'الخلية الرمادية = لم تُرصد بعد (لا تُحتسب). اضغط اسم الطالب لملفه، ورأس العمود لخياراته.</div>';
  document.getElementById('tt-body').innerHTML=h;
}

function ttDot(sid,a,c){
  var v=_ttData.students.filter(function(x){return x.id===sid;})[0].marks[String(a.id)];
  var cls='tt-na', txt='+';
  if(v!=null){
    if(c.grade_mode==='bool'){ if(v>=1){cls='tt-ok';txt='✓';} else {cls='tt-no';txt='✗';} }
    else { cls='tt-nu'; txt=ttNum(v); }
  }
  return '<span class="tt-d '+cls+'" onclick="ttCell(\''+sid+'\','+a.id+','+c.id+')">'+txt+'</span>';
}

/* النقر يدوّر: لم يُرصد ← صحيح ← خطأ ← لم يُرصد. وفي وضع الدرجات يُسأل رقم. */
function ttCell(sid,aid,cid){
  var c=_ttData.components.filter(function(x){return x.id===cid;})[0];
  var stu=_ttData.students.filter(function(x){return x.id===sid;})[0];
  var cur=stu.marks[String(aid)];
  var nv;
  if(c.grade_mode==='bool'){
    if(cur==null) nv=1; else if(cur>=1) nv=0; else nv=null;
  }else{
    var a=(c.assessments||[]).filter(function(x){return x.id===aid;})[0];
    var raw=prompt('الدرجة من '+ttNum(a.max_score)+' (اتركه فارغاً لمسح الرصد):',cur==null?'':cur);
    if(raw===null) return;
    raw=raw.trim();
    if(raw===''){ nv=null; }
    else { nv=parseFloat(raw);
           if(isNaN(nv)){alert('أدخل رقماً صحيحاً');return;}
           if(nv>a.max_score){alert('الدرجة تتجاوز درجة التقييم ('+ttNum(a.max_score)+')');return;} }
  }
  if(nv==null) delete stu.marks[String(aid)]; else stu.marks[String(aid)]=nv;
  ttRender();
  ttQueueSave(aid,sid,nv);
}

/* الرصد يُرسل فوراً، وإعادةُ الحساب تؤجَّل نصف ثانية بعد آخر نقرة:
   المعلّم يرصد ثلاثين طالباً متتابعين، فلا يُعاد جلب الدفتر ثلاثين مرة.
   الحساب يبقى في الخادم وحده حتى لا تختلف نسختان من المعادلة. */
function ttQueueSave(aid,sid,val){
  _ttPending++;
  api('/web/api/tt/mark',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({asmt_id:aid,student_id:sid,value:val})}).then(function(r){
    _ttPending--;
    if(r&&!r.ok&&r.msg) alert(r.msg);
  });
  clearTimeout(_ttSaveTimer);
  _ttSaveTimer=setTimeout(function(){ if(_ttPending===0) ttLoad(); else ttQueueSave2(); },600);
}
function ttQueueSave2(){ clearTimeout(_ttSaveTimer); _ttSaveTimer=setTimeout(function(){
  if(_ttPending===0) ttLoad(); else ttQueueSave2(); },300); }

async function ttAddAssessment(cid){
  var c=_ttData.components.filter(function(x){return x.id===cid;})[0];
  var body={comp_id:cid};
  if(c.grade_mode==='score'){
    var b=await api('/web/api/tt/component/budget?comp_id='+cid);
    if(!b||!b.ok) return;
    if(b.remaining<=0){ alert('اكتملت الدرجات\n\nلا توجد درجات متبقية في مكوّن «'+c.name+'».'); return; }
    var raw=prompt('درجة التقييم الجديد — المتبقي للمكوّن '+ttNum(b.remaining)+':',ttNum(b.remaining));
    if(raw===null) return;
    var v=parseFloat(raw);
    if(isNaN(v)||v<=0){alert('أدخل درجةً صحيحة');return;}
    body.max_score=v;
  }
  var t=prompt('اسم التقييم (اتركه فارغاً للترقيم التلقائي):','');
  if(t===null) return;
  if(t.trim()) body.title=t.trim();
  var r=await api('/web/api/tt/assessment/add',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!ttOk(r,'الإضافة')) return;
  ttLoad();
}

function ttCompMenu(cid){
  var c=_ttData.components.filter(function(x){return x.id===cid;})[0];
  var mode=c.grade_mode==='bool'?'صح / خطأ':'درجات';
  var cat=c.category==='exam'?'تقويمات شفهية وتحريرية':'المهام الأدائية والمشاركة';
  showCoModal('مكوّن: '+ttEsc(c.name),
    '<div style="display:grid;gap:8px;font-size:14px">'+
    '<div>الدرجة: <b>'+ttNum(c.max_score)+'</b> · التصحيح: <b>'+mode+'</b></div>'+
    '<div>التصنيف: <b>'+cat+'</b> · التقييمات: <b>'+(c.assessments||[]).length+'</b></div>'+
    '<hr style="border:none;border-top:1px solid #E2E8F0;margin:6px 0">'+
    '<button class="btn bp1" onclick="ttAddAssessment('+cid+');document.getElementById(\'co-modal\').remove()">+ إضافة تقييم</button>'+
    '<button class="btn bp2" onclick="ttDistribution();document.getElementById(\'co-modal\').remove()">تعديل توزيع الدرجات</button>'+
    '<button class="btn" style="background:#FEE2E2;color:#991B1B" onclick="ttDeleteComp('+cid+')">حذف المكوّن وكل تقييماته</button>'+
    '</div>','#1565C0','#0D47A1');
}

function ttAsmtMenu(aid,cid){
  var c=_ttData.components.filter(function(x){return x.id===cid;})[0];
  var a=(c.assessments||[]).filter(function(x){return x.id===aid;})[0];
  var extra=c.grade_mode==='score'?(' · من '+ttNum(a.max_score)):'';
  var canUndo=((_ttData.undoable||[]).indexOf(aid)>=0);
  showCoModal(ttEsc(a.title)+extra,
    '<div style="display:grid;gap:8px">'+
    '<button class="btn bp1" onclick="ttAwardFull('+aid+')">منح الجميع الدرجة الكاملة</button>'+
    (canUndo?('<button class="btn" style="background:#FEF3C7;color:#92400E" '+
      'onclick="ttUndoAward('+aid+')"><i class="fas fa-rotate-left"></i> '+
      'التراجع عن منح الجميع — إعادة ما كان قبله</button>'):'')+
    '<button class="btn bp2" onclick="ttWheel()">🎯 عجلة الأسماء</button>'+
    '<button class="btn" style="background:#FEE2E2;color:#991B1B" onclick="ttDeleteAsmt('+aid+')">حذف هذا التقييم</button>'+
    '</div>','#1565C0','#0D47A1');
}

async function ttAwardFull(aid){
  if(!confirm('منح جميع طلاب الفصل الدرجة الكاملة في هذا التقييم؟\n\n'+
              'ما رُصد سابقاً سيُستبدل — ويمكنك التراجع بعدها من القائمة نفسها.')) return;
  var r=await api('/web/api/tt/award-full',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({asmt_id:aid})});
  var m=document.getElementById('co-modal'); if(m)m.remove();
  if(!ttOk(r,'التنفيذ')) return;
  if(r.overwritten)
    alert('مُنح '+r.count+' طالباً الدرجة الكاملة، وتغيّر رصدُ '+r.overwritten+' منهم.\n\n'+
          'للتراجع: اضغط رأس العمود ثم «التراجع عن منح الجميع».');
  ttLoad();
}

async function ttUndoAward(aid){
  var r=await api('/web/api/tt/undo-award',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({asmt_id:aid})});
  var m=document.getElementById('co-modal'); if(m)m.remove();
  if(!ttOk(r,'التراجع')) return;
  ttLoad();
}

/* ── تصفير أرقام الدفتر ── */
function ttResetDialog(){
  if(!_ttData){alert('اختر مادةً أولاً');return;}
  showCoModal('تصفير أرقام الدفتر',
    '<div class="ab aw">يمسح <b>الأرقام</b> وحدها: الرصد ودرجات الحضور اليدوية '+
    'والمخالفات. أما المكوّنات والتقييمات فتبقى كما هي.<br>'+
    '<b>لا يمكن التراجع عن هذه العملية.</b></div>'+
    '<div class="fg"><label class="fl">النطاق</label><select id="ttr-scope">'+
    '<option value="period">الفترة الحالية فقط (الفترة '+_ttData.period+')</option>'+
    '<option value="all">كل فترات هذه المادة</option></select></div>'+
    '<div class="fg"><label class="fl">أدخل كلمة مرورك للتأكيد</label>'+
    '<input type="password" id="ttr-pwd" autocomplete="current-password" '+
    'placeholder="كلمة مرور حسابك"></div>'+
    '<button class="btn" style="width:100%;background:#DC2626;color:#fff" '+
    'onclick="ttDoReset()">تصفير الأرقام</button>',
    '#B45309','#92400E');
}

async function ttDoReset(){
  var pwd=document.getElementById('ttr-pwd').value||'';
  if(!pwd){alert('أدخل كلمة المرور');return;}
  var scope=document.getElementById('ttr-scope').value;
  if(!confirm('تأكيد أخير: تصفير أرقام '+
     (scope==='all'?'كل الفترات':'الفترة '+_ttData.period)+' في مادة «'+
     _ttData.subject.subject+'»؟')) return;
  var r=await api('/web/api/tt/reset',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({subject_id:_ttData.subject.id,period:_ttData.period,
                         scope:scope,password:pwd})});
  if(!ttOk(r,'التصفير')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  alert('تم التصفير — مُسح رصد '+r.marks+' خلية.');
  ttLoad();
}

/* ── نسخ التوزيع إلى مواد أخرى ── */
function ttCopyDist(){
  var d=_ttData;
  api('/web/api/tt/subjects').then(function(s){
    if(!s||!s.ok) return;
    var others=(s.subjects||[]).filter(function(x){return x.id!==d.subject.id;});
    if(!others.length){
      alert('لا توجد مواد أخرى لديك لنسخ التوزيع إليها.'); return;
    }
    var h='<div class="tt-step">يُنسخ توزيع «'+ttEsc(d.subject.subject)+
          '» للفترة '+d.period+' إلى المواد المختارة، في الفترة نفسها.</div>';
    others.forEach(function(o){
      h+='<label class="tt-chk" style="display:flex;width:100%"><input type="checkbox" class="ttc-t" '+
         'value="'+o.id+'" onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+
         ttEsc(o.subject)+' — '+ttEsc(o.class_name)+'</label>';
    });
    h+='<label class="tt-chk on" style="display:flex;width:100%;margin-top:10px">'+
       '<input type="checkbox" id="ttc-asm" checked onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+
       'انسخ أعمدة التقييمات أيضاً (فارغةً بلا درجات)</label>'+
       '<label class="tt-chk" style="display:flex;width:100%">'+
       '<input type="checkbox" id="ttc-opt" onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+
       'انسخ سقفَي درجة الحضور والسلوك أيضاً (السقوف وحدها، لا الرصد)</label>'+
       '<label class="tt-chk" style="display:flex;width:100%">'+
       '<input type="checkbox" id="ttc-rep" onchange="this.parentNode.classList.toggle(\'on\',this.checked)">'+
       'استبدل حتى لو كانت المادة فيها درجات مرصودة (تُحذف)</label>'+
       '<div class="tt-step">المادة الفارغة يُستبدل توزيعها دائماً — لا شيء فيها ليُفقد. '+
       'وما رُصدت فيه درجات يُتخطّى إلا بتأشير الخيار أعلاه.</div>'+
       '<button class="btn bp1" style="width:100%" onclick="ttDoCopyDist()">نسخ التوزيع</button>';
    showCoModal('نسخ التوزيع إلى مواد أخرى',h,'#1565C0','#0D47A1');
  });
}

async function ttDoCopyDist(){
  var targets=[].slice.call(document.querySelectorAll('.ttc-t:checked'))
                 .map(function(x){return parseInt(x.value);});
  if(!targets.length){alert('اختر مادةً واحدة على الأقل');return;}
  var rep=document.getElementById('ttc-rep').checked;
  if(rep && !confirm('سيُحذف ما رُصد من درجات في المواد المختارة لهذه الفترة. متابعة؟')) return;
  var r=await api('/web/api/tt/components/copy',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({from_subject_id:_ttData.subject.id,period:_ttData.period,
      targets:targets, with_assessments:document.getElementById('ttc-asm').checked,
      with_options:document.getElementById('ttc-opt').checked,
      replace:rep})});
  if(!ttOk(r,'النسخ')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  alert('نُسخ '+r.components+' مكوّناً'+
        (r.assessments?(' و'+r.assessments+' عمود تقييم'):'')+
        ' إلى '+r.copied+' مادة.'+
        (r.skipped?('\n\nوتُخطّيت '+r.skipped+' مادة لأن فيها درجاتٍ مرصودة — '+
                    'أشِّر «استبدل حتى لو…» لتشملها.'):''));
  ttLoad();
}

async function ttDeleteAsmt(aid){
  if(!confirm('حذف التقييم وكل الدرجات المرصودة فيه؟')) return;
  await api('/web/api/tt/assessment/delete',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({asmt_id:aid})});
  var m=document.getElementById('co-modal'); if(m)m.remove();
  ttLoad();
}

async function ttDeleteComp(cid){
  if(!confirm('حذف المكوّن وكل تقييماته ودرجاته؟ لا يمكن التراجع.')) return;
  await api('/web/api/tt/component/delete',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({comp_id:cid})});
  var m=document.getElementById('co-modal'); if(m)m.remove();
  ttLoad();
}

/* ── توزيع الدرجات ── */
function ttDistribution(){
  if(!_ttData){alert('اختر مادةً أولاً');return;}
  var comps=_ttData.components||[];
  var tot=0; comps.forEach(function(c){tot+=parseFloat(c.max_score)||0;});
  var h='<div style="font-size:13px;color:#64748B;margin-bottom:10px">'+
        'مجموع المكوّنات الحالي: <b>'+ttNum(tot)+'</b> درجة</div>';
  comps.forEach(function(c){
    var pill=c.category==='exam'?'<span class="tt-pill tt-pe">تقويمات</span>':'<span class="tt-pill tt-pp">مهام أدائية</span>';
    var mode=c.grade_mode==='bool'?'صح/خطأ':'درجات';
    h+='<div class="tt-cmp"><div><b>'+ttEsc(c.name)+'</b> '+pill+
       '<div style="font-size:12px;color:#64748B;margin-top:3px">'+ttNum(c.max_score)+' درجة · '+mode+
       ' · موزَّع '+ttNum(c.allocated)+'</div></div>'+
       '<div style="display:flex;gap:6px">'+
       '<button class="btn bsm bp2" onclick="ttEditComp('+c.id+')">تعديل</button>'+
       '<button class="btn bsm" style="background:#FEE2E2;color:#991B1B" onclick="ttDeleteComp('+c.id+')">حذف</button>'+
       '</div></div>';
  });
  h+='<button class="btn bp1" style="width:100%;margin-top:6px" onclick="ttEditComp(0)">+ إضافة مكوّن جديد</button>'+
     '<button class="btn bp2" style="width:100%;margin-top:8px" onclick="ttCopyDist()">'+
     '<i class="fas fa-copy"></i> نسخ هذا التوزيع إلى موادي الأخرى</button>';
  showCoModal('توزيع الدرجات','<div id="tt-dist">'+h+'</div>','#1565C0','#0D47A1');
}

function ttEditComp(cid){
  var c=cid?_ttData.components.filter(function(x){return x.id===cid;})[0]:null;
  var h='<div class="fg"><label class="fl">اسم المكوّن</label>'+
        '<input type="text" id="ttc-name" value="'+(c?ttEsc(c.name):'')+'" placeholder="مثال: واجبات"></div>'+
        '<div class="fg"><label class="fl">مجموع درجات المكوّن</label>'+
        '<input type="number" id="ttc-max" min="1" step="0.5" value="'+(c?ttNum(c.max_score):10)+'"></div>'+
        '<div class="fg"><label class="fl">تصنيف التقييم</label><select id="ttc-cat">'+
        '<option value="perf"'+(c&&c.category==='perf'?' selected':'')+'>المهام الأدائية والمشاركة</option>'+
        '<option value="exam"'+(c&&c.category==='exam'?' selected':'')+'>تقويمات شفهية وتحريرية</option>'+
        '</select></div>'+
        '<div class="fg"><label class="fl">طريقة التصحيح</label><select id="ttc-mode">'+
        '<option value="bool"'+(c&&c.grade_mode==='bool'?' selected':'')+'>صح / خطأ — عدد التقييمات مفتوح</option>'+
        '<option value="score"'+(c&&c.grade_mode==='score'?' selected':'')+'>درجات — كل تقييم يقتطع من درجة المكوّن</option>'+
        '</select></div>'+
        '<div style="font-size:12px;color:#64748B;margin:8px 0 14px">'+
        'في «صح/خطأ» تُحسب درجة الطالب نسبةَ ما أصابه من التقييمات مضروبةً في درجة المكوّن. '+
        'وفي «درجات» يُجمع ما رُصد له، ولا يُسمح بتوزيع أكثر من درجة المكوّن.</div>'+
        '<button class="btn bp1" style="width:100%" onclick="ttSaveComp('+(cid||0)+')">حفظ</button>';
  showCoModal(cid?'تعديل مكوّن':'إضافة مكوّن',h,'#1565C0','#0D47A1');
}

async function ttSaveComp(cid){
  var body={subject_id:_ttData.subject.id,period:_ttData.period,
            name:document.getElementById('ttc-name').value,
            max_score:document.getElementById('ttc-max').value,
            category:document.getElementById('ttc-cat').value,
            grade_mode:document.getElementById('ttc-mode').value};
  if(cid) body.comp_id=cid;
  var r=await api('/web/api/tt/component/save',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!ttOk(r,'الحفظ')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  await ttLoad(); ttDistribution();
}

/* ── إسناد مادة وحذفها ── */
function ttNewSubject(){
  var opts='';
  _ttClasses.forEach(function(c){opts+='<option value="'+ttEsc(c.id)+'">'+ttEsc(c.name)+'</option>';});
  showCoModal('إسناد مادة',
    '<div class="fg"><label class="fl">الفصل</label><select id="tts-cls">'+opts+'</select></div>'+
    '<div class="fg"><label class="fl">المادة</label>'+
    '<input type="text" id="tts-name" placeholder="مثال: لغتي الخالدة"></div>'+
    '<div style="font-size:12px;color:#64748B;margin:8px 0 14px">'+
    'سيُنشأ توزيعٌ ابتدائي (٦٠ درجة لأعمال السنة) يمكنك تعديله بعد الإنشاء.</div>'+
    '<button class="btn bp1" style="width:100%" onclick="ttCreateSubject()">إنشاء</button>',
    '#1565C0','#0D47A1');
}

async function ttCreateSubject(){
  var r=await api('/web/api/tt/subject/create',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({class_id:document.getElementById('tts-cls').value,
                           subject:document.getElementById('tts-name').value})});
  if(!ttOk(r,'الإنشاء')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  await ttInit();
  var sel=document.getElementById('tt-subj'); sel.value=r.id; ttLoad();
}

async function ttDeleteSubject(){
  var sid=document.getElementById('tt-subj').value;
  if(!sid){alert('اختر مادةً أولاً');return;}
  if(!confirm('حذف المادة وكل مكوّناتها وتقييماتها ودرجاتها؟ لا يمكن التراجع.')) return;
  await api('/web/api/tt/subject/delete',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({subject_id:parseInt(sid)})});
  document.getElementById('tt-subj').value='';
  await ttInit(); ttLoad();
}

/* ── ملف الطالب ── */
function ttStudent(sid){
  var s=_ttData.students.filter(function(x){return x.id===sid;})[0];
  if(!s) return;
  var h='<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px">'+
        '<div class="sc" style="flex:1;min-width:120px"><div class="v">'+(s.total==null?'—':s.total)+'</div><div class="l">الدرجة من ١٠٠</div></div>'+
        '<div class="sc" style="flex:1;min-width:120px"><div class="v">'+(s.attendance==null?'—':s.attendance+'٪')+'</div><div class="l">نسبة الحضور</div></div>'+
        '</div><div class="tw"><table><thead><tr><th>المكوّن</th><th>النتيجة</th><th>من</th></tr></thead><tbody>';
  (_ttData.components||[]).forEach(function(c){
    var v=s.components[String(c.id)];
    h+='<tr><td style="text-align:right">'+ttEsc(c.name)+'</td><td>'+(v==null?'لم يُرصد':ttNum(v))+
       '</td><td>'+ttNum(c.max_score)+'</td></tr>';
  });
  h+='</tbody></table></div>';
  showCoModal('ملف الطالب — '+ttEsc(s.name),h,'#1565C0','#0D47A1');
}

/* ── الحضور والسلوك ── */
function ttOptions(){
  if(!_ttData){alert('اختر مادةً أولاً');return;}
  var d=_ttData;
  showCoModal('الحضور والسلوك',
    '<div class="fg"><label class="fl">مصدر درجة الحضور</label><select id="tto-mode">'+
    '<option value="system"'+(d.att_mode==='system'?' selected':'')+'>من النظام — تُحسب من سجل غياب المدرسة</option>'+
    '<option value="manual"'+(d.att_mode==='manual'?' selected':'')+'>يدوي — أرصدها بنفسي</option>'+
    '</select></div>'+
    '<div class="fg"><label class="fl">درجة الحضور (صفر = بلا درجة، تُعرض نسبةً فقط)</label>'+
    '<input type="number" id="tto-amax" min="0" step="0.5" value="'+ttNum(d.att_max)+'"></div>'+
    '<div class="fg"><label class="fl">درجة السلوك (صفر = بلا درجة)</label>'+
    '<input type="number" id="tto-bmax" min="0" step="0.5" value="'+ttNum(d.beh_max)+'"></div>'+
    '<div class="tt-step">في الوضع الآلي تُحسب درجة الحضور من نسبة حضور الطالب في سجل المدرسة. '+
    'ودرجة السلوك تبدأ كاملةً للجميع ويُحسم منها بكل مخالفة تُسجَّل.</div>'+
    '<button class="btn bp1" style="width:100%" onclick="ttSaveOptions()">حفظ</button>',
    '#1565C0','#0D47A1');
}

async function ttSaveOptions(){
  var r=await api('/web/api/tt/subject/options',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({subject_id:_ttData.subject.id,
      attendance_mode:document.getElementById('tto-mode').value,
      attendance_max:document.getElementById('tto-amax').value,
      behavior_max:document.getElementById('tto-bmax').value})});
  if(!ttOk(r,'الحفظ')) return;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  ttLoad();
}

function ttAttCell(sid){
  var s=_ttData.students.filter(function(x){return x.id===sid;})[0];
  var raw=prompt('درجة الحضور من '+ttNum(_ttData.att_max)+' — '+s.name+
                 '\n(نسبة حضوره في سجل المدرسة: '+(s.attendance==null?'—':s.attendance+'٪')+')'+
                 '\nاتركه فارغاً لمسح الرصد:', s.att_score==null?'':s.att_score);
  if(raw===null) return;
  raw=raw.trim();
  var v=(raw==='')?null:parseFloat(raw);
  if(raw!=='' && isNaN(v)){alert('أدخل رقماً صحيحاً');return;}
  api('/web/api/tt/attendance-mark',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({subject_id:_ttData.subject.id,period:_ttData.period,
                         student_id:sid,value:v})}).then(function(r){
    if(!ttOk(r,'الرصد')) return;
    ttLoad();
  });
}

function ttBehavior(sid){
  var s=_ttData.students.filter(function(x){return x.id===sid;})[0];
  api('/web/api/tt/behavior/list?subject_id='+_ttData.subject.id+
      '&student_id='+encodeURIComponent(sid)+'&period='+_ttData.period).then(function(d){
    if(!d||!d.ok) return;
    var rem=(s.beh_score==null)?0:s.beh_score;      // المتبقي = الدرجة الحالية
    var h='<div class="tt-step">درجة السلوك الحالية: <b>'+ttNum(rem)+
          '</b> من '+ttNum(_ttData.beh_max)+' — المتبقي للحسم <b>'+ttNum(rem)+'</b></div>';
    if(rem<=0)
      h+='<div class="ab aw" style="margin-bottom:10px">نفدت درجة السلوك. '+
         'المخالفة تُسجَّل في السجل بلا حسم إضافي.</div>';
    h+='<div style="display:grid;gap:6px">';
    (d.kinds||[]).forEach(function(k){
      var eff=Math.min(k.deduct,rem);               // الحسم الفعلي بعد التقييد
      h+='<button class="btn bp2" style="justify-content:space-between" '+
         'onclick="ttAddBehavior(\''+sid+'\',\''+k.kind+'\','+k.deduct+')">'+
         '<span><i class="fas '+k.icon+'"></i> '+ttEsc(k.kind)+'</span>'+
         '<span style="color:'+(eff<k.deduct?'#94A3B8':'#B91C1C')+'">−'+ttNum(eff)+
         (eff<k.deduct?' <span style="font-size:10px">(من −'+k.deduct+')</span>':'')+
         '</span></button>';
    });
    h+='</div>';
    if((d.rows||[]).length){
      h+='<div class="st" style="margin:14px 0 6px">المخالفات المسجَّلة</div><div class="tw"><table>'+
         '<thead><tr><th>المخالفة</th><th>الحسم</th><th>التاريخ</th><th></th></tr></thead><tbody>';
      d.rows.forEach(function(r){
        h+='<tr><td style="text-align:right">'+ttEsc(r.kind)+
           (r.note?'<div style="font-size:11px;color:#64748B">'+ttEsc(r.note)+'</div>':'')+'</td>'+
           '<td>−'+ttNum(r.deduct)+'</td><td style="font-size:11px">'+ttEsc((r.created_at||'').slice(0,10))+'</td>'+
           '<td><button class="btn bsm" style="background:#FEE2E2;color:#991B1B" '+
           'onclick="ttDelBehavior('+r.id+',\''+sid+'\')">حذف</button></td></tr>';
      });
      h+='</tbody></table></div>';
    }else{
      h+='<div class="tt-step" style="margin-top:12px">لا توجد مخالفات مسجَّلة.</div>';
    }
    showCoModal('المخالفات السلوكية — '+ttEsc(s.name),h,'#EA580C','#9A3412');
  });
}

async function ttAddBehavior(sid,kind,deduct){
  var note=prompt('ملاحظة (اختياري) — '+kind+':','');
  if(note===null) return;
  var r=await api('/web/api/tt/behavior/add',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({subject_id:_ttData.subject.id,period:_ttData.period,
                         student_id:sid,kind:kind,note:note,deduct:deduct})});
  if(!ttOk(r,'التسجيل')) return;
  if(r.capped)
    alert('سُجّلت المخالفة، وحُسم '+ttNum(r.deduct)+' بدل '+ttNum(r.requested)+
          '.\n\nدرجة السلوك ('+ttNum(r.max)+') لا يُحسم منها أكثر من قيمتها.');
  await ttLoad(); ttBehavior(sid);
}

async function ttDelBehavior(bid,sid){
  await api('/web/api/tt/behavior/delete',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({subject_id:_ttData.subject.id,behavior_id:bid})});
  await ttLoad(); ttBehavior(sid);
}

/* ── عجلة الأسماء ── */
var _ttWheelNames=[], _ttWheelAngle=0, _ttWheelSpinning=false;
var _TT_PAL=['#EF4444','#F59E0B','#10B981','#3B82F6','#8B5CF6','#EC4899','#14B8A6','#F97316'];

function ttWheel(){
  if(!_ttData||!_ttData.students.length){alert('اختر مادةً فيها طلاب أولاً');return;}
  _ttWheelNames=_ttData.students.map(function(s){return s.name;});
  _ttWheelAngle=0; _ttWheelSpinning=false;
  var m=document.getElementById('co-modal'); if(m)m.remove();
  showCoModal('🎯 عجلة الأسماء',
    '<div style="text-align:center">'+
    '<div style="position:relative;display:inline-block">'+
      '<canvas id="tt-wc" width="340" height="340" style="max-width:100%"></canvas>'+
      '<div style="position:absolute;top:-4px;left:50%;transform:translateX(-50%);width:0;height:0;'+
      'border-left:12px solid transparent;border-right:12px solid transparent;'+
      'border-top:24px solid #DC2626;filter:drop-shadow(0 2px 3px rgba(0,0,0,.3))"></div>'+
    '</div>'+
    '<div id="tt-wout" style="font-size:22px;font-weight:900;color:#0D47A1;min-height:34px;margin:10px 0">'+
    'أدر العجلة لاختيار طالب</div>'+
    '<div style="display:flex;gap:8px">'+
      '<button class="btn bp1" style="flex:1" id="tt-wbtn" onclick="ttSpin()">أدر العجلة</button>'+
      '<button class="btn bp2" onclick="ttWheelReset()">إعادة الأسماء</button>'+
    '</div></div>','#F59E0B','#DC2626');
  setTimeout(ttDrawWheel,60);
}

function ttDrawWheel(){
  var c=document.getElementById('tt-wc'); if(!c) return;
  var x=c.getContext('2d'), n=_ttWheelNames.length, R=c.width/2;
  x.clearRect(0,0,c.width,c.height);
  if(!n){ x.font='16px Tajawal,Arial,sans-serif'; x.fillStyle='#94A3B8'; x.textAlign='center';
          x.fillText('انتهت الأسماء — اضغط «إعادة الأسماء»',R,R); return; }
  var step=2*Math.PI/n;
  for(var i=0;i<n;i++){
    var a0=_ttWheelAngle+i*step;
    x.beginPath(); x.moveTo(R,R); x.arc(R,R,R-5,a0,a0+step); x.closePath();
    x.fillStyle=_TT_PAL[i%_TT_PAL.length]; x.fill();
    x.strokeStyle='#fff'; x.lineWidth=1.5; x.stroke();
    x.save(); x.translate(R,R); x.rotate(a0+step/2);
    x.textAlign='right'; x.fillStyle='#fff';
    x.font='bold '+(n>20?9:(n>13?11:13))+'px Tajawal,Arial,sans-serif';
    var nm=_ttWheelNames[i]; if(nm.length>17) nm=nm.slice(0,16)+'…';
    x.fillText(nm,R-18,4); x.restore();
  }
  x.beginPath(); x.arc(R,R,27,0,2*Math.PI); x.fillStyle='#1E293B'; x.fill();
  x.strokeStyle='#fff'; x.lineWidth=3; x.stroke();
}

function ttSpin(){
  if(_ttWheelSpinning||!_ttWheelNames.length) return;
  _ttWheelSpinning=true;
  var btn=document.getElementById('tt-wbtn'); if(btn) btn.disabled=true;
  var n=_ttWheelNames.length, step=2*Math.PI/n;
  var start=_ttWheelAngle, target=start+(5+Math.random()*3)*2*Math.PI;
  var t0=performance.now(), dur=3800, done=false;

  function finish(){
    if(done) return; done=true;
    _ttWheelAngle=target; ttDrawWheel();
    _ttWheelSpinning=false; if(btn) btn.disabled=false;
    // المؤشر أعلى العجلة، أي الزاوية ‎−90°‎ في إحداثيات الرسم
    var norm=((-Math.PI/2-target)%(2*Math.PI)+2*Math.PI)%(2*Math.PI);
    var idx=Math.floor(norm/step)%n;
    var out=document.getElementById('tt-wout');
    if(out) out.textContent='🎉 '+_ttWheelNames[idx];
    _ttWheelNames.splice(idx,1);      // لا يُسأل الطالب مرتين في الحصة نفسها
    setTimeout(ttDrawWheel,800);
  }

  function frame(t){
    if(done) return;
    var p=Math.min(1,(t-t0)/dur);
    _ttWheelAngle=start+(target-start)*(1-Math.pow(1-p,3));   // تباطؤ تدريجي
    ttDrawWheel();
    if(p<1) requestAnimationFrame(frame); else finish();
  }
  requestAnimationFrame(frame);
  // المتصفح يوقف requestAnimationFrame في التبويب المخفي. بلا هذه الشبكة
  // تبقى العجلة معلّقةً والزر معطّلاً بلا نتيجة إن غاب الرسم.
  setTimeout(finish, dur+250);
}

function ttWheelReset(){
  if(!_ttData) return;
  _ttWheelNames=_ttData.students.map(function(s){return s.name;});
  _ttWheelAngle=0; ttDrawWheel();
  var out=document.getElementById('tt-wout');
  if(out) out.textContent='أُعيدت الأسماء ('+_ttWheelNames.length+')';
}

/* الورقة تُبنى في الخادم لا في المتصفح: الترويسة والشعار واسم المدير
   تُقرأ من إعدادات المدرسة، وهي غير متاحة لجافاسكربت اللوحة. */
function ttPrint(){
  if(!_ttData){alert('اختر مادةً أولاً');return;}
  window.open('/web/api/tt/print?subject_id='+_ttData.subject.id+
              '&period='+_ttData.period,'_blank');
}

/* ── TEACHER REFERRALS (تحويل طالب) ── */
async function loadRefStudents(){
  var d=await api('/web/api/students');if(!d||!d.ok)return;
  var all=[];d.classes.forEach(function(c){c.students.forEach(function(s){all.push(Object.assign({},s,{class_name:c.name,class_id:c.id}));});});
  window._refStudents=all;
  document.getElementById('rt-stu').innerHTML='<option value="">اختر طالباً</option>'+
    all.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}
function rtAutoClass(){
  var id=document.getElementById('rt-stu').value;
  var s=(window._refStudents||[]).find(function(x){return x.id==id;});
  if(s)document.getElementById('rt-cls').value=s.class_name;
  else document.getElementById('rt-cls').value='';
}
async function submitTeacherReferral(){
  var stuSel=document.getElementById('rt-stu');
  if(!stuSel.value){ss('rt-st','اختر طالباً','er');return;}
  var st = (window._refStudents||[]).find(function(x){return x.id==stuSel.value;});
  var payload={
    student_id:stuSel.value,
    student_name:stuSel.options[stuSel.selectedIndex].text,
    class_id:st?st.class_id:'',
    class_name:document.getElementById('rt-cls').value,
    subject:document.getElementById('rt-subj').value,
    period:document.getElementById('rt-per').value,
    session_time:document.getElementById('rt-time').value||'',
    violation_type:document.getElementById('rt-vtype').value,
    violation:document.getElementById('rt-violation').value,
    problem_causes:document.getElementById('rt-causes').value,
    repeat_count:document.getElementById('rt-repeat').value,
    teacher_action1:document.getElementById('rt-act1').value,
    teacher_action2:document.getElementById('rt-act2').value
  };
  ss('rt-st','⏳ جارٍ الإرسال...','ai');
  var r=await fetch('/web/api/create-referral',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  var d=await r.json();
  if(d.ok){
    ss('rt-st','✅ تم إرسال التحويل لمدير/وكيل شؤون الطلاب','ok');
    document.getElementById('rt-subj').value='';document.getElementById('rt-violation').value='';
    document.getElementById('rt-causes').value='';document.getElementById('rt-act1').value='';
    document.getElementById('rt-act2').value='';
  }else ss('rt-st','❌ '+(d.msg||'خطأ'),'er');
}
async function loadRefHistory(){
  var d=await api('/web/api/referral-history');if(!d||!d.ok)return;
  var stLabel={pending:'⏳ بانتظار الوكيل',with_deputy:'📋 مع الوكيل',with_counselor:'👨‍🏫 مع الموجه',resolved:'✅ تم الحل'};
  document.getElementById('rt-hist-tbl').innerHTML=(d.referrals||[]).map(function(r){
    return `<tr><td>${r.id}</td><td>${r.ref_date}</td><td>${r.student_name}</td><td>${r.class_name}</td><td><span class="badge ${r.status==='resolved'?'bg':'bb'}">${(stLabel[r.status]||r.status)}</span></td><td><button class="btn bp1 bsm" onclick="openTeacherRefDetails(${r.id})">🔍 التفاصيل</button></td></tr>`;
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد</td></tr>';
}

async function openTeacherRefDetails(id){
  var d=await api('/web/api/referral/'+id);
  if(!d||!d.ok){alert('❌ فشل تحميل تفاصيل التحويل');return;}
  var r=d.referral;
  var html='<div style="line-height:1.8;padding:12px;font-size:13px;color:#333;">';
  html+='<div style="margin-bottom:12px"><strong>نوع المخالفة:</strong> '+r.violation_type+' — '+r.violation+'</div>';
  if(r.problem_causes) html+='<div style="margin-bottom:12px"><strong>الأسباب:</strong> '+r.problem_causes+'</div>';
  
  // Teacher Actions
  if(r.teacher_action1 || r.teacher_action2){
    var ta='<ul style="margin:4px 0;padding-inline-start:20px">';
    if(r.teacher_action1) ta+='<li>'+r.teacher_action1+'</li>';
    if(r.teacher_action2) ta+='<li>'+r.teacher_action2+'</li>';
    ta+='</ul>';
    html+='<div style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;padding:8px;margin-bottom:10px;color:#1e3a8a"><strong style="display:block;margin-bottom:4px">📝 إجراءات المعلم:</strong>'+ta+'</div>';
  }
  
  // Deputy Actions
  if(r.deputy_action1 || r.deputy_action2){
    var da='<ul style="margin:4px 0;padding-inline-start:20px">';
    if(r.deputy_action1) da+='<li>'+r.deputy_action1+'</li>';
    if(r.deputy_action2) da+='<li>'+r.deputy_action2+'</li>';
    if(r.refer_to_counselor) da+='<li><span style="background:#fef08a;padding:2px 6px;border-radius:4px;color:#a16207;font-size:11px">تم التحويل للموجه</span></li>';
    da+='</ul>';
    var dd=r.deputy_meeting_date?' '+r.deputy_meeting_date:'';
    html+='<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:6px;padding:8px;margin-bottom:10px;color:#92400e"><strong style="display:block;margin-bottom:4px">📋 إجراء الوكيل'+dd+':</strong>'+da+'</div>';
  }
  
  // Counselor Actions
  if(r.counselor_action1 || r.counselor_action2 || r.counselor_action3 || r.counselor_action4){
    var ca='<ul style="margin:4px 0;padding-inline-start:20px">';
    if(r.counselor_action1) ca+='<li>'+r.counselor_action1+'</li>';
    if(r.counselor_action2) ca+='<li>'+r.counselor_action2+'</li>';
    if(r.counselor_action3) ca+='<li>'+r.counselor_action3+'</li>';
    if(r.counselor_action4) ca+='<li>'+r.counselor_action4+'</li>';
    ca+='</ul>';
    var cd=r.counselor_meeting_date?' '+r.counselor_meeting_date:'';
    html+='<div style="background:#f3e5f5;border:1px solid #e1bee7;border-radius:6px;padding:8px;margin-bottom:10px;color:#4a148c"><strong style="display:block;margin-bottom:4px">🧠 إجراء الموجه'+cd+':</strong>'+ca+'</div>';
  }
  html+='</div>';
  showCoModal('تفاصيل التحويل رقم '+id, html, '#1565C0', '#0D47A1');
}

/* ── DEPUTY REFERRALS (استلام تحويلات) ── */
async function loadDeputyReferrals(){
  var sf=document.getElementById('rd-filter').value;
  var url='/web/api/all-referrals'+(sf!=='all'?'?status='+sf:'');
  var d=await api(url);if(!d||!d.ok)return;
  var stLabel={pending:'⏳ بانتظار الوكيل',with_deputy:'📋 مع الوكيل',with_counselor:'👨‍🏫 مع الموجه',resolved:'✅ تم الحل'};
  document.getElementById('rd-tbl').innerHTML=(d.referrals||[]).map(function(r){
    return '<tr><td>'+r.id+'</td><td>'+r.ref_date+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td><td>'+r.teacher_name+'</td>'+
      '<td><span class="badge '+(r.status==='resolved'?'bg':'bb')+'">'+(stLabel[r.status]||r.status)+'</span></td>'+
      '<td><button class="btn bp1 bsm" onclick="openDeputyReferralModal('+r.id+')">التفاصيل</button></td></tr>';
  }).join('')||'<tr><td colspan="7" style="color:#9CA3AF">لا يوجد</td></tr>';
}
window._curRef=0;
async function openDeputyReferralModal(id){
  var d=await api('/web/api/referral/'+id);if(!d||!d.ok){alert('خطأ');return;}
  window._curRef=id;var r=d.referral;
  document.getElementById('rd-m-id').innerText='#'+r.id;
  document.getElementById('rd-m-details').innerHTML='<strong>الطالب:</strong> '+r.student_name+' &nbsp;|&nbsp; <strong>المعلم:</strong> '+r.teacher_name+'<br>'+
    '<strong>المخالفة:</strong> '+r.violation_type+' - '+r.violation+'<br><strong>الأسباب:</strong> '+r.problem_causes+'<br><strong>إجراءات المعلم:</strong> '+(r.teacher_action1||'')+' / '+(r.teacher_action2||'');
  document.getElementById('rd-m-date').value=(r.deputy_meeting_date||new Date().toISOString().split('T')[0]);
  document.getElementById('rd-m-act1').value=(r.deputy_action1||'التوجيه والإرشاد');
  document.getElementById('rd-m-act2').value=(r.deputy_action2||'');
  document.getElementById('rd-modal').style.display='block';
}
async function saveDeputyAction(referToCounselor){
  var payload={
    deputy_meeting_date:document.getElementById('rd-m-date').value,
    deputy_action1:document.getElementById('rd-m-act1').value,
    deputy_action2:document.getElementById('rd-m-act2').value,
    refer_to_counselor:referToCounselor
  };
  var r=await fetch('/web/api/update-referral/'+window._curRef,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  var d=await r.json();if(d.ok){ss('rd-m-st','✅ تم الحفظ','ok');loadDeputyReferrals();}else ss('rd-m-st','❌ خطأ','er');
}
async function closeDeputyReferral(){
  if(!confirm('إغلاق هذا التحويل كـ (تم الحل)؟'))return;
  var r=await fetch('/web/api/close-referral/'+window._curRef,{method:'POST'});
  var d=await r.json();if(d.ok){document.getElementById('rd-modal').style.display='none';loadDeputyReferrals();alert('تم إغلاق التحويل');}
}

/* ── PARENT VISITS (زيارات أولياء الأمور) ── */
var _pvRows=[], _pvStudMap={};
var _pvTimes=["07:00","07:15","07:30","07:45","08:00","08:15","08:30","08:45",
  "09:00","09:15","09:30","09:45","10:00","10:15","10:30","10:45",
  "11:00","11:15","11:30","11:45","12:00","12:15","12:30","12:45",
  "13:00","13:15","13:30","13:45","14:00","14:30","15:00"];

function pvInit(){
  var d=new Date(), pad=function(n){return String(n).padStart(2,'0');};
  var today=d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  var m1=d.getFullYear()+'-'+pad(d.getMonth()+1)+'-01';
  document.getElementById('pv-from').value=m1;
  document.getElementById('pv-to').value=today;
  pvLoad();
}

async function pvLoad(){
  var from=document.getElementById('pv-from').value;
  var to=document.getElementById('pv-to').value;
  var d=await api('/web/api/parent-visits?from='+from+'&to='+to);
  if(!d||!d.ok)return;
  _pvRows=d.visits||[];
  pvRender(_pvRows);
  pvStats(_pvRows);
}

function pvStats(rows){
  var wrap=document.getElementById('pv-stats');
  var total=rows.length;
  var reasons={};
  rows.forEach(function(r){reasons[r.visit_reason]=(reasons[r.visit_reason]||0)+1;});
  var topReason=Object.entries(reasons).sort(function(a,b){return b[1]-a[1];});
  var html='<div class="sc" style="background:#EFF6FF;border-color:#BFDBFE">'
    +'<div class="v" style="color:#1d4ed8">'+total+'</div><div class="l">إجمالي الزيارات</div></div>';
  if(topReason.length>0)
    html+='<div class="sc" style="background:#F0FDF4;border-color:#BBF7D0">'
      +'<div class="v" style="color:#166534;font-size:14px">'+topReason[0][0]+'</div>'
      +'<div class="l">أكثر أسباب الزيارة</div></div>';
  var rcvMap={};
  rows.forEach(function(r){rcvMap[r.received_by]=(rcvMap[r.received_by]||0)+1;});
  var topRcv=Object.entries(rcvMap).sort(function(a,b){return b[1]-a[1];});
  if(topRcv.length>0)
    html+='<div class="sc" style="background:#FFF7ED;border-color:#FED7AA">'
      +'<div class="v" style="color:#c2410c;font-size:14px">'+topRcv[0][0]+'</div>'
      +'<div class="l">أكثر الجهات استقبالاً</div></div>';
  wrap.innerHTML=html;
}

function pvFilter(){
  var q=document.getElementById('pv-search').value.toLowerCase().trim();
  var filtered=_pvRows.filter(function(r){
    return !q||Object.values(r).some(function(v){return String(v).toLowerCase().includes(q);});
  });
  pvRender(filtered);
}

function pvRender(rows){
  var tbody=document.getElementById('pv-tbl');
  var empty=document.getElementById('pv-empty');
  if(!rows.length){tbody.innerHTML='';empty.style.display='block';return;}
  empty.style.display='none';
  tbody.innerHTML=rows.map(function(r){
    return '<tr>'
      +'<td>'+r.id+'</td>'
      +'<td>'+r.date+'</td>'
      +'<td>'+r.visit_time+'</td>'
      +'<td>'+r.student_name+'</td>'
      +'<td>'+r.class_name+'</td>'
      +'<td>'+(r.guardian_name||'-')+'</td>'
      +'<td><span class="badge bb">'+r.visit_reason+'</span></td>'
      +'<td>'+r.received_by+'</td>'
      +'<td>'+r.visit_result+'</td>'
      +'<td style="max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="'+(r.notes||'')+'">'+(r.notes||'-')+'</td>'
      +'<td><button class="btn bsm" style="background:#fee2e2;color:#991b1b" onclick="pvDelete('+r.id+')">'
      +'<i class="fas fa-trash"></i></button></td>'
      +'</tr>';
  }).join('');
}

function pvOpenAdd(){
  var modal=document.getElementById('pv-modal');
  modal.style.display='flex';
  /* التاريخ والوقت */
  var d=new Date(),pad=function(n){return String(n).padStart(2,'0');};
  document.getElementById('pv-add-date').value=
    d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  var timeEl=document.getElementById('pv-add-time');
  timeEl.innerHTML=_pvTimes.map(function(t){return '<option>'+t+'</option>';}).join('');
  var nowMin=d.getHours()*60+d.getMinutes();
  var closest=_pvTimes.reduce(function(a,b){
    var ta=parseInt(a.split(':')[0])*60+parseInt(a.split(':')[1]);
    var tb=parseInt(b.split(':')[0])*60+parseInt(b.split(':')[1]);
    return Math.abs(tb-nowMin)<Math.abs(ta-nowMin)?b:a;
  });
  timeEl.value=closest;
  /* الفصول من _classes العامة */
  var clsEl=document.getElementById('pv-add-cls');
  clsEl.innerHTML='<option value="">اختر الفصل</option>';
  (_classes||[]).forEach(function(c){
    clsEl.innerHTML+='<option value="'+c.id+'" data-name="'+c.name+'">'+c.name+'</option>';
  });
  document.getElementById('pv-add-stu').innerHTML='<option value="">اختر الطالب</option>';
  document.getElementById('pv-add-grd').value='';
  document.getElementById('pv-add-reason').value='';
  document.getElementById('pv-add-rcv').value='';
  document.getElementById('pv-add-result').value='';
  document.getElementById('pv-add-notes').value='';
  document.getElementById('pv-add-st').innerHTML='';
}

async function pvLoadStudents(){
  var clsEl=document.getElementById('pv-add-cls');
  var cid=clsEl.value;
  var stuEl=document.getElementById('pv-add-stu');
  stuEl.innerHTML='<option value="">اختر الطالب</option>';
  document.getElementById('pv-add-grd').value='';
  _pvStudMap={};
  if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);
  if(!d||!d.ok)return;
  (d.students||[]).forEach(function(s){
    _pvStudMap[s.id]=s.name;
    stuEl.innerHTML+='<option value="'+s.id+'">'+s.name+'</option>';
  });
}

function pvFillGuardian(){
  var stuEl=document.getElementById('pv-add-stu');
  var sid=stuEl.value;
  var sname=stuEl.options[stuEl.selectedIndex]&&stuEl.options[stuEl.selectedIndex].text;
  document.getElementById('pv-add-grd').value=sname?'ولي أمر: '+sname:'';
}

async function pvSave(){
  var date=document.getElementById('pv-add-date').value;
  var time=document.getElementById('pv-add-time').value;
  var stuEl=document.getElementById('pv-add-stu');
  var sid=stuEl.value;
  var sname=stuEl.options[stuEl.selectedIndex]&&stuEl.options[stuEl.selectedIndex].text;
  var clsEl=document.getElementById('pv-add-cls');
  var cls=clsEl.options[clsEl.selectedIndex]&&clsEl.options[clsEl.selectedIndex].dataset.name||clsEl.value;
  var grd=document.getElementById('pv-add-grd').value;
  var reason=document.getElementById('pv-add-reason').value;
  var rcv=document.getElementById('pv-add-rcv').value;
  var result=document.getElementById('pv-add-result').value;
  var notes=document.getElementById('pv-add-notes').value.trim();
  var st=document.getElementById('pv-add-st');
  if(!date||!time||!sid||!cls||!reason||!rcv||!result){
    st.innerHTML='<span style="color:#dc2626">⚠️ يرجى تعبئة جميع الحقول المطلوبة</span>';return;
  }
  st.innerHTML='⏳ جارٍ الحفظ...';
  var payload={date:date,visit_time:time,student_id:sid,student_name:sname,
    class_name:cls,guardian_name:grd,visit_reason:reason,received_by:rcv,
    visit_result:result,notes:notes};
  var r=await fetch('/web/api/parent-visits',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  var d=await r.json();
  if(d.ok){
    document.getElementById('pv-modal').style.display='none';
    pvLoad();
  } else {
    st.innerHTML='<span style="color:#dc2626">❌ '+d.msg+'</span>';
  }
}

async function pvDelete(id){
  if(!confirm('هل تريد حذف هذا السجل؟'))return;
  var r=await fetch('/web/api/parent-visits/'+id,{method:'DELETE'});
  var d=await r.json();
  if(d.ok)pvLoad();else alert('خطأ في الحذف');
}

function pvPrintReport(){
  var from=document.getElementById('pv-from').value;
  var to=document.getElementById('pv-to').value;
  var url='/web/parent-visits/report?from='+from+'&to='+to;
  var q=document.getElementById('pv-search').value.trim();
  if(q){url+='&q='+encodeURIComponent(q);}
  window.open(url,'_blank');
}

/* إغلاق مودال زيارات عند النقر خارجه */
document.addEventListener('click',function(e){
  var m=document.getElementById('pv-modal');
  if(m&&e.target===m)m.style.display='none';
});

/* ── TEACHER FORMS (نماذج المعلم) ── */
async function toBase64(file){
   return new Promise(function(resolve){
       if(!file) return resolve('');
       var reader = new FileReader();
       reader.onload = function(e){ resolve(e.target.result.split(',')[1]); };
       reader.onerror = function(){ resolve(''); };
       reader.readAsDataURL(file);
   });
}
async function submitTeacherForm(formType, sendToPrincipal){
  var payload={form_type:formType,send:sendToPrincipal};
  if(formType==='lesson'){
    payload.strategy=document.getElementById('tfl-strat').value;
    payload.subject=document.getElementById('tfl-subj').value;
    payload.date=document.getElementById('tfl-date').value;
    payload.grade=document.getElementById('tfl-grade').value;
    payload.class_name=document.getElementById('tfl-cls').value;
    payload.student_count=document.getElementById('tfl-count').value;
    payload.lesson=document.getElementById('tfl-lesson').value;
    payload.evidence=document.getElementById('tfl-evidence').value;
    payload.goals=document.getElementById('tfl-goals').value.split('\n').filter(Boolean);
    payload.tools=Array.from(document.querySelectorAll('#tfl-tools input:checked')).map(function(c){return c.value;});
    payload.evidence_img_b64 = await toBase64(document.getElementById('tfl-ev-img').files[0]);
    payload.executor_name = document.getElementById('tfl-executor').value;
    payload.principal_name = document.getElementById('tfl-principal').value;
  } else {
    payload.date=document.getElementById('tfp-date').value || new Date().toISOString().split('T')[0];
    payload.executor=document.getElementById('tfp-exec').value;
    payload.place=document.getElementById('tfp-place').value;
    payload.target=document.getElementById('tfp-target').value;
    payload.count=document.getElementById('tfp-count').value;
    payload.goals=document.getElementById('tfp-goals').value.split('\n').filter(Boolean);
    payload.img1_b64 = await toBase64(document.getElementById('tfp-img1').files[0]);
    payload.img2_b64 = await toBase64(document.getElementById('tfp-img2').files[0]);
    payload.executor_name = document.getElementById('tfp-executor').value;
    payload.principal_name = document.getElementById('tfp-principal').value;
  }
  var stId=formType==='lesson'?'tfl-st':'tfp-st';
  ss(stId,'⏳ جارٍ الإنشاء...','ai');
  try {
      if(!sendToPrincipal){
         var r = await fetch('/web/api/generate-teacher-form',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
         var blob = await r.blob();
         ss(stId,'✅ تم الإنشاء','ok');
         var url=URL.createObjectURL(blob);
         var w=window.open(url,'_blank');
         if(!w){var a=document.createElement('a');a.href=url;a.download=formType+'.pdf';document.body.appendChild(a);a.click();URL.revokeObjectURL(url);}
      } else {
         var r = await fetch('/web/api/send-teacher-form',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
         var d = await r.json();
         if(d.ok) ss(stId,'✅ '+d.msg,'ok'); else ss(stId,'❌ '+d.msg,'er');
      }
  } catch(err) {
      ss(stId,'❌ فشل العملية','er');
  }
}


/* ── CLASS LIST ── */
async function loadClassList(){
  var d=await api('/web/api/classes');if(!d||!d.ok){document.getElementById('cn-list').innerHTML='<p style="color:var(--mu)">لا يوجد فصول</p>';return;}
  document.getElementById('cn-list').innerHTML='<div style="display:flex;flex-wrap:wrap;gap:8px">'+
    d.classes.map(function(c){return '<div class="sci" style="min-width:200px"><strong>'+c.name+'</strong><span class="badge bb" style="margin-right:8px">'+c.count+' طالب</span></div>';}).join('')+'</div>';
}

/* ── LOGS ── */
async function loadLogsAbs(){
  var from=document.getElementById('lg-from').value;var to=document.getElementById('lg-to').value;
  var url='/web/api/absences-range?from='+from+'&to='+to;
  var cls=document.getElementById('lg-cls').value;if(cls)url+='&class_id='+cls;
  var d=await api(url);if(!d||!d.ok)return;
  document.getElementById('lg-abs-tbl').innerHTML=(d.rows||[]).map(function(r){
    return '<tr><td>'+r.date+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td><td>'+(r.period||'-')+'</td><td>'+(r.teacher_name||'-')+'</td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF">لا يوجد</td></tr>';
}

/* ── RESULTS ── */
async function loadResults(){
  var d=await api('/web/api/results');if(!d||!d.ok){document.getElementById('res-table').innerHTML='<tr><td colspan="6" style="color:#9CA3AF">لا توجد نتائج</td></tr>';return;}
  document.getElementById('res-table').innerHTML=(d.results||[]).map(function(r){
    return '<tr><td>'+r.identity_no+'</td><td>'+r.student_name+'</td><td>'+(r.section||'-')+'</td>'+
           '<td>'+(r.school_year||'-')+'</td><td>'+(r.gpa||'-')+'</td>'+
           '<td><a href="/results/'+r.identity_no+'" target="_blank" class="btn bp1 bsm">عرض</a></td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا توجد نتائج</td></tr>';
}
async function uploadResults(){
  var year=document.getElementById('res-year').value.trim();
  var f=document.getElementById('res-pdf').files[0];
  if(!year||!f){ss('res-up-st','اختر العام الدراسي وملف PDF','er');return;}
  ss('res-up-st','⏳ جارٍ الرفع...','ai');
  var fd=new FormData();fd.append('year',year);fd.append('file',f);
  try{
    var r=await fetch('/web/api/upload-results',{method:'POST',body:fd});
    var d=await r.json();
    ss('res-up-st',d.ok?('✅ تم الرفع — عدد الطلاب: '+(d.count||0)):('❌ '+(d.msg||'فشل')),d.ok?'ok':'er');
    if(d.ok){document.getElementById('res-pdf').value='';loadResults();}
  }catch(e){ss('res-up-st','❌ خطأ في الاتصال','er');}
}

/* ── NOOR ── */
async function exportNoor(){
  var date=document.getElementById('noor-date').value||today;
  var cls=document.getElementById('noor-cls').value;
  var url='/web/api/noor-export?date='+date+(cls?'&class_id='+cls:'');
  var r=await fetch(url);
  if(r.ok){var b=await r.blob();var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='noor_'+date+'.xlsx';a.click();}
  else{ss('noor-st','❌ فشل التصدير','er');}
}
async function saveNoorCfg(){
  var time=document.getElementById('noor-time').value;
  var auto=document.getElementById('noor-auto').checked;
  try{
    var r=await fetch('/web/api/save-noor-config',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({auto_export:auto,export_time:time})});
    var d=await r.json();ss('noor-st',d.ok?'✅ تم حفظ إعدادات نور':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
  }catch(e){ss('noor-st','❌ خطأ في الاتصال','er');}
}

/* ── MADRASATI SYNC ── */
var _madFailed = [];
var _madPollTimer = null;
function _madExcuse(){
  var el=document.querySelector('input[name="mad-excuse"]:checked');
  return el ? el.value : 'excused';
}
async function madrasatiInit(){
  var dEl=document.getElementById('mad-date');
  if(dEl && !dEl.value) dEl.value=today;
  try{
    var r=await fetch('/web/api/teachers');
    var d=await r.json();
    var sel=document.getElementById('mad-tch-sel');
    if(sel && Array.isArray(d.teachers||d.rows||d)){
      var list=d.teachers||d.rows||d;
      sel.innerHTML='<option value="">-- اختر المعلم --</option>'+list.map(function(t){
        var n=t['اسم المعلم']||t.full_name||t.name||'';
        return n ? '<option value="'+n.replace(/"/g,'&quot;')+'">'+n+'</option>' : '';
      }).join('');
    }
  }catch(e){}
  madrasatiPreview();
}
async function madrasatiPreview(){
  var date=(document.getElementById('mad-date').value||today);
  var period=document.getElementById('mad-period').value||1;
  var excuse=_madExcuse();
  try{
    var r=await fetch('/web/api/madrasati/preview?period='+period+'&date='+encodeURIComponent(date)+'&excuse_mode='+excuse);
    var d=await r.json();
    var tb=document.getElementById('mad-table');
    if(!d.ok){ss('mad-st','❌ '+(d.msg||'تعذرت المعاينة'),'er');return;}
    var items=d.items||[];
    ss('mad-st','الحصة '+d.period_name+' ('+d.date+'): '+items.length+' حصة مجدولة','ok');
    tb.innerHTML=items.map(function(it){
      var acc=it.session_valid?'✅ مربوط (جلسة جاهزة)':(it.has_account?'🔑 مربوط':'⛔ غير مربوط');
      var srcs={}; (it.absentees||[]).forEach(function(a){srcs[a.source]=1;});
      var srcTxt=(srcs.biometric||srcs.morning)?'بصمة / صباحي':(srcs.teacher_period?'إدخال المعلم':'لا يوجد غياب');
      return '<tr data-t="'+it.teacher_name.replace(/"/g,'&quot;')+'" data-c="'+it.class_name.replace(/"/g,'&quot;')+'">'
        +'<td>'+it.teacher_name+'</td><td>'+it.class_name+'</td><td>'+it.absent_count+'</td>'
        +'<td>'+srcTxt+'</td><td>'+acc+'</td><td class="mad-res">جاهز</td></tr>';
    }).join('') || '<tr><td colspan="6" style="text-align:center;color:#64748b">لا توجد حصص مجدولة لهذه الحصة</td></tr>';
  }catch(e){ss('mad-st','❌ خطأ في الاتصال','er');}
}
async function madrasatiRun(onlyTeachers){
  var date=(document.getElementById('mad-date').value||today);
  var period=parseInt(document.getElementById('mad-period').value||1,10);
  var excuse=_madExcuse();
  await madrasatiPreview();
  try{
    var r=await fetch('/web/api/madrasati/sync-period',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({period:period,date:date,excuse_mode:excuse,only_teachers:onlyTeachers||null})});
    var d=await r.json();
    if(!d.ok){ss('mad-st','❌ '+(d.msg||'فشل بدء الترحيل'),'er');return;}
    ss('mad-st','⏳ جارٍ الترحيل إلى مدرستي...','ok');
    if(_madPollTimer) clearInterval(_madPollTimer);
    _madPollTimer=setInterval(function(){ _madPollJob(d.job_id); }, 1500);
  }catch(e){ss('mad-st','❌ خطأ في الاتصال','er');}
}
async function _madPollJob(jobId){
  try{
    var r=await fetch('/web/api/madrasati/job/'+jobId);
    var st=await r.json();
    if(!st.ok) return;
    var map={};
    _madFailed=[];
    (st.results||[]).forEach(function(res){
      map[res.teacher_name+'||'+res.class_name]=res;
      if(res.status!=='success' && res.status!=='no_account') _madFailed.push(res.teacher_name);
    });
    document.querySelectorAll('#mad-table tr').forEach(function(tr){
      var res=map[tr.getAttribute('data-t')+'||'+tr.getAttribute('data-c')];
      if(res){
        var icon=res.status==='success'?'✅':(res.status==='no_account'?'⛔':'❌');
        var cell=tr.querySelector('.mad-res');
        if(cell) cell.textContent=icon+' '+(res.detail||res.status);
      }
    });
    ss('mad-st','التقدم: '+(st.done||0)+' / '+(st.total||0)+(st.running?' — جارٍ التنفيذ...':' — ✅ اكتمل الترحيل'), 'ok');
    if(!st.running && _madPollTimer){ clearInterval(_madPollTimer); _madPollTimer=null; }
  }catch(e){}
}
function madrasatiRetryFailed(){
  if(!_madFailed.length){ss('mad-st','لا توجد عمليات فاشلة لإعادة المحاولة','er');return;}
  madrasatiRun(_madFailed);
}
async function madrasatiSaveTeacher(){
  var t=document.getElementById('mad-tch-sel').value;
  var em=document.getElementById('mad-tch-email').value.trim();
  var pw=document.getElementById('mad-tch-pw').value;
  try{
    var r=await fetch('/web/api/madrasati/teacher-account',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({teacher_name:t,email:em,password:pw})});
    var d=await r.json();
    ss('mad-acc-st',d.ok?'✅ '+d.msg:'❌ '+d.msg,d.ok?'ok':'er');
    if(d.ok){document.getElementById('mad-tch-pw').value='';madrasatiPreview();}
  }catch(e){ss('mad-acc-st','❌ خطأ في الاتصال','er');}
}
async function madrasatiMyInit(){
  try{
    var r=await fetch('/web/api/madrasati/my-account');
    var d=await r.json();
    var info=document.getElementById('mad-my-info');
    if(d.linked){
      document.getElementById('mad-my-email').value=d.email||'';
      info.innerHTML='<span style="color:#166534;font-weight:bold">✅ حسابك مربوط: '+(d.email||'')+'</span>'
        +(d.session_valid?' <span style="color:#0284c7">(الجلسة جاهزة)</span>':'');
    }else{
      info.innerHTML='<span style="color:#b45309">⚠️ لم يتم ربط حساب مدرستي بعد.</span>';
    }
  }catch(e){}
}
async function madrasatiSaveMyAccount(){
  var em=document.getElementById('mad-my-email').value.trim();
  var pw=document.getElementById('mad-my-pw').value;
  try{
    var r=await fetch('/web/api/madrasati/my-account',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({email:em,password:pw})});
    var d=await r.json();
    ss('mad-my-st',d.ok?'✅ '+d.msg:'❌ '+d.msg,d.ok?'ok':'er');
    if(d.ok){document.getElementById('mad-my-pw').value='';madrasatiMyInit();}
  }catch(e){ss('mad-my-st','❌ خطأ في الاتصال','er');}
}
async function madrasatiTestMyAccount(){
  ss('mad-my-st','⏳ جارٍ اختبار الدخول لمنصة مدرستي...','ok');
  try{
    var r=await fetch('/web/api/madrasati/my-account/test',{method:'POST'});
    var d=await r.json();
    ss('mad-my-st',d.ok?'✅ '+d.msg:'❌ '+d.msg,d.ok?'ok':'er');
    madrasatiMyInit();
  }catch(e){ss('mad-my-st','❌ خطأ في الاتصال','er');}
}

/* ── مناداة أولياء الأمور: من في المدرسة، والمنادَون في المقدمة ── */
var _pcb = {students:[], orphan:[], counts:{}};
var _pcbTimer = null;

/* التنبيه الصوتي.
   الصوت يُولَّد بـWeb Audio لا من ملف: لا أصل يُشحن ولا يُحدَّث، ويعمل
   بلا إنترنت. والمتصفح يمنع التشغيل قبل تفاعل المستخدم، فنفتح السياق
   عند أول نقرة ونُظهر تنبيهاً إن لم يُفتح بعد. */
var _pcbAudio = null;
var _pcbSeen = null;   /* null = لم نُحمّل بعد؛ أول تحميل لا يرنّ */
var _pcbTitleBase = null;

function pcbAudioUnlock(){
  try{
    if(!_pcbAudio){
      var C = window.AudioContext || window.webkitAudioContext;
      if(!C) return;
      _pcbAudio = new C();
    }
    if(_pcbAudio.state === 'suspended') _pcbAudio.resume();
    pcbSoundHint();
  }catch(e){}
}
document.addEventListener('click', pcbAudioUnlock);

function pcbSoundHint(){
  var el = document.getElementById('pcb-sound-hint');
  if(!el) return;
  var on = document.getElementById('pcb-sound');
  if(on && on.checked && (!_pcbAudio || _pcbAudio.state !== 'running')){
    el.textContent = 'اضغط في أي مكان لتفعيل الصوت';
  } else { el.textContent = ''; }
}

function pcbChime(times){
  if(!_pcbAudio || _pcbAudio.state !== 'running') return;
  var t = _pcbAudio.currentTime;
  for(var i=0;i<(times||2);i++){
    var o = _pcbAudio.createOscillator(), g = _pcbAudio.createGain();
    o.type = 'sine';
    o.frequency.setValueAtTime(880, t);
    o.frequency.setValueAtTime(1175, t+0.13);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(0.28, t+0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t+0.38);
    o.connect(g); g.connect(_pcbAudio.destination);
    o.start(t); o.stop(t+0.42);
    t += 0.5;
  }
}

function pcbSoundToggle(){
  var on = document.getElementById('pcb-sound').checked;
  try{ localStorage.setItem('pcbSound', on ? '1' : '0'); }catch(e){}
  if(on) pcbAudioUnlock();
  pcbSoundHint();
}

function pcbTestSound(){
  pcbAudioUnlock();
  pcbChime(1);
  pcbSoundHint();
}

/* عنوان التبويب يحمل عدد المنتظرين — يراه الموظف ولو كان في تبويب آخر */
function pcbSetTitle(n){
  if(_pcbTitleBase === null) _pcbTitleBase = document.title.replace(/^\(\d+\)\s*/, '');
  document.title = n > 0 ? '(' + n + ') ' + _pcbTitleBase : _pcbTitleBase;
}

function pcbEsc(s){
  return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function pcbTime(t){ return (t && t.length>=16) ? t.slice(11,16) : ''; }

async function pcbLoad(){
  var date = document.getElementById('pcb-date').value || today;
  var d = await api('/web/api/parent-calls?date='+encodeURIComponent(date));
  if(!d || !d.ok){ document.getElementById('pcb-counts').innerHTML =
      '<span style="color:#c62828">تعذّر التحميل</span>'; return; }
  _pcb = {students:d.students||[], orphan:d.calls_not_inside||[], counts:d.counts||{}};
  pcbDetectNew();
  pcbRender();
}

/* يرنّ للنداء الجديد وحده. أول تحميل يبني القائمة بلا رنين، وإلا رنّ
   لكل منتظر قائم كلما فُتحت الشاشة. */
function pcbDetectNew(){
  var now = {}, fresh = 0;
  _pcb.students.forEach(function(s){ if(s.called && s.call_id) now[s.call_id]=1; });
  _pcb.orphan.forEach(function(o){ if(o.call_id) now[o.call_id]=1; });

  if(_pcbSeen === null){ _pcbSeen = now; pcbSetTitle(_pcb.counts.waiting||0); return; }
  for(var k in now){ if(!_pcbSeen[k]) fresh++; }
  _pcbSeen = now;

  var on = document.getElementById('pcb-sound');
  if(fresh > 0 && on && on.checked) pcbChime(fresh > 1 ? 2 : 1);
  pcbSetTitle(_pcb.counts.waiting||0);
  pcbSoundHint();
}

function pcbRender(){
  var c = _pcb.counts;
  document.getElementById('pcb-counts').innerHTML =
      '<div style="display:flex;gap:14px;flex-wrap:wrap;font-size:14px">'
    + '<b>داخل المدرسة: '+(c.inside||0)+'</b>'
    + '<span style="color:#c62828">ينتظر ولي أمره: '+(c.waiting||0)+'</span>'
    + '<span style="color:#2e7d32">تم تسليمه اليوم: '+(c.done||0)+'</span></div>';

  var orph = _pcb.orphan;
  document.getElementById('pcb-orphan').innerHTML = orph.length
    ? '<div style="background:#fff3e0;border-right:4px solid #ef6c00;padding:10px;'
      + 'border-radius:6px;margin-bottom:12px;font-size:13px">'
      + '<b>نداءات لطلاب غير مسجَّلين داخل المدرسة اليوم ('+orph.length+')</b> — '
      + 'قد لا يكون الحضور سُجّل بعد، أو الطالب غائب وولي أمره لا يعلم:<br>'
      + orph.map(function(o){
          return '<span style="display:inline-block;margin:4px 0 0 10px">'
               + pcbEsc(o.student_name)+' <span style="color:#888">('+pcbEsc(o.class_name)+' — '
               + pcbTime(o.called_at)+')</span> '
               + '<button class="btn bp2" style="padding:2px 8px;font-size:11px" '
               + 'onclick="pcbDone('+o.call_id+')">إنهاء</button></span>';
        }).join('')
      + '</div>'
    : '';

  var q = (document.getElementById('pcb-q').value||'').trim();
  var cls = document.getElementById('pcb-cls').value;
  var rows = _pcb.students.filter(function(s){
    if(cls && String(s.class_id)!==String(cls)) return false;
    if(q && s.student_name.indexOf(q)===-1) return false;
    return true;
  });

  if(!rows.length){
    document.getElementById('pcb-table').innerHTML =
      '<div style="color:#666">لا يوجد طلاب مطابقون.</div>';
    return;
  }

  document.getElementById('pcb-table').innerHTML =
      '<div class="tw"><table><thead><tr>'
    + '<th style="width:6px"></th><th>الطالب</th><th>الفصل</th><th>الحالة</th>'
    + '<th>وقت النداء</th><th style="width:150px">الإجراء</th></tr></thead><tbody>'
    + rows.map(function(s){
        var bar = s.called ? 'background:#E11D48' : 'background:transparent';
        var bg  = s.called ? 'background:#FFF1F2' : '';
        var name = pcbEsc(s.student_name)
                 + (s.called ? ' <span style="color:#E11D48;font-weight:700">• ولي أمره ينتظر</span>' : '')
                 + (s.handled_today && !s.called ? ' <span style="color:#2e7d32;font-size:11px">(سُلّم اليوم)</span>' : '');
        var act = s.called
          ? '<button class="btn bp1" onclick="pcbDone('+s.call_id+')">تم التسليم</button> '
            + '<button class="btn bp2" style="padding:4px 8px" onclick="pcbCancel('+s.call_id+')">إلغاء</button>'
          : '';
        var note = s.note ? '<div style="font-size:11px;color:#888">'+pcbEsc(s.note)+'</div>' : '';
        return '<tr style="'+bg+'"><td style="padding:0;'+bar+'"></td>'
             + '<td>'+name+note+'</td>'
             + '<td>'+pcbEsc(s.class_name)+'</td>'
             + '<td style="font-size:12px;color:#666">'+pcbEsc(s.status)+'</td>'
             + '<td>'+pcbTime(s.called_at)+'</td>'
             + '<td>'+act+'</td></tr>';
      }).join('')
    + '</tbody></table></div>';
}

async function pcbSetStatus(id, st){
  try{
    var r = await fetch('/web/api/parent-calls/'+id+'/status',{method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({status:st})});
    var d = await r.json();
    if(d.ok) pcbLoad();
  }catch(e){}
}
function pcbDone(id){ pcbSetStatus(id,'done'); }
function pcbCancel(id){ if(confirm('إلغاء هذا النداء؟')) pcbSetStatus(id,'cancelled'); }

async function pcbStats(){
  var f = document.getElementById('pcb-from').value;
  var t = document.getElementById('pcb-to').value;
  var u = '/web/api/parent-calls/stats?limit=20'
        + (f?'&date_from='+encodeURIComponent(f):'')
        + (t?'&date_to='+encodeURIComponent(t):'');
  var d = await api(u);
  if(!d || !d.ok){ document.getElementById('pcb-stats').innerHTML='تعذّر التحميل'; return; }
  if(!d.rows.length){ document.getElementById('pcb-stats').innerHTML =
      '<div style="color:#666">لا توجد نداءات في هذه الفترة.</div>'; return; }
  var max = d.rows[0].calls || 1;
  document.getElementById('pcb-stats').innerHTML =
      '<div class="tw"><table><thead><tr><th>#</th><th>الطالب</th><th>الفصل</th>'
    + '<th>عدد النداءات</th><th>آخر نداء</th></tr></thead><tbody>'
    + d.rows.map(function(r,i){
        var w = Math.round((r.calls/max)*100);
        return '<tr><td>'+(i+1)+'</td><td>'+pcbEsc(r.student_name)+'</td>'
             + '<td>'+pcbEsc(r.class_name)+'</td>'
             + '<td><div style="display:flex;align-items:center;gap:8px">'
             + '<div style="height:8px;width:'+w+'%;min-width:6px;background:#E11D48;border-radius:4px"></div>'
             + '<b>'+r.calls+'</b></div></td>'
             + '<td style="font-size:12px;color:#666">'+pcbEsc((r.last_call||'').slice(0,16))+'</td></tr>';
      }).join('')
    + '</tbody></table></div>';
}

function pcbInit(){
  fillSel('pcb-cls');
  var d=document.getElementById('pcb-date'); if(d&&!d.value)d.value=today;
  var f=document.getElementById('pcb-from'); if(f&&!f.value)f.value=today;
  var t=document.getElementById('pcb-to');   if(t&&!t.value)t.value=today;

  var snd=document.getElementById('pcb-sound');
  var pref='1';
  try{ var v=localStorage.getItem('pcbSound'); if(v!==null) pref=v; }catch(e){}
  if(snd) snd.checked = (pref==='1');
  pcbAudioUnlock(); pcbSoundHint();

  _pcbSeen = null;   /* فتحُ الشاشة ليس نداءً جديداً */
  _pcbSig = null; _pcbFullAt = 0;
  pcbLoad(); pcbStats();
  if(_pcbTimer) clearInterval(_pcbTimer);
  /* ثانيتان بدل خمس عشرة. الاستطلاع هنا بصمةٌ خفيفة لا اللوحةَ كاملة،
     فلا تُسحب اللوحة (وفيها خلطة الحضور) إلا إذا تغيّر شيء فعلاً.
     ومعها تحديث كامل كل دقيقة، لأن «من في المدرسة الآن» يتغيّر بوصول
     الطالبات لا بالنداءات، فلا تلتقطه البصمة. */
  _pcbTimer = setInterval(pcbTick, 2000);
}

var _pcbSig = null, _pcbFullAt = 0, _pcbBusy = false;
async function pcbTick(){
  var tab=document.getElementById('tab-parent_calls_board');
  var on=document.getElementById('pcb-auto');
  if(!tab || !tab.classList.contains('active')){ pcbSetTitle(0); return; }
  if(!on || !on.checked) return;
  if(_pcbBusy) return;                 /* لا نُكدّس طلبات على شبكة بطيئة */
  _pcbBusy = true;
  try{
    var date = document.getElementById('pcb-date').value || today;
    var s = await api('/web/api/parent-calls/signal?date='+encodeURIComponent(date));
    var now = Date.now();
    var changed = s && s.ok && s.sig !== _pcbSig;
    if(s && s.ok) _pcbSig = s.sig;
    if(changed || now - _pcbFullAt > 60000){
      _pcbFullAt = now;
      await pcbLoad();
    }
  }catch(e){}
  finally{ _pcbBusy = false; }
}

/* ── GRADE ANALYSIS — يستخدم نفس محرّك التطبيق المكتبي ── */
async function analyzeStudent(forcedSid){
  var sid = forcedSid || document.getElementById('an-student').value;
  if(!sid){alert('اختر طالباً');return;}
  
  if(forcedSid) {
      showTab('student_analysis');
      var sel = document.getElementById('an-student');
      if(sel) {
          // جلب أو إنشاء الخيار
          var existing = Array.from(sel.options).find(o => o.value === sid);
          if(!existing){
              var opt = document.createElement('option');
              opt.value = sid; opt.text = 'تحميل الطالب...'; opt.selected = true;
              sel.appendChild(opt);
          } else {
              existing.selected = true;
          }
      }
  }

  var box=document.getElementById('an-result');
  box.style.display='block';
  document.getElementById('an-header-name').textContent = '⏳ جاري تحميل بيانات الطالب...';
  
  var d=await api('/web/api/student-analysis/'+sid);
  if(!d||!d.ok){
      document.getElementById('an-header-name').textContent = '❌ فشل التحميل';
      return;
  }
  var a=d.data||{};
  
  // تحديث الاسم في الهيدر والدروب داون
  var fullName = a.name || 'طالب';
  var className = a.class_name || '';
  document.getElementById('an-header-name').innerHTML = '<i class="fas fa-user-graduate"></i> ' + fullName + (className ? ' — <span style="font-weight:400; font-size:16px">' + className + '</span>' : '');
  
  // تحديث نص الخيار في الدروب داون إذا كان غير واضح
  var sel = document.getElementById('an-student');
  if(sel && sel.value === sid){
      var opt = sel.options[sel.selectedIndex];
      /* fem-ok: الطرفان نصٌّ معروض — يُؤنَّثان معاً فتبقى المقارنة صحيحة */
      if(opt.text === 'تحميل الطالب...' || opt.text === 'طالب محدد...') {
          opt.text = fullName;
      }
  }
  
  document.getElementById('an-total-points').textContent = a.total_points || 0;
  document.getElementById('an-portal-st').innerHTML = '<button class="btn bsm bp1" onclick="getPortalLink(\''+sid+'\')">توليد الرابط</button>';
  
  var cardsHtml=crd(a.total_absences||0,'#C62828','أيام الغياب','🔴')+
                crd(a.total_tardiness||0,'#E65100','مرات التأخر','⏰')+
                crd(a.total_excuses||0,'#2E7D32','أعذار مقبولة','✅')+
                crd(a.referrals_count||0,'#7c3aed','تحويلات الموجّه','🧠');
  document.getElementById('an-cards').innerHTML=cardsHtml;
  
  renderStudentCharts(a);
  
  var tblBody=document.getElementById('an-table-body');
  tblBody.innerHTML=(a.timeline||[]).map(function(t){
    var cl=(t.type==='غياب')?'r':(t.type==='تأخر')?'o':'g';
    return '<tr><td>'+t.date+'</td><td><span class="badge '+cl+'">'+t.type+'</span></td><td>'+(t.notes||t.details||'-')+'</td><td>'+(t.status||'مسجل')+'</td></tr>';
  }).join('')||'<tr><td colspan="4" style="color:var(--mu);text-align:center">لا يوجد سجل</td></tr>';

  var ptsBody=document.getElementById('an-pts-table-body');
  var ptsHist = a.points_history || [];
  if(ptsHist.length > 0){
      document.getElementById('an-pts-section').style.display = 'block';
      ptsBody.innerHTML = ptsHist.map(function(p){
          var auth = p.author_name || p.author_id || 'مدير';
          return '<tr><td>'+p.date+'</td><td><span class="badge g">+'+p.points+'</span></td><td>'+(p.reason||'-')+'</td><td>'+auth+'</td></tr>';
      }).join('');
  } else {
      document.getElementById('an-pts-section').style.display = 'none';
  }

  ttLoadStudentGradebook(sid);
}

/* ── دفتر المتابعة داخل صفحة تحليل الطالب ──
   يعبر حدود المعلّم: هذه صفحة الطالب لا صفحة المادة، فتجمع مواده كلها. */
async function ttLoadStudentGradebook(sid){
  var host=document.getElementById('an-tt-section');
  if(!host){
    host=document.createElement('div');
    host.id='an-tt-section';
    host.className='section';
    host.style.marginTop='20px';
    document.getElementById('an-result').appendChild(host);
  }
  host.innerHTML='<div class="st">دفتر المتابعة</div><div class="loading">⏳</div>';
  var d=await api('/web/api/tt/student-across?student_id='+encodeURIComponent(sid));
  if(!d||!d.ok||!(d.rows||[]).length){
    host.innerHTML='<div class="st">دفتر المتابعة</div>'+
      '<div class="ab ai">لا يوجد رصدٌ لهذا الطالب في دفاتر المعلمين بعد.</div>';
    return;
  }
  var h='<div class="st">دفتر المتابعة — '+d.subjects+' مواد · المعدل '+
        (d.average==null?'—':d.average)+'</div>'+
        '<div class="tw"><table><thead><tr><th>المادة</th><th>المعلم</th><th>الفترة</th>'+
        '<th>الدرجة</th><th>متوسط الفصل</th><th>التصنيف</th><th>الحضور</th>'+
        '<th>مخالفات</th></tr></thead><tbody>';
  (d.rows||[]).forEach(function(r){
    h+='<tr><td style="text-align:right">'+ttEsc(r.subject)+'</td>'+
       '<td style="font-size:12px">'+ttEsc(r.teacher||'—')+'</td>'+
       '<td>'+r.period+'</td>'+
       '<td><b>'+(r.total==null?'—':r.total)+'</b></td>'+
       '<td style="color:#64748B">'+(r.class_avg==null?'—':r.class_avg)+'</td>'+
       '<td><span class="tt-tier" style="background:'+r.tier_bg+';color:'+r.tier_color+'">'+
       ttEsc(r.tier)+'</span></td>'+
       '<td>'+(r.attendance==null?'—':r.attendance+'٪')+'</td>'+
       '<td>'+(r.behavior||0)+'</td></tr>';
  });
  h+='</tbody></table></div>';

  var flags=[], acts=[];
  (d.rows||[]).forEach(function(r){
    (r.flags||[]).forEach(function(f){flags.push(r.subject+': '+f);});
    (r.actions||[]).forEach(function(a){acts.push(a);});
  });
  acts=acts.filter(function(v,i,s){return s.indexOf(v)===i;});
  if(flags.length){
    h+='<div class="st" style="margin:14px 0 8px">ما لوحظ</div>'+
       flags.map(function(f){return '<span class="tt-flag">'+ttEsc(f)+'</span>';}).join('');
  }
  if(acts.length){
    h+='<div class="st" style="margin:14px 0 8px">المعالجة المقترحة</div>'+
       acts.map(function(a){return '<span class="tt-act">'+ttEsc(a)+'</span>';}).join('');
  }
  host.innerHTML=h;
}

function renderStudentCharts(data){
    // منطق رسم المخططات (يمكن تفصيله لاحقاً)
}

/* ── LEADERBOARD & POINTS ── */
async function loadLeaderboard(){
  // جلب الرصيد إذا كان المستخدم معلماً
  var uname = document.body.dataset.user;
  var month = new Date().toISOString().slice(0, 7);
  var d_bal = await api('/web/api/teacher-balance?username='+uname+'&month='+month);
  
  if(d_bal && d_bal.ok){
      var limit = d_bal.limit || 100;
      var used = d_bal.balance || 0;
      var rem = limit - used;
      if(rem < 0) rem = 0;
      
      var card = document.getElementById('lb-balance-card');
      var remEl = document.getElementById('lb-remaining');
      var barEl = document.getElementById('lb-balance-bar');
      var noteEl = document.getElementById('lb-balance-note');
      
      if(uname === 'admin') {
          if(card) card.style.display = 'none'; // المدير لا يحتاج لرؤية رصيده الخاص في هذا الكارت
      } else {
          if(card) {
              card.style.display = 'flex';
              if(remEl) remEl.textContent = rem;
              if(barEl) barEl.style.width = Math.max(0, Math.min(100, (rem/limit)*100)) + '%';
              if(noteEl) noteEl.innerHTML = 'الحد المسموح لك: ' + limit + ' نقطة شهرياً<br>تم استهلاك: ' + used;
              
              // تغيير لون البار إذا قارب على الانتهاء
              if(barEl) barEl.style.background = (rem <= limit * 0.2) ? '#f87171' : '#fff';
          }
      }
  }

  var d=await api('/web/api/leaderboard'); if(!d||!d.ok) return;
  document.getElementById('lb-table').innerHTML = d.rows.map(function(r, i){
    var icon = (i===0)?'🥇':(i===1)?'🥈':(i===2)?'🥉':'';
    return '<tr><td>'+(i+1)+' '+icon+'</td><td>'+r.name+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge bg" style="font-size:14px">'+r.points+' ⭐</span></td>'+
           '<td><button class="btn bsm bp2" onclick="showAnForLb(\''+r.student_id+'\')">تحليل</button></td></tr>';
  }).join('') || '<tr><td colspan="5" style="color:var(--mu);text-align:center">لا توجد بيانات حالياً</td></tr>';
}
function showAnForLb(sid){
  analyzeStudent(sid);
}
async function loadLbStus(){
  var cid = document.getElementById('lb-cls').value; if(!cid) return;
  var d = await api('/web/api/class-students/'+cid); if(!d||!d.ok) return;
  document.getElementById('lb-stu').innerHTML = '<option value="">اختر</option>' +
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}
async function addPointsManual(){
  var sid = document.getElementById('lb-stu').value;
  var pts = document.getElementById('lb-pts').value;
  var reason = document.getElementById('lb-reason').value;
  if(!sid||!pts){ alert('أكمل البيانات'); return; }
  ss('lb-st', '⏳ جارٍ المنح...', 'in');
  try {
      var r=await fetch('/web/api/points/add', {method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({student_id:sid, points:parseInt(pts), reason:reason})});
      var d=await r.json();
      if(d.ok){ 
          ss('lb-st', '✅ تم منح النقاط بنجاح — تم الخصم من رصيدك الشهري', 'ok'); 
          loadLeaderboard(); 
          document.getElementById('lb-pts').value = 5;
          document.getElementById('lb-reason').value = '';
      } else { ss('lb-st', '❌ '+(d.msg||'فشل'), 'er'); }
  } catch(e) { ss('lb-st', '❌ خطأ اتصال', 'er'); }
}

async function loadPointsAdminLogs(){
  var tb=document.getElementById('pc-logs-table-v2'); if(!tb) return;
  tb.innerHTML='<tr><td colspan="6" style="text-align:center;padding:15px">⏳ جارٍ التحميل...</td></tr>';
  var d=await api('/web/api/admin/points-logs-v2');if(!d||!d.ok){
    tb.innerHTML='<tr><td colspan="6" style="text-align:center;color:#ef4444;padding:15px">❌ فشل تحميل البيانات</td></tr>';
    return;
  }
  var logs = d.logs || [];
  if(logs.length===0){
    tb.innerHTML='<tr><td colspan="6" style="text-align:center;color:#64748b;padding:15px">لا توجد عمليات مسجلة حالياً</td></tr>';
    return;
  }
  tb.innerHTML=logs.map(function(r){
    var teacher = r.teacher_full_name || r.author_name || r.author_id || 'مدير';
    return '<tr><td style="font-size:12px">'+r.date+'</td><td style="font-weight:600">'+teacher+'</td><td>'+(r.student_name||'طالب')+' <small style="display:block;color:#94a3b8">'+(r.class_name||'-')+'</small></td>'+
           '<td><span class="badge bg" style="font-size:13px">+'+r.points+'</span></td><td style="font-size:12px;color:#475569">'+(r.reason||'-')+'</td>'+
           '<td><button class="btn bp3 bsm" onclick="deletePointsRecord('+r.id+')"><i class="fas fa-trash-alt"></i></button></td></tr>';
  }).join('');
}

async function loadTeachersUsage(){
  var tb=document.getElementById('pc-usage-table-v2'); if(!tb) return;
  tb.innerHTML='<tr><td colspan="5" style="text-align:center;padding:15px">⏳ جارٍ التحميل...</td></tr>';
  var month = document.getElementById('pc-month') ? document.getElementById('pc-month').value : new Date().toISOString().slice(0,7);
  var d=await api('/web/api/admin/points-usage-v2?month='+month);if(!d||!d.ok){
    tb.innerHTML='<tr><td colspan="5" style="text-align:center;color:#ef4444;padding:15px">❌ فشل تحميل البيانات</td></tr>';
    return;
  }
  var usage = d.usage || [];
  if(usage.length===0){
    tb.innerHTML='<tr><td colspan="5" style="text-align:center;color:#64748b;padding:15px">لا توجد بيانات لهذا الشهر</td></tr>';
    return;
  }
  tb.innerHTML=usage.map(function(r){
    var used = r.used || 0;
    var limit = r.limit || 100;
    var rem = r.remaining || 0;
    var pct = limit > 0 ? Math.min(100, (used/limit)*100) : 0;
    var color = pct > 90 ? '#ef4444' : (pct > 70 ? '#f59e0b' : '#10b981');
    var statusTxt = rem <= 0 ? 'منتهي' : (rem < 20 ? 'منخفض' : 'متوفر');
    var statusBg = rem <= 0 ? '#fee2e2' : (rem < 20 ? '#fef3c7' : '#dcfce7');
    var statusColor = rem <= 0 ? '#991b1b' : (rem < 20 ? '#92400e' : '#166534');
    
    return '<tr>' +
           '<td style="font-weight:700">'+(r.name||r.username)+'<br><small style="font-weight:normal;color:#64748b">'+(r.role==='activity_leader'?'رائد نشاط':'معلم')+'</small></td>' +
           '<td><b>'+used+'</b> / '+limit+'</td>' +
           '<td style="color:#16a34a; font-weight:bold">+' + (r.extra || 0) + '</td>' +
           '<td style="color:'+color+'; font-weight:900; font-size:15px">'+rem+'</td>' +
           '<td><span class="badge" style="background:'+statusBg+'; color:'+statusColor+'; font-size:11px; padding:3px 8px">'+statusTxt+'</span></td>' +
           '</tr>';
  }).join('');
}
async function savePointsSettings(){
  var lim=document.getElementById('pc-limit-cfg').value;if(!lim){alert('أدخل الحد');return;}
  var r=await fetch('/web/api/admin/points-settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({limit:parseInt(lim)})});
  var d=await r.json();if(d.ok){alert('✅ تم الحفظ');loadTeachersUsage();}
}
async function deletePointsRecord(id){
  if(!confirm('هل أنت متأكد من حذف هذا السجل؟ سيتم إعادة النقاط لرصيد المعلم.'))return;
  var r=await fetch('/web/api/admin/points-delete/'+id,{method:'DELETE'});
  var d=await r.json();if(d.ok){loadPointsAdminLogs();loadTeachersUsage();}
}
async function loadUsersForAdj(){
  var d=await api('/web/api/users');if(!d||!d.ok)return;
  var sel = document.getElementById('pc-adj-user'); if(!sel) return;
  var users = d.users || [];
  sel.innerHTML='<option value="">اختر مستخدماً</option>'+
    users.filter(u=>u.role!=='admin').map(u=>'<option value="'+u.username+'">'+u.full_name+' ('+u.role+')</option>').join('');
}
async function adjustUserPoints(){
  var u=document.getElementById('pc-adj-user').value;
  var p=document.getElementById('pc-adj-pts').value;
  var r=document.getElementById('pc-adj-reason').value;
  if(!u||!p){alert('أكمل البيانات');return;}
  var res=await fetch('/web/api/admin/points-adjust',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:u,points:parseInt(p),reason:r})});
  var d=await res.json();
  if(d.ok){alert('✅ تم زيادة الرصيد بنجاح');loadTeachersUsage();loadPointsAdminLogs();}else{alert('❌ '+d.msg);}
}


async function getPortalLink(sid){
  var st = document.getElementById('an-portal-st');
  st.textContent = '⏳ جاري التوليد...';
  var d = await api('/web/api/portal-link/'+sid);
  if(d && d.ok){
    st.innerHTML = '<a href="'+d.link+'" target="_blank" style="color:var(--pr);font-weight:700;margin-right:10px">🔗 فتح الرابط</a> ' +
                   '<button class="btn bsm bp1" onclick="navigator.clipboard.writeText(\''+d.link+'\');alert(\'تم نسخ الرابط\')">نسخ</button>';
  } else { st.textContent = '❌ فشل'; }
}

async function loadGradeAnalysis(){
  // عند فتح التبويب: حاول جلب آخر تحليل محفوظ
  var d=await api('/web/api/grade-analysis');
  if(d&&d.ok&&d.has_data&&d.html){
    renderGaHtml(d.html);
    ss('ga-st','📌 يتم عرض آخر تحليل محفوظ — ارفع ملفاً جديداً لتحديثه','ai');
  }
}
async function analyzeGrades(){
  var f=document.getElementById('ga-file').files[0];
  if(!f){ss('ga-st','اختر ملفاً أولاً','er');return;}
  ss('ga-st','⏳ جارٍ تحليل الملف بنفس محرّك التطبيق المكتبي...','ai');
  document.getElementById('ga-res').innerHTML='<div class="loading">⏳ جارٍ التحليل...</div>';
  document.getElementById('ga-summary').innerHTML='';
  var fd=new FormData();fd.append('file',f);
  try{
    var r=await fetch('/web/api/grade-analysis-upload',{method:'POST',body:fd});
    var d=await r.json();
    if(!d.ok){
      ss('ga-st','❌ '+(d.msg||'فشل التحليل'),'er');
      document.getElementById('ga-res').innerHTML='<div class="ab ae">❌ '+(d.msg||'فشل')+'</div>';
      return;
    }
    ss('ga-st','✅ تم تحليل '+d.students+' طالب','ok');
    document.getElementById('ga-summary').innerHTML='<div class="stat-cards">'+
      crd(d.students,'#1565C0','عدد الطلاب','👨‍🎓')+
      crd(d.average+'%','#2471A3','متوسط التحصيل','📊')+
      crd(d.pass_rate+'%',d.pass_rate>=70?'#27AE60':'#E67E22','نسبة النجاح','✅')+
      '</div>';
    renderGaHtml(d.html);
  }catch(e){
    ss('ga-st','❌ خطأ في الاتصال','er');
    document.getElementById('ga-res').innerHTML='<div class="ab ae">❌ خطأ في الاتصال</div>';
  }
}
function renderGaHtml(html){
  // عرض HTML في iframe لعزل الأنماط ومنع تعارضها مع الصفحة
  var box=document.getElementById('ga-res');
  box.innerHTML='<iframe id="ga-frame" style="width:100%;height:800px;border:1px solid var(--bd);border-radius:var(--rd);background:#fff" sandbox="allow-same-origin allow-modals allow-scripts allow-forms"></iframe>'+
    '<div style="margin-top:8px;text-align:left"><button class="btn bp4 bsm" onclick="printGaFrame()">🖨️ طباعة التقرير</button></div>';
  var iframe=document.getElementById('ga-frame');
  var doc=iframe.contentDocument||iframe.contentWindow.document;
  doc.open();
  doc.write('<!DOCTYPE html><html dir="rtl"><head><meta charset="UTF-8"><style>body{margin:0;font-family:Tahoma,Arial,sans-serif;direction:rtl}</style></head><body>'+html+'</body></html>');
  doc.close();
}
function printGaFrame(){
  // بدلاً من طباعة لوحة التحكم التفاعلية، نفتح رابط الطباعة المهيأ لـ A4 في نافذة جديدة
  var sub = "الكل";
  // يمكننا محاولة جلب الفلتر المختار مستقبلاً إذا أضفنا اختيار مادة في الويب
  window.open('/web/api/grade-analysis-print?subject=' + encodeURIComponent(sub), '_blank');
}

/* ── REPORT HELPERS ── */
async function loadClassReport(){
  var cid=document.getElementById('tr-cls').value;
  var sem=document.getElementById('tr-sem').value;
  var box=document.getElementById('tr-res');
  ss('tr-st','⏳ جارٍ التحميل...','ai');
  if(box)box.innerHTML='<div class="loading">⏳</div>';
  try{
    var url='/web/api/class-report?semester='+encodeURIComponent(sem);
    if(cid) url+='&class_id='+encodeURIComponent(cid);
    var d=await api(url);
    if(!d||!d.ok){ss('tr-st','❌ '+((d&&d.msg)||'فشل'),'er');if(box)box.innerHTML='';return;}
    ss('tr-st','','');
    var title=cid?(d.class_name||cid):'جميع الفصول';
    var html='<div class="section"><div class="st">الفصل الدراسي '+(sem==='1'?'الأول':sem==='2'?'الثاني':'الثالث')+' — '+title+'</div></div>'+
      '<div class="stat-cards">'+
      crd(d.students||0,'#1565C0','عدد الطلاب','👨‍🎓')+
      crd(d.total_absences||0,'#C62828','إجمالي الغياب','🔴')+
      crd(d.total_tardiness||0,'#E65100','إجمالي التأخر','⏰')+
      crd((d.avg_absent_per_student||0).toFixed(1),'#7c3aed','متوسط الغياب/طالب','📊')+
      '</div>';
    html+='<div class="section"><div class="st">الطلاب مرتبون حسب الغياب</div><div class="tw"><table><thead><tr><th>#</th><th>الطالب</th><th>الفصل</th><th>أيام الغياب</th><th>التأخر</th></tr></thead><tbody>';
    (d.rows||[]).forEach(function(r,i){
      html+='<tr><td>'+(i+1)+'</td><td>'+r.name+'</td><td>'+(r.class_name||'')+'</td><td>'+r.absences+'</td><td>'+r.tardiness+'</td></tr>';
    });
    html+='</tbody></table></div></div>';
    if(box)box.innerHTML=html;
  }catch(e){ss('tr-st','❌ خطأ في الاتصال','er');if(box)box.innerHTML='';}
}
async function addStudentManual(){
  var id=document.getElementById('as-id').value.trim();
  var name=document.getElementById('as-name').value.trim();
  var cls=document.getElementById('as-cls').value;
  var phone=document.getElementById('as-phone').value.trim();
  var level=document.getElementById('as-level').value;
  if(!id||!name||!cls){ss('as-st','أكمل الحقول المطلوبة (الرقم، الاسم، الفصل)','er');return;}
  try{
    var r=await fetch('/web/api/add-student',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({student_id:id,name:name,class_id:cls,phone:phone,level:level})});
    var d=await r.json();
    ss('as-st',d.ok?'✅ تمت الإضافة بنجاح':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
    if(d.ok){
      document.getElementById('as-id').value='';
      document.getElementById('as-name').value='';
      document.getElementById('as-phone').value='';
    }
  }catch(e){ss('as-st','❌ خطأ في الاتصال','er');}
}
async function importExcel(){
  var f=document.getElementById('as-xl-file').files[0];
  if(!f){ss('as-xl-st','اختر ملفاً','er');return;}
  ss('as-xl-st','⏳ جارٍ الاستيراد...','ai');
  var fd=new FormData();fd.append('file',f);fd.append('mode','generic');
  try{
    var r=await fetch('/web/api/import-students',{method:'POST',body:fd});
    var d=await r.json();
    ss('as-xl-st',d.ok?('✅ تم استيراد '+(d.count||0)+' طالباً'):('❌ '+(d.msg||'فشل')),d.ok?'ok':'er');
    if(d.ok)document.getElementById('as-xl-file').value='';
  }catch(e){ss('as-xl-st','❌ خطأ في الاتصال','er');}
}
/* ── استيراد نور بمعاينة — لا يُكتب شيء قبل موافقتك ── */
var _npToken=null;
function _npChip(n,txt,color){
  return '<span style="display:inline-block;padding:5px 11px;border-radius:20px;font-size:12px;'+
         'font-weight:700;background:'+color+'22;color:'+color+'">'+txt+': '+n+'</span>';
}
function _npTable(title,rows,heads,fn){
  var h='<div style="margin-bottom:14px"><div style="font-weight:700;margin-bottom:6px">'+title+
        ' <span style="color:#6B7280;font-weight:400">('+rows.length+')</span></div>'+
        '<div class="tw"><table><thead><tr>';
  heads.forEach(function(x){h+='<th>'+x+'</th>';});
  h+='</tr></thead><tbody>';
  rows.slice(0,300).forEach(function(x){
    h+='<tr>'+fn(x).map(function(v){return '<td>'+(v===''||v==null?'—':v)+'</td>';}).join('')+'</tr>';
  });
  if(rows.length>300)h+='<tr><td colspan="'+heads.length+'" style="color:#6B7280">…و'+(rows.length-300)+' غيرهم</td></tr>';
  return h+'</tbody></table></div></div>';
}
async function previewNoor(){
  var fi=document.getElementById('as-noor-file');
  var f=fi.files[0];
  if(!f){ss('as-noor-st','اختر ملف نور أولاً','er');return;}
  ss('as-noor-st','⏳ جارٍ تحليل الملف ومقارنته بالكشف الحالي...','ai');
  document.getElementById('np-wrap').style.display='none';
  var fd=new FormData();fd.append('file',f);
  try{
    var r=await fetch('/web/api/import-students/preview',{method:'POST',body:fd});
    var d=await r.json();
    if(!d.ok){ss('as-noor-st','❌ '+(d.msg||'تعذّر التحليل'),'er');return;}
    _npToken=d.token;
    ss('as-noor-st','✅ تم التحليل — راجع التغييرات ثم طبّقها','ok');
    var c=d.counts||{};
    document.getElementById('np-sum').innerHTML=
      _npChip(c.current||0,'الكشف الحالي','#1565C0')+
      _npChip(c.in_file||0,'في الملف','#1565C0')+
      _npChip(c.moved||0,'سيُنقل لصف آخر','#E06A0C')+
      _npChip(c.added||0,'جديد','#059669')+
      _npChip(c.removed||0,'ليس في الملف','#B91C1C')+
      _npChip(c.academic_kept||0,'رقم أكاديمي محفوظ','#059669');
    var h='';
    if((d.moved||[]).length)h+=_npTable('🔄 طلاب سيُنقلون إلى صف/فصل آخر',d.moved,
      ['الطالب','الرقم الأكاديمي','من','إلى'],
      function(x){return [x.name,x.academic_no,x.from,x.to];});
    if((d.added||[]).length)h+=_npTable('➕ طلاب جدد سيُضافون',d.added,
      ['الطالب','رقم الهوية','الفصل'],
      function(x){return [x.name,x.id,x.to];});
    if((d.removed||[]).length)h+=_npTable('⚠️ في الكشف الحالي وليسوا في الملف',d.removed,
      ['الطالب','الرقم الأكاديمي','الفصل الحالي'],
      function(x){return [x.name,x.academic_no,x.from];});
    if(!h)h='<div class="ab ai">لا تغييرات — الملف مطابق للكشف الحالي.</div>';
    if((d.notes||[]).length)h+='<div class="ab ai" style="margin-top:10px">'+
      d.notes.map(function(n){return String(n).replace(/\n/g,'<br>');}).join('<br>')+'</div>';
    document.getElementById('np-lists').innerHTML=h;
    document.getElementById('np-wrap').style.display='';
  }catch(e){ss('as-noor-st','❌ خطأ في الاتصال','er');}
}
function cancelNoorImport(){
  _npToken=null;
  document.getElementById('np-wrap').style.display='none';
  ss('as-noor-st','أُلغيت المعاينة — لم يتغيّر شيء','ai');
}
async function applyNoorImport(){
  if(!_npToken){ss('np-st','لا توجد معاينة سارية — أعد رفع الملف','er');return;}
  var rm=document.getElementById('np-rm').checked;
  if(rm&&!confirm('سيُحذف الطلاب غير الموجودين في الملف من الكشف نهائياً. متابعة؟'))return;
  ss('np-st','⏳ جارٍ التطبيق...','ai');
  try{
    var r=await fetch('/web/api/import-students/apply',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({token:_npToken,
        apply_moves:document.getElementById('np-moves').checked,
        add_new:document.getElementById('np-add').checked,
        generate_numbers:document.getElementById('np-gen').checked,
        remove_missing:rm})});
    var d=await r.json();
    if(!d.ok){ss('np-st','❌ '+(d.msg||'فشل التطبيق'),'er');return;}
    ss('np-st','✅ تم — نُقل '+(d.moved||0)+' · أُضيف '+(d.added||0)+
       ' · وُلّد '+(d.numbers_generated||0)+' رقماً للجدد'+
       ((d.removed||0)?(' · حُذف '+d.removed):'')+' · الإجمالي '+(d.total||0),'ok');
    _npToken=null;
    document.getElementById('as-noor-file').value='';
    document.getElementById('np-wrap').style.display='none';
    if(typeof loadStudents==='function')loadStudents();
  }catch(e){ss('np-st','❌ خطأ في الاتصال','er');}
}

/* ── تحديث الجوالات من نور — الجوال وحده يتغيّر، والرقم الأكاديمي كما هو ── */
var _phToken=null;
async function previewPhones(){
  var f=document.getElementById('phup-file').files[0];
  if(!f){ss('phup-st','اختر ملف نور أولاً','er');return;}
  ss('phup-st','⏳ جارٍ مقارنة الجوالات بالكشف...','ai');
  document.getElementById('phup-wrap').style.display='none';
  var fd=new FormData();fd.append('file',f);
  try{
    var r=await fetch('/web/api/phones-update/preview',{method:'POST',body:fd});
    var d=await r.json();
    if(!d.ok){ss('phup-st','❌ '+(d.msg||'تعذّر التحليل'),'er');return;}
    _phToken=d.token;
    var c=d.counts||{};
    document.getElementById('phup-sum').innerHTML=
      _npChip(c.change||0,'سيتغيّر جواله','#E06A0C')+
      _npChip(c.same||0,'مطابق','#059669')+
      _npChip(c.file_empty||0,'فارغ في الملف (يبقى كما هو)','#6B7280')+
      _npChip(c.not_in_file||0,'في الكشف وليس في الملف','#6B7280')+
      _npChip(c.not_in_list||0,'في الملف وليس في الكشف (لا يُضاف)','#6B7280');
    var rows=d.changes||[];
    document.getElementById('phup-list').innerHTML=rows.length?
      _npTable('📱 الجوالات التي ستتغيّر',rows,['الطالب','الفصل','الجوال الحالي','الجوال الجديد'],
        function(x){return [x.name,x.class_name,x.old,x.new];}):
      '<div class="ab ai">لا تغيير — جوالات الملف مطابقة للكشف.</div>';
    document.getElementById('phup-wrap').style.display='';
    ss('phup-st',rows.length?'✅ راجع التغييرات ثم طبّقها':'لا تغيير','ok');
  }catch(e){ss('phup-st','❌ خطأ في الاتصال','er');}
}
async function applyPhones(){
  if(!_phToken){ss('phup-st','لا توجد معاينة سارية — أعد رفع الملف','er');return;}
  ss('phup-st','⏳ جارٍ التطبيق...','ai');
  try{
    var r=await fetch('/web/api/phones-update/apply',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({token:_phToken})});
    var d=await r.json();
    _phToken=null;
    if(!d.ok){ss('phup-st','❌ '+(d.msg||'فشل التطبيق'),'er');return;}
    ss('phup-st','✅ تم تحديث '+(d.updated||0)+' جوالاً — ولم يتغيّر شيءٌ غيره','ok');
    document.getElementById('phup-wrap').style.display='none';
    document.getElementById('phup-file').value='';
    if(typeof loadStudents==='function')loadStudents();
  }catch(e){ss('phup-st','❌ خطأ في الاتصال','er');}
}
function cancelPhones(){
  _phToken=null;
  document.getElementById('phup-wrap').style.display='none';
  ss('phup-st','أُلغيت المعاينة — لم يتغيّر شيء','ai');
}

/* ── تقرير الرسائل المُرسَلة ── */
function mrQuick(back){
  var to=new Date(),fr=new Date();fr.setDate(fr.getDate()-back);
  var f=function(d){return d.toISOString().slice(0,10);};
  document.getElementById('mr-from').value=f(fr);
  document.getElementById('mr-to').value=f(to);
  loadMsgReport();
}
function _mrCard(label,val,color){
  return '<div style="flex:1;min-width:120px;background:#fff;border:1px solid #E5E9F0;'+
    'border-radius:12px;padding:12px 14px;text-align:center">'+
    '<div style="font-size:22px;font-weight:800;color:'+color+'">'+val+'</div>'+
    '<div style="font-size:12px;color:#6B7280;margin-top:2px">'+label+'</div></div>';
}
async function loadMsgReport(){
  var fr=document.getElementById('mr-from').value,to=document.getElementById('mr-to').value;
  if(!fr||!to){mrQuick(6);return;}
  ss('mr-st','⏳ جارٍ التحميل...','ai');
  var q='/web/api/messages-report?date_from='+fr+'&date_to='+to+
        '&message_type='+encodeURIComponent(document.getElementById('mr-type').value)+
        '&status='+encodeURIComponent(document.getElementById('mr-status').value)+
        '&class_id='+encodeURIComponent(document.getElementById('mr-cls').value);
  var d=await api(q);
  if(!d||!d.ok){ss('mr-st','❌ '+((d&&d.msg)||'تعذّر التحميل'),'er');return;}
  ss('mr-st','','ai');
  var s=d.summary||{},ab=s.absence||{},td=s.tardiness||{};
  var h='<div class="section"><div style="display:flex;gap:10px;flex-wrap:wrap">'+
    _mrCard('إجمالي الرسائل',s.total||0,'#1565C0')+
    _mrCard('وصلت',s.success||0,'#059669')+
    _mrCard('فشلت',s.failed||0,'#B91C1C')+
    _mrCard('رسائل الغياب',ab.total||0,'#7C3AED')+
    _mrCard('رسائل التأخر',td.total||0,'#E06A0C')+
    '</div>';
  if((s.total||0)===0){
    h+='<div class="ab ai" style="margin-top:12px">لا توجد رسائل مُسجّلة في هذه المدة. '+
       'التسجيل يبدأ من أول إرسال بعد هذا التحديث.</div></div>';
    document.getElementById('mr-out').innerHTML=h;return;
  }
  h+='<div style="margin-top:10px;font-size:13px;color:#475569">'+
     'الغياب: وصلت <b>'+(ab.success||0)+'</b> · فشلت <b>'+(ab.failed||0)+'</b> — '+
     'التأخر: وصلت <b>'+(td.success||0)+'</b> · فشلت <b>'+(td.failed||0)+'</b></div></div>';
  if((d.days||[]).length>1){
    h+='<div class="section"><h3 style="margin:0 0 8px;font-size:14px;color:#0C2E56">حسب اليوم</h3>'+
       '<div class="tw"><table><thead><tr><th>التاريخ</th><th>وصلت</th><th>فشلت</th></tr></thead><tbody>';
    d.days.forEach(function(x){
      h+='<tr><td>'+x.date+'</td><td style="color:#059669">'+x.success+'</td>'+
         '<td style="color:'+(x.failed?'#B91C1C':'#9CA3AF')+'">'+x.failed+'</td></tr>';});
    h+='</tbody></table></div></div>';
  }
  var TY={absence:'غياب',tardiness:'تأخر',reward:'تحفيز',contact_confirm:'تأكيد الرقم'};
  h+='<div class="section"><h3 style="margin:0 0 8px;font-size:14px;color:#0C2E56">التفاصيل</h3>'+
     '<div class="tw"><table><thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th>'+
     '<th>النوع</th><th>الجوال</th><th>الحالة</th><th>السبب</th></tr></thead><tbody>';
  (d.rows||[]).forEach(function(r){
    var okv=String(r.status||'').toLowerCase();
    // ‏outcome من الخادم: «فشل: …» من المكتبي كان يظهر «وصلت» لأنه ليس Failed حرفياً
    var oc=r.outcome||'';
    var bad=oc?(oc==='failed'||oc==='unsure'):(okv==='failed'||okv==='fail'||okv==='error'||okv==='');
    var col=oc==='unsure'?'#B45309':(bad?'#B91C1C':'#059669');
    var lab=oc==='unsure'?'لم يُتأكد':(bad?'فشلت':'وصلت');
    h+='<tr><td>'+(r.date||'')+'</td><td>'+(r.student_name||'')+'</td>'+
       '<td>'+(r.class_name||'—')+'</td>'+
       '<td>'+(TY[r.message_type]||r.message_type||'—')+(r.template_used==='biometric'?' (البصمة)':'')+'</td>'+
       '<td>'+(r.phone||'—')+'</td>'+
       '<td style="color:'+col+';font-weight:700">'+
         lab+'</td>'+
       '<td style="font-size:12px;color:#6B7280">'+(r.detail||'')+'</td></tr>';
  });
  h+='</tbody></table></div>';
  if(d.truncated)h+='<div style="margin-top:8px;color:#6B7280;font-size:12px">'+
    'عُرضت أول ١٠٠٠ رسالة فقط — ضيّق المدة لعرض الباقي.</div>';
  h+='</div>';
  document.getElementById('mr-out').innerHTML=h;
}
/* ── أرقام تحتاج تصحيحاً في نور ── */
/* المفاتيح لاتينية — تصل من JSON ولا يُؤنَّث، والتسميات عربية هنا
   ليُؤنّثها الوسيط في مدارس البنات (نفس قاعدة _WA_SRC). */
var _BADKIND={no_whatsapp:'لا واتساب على الرقم', missing:'لا يوجد رقم',
              bad_format:'رقم غير صالح'};
var _BADCOLOR={no_whatsapp:'#B45309', missing:'#B91C1C', bad_format:'#6D28D9'};
function bnEsc(s){
  return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
async function loadBadNumbers(){
  ss('mr-st','⏳ جارٍ الفحص...','ai');
  var d=await api('/web/api/messages-report/bad-numbers?days=30');
  if(!d||!d.ok){ss('mr-st','❌ '+((d&&d.msg)||'تعذّر الفحص'),'er');return;}
  ss('mr-st','','ai');
  var h='<div class="section"><h3 style="margin:0 0 4px;color:#0C2E56">🔧 أرقام تحتاج تصحيحاً في نور</h3>'+
        '<div style="color:#6B7280;font-size:12.5px;margin-bottom:12px">'+
        'كل رقم مرّة واحدة خلال آخر ٣٠ يوماً. استُبعد من وصلته رسالة واحدة على الأقل.</div>';
  if(!d.rows.length){
    h+='<div style="padding:16px;background:#ECFDF5;border-radius:8px;color:#065F46">'+
       '✅ لا يوجد رقم معطوب — كل أرقام أولياء الأمور تعمل.</div></div>';
    document.getElementById('mr-out').innerHTML=h;return;
  }
  var c=d.counts||{};
  h+='<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px">';
  Object.keys(_BADKIND).forEach(function(k){
    if(!c[k])return;
    h+='<div style="padding:8px 14px;border-radius:8px;background:#F8FAFC;'+
       'border-right:3px solid '+_BADCOLOR[k]+'"><b style="font-size:17px">'+c[k]+
       '</b> <span style="font-size:12px;color:#6B7280">'+_BADKIND[k]+'</span></div>';
  });
  h+='</div><div class="tw"><table><thead><tr>'+
     '<th>#</th><th>الطالب</th><th>الفصل</th><th>الجوال</th>'+
     '<th>المشكلة</th><th>مرات الفشل</th><th>آخر محاولة</th></tr></thead><tbody>';
  d.rows.forEach(function(r,i){
    h+='<tr><td>'+(i+1)+'</td><td>'+bnEsc(r.student_name)+'</td>'+
       '<td>'+bnEsc(r.class_name)+'</td>'+
       '<td style="direction:ltr;text-align:right">'+(r.phone||'—')+'</td>'+
       '<td style="color:'+(_BADCOLOR[r.kind]||'#6B7280')+';font-weight:700">'+
         bnEsc(_BADKIND[r.kind]||r.kind)+'</td>'+
       '<td>'+r.fails+'</td><td style="font-size:12px">'+(r.last_date||'')+'</td></tr>';
  });
  h+='</tbody></table></div>'+
     '<div style="margin-top:10px;font-size:12.5px;color:#6B7280">'+
     'صحّح هذه الأرقام في نور ثم أعد استيراد ملف الطلاب — أو عدّلها من «إدارة الطلاب».</div></div>';
  document.getElementById('mr-out').innerHTML=h;
}
function printMsgReport(){
  var o=document.getElementById('mr-out');
  if(!o||!o.innerHTML.trim()){alert('اعرض التقرير أولاً');return;}
  var w=window.open('','_blank');
  w.document.write('<html dir="rtl"><head><meta charset="utf-8"><title>تقرير الرسائل</title>'+
    '<style>body{font-family:Tahoma;padding:18px}table{width:100%;border-collapse:collapse;font-size:12px}'+
    'th,td{border:1px solid #ccc;padding:5px;text-align:right}th{background:#eef3f9}'+
    'h2{color:#0C2E56}</style></head><body><h2>تقرير الرسائل المُرسَلة</h2>'+
    '<div>من '+document.getElementById('mr-from').value+' إلى '+
    document.getElementById('mr-to').value+'</div>'+o.innerHTML+'</body></html>');
  w.document.close();w.focus();w.print();
}

/* ── إدارة المعلمين ── */
var _teachersRec=[];
async function importStaffFile(){
  var fi=document.getElementById('tm-file');
  var f=fi&&fi.files[0];
  if(!f){ss('tm-imp-st','اختر ملف نور أولاً','er');return;}
  ss('tm-imp-st','⏳ جارٍ قراءة الملف...','ai');
  var fd=new FormData(); fd.append('file',f);
  try{
    var r=await fetch('/web/api/teachers/import',{method:'POST',body:fd});
    var d=await r.json();
    if(!d.ok){ss('tm-imp-st','❌ '+(d.msg||'تعذّر الاستيراد'),'er');return;}
    var c=d.counts||{};
    ss('tm-imp-st','✅ '+(d.job?('ملف '+d.job+': '):'')+
      'قُرئ '+d.in_file+' — أُضيف '+d.added+' وحُدِّث '+d.updated+
      ' · الطاقم الآن '+d.total+
      ' ('+(c.teacher||0)+' معلم، '+(c.staff||0)+' إداري، '+
      (c.counselor||0)+' موجه)','ok');
    fi.value='';
    _teachersRec=[];
    var dd=await api('/web/api/teachers');
    _teachersRec=(dd&&dd.ok)?(dd.teachers||[]):[];
    renderTeachersTbl();
  }catch(e){ss('tm-imp-st','❌ خطأ في الاتصال','er');}
}
async function loadTeachersMgmt(){
  var host=document.getElementById('tab-teachers_mgmt');
  var body=document.getElementById('tm-screen');
  if(host&&body&&body.parentNode!==host)host.appendChild(body);
  var d=await api('/web/api/teachers');
  _teachersRec=(d&&d.ok)?(d.teachers||[]):[];
  tmSetJob('teacher');
}
/* تبويب «إدارة الإداريين» — الشاشة نفسها بمُرشِّح مختلف. لا تكرار
   للنموذج ولا للجدول: النسختان كانتا ستفترقان عند أول تعديل. */
async function loadAdminsMgmt(){
  var host=document.getElementById('tab-admins_mgmt');
  var body=document.getElementById('tm-screen');
  if(host&&body&&body.parentNode!==host)host.appendChild(body);
  var d=await api('/web/api/teachers');
  _teachersRec=(d&&d.ok)?(d.teachers||[]):[];
  tmSetJob('staff');
}
/* ⚠️ مفاتيح لاتينية فقط. المفتاح العربي يُعيد التأنيث كتابته في
   مدارس البنات فيصير مفتاحاً لا وجود له، وتظهر القائمة بلا أسماء.
   الواجهة ترفق name/phone/subject/job لهذا السبب. */
function _tName(t){return String((t&&(t.name||t.full_name))||'').trim();}
/* ⚠️ الرمز لاتيني عمداً. التصنيف بنصّ عربي داخل الشيفرة يكسره
   التأنيث في مدارس البنات: 'اداري' تصير 'ادارية' فلا تُطابق البيانات.
   الواجهة ترسل job_code جاهزاً. والتسميات أدناه عربية بالمذكّر —
   وهذه يُراد تأنيثها عند العرض، فتبقى كما هي. */
var _JOB_LABEL = {teacher:'معلم', staff:'إداري', counselor:'موجه طلابي'};
var _JOB_COLOR = {teacher:'#065f46', staff:'#2563eb', counselor:'#059669'};
function _tJob(t){
  var c=(t&&t.job_code)||'';
  return (c==='staff'||c==='counselor')?c:'teacher';
}
var _tmJobFilter='';
function tmSetJob(j){
  _tmJobFilter=j;
  var box=document.getElementById('tm-jobs');
  if(box)Array.prototype.forEach.call(box.children,function(b){
    b.className='btn bsm '+(b.getAttribute('data-j')===j?'bp1':'bp2');});
  renderTeachersTbl();
}
function renderTeachersTbl(){
  var tb=document.getElementById('tm-table');if(!tb)return;
  var qe=document.getElementById('tm-q');
  var q=((qe&&qe.value)||'').toLowerCase();
  var arr=_teachersRec.filter(function(t){
    if(_tmJobFilter&&_tJob(t)!==_tmJobFilter)return false;
    if(!q)return true;
    return _tName(t).toLowerCase().indexOf(q)>=0||
           String((t&&t.subject)||'').toLowerCase().indexOf(q)>=0;
  });
  tb.innerHTML=arr.map(function(t,i){
    var n=_tName(t),p=String((t&&t.phone)||''),s=String((t&&t.subject)||'');
    var j=_tJob(t), jl=_JOB_LABEL[j]||j;
    var esc=n.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
    return '<tr><td>'+(i+1)+'</td><td>'+n+'</td>'+
      '<td><span class="badge" style="background:'+_JOB_COLOR[j]+'22;color:'+_JOB_COLOR[j]+'">'+jl+'</span></td>'+
      '<td>'+(p||'—')+'</td><td>'+(s||'—')+'</td>'+
      '<td><button class="btn bp2 bsm" onclick="editTeacherRec(\''+esc+'\')">✏️ تعديل</button> '+
      '<button class="btn bp2 bsm" style="background:#FEE2E2;color:#B91C1C" onclick="delTeacherRec(\''+esc+'\')">🗑️</button></td></tr>';
  }).join('')||'<tr><td colspan="6" style="color:#9CA3AF">لا يوجد أحد بهذه الوظيفة — استورد ملف نور أو أضف يدوياً أعلاه</td></tr>';
  var sm=document.getElementById('tm-sum');
  if(sm){
    var c={teacher:0,staff:0,counselor:0};
    _teachersRec.forEach(function(t){c[_tJob(t)]++;});
    sm.innerHTML='<span class="badge bb">'+arr.length+' معروضاً</span> '+
      '<span class="badge" style="background:#065f4622;color:#065f46">'+c.teacher+' معلم</span> '+
      '<span class="badge" style="background:#2563eb22;color:#2563eb">'+c.staff+' إداري</span> '+
      '<span class="badge" style="background:#05966922;color:#059669">'+c.counselor+' موجه</span>';
  }
}
function editTeacherRec(name){
  var t=null;
  for(var i=0;i<_teachersRec.length;i++){if(_tName(_teachersRec[i])===name){t=_teachersRec[i];break;}}
  if(!t)return;
  document.getElementById('tm-name').value=name;
  document.getElementById('tm-phone').value=t.phone||'';
  document.getElementById('tm-subject').value=t.subject||'';
  document.getElementById('tm-nid').value=t.nid||'';
  var jb=document.getElementById('tm-job');if(jb)jb.value=_tJob(t);
  document.getElementById('tm-orig').value=name;
  ss('tm-st','✏️ تعديل: '+name+' — عدّل الحقول ثم احفظ','ai');
}
function resetTeacherForm(){
  ['tm-name','tm-phone','tm-subject','tm-nid','tm-orig'].forEach(function(id){
    var e=document.getElementById(id);if(e)e.value='';});
  var jb=document.getElementById('tm-job');
  // الوظيفة تعود إلى المُرشَّح المعروض — من يفتح «الإداريات» يضيف إدارية
  if(jb)jb.value=_tmJobFilter||'teacher';
  ss('tm-st','','ai');
}
async function saveTeacherRec(){
  var name=(document.getElementById('tm-name').value||'').trim();
  if(!name){ss('tm-st','اسم المعلم مطلوب','er');return;}
  ss('tm-st','⏳ جارٍ الحفظ...','ai');
  try{
    var r=await fetch('/web/api/teachers/save',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name:name,
        phone:document.getElementById('tm-phone').value,
        subject:document.getElementById('tm-subject').value,
        national_id:document.getElementById('tm-nid').value,
        job:(document.getElementById('tm-job')||{}).value||'',
        original:document.getElementById('tm-orig').value})});
    var d=await r.json();
    if(!d.ok){ss('tm-st','❌ '+(d.msg||'خطأ'),'er');return;}
    ss('tm-st',d.created?'✅ أُضيف السجل':'✅ حُفظ التعديل','ok');
    resetTeacherForm();loadTeachersMgmt();
  }catch(e){ss('tm-st','❌ خطأ في الاتصال','er');}
}
async function delTeacherRec(name){
  if(!confirm('حذف المعلم «'+name+'» من قائمة المعلمين؟'))return;
  try{
    var r=await fetch('/web/api/teachers/delete',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name})});
    var d=await r.json();
    ss('tm-st',d.ok?'✅ حُذف المعلم':('❌ '+(d.msg||'خطأ')),d.ok?'ok':'er');
    if(d.ok)loadTeachersMgmt();
  }catch(e){ss('tm-st','❌ خطأ في الاتصال','er');}
}

/* ── NOTES ── */
function renderNotes(){
  var cols={info:'#DBEAFE',warning:'#FEF3C7',task:'#DCFCE7'};var ics={info:'ℹ️',warning:'⚠️',task:'✅'};
  document.getElementById('qn-list').innerHTML=_notes.length
    ?_notes.map(function(n,i){return '<div style="display:flex;align-items:start;gap:10px;padding:12px;background:'+(cols[n.type]||'#F8FAFF')+';border-radius:8px;margin-bottom:8px">'+
        '<span style="font-size:18px">'+(ics[n.type]||'📝')+'</span>'+
        '<div style="flex:1"><div style="font-size:13px">'+n.text+'</div>'+
        '<div style="font-size:11px;color:var(--mu);margin-top:4px">'+n.date+'</div></div>'+
        '<button onclick="delNote('+i+')" style="background:none;border:none;cursor:pointer;color:#94A3B8;font-size:18px">×</button></div>';}).join('')
    :'<p style="color:#94A3B8;text-align:center;padding:30px">لا توجد ملاحظات</p>';
}
function addNote(){
  var text=document.getElementById('qn-text').value.trim();var type=document.getElementById('qn-type').value;
  if(!text)return;_notes.unshift({text:text,type:type,date:new Date().toLocaleString('ar-SA')});
  try{localStorage.setItem('darb_notes',JSON.stringify(_notes));}catch(e){}
  document.getElementById('qn-text').value='';renderNotes();
}
function delNote(i){_notes.splice(i,1);try{localStorage.setItem('darb_notes',JSON.stringify(_notes));}catch(e){}renderNotes();}

/* ── UTILITIES ── */
function exportTbl(id,name){
  var tb=document.getElementById(id);if(!tb)return;
  var rows=Array.from(tb.querySelectorAll('tr')).map(function(tr){
    return Array.from(tr.querySelectorAll('th,td')).map(function(td){return td.textContent.trim();}).join('\t');}).join('\n');
  var b=new Blob(['\uFEFF'+rows],{type:'text/plain;charset=utf-8'});
  var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=name+'_'+today+'.txt';a.click();
}
function printSec(id){
  var c=document.getElementById(id);if(!c)return;
  var w=window.open('','_blank');w.document.write('<html dir="rtl"><head><meta charset="UTF-8"><title>طباعة</title></head><body>'+c.innerHTML+'</body></html>');
  w.print();w.close();
}

/* ── ACADEMIC INQUIRIES ── */
async function loadCounselorInquiries(){
  var d=await api('/web/api/academic-inquiries');
  if(!d||!d.ok)return;
  document.getElementById('coinq-tbl').innerHTML=(d.rows||[]).map(function(r){
    var st = r.status==='جديد'?'<span class="badge bo">جديد - بانتظار المعلم</span>':'<span class="badge bg">تم الرد</span>';
    return '<tr><td>'+r.inquiry_date+'</td><td>'+r.teacher_name+'</td><td>'+r.class_name+'</td><td>'+r.subject+'</td><td>'+st+'</td>'+
    '<td><button class="btn bp1 bsm" onclick="viewInqDetails('+r.id+',true)">الرد</button></td></tr>';
  }).join('')||'<tr><td colspan="6" style="text-align:center;color:var(--mu)">لا توجد خطابات</td></tr>';
  
  // load teachers drop down
  var dt=await api('/web/api/teachers');
  if(dt&&dt.ok){
     document.getElementById('coinq-teacher').innerHTML='<option value="">اختر المعلم</option>'+
       dt.teachers.map(function(t){var n=(t&&(t.name||t.full_name))||'';return '<option value="'+n+'">'+n+'</option>';}).join('');
  }
}

async function sendCounselorInquiry(){
  var tSel=document.getElementById('coinq-teacher');
  var teacher_uname = tSel.value;
  var teacher_name = tSel.options[tSel.selectedIndex]?tSel.options[tSel.selectedIndex].text:'';
  var date = document.getElementById('coinq-date').value;
  var class_name = document.getElementById('coinq-class').value;
  var subject = document.getElementById('coinq-subject').value;
  var student_name = document.getElementById('coinq-student').value;
  if(!teacher_uname || !class_name || !subject){
    ss('coinq-st','أكمل البيانات المطلوبة (المعلم، الفصل، المادة)','er'); return;
  }
  var r = await fetch('/web/api/create-academic-inquiry',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({
      inquiry_date:date, teacher_username:teacher_uname, teacher_name:teacher_name,
      class_name:class_name, subject:subject, student_name:student_name
    })});
  var d=await r.json();
  ss('coinq-st',d.ok?'✅ تم إرسال الخطاب للمعلم':'❌ '+(d.msg||'خطأ'),d.ok?'ok':'er');
  if(d.ok){
    document.getElementById('coinq-class').value='';
    document.getElementById('coinq-subject').value='';
    document.getElementById('coinq-student').value='الكل';
    loadCounselorInquiries();
  }
}

async function loadTeacherInquiries(){
  var d=await api('/web/api/academic-inquiries');
  if(!d||!d.ok)return;
  document.getElementById('tfinq-tbl').innerHTML=(d.rows||[]).map(function(r){
    var st = r.status==='جديد'?'<span class="badge bo">جديد</span>':'<span class="badge bg">تم الرد</span>';
    var btn = r.status==='جديد'? '<button class="btn bp1 bsm" onclick="openTeacherInquiryReply('+r.id+')">رد على الاستفسار</button>'
           : '<button class="btn bp4 bsm" onclick="viewInqDetails('+r.id+',false)">التفاصيل</button>';
    return '<tr><td>'+r.inquiry_date+'</td><td>'+r.class_name+'</td><td>'+r.subject+'</td><td>'+r.student_name+'</td><td>'+st+'</td>'+
    '<td>'+btn+'</td></tr>';
  }).join('')||'<tr><td colspan="6" style="text-align:center;color:var(--mu)">لا توجد خطابات مرسلة لك</td></tr>';
}

function openTeacherInquiryReply(id){
  document.getElementById('tfinq-id').value = id;
  document.getElementById('tfinq-reasons').value = '';
  document.getElementById('tfinq-evidence').value = '';
  document.getElementById('tfinq-file').value = '';
  document.getElementById('tfinq-st').innerHTML = '';
  document.getElementById('tfinq-reply-form').style.display = 'block';
  document.getElementById('tfinq-reply-form').scrollIntoView();
}

async function submitTeacherInquiryReply(){
  var id = document.getElementById('tfinq-id').value;
  var reasons = document.getElementById('tfinq-reasons').value;
  var evidence = document.getElementById('tfinq-evidence').value;
  var file_b64 = await toBase64(document.getElementById('tfinq-file').files[0]);
  
  if(!reasons){
      ss('tfinq-st','الرجاء كتابة الأسباب على الأقل','er');return;
  }
  
  var payload = {
      id: id,
      reasons: reasons,
      evidence_text: evidence,
      evidence_img_b64: file_b64,
      reply_date: new Date().toISOString().split('T')[0]
  };
  
  ss('tfinq-st','⏳ جارٍ الإرسال...','ai');
  var r = await fetch('/web/api/reply-academic-inquiry',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  var d = await r.json();
  if(d.ok){
      ss('tfinq-st','✅ تم إرسال الرد بنجاح','ok');
      document.getElementById('tfinq-reply-form').style.display = 'none';
      loadTeacherInquiries();
  } else {
      ss('tfinq-st','❌ '+(d.msg||'خطأ'),'er');
  }
}

function viewInqDetails(id, isCounselor){
  if(typeof showCoModal !== 'function'){
     alert('تم تسجيل الرد أو الخطاب. يمكنك مراجعته.');
     return;
  }
  fetch('/web/api/academic-inquiries').then(function(r){return r.json();}).then(function(d){
    if(d.ok){
      var inq = (d.rows||[]).find(function(x){return x.id==id;});
      if(inq){
        var html = '<div style="line-height:1.6;font-size:14px;padding:10px">';
        html += '<p><strong>التاريخ:</strong> '+inq.inquiry_date+'</p>';
        html += '<p><strong>المعلم:</strong> '+inq.teacher_name+'</p>';
        html += '<p><strong>الفصل:</strong> '+inq.class_name+'</p>';
        html += '<p><strong>المادة:</strong> '+inq.subject+'</p>';
        html += '<p><strong>الطالب:</strong> '+inq.student_name+'</p>';
        if(inq.status !== 'جديد'){
            html += '<hr><p><strong>تاريخ الرد:</strong> '+inq.reply_date+'</p>';
            html += '<p><strong>أسباب تدني المستوى:</strong> '+(inq.reasons||'-')+'</p>';
            html += '<p><strong>الشواهد:</strong> '+(inq.evidence_text||'-')+'</p>';
            if(inq.evidence_file) {
                 html += '<p><strong>مرفق:</strong> (تم إرفاق صورة/ملف في النظام)</p>';
            }
        } else {
            html += '<hr><p style="color:red">لم يتم الرد من المعلم بعد.</p>';
        }
        html += '</div>';
        showCoModal('تفاصيل الاستفسار الأكاديمي', html, '#1565C0', '#0D47A1');
      }
    }
  });
}

async function checkUnreadCirculars(){
  try {
    // جلب عدد التعاميم غير المقروءة
    var d = await api('/web/api/circulars/unread-count');
    if(d && d.ok && d.count > 0){
      var html = '<div style="text-align:center;padding:10px">' +
                 '<div style="font-size:50px;margin-bottom:15px">🔔</div>' +
                 '<h3 style="color:#f97316;margin-bottom:10px">لديك تعاميم جديدة غير مقروءة!</h3>' +
                 '<p style="color:#64748b;margin-bottom:20px;font-size:15px">يوجد عدد <b>('+d.count+')</b> تعميم جديد بانتظار مراجعتك في تبويب التعاميم والنشرات.</p>' +
                 '<button class="btn bp1" style="width:100%;justify-content:center;padding:12px;font-size:16px" onclick="showTab(\'circulars\');document.getElementById(\'co-modal\').remove();">' +
                 '<i class="fas fa-scroll" style="margin-left:8px"></i> الانتقال للتعاميم الآن</button>' +
                 '</div>';
      showCoModal('تنبيه هام', html, '#f97316', '#ea580c');
    }
  } catch(e) { console.error('checkUnreadCirculars Error:', e); }
}

/* ── TEACHER REPORTS (Admin) ── */
async function checkUnreadTeacherReports(){
  try {
    if(!_me || !['admin','deputy'].includes(_me.role)) return;
    var d = await api('/web/api/teacher-reports/unread-count');
    if(d && d.ok && d.count > 0){
      var html = '<div style="text-align:center;padding:10px">' +
                 '<div style="font-size:50px;margin-bottom:15px">📄</div>' +
                 '<h3 style="color:#7c3aed;margin-bottom:10px">تقارير معلمين جديدة!</h3>' +
                 '<p style="color:#64748b;margin-bottom:20px;font-size:15px">يوجد <b>('+d.count+')</b> تقرير جديد من المعلمين بانتظار مراجعتك.</p>' +
                 '<button class="btn" style="background:#7c3aed;color:#fff;width:100%;justify-content:center;padding:12px;font-size:16px" ' +
                 'onclick="showTab(\'teacher_reports_admin\');document.getElementById(\'co-modal\').remove();">' +
                 '<i class="fas fa-file-pdf" style="margin-left:8px"></i> عرض التقارير</button>' +
                 '</div>';
      showCoModal('تقارير معلمين جديدة', html, '#7c3aed', '#6d28d9');
    }
  } catch(e) {}
}

async function loadTeacherReportsAdmin(){
  var tb = document.getElementById('tra-tbody');
  if(!tb) return;
  tb.innerHTML = '<tr><td colspan="6" style="text-align:center">⏳ جارٍ التحميل...</td></tr>';
  var d = await api('/web/api/teacher-reports');
  if(!d || !d.ok){ tb.innerHTML='<tr><td colspan="6" style="color:red;text-align:center">❌ فشل التحميل</td></tr>'; return; }
  var rows = d.reports || [];
  var badge = document.getElementById('tra-badge');
  var unread = rows.filter(function(r){return !r.is_read;}).length;
  if(badge){ if(unread>0){badge.textContent=unread+' جديد';badge.style.display='inline-block';}else{badge.style.display='none';} }
  if(!rows.length){ tb.innerHTML='<tr><td colspan="6" style="text-align:center;color:var(--mu)">لا توجد تقارير</td></tr>'; return; }
  tb.innerHTML = rows.map(function(r){
    var typeLabel = r.form_type==='lesson'?'📘 تحضير درس':'📊 تقرير تنفيذ';
    var statusBadge = r.is_read
      ? '<span class="badge bg" style="font-size:11px">مقروء</span>'
      : '<span class="badge bo" style="font-size:11px">جديد</span>';
    var date = r.submitted_at ? r.submitted_at.substring(0,16).replace('T',' ') : '-';
    return '<tr style="'+(r.is_read?'':'background:#f5f3ff')+'">' +
      '<td>'+typeLabel+'</td>' +
      '<td style="font-weight:600">'+r.title+'</td>' +
      '<td>'+r.submitted_name+'</td>' +
      '<td style="font-size:12px;color:#64748b">'+date+'</td>' +
      '<td>'+statusBadge+'</td>' +
      '<td style="display:flex;gap:6px">' +
        '<button class="btn bp1 bsm" onclick="viewTeacherReport('+r.id+')"><i class="fas fa-eye"></i> عرض</button>' +
        '<button class="btn bp3 bsm" onclick="deleteTeacherReport('+r.id+')"><i class="fas fa-trash"></i></button>' +
      '</td></tr>';
  }).join('');
}

async function viewTeacherReport(id){
  await fetch('/web/api/teacher-reports/'+id+'/read', {method:'POST'});
  window.open('/web/api/teacher-reports/'+id+'/pdf','_blank');
  setTimeout(loadTeacherReportsAdmin, 800);
}

async function deleteTeacherReport(id){
  if(!confirm('هل تريد حذف هذا التقرير نهائياً؟')) return;
  var r = await fetch('/web/api/teacher-reports/'+id, {method:'DELETE'});
  var d = await r.json();
  if(d.ok) loadTeacherReportsAdmin(); else alert('فشل الحذف');
}

async function submitTeacherFormPortal(formType){
  var stId = formType==='lesson'?'tfl-st':'tfp-st';
  ss(stId,'⏳ جارٍ الإرسال...','ai');
  try {
    var payload = {form_type: formType};
    if(formType==='lesson'){
      payload.strategy = document.getElementById('tfl-strat').value;
      payload.subject  = document.getElementById('tfl-subj').value;
      payload.date     = document.getElementById('tfl-date').value;
      payload.grade    = document.getElementById('tfl-grade').value;
      payload.class_name    = document.getElementById('tfl-cls').value;
      payload.student_count = document.getElementById('tfl-count').value;
      payload.lesson   = document.getElementById('tfl-lesson').value;
      payload.evidence = document.getElementById('tfl-evidence').value;
      payload.goals    = document.getElementById('tfl-goals').value.split('\n').filter(Boolean);
      payload.tools    = Array.from(document.querySelectorAll('#tfl-tools input:checked')).map(function(c){return c.value;});
      payload.evidence_img_b64 = await toBase64(document.getElementById('tfl-ev-img').files[0]);
      payload.executor_name  = document.getElementById('tfl-executor').value;
      payload.principal_name = document.getElementById('tfl-principal').value;
    } else {
      payload.date     = document.getElementById('tfp-date').value || new Date().toISOString().split('T')[0];
      payload.executor = document.getElementById('tfp-exec').value;
      payload.place    = document.getElementById('tfp-place').value;
      payload.target   = document.getElementById('tfp-target').value;
      payload.count    = document.getElementById('tfp-count').value;
      payload.goals    = document.getElementById('tfp-goals').value.split('\n').filter(Boolean);
      payload.img1_b64 = await toBase64(document.getElementById('tfp-img1').files[0]);
      payload.img2_b64 = await toBase64(document.getElementById('tfp-img2').files[0]);
      payload.executor_name  = document.getElementById('tfp-executor').value;
      payload.principal_name = document.getElementById('tfp-principal').value;
    }
    var r = await fetch('/web/api/teacher-reports/submit', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
    });
    var d = await r.json();
    if(d.ok) ss(stId,'✅ تم الإرسال للإدارة بنجاح','ok');
    else ss(stId,'❌ '+(d.msg||'فشل الإرسال'),'er');
  } catch(err){ ss(stId,'❌ خطأ في الإرسال','er'); }
}

/* ── PARTIAL ABSENCE ── */
var _paRows=[], _paDate='';
async function loadPartialAbsences(){
  var date=document.getElementById('pa-date').value;
  var minP=document.getElementById('pa-min-period').value;
  if(!date){ss('pa-st','اختر تاريخاً','er');return;}
  ss('pa-st','⏳ جارٍ البحث...','ai');
  var d=await api('/web/api/partial-absences?date='+date+'&min_period='+minP);
  if(!d||!d.ok){ss('pa-st','❌ '+(d&&d.msg||'خطأ'),'er');return;}
  _paRows=d.rows||[]; _paDate=date;
  if(!_paRows.length){ss('pa-st','✅ لا يوجد طلاب في هذه الحالة ليوم '+date,'ok');document.getElementById('pa-list').innerHTML='';return;}
  ss('pa-st',_paRows.length+' طالب بحاجة تصنيف','ai');
  var statusColors={'هارب':'#dc2626','مستأذن':'#2563eb','غير محدد':'#94a3b8'};
  var html='<div class="tw"><table><thead><tr><th>#</th><th>الطالب</th><th>الفصل</th><th>حصص الغياب</th><th>الحالة</th><th>تصنيف</th></tr></thead><tbody>';
  _paRows.forEach(function(r,i){
    var sid=String(r.student_id);
    var periods=(r.absent_periods||'').split(',').map(function(p){return 'ح'+p;}).join('، ');
    var sc=statusColors[r.status]||'#94a3b8';
    var classified=r.status!=='غير محدد';
    var rowBg=r.status==='هارب'?'background:#FEF2F2':r.status==='مستأذن'?'background:#EFF6FF':'';
    html+='<tr style="'+rowBg+'">';
    html+='<td>'+(i+1)+'</td><td>'+r.student_name+'</td><td>'+r.class_name+'</td>';
    html+='<td>'+periods+'</td>';
    html+='<td><span style="color:'+sc+';font-weight:700">'+r.status+'</span></td>';
    html+='<td style="white-space:nowrap;display:flex;gap:4px">';
    if(!classified||r.status==='هارب')
      html+='<button class="btn bsm" style="background:#dc2626;color:#fff" onclick="paMarkEscaped(this,'+i+')">🏃 هارب</button>';
    if(!classified||r.status==='مستأذن')
      html+='<button class="btn bsm" style="background:#2563eb;color:#fff" onclick="paMarkPermitted(this,'+i+')">📋 مستأذن</button>';
    if(classified)
      html+='<button class="btn bp2 bsm" onclick="paReset(\''+sid+'\')">↩</button>';
    html+='</td></tr>';
  });
  html+='</tbody></table></div>';
  document.getElementById('pa-list').innerHTML=html;
}
async function paMarkEscaped(btn, idx){
  var row=_paRows[idx]; if(!row)return;
  btn.disabled=true; btn.textContent='⏳';
  var r=await fetch('/web/api/partial-absences/mark-escaped',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:row.student_id,student_name:row.student_name,
      class_name:row.class_name,date:_paDate,absent_periods:row.absent_periods})});
  var d=await r.json();
  if(d&&d.ok){loadPartialAbsences();loadEscapedReport();}
  else{btn.disabled=false;btn.textContent='🏃 هارب';alert('❌ '+(d&&d.msg||'خطأ'));}
}
async function paMarkPermitted(btn, idx){
  var row=_paRows[idx]; if(!row)return;
  btn.disabled=true; btn.textContent='⏳';
  var r=await fetch('/web/api/partial-absences/mark-permitted',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:row.student_id,student_name:row.student_name,
      class_name:row.class_name,date:_paDate,absent_periods:row.absent_periods})});
  var d=await r.json();
  /* تقرير الهاربين أسفل الشاشة يقرأ من مصدر آخر — بلا إعادة تحميله
     تبقى الشاشة كما هي وإن صحّت البيانات، فيظن المستخدم أن شيئاً لم يحدث. */
  if(d&&d.ok){loadPartialAbsences();loadEscapedReport();}
  else{btn.disabled=false;btn.textContent='📋 مستأذن';alert('❌ '+(d&&d.msg||'خطأ'));}
}
async function paReset(sid){
  var r=await fetch('/web/api/partial-absences/status',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:sid,status:'غير محدد',date:_paDate})});
  var d=await r.json();
  if(d&&d.ok){loadPartialAbsences();loadEscapedReport();}
}
async function loadEscapedReport(){
  var month=today.substring(0,7);
  var d=await api('/web/api/escaped-report?month='+month);
  var box=document.getElementById('pa-escaped-report');
  if(!d||!d.ok||!d.rows||!d.rows.length){box.innerHTML='<div class="ab ai" style="font-size:13px">لا يوجد هاربون هذا الشهر</div>';return;}
  var html='<div class="tw"><table><thead><tr><th>التاريخ</th><th>الطالب</th><th>الفصل</th><th>التفاصيل</th><th>الحالة</th></tr></thead><tbody>';
  d.rows.forEach(function(r){
    html+='<tr style="background:#FEF2F2"><td>'+r.date+'</td><td style="color:#dc2626;font-weight:700">'+r.student_name+'</td><td>'+r.class_name+'</td><td style="font-size:12px;color:#64748B">'+r.notes+'</td><td>'+r.status+'</td></tr>';
  });
  html+='</tbody></table></div>';
  box.innerHTML=html;
}
var _escRows=[];
async function loadAlertsEscaped(){
  var monthEl=document.getElementById('al-esc-month');
  if(!monthEl.value) monthEl.value=today.substring(0,7);
  var month=monthEl.value;
  var d=await api('/web/api/escaped-report?month='+month);
  var tbody=document.getElementById('al-esc-tbody');
  var st=document.getElementById('al-esc-st');
  if(!d||!d.ok){st.textContent='❌ خطأ في التحميل';tbody.innerHTML='';return;}
  _escRows=d.rows||[];
  st.textContent=_escRows.length?_escRows.length+' طالب مسجَّل هارب هذا الشهر':'';
  if(!_escRows.length){tbody.innerHTML='<tr><td colspan="7" style="color:#9CA3AF;text-align:center">لا يوجد هاربون هذا الشهر</td></tr>';return;}
  tbody.innerHTML=_escRows.map(function(r,i){
    var notesShort=(r.notes||'').replace('هروب من المدرسة — الحصص الغائبة: ','');
    var referred=r.status==='مُحال';
    return '<tr style="background:#FEF2F2" data-idx="'+i+'" data-sid="'+r.student_id+'" data-name="'+r.student_name+'" data-cls="'+r.class_name+'">'+
      '<td><input type="checkbox" class="al-esc-chk" value="'+i+'"'+(referred?' disabled':'')+'></td>'+
      '<td style="color:#dc2626;font-weight:700">'+(i+1)+'</td>'+
      '<td>'+r.date+'</td>'+
      '<td style="color:#dc2626;font-weight:700">🏃 '+r.student_name+'</td>'+
      '<td>'+r.class_name+'</td>'+
      '<td style="font-size:12px">'+notesShort+'</td>'+
      '<td><span style="color:'+(referred?'#16a34a':'#dc2626')+';font-weight:700">'+(referred?'✅ مُحال للموجّه':'جديد')+'</span></td>'+
      '</tr>';
  }).join('');
}
async function referEscapedToCounselor(){
  var checked=[...document.querySelectorAll('.al-esc-chk:checked')];
  if(!checked.length){ss('al-esc-st','اختر طالباً على الأقل','er');return;}
  var students=checked.map(function(chk){
    var idx=parseInt(chk.value);
    var r=_escRows[idx];
    return {student_id:r.student_id,student_name:r.student_name,class_name:r.class_name,
            absence_count:0,referral_type:'هروب'};
  });
  ss('al-esc-st','⏳ جارٍ التحويل...','ai');
  var r=await fetch('/web/api/refer-to-counselor',{method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({students:students,date:today,ref_type:'هروب'})});
  var d=await r.json();
  if(d&&d.ok){
    ss('al-esc-st','✅ تم التحويل: '+d.added+' طالب','ok');
    loadAlertsEscaped();
  } else {
    ss('al-esc-st','❌ '+(d&&d.msg||'خطأ'),'er');
  }
}

/* ── SCHOOL REPORTS ── */
var _srCat='', _srCatCanUpload=false;
var _SR_CATS=[
  {key:'admin',         label:'تقارير الإدارة',           icon:'👑', color:'#7c3aed', bg:'#f5f3ff', roles:['admin']},
  {key:'educational',   label:'تقارير الشؤون التعليمية',   icon:'📚', color:'#1d4ed8', bg:'#eff6ff', roles:['admin','deputy']},
  {key:'school_affairs',label:'تقارير الشؤون المدرسية',    icon:'🏫', color:'#059669', bg:'#f0fdf4', roles:['admin','deputy']},
  {key:'guidance',      label:'تقارير التوجيه الطلابي',    icon:'💡', color:'#d97706', bg:'#fffbeb', roles:['admin','counselor']},
  {key:'activity',      label:'تقارير النشاط الطلابي',     icon:'⚽', color:'#dc2626', bg:'#fef2f2', roles:['admin','activity_leader']},
  {key:'achievement',   label:'تقارير التحصيل الدراسي',    icon:'🏆', color:'#b45309', bg:'#fefce8', roles:['admin','deputy','teacher']},
];
async function loadSchoolReports(){
  document.getElementById('sr-grid').style.display='';
  document.getElementById('sr-cat-view').style.display='none';
  _srCat='';
  var d=await api('/web/api/school-reports/counts');
  var counts=(d&&d.ok)?d.counts:{};
  var role=(_me&&_me.role)?_me.role:'';
  document.getElementById('sr-folders').innerHTML=_SR_CATS.map(function(c){
    var cnt=counts[c.key]||0;
    return '<div onclick="srOpenCategory(\''+c.key+'\')" style="cursor:pointer;background:'+c.bg+';border:2px solid '+c.color+'40;border-radius:16px;padding:28px 16px 20px;text-align:center;transition:transform .18s,box-shadow .18s;box-shadow:0 2px 8px rgba(0,0,0,.07)" onmouseover="this.style.transform=\'translateY(-5px)\';this.style.boxShadow=\'0 10px 24px rgba(0,0,0,.13)\'" onmouseout="this.style.transform=\'\';this.style.boxShadow=\'0 2px 8px rgba(0,0,0,.07)\'">'
      +'<div style="font-size:50px;margin-bottom:10px;line-height:1">'+c.icon+'</div>'
      +'<div style="font-size:13px;font-weight:700;color:'+c.color+';margin-bottom:10px;line-height:1.3">'+c.label+'</div>'
      +'<div style="background:'+c.color+';color:#fff;border-radius:20px;padding:3px 14px;font-size:12px;display:inline-block;font-weight:600">'+cnt+' '+(cnt===1?'تقرير':'تقارير')+'</div>'
      +'</div>';
  }).join('');
}
async function srOpenCategory(cat){
  _srCat=cat;
  var c=_SR_CATS.find(function(x){return x.key===cat;})||{label:cat,color:'#333',bg:'#fff',roles:[]};
  var role=(_me&&_me.role)?_me.role:'';
  _srCatCanUpload=c.roles.indexOf(role)>=0;
  document.getElementById('sr-cat-title').textContent=c.label;
  var badge=document.getElementById('sr-cat-badge');
  badge.style.background=c.color; badge.textContent=c.label;
  document.getElementById('sr-upload-section').style.display=_srCatCanUpload?'':'none';
  document.getElementById('sr-grid').style.display='none';
  document.getElementById('sr-cat-view').style.display='';
  var rd=document.getElementById('sr-rdate'); if(rd&&!rd.value)rd.value=today;
  await srLoadList();
}
function srBack(){
  _srCat='';
  document.getElementById('sr-cat-view').style.display='none';
  document.getElementById('sr-grid').style.display='';
  loadSchoolReports();
}
async function srLoadList(){
  var el=document.getElementById('sr-list');
  if(!el)return;
  el.innerHTML='<div style="text-align:center;color:var(--mu);padding:30px">⏳ جاري التحميل...</div>';
  var d=await api('/web/api/school-reports?category='+encodeURIComponent(_srCat));
  if(!d||!d.ok){el.innerHTML='<div style="color:#ef4444;padding:16px">❌ خطأ في التحميل</div>';return;}
  if(!d.rows||!d.rows.length){
    el.innerHTML='<div style="text-align:center;color:var(--mu);padding:48px"><div style="font-size:48px;opacity:.25;margin-bottom:12px"><i class="fas fa-folder-open"></i></div>لا توجد تقارير مرفوعة بعد</div>';
    return;
  }
  el.innerHTML=d.rows.map(function(r){
    var extIcon='📄';
    var fn=(r.file_name||'').toLowerCase();
    if(fn.endsWith('.pdf'))extIcon='📕';
    else if(fn.match(/\.(doc|docx)$/))extIcon='📘';
    else if(fn.match(/\.(xls|xlsx)$/))extIcon='📗';
    else if(fn.match(/\.(ppt|pptx)$/))extIcon='📙';
    else if(fn.match(/\.(jpg|jpeg|png)$/))extIcon='🖼️';
    var sz=r.file_size?'('+Math.round(r.file_size/1024)+' KB)':'';
    return '<div style="border:1px solid var(--bd);border-radius:12px;padding:16px;margin-bottom:12px;background:var(--card)">'
      +'<div style="display:flex;align-items:flex-start;gap:14px;flex-wrap:wrap">'
      +'<div style="font-size:32px;line-height:1;padding-top:2px">'+extIcon+'</div>'
      +'<div style="flex:1;min-width:180px">'
      +'<div style="font-size:15px;font-weight:700;margin-bottom:4px">'+r.title+'</div>'
      +(r.description?'<div style="color:var(--mu);font-size:13px;margin-bottom:6px">'+r.description+'</div>':'')
      +'<div style="font-size:12px;color:var(--mu)">📅 '+r.report_date+' &nbsp;·&nbsp; 👤 '+r.uploaded_by+' &nbsp;·&nbsp; 📎 '+(r.file_name||'')+' '+sz+'</div>'
      +'</div>'
      +'<div style="display:flex;gap:8px;align-items:center;flex-shrink:0">'
      +'<a href="/web/api/school-reports/file/'+r.id+'" target="_blank" class="btn bp2 bsm"><i class="fas fa-download"></i> تحميل</a>'
      +(_srCatCanUpload?'<button class="btn bp5 bsm" onclick="srDelete('+r.id+',\''+String(r.title).replace(/'/g,"\\'")+'\')" title="حذف"><i class="fas fa-trash"></i></button>':'')
      +'</div>'
      +'</div>'
      +'</div>';
  }).join('');
}
async function srUpload(){
  var title=(document.getElementById('sr-title').value||'').trim();
  var rdate=document.getElementById('sr-rdate').value||'';
  var desc=(document.getElementById('sr-desc').value||'').trim();
  var fileEl=document.getElementById('sr-file');
  var st=document.getElementById('sr-upload-st');
  if(!title){st.textContent='❌ أدخل عنوان التقرير';st.style.color='#ef4444';return;}
  if(!rdate){st.textContent='❌ أدخل تاريخ التقرير';st.style.color='#ef4444';return;}
  if(!fileEl.files||!fileEl.files[0]){st.textContent='❌ اختر ملفاً';st.style.color='#ef4444';return;}
  st.textContent='⏳ جاري الرفع...';st.style.color='#f59e0b';
  var fd=new FormData();
  fd.append('file',fileEl.files[0]);
  fd.append('category',_srCat);
  fd.append('title',title);
  fd.append('report_date',rdate);
  fd.append('description',desc);
  try{
    var r=await fetch('/web/api/school-reports/upload',{method:'POST',body:fd});
    var d=await r.json();
    if(d.ok){
      st.textContent='✅ تم رفع التقرير بنجاح';st.style.color='#22c55e';
      document.getElementById('sr-title').value='';
      document.getElementById('sr-desc').value='';
      fileEl.value='';
      await srLoadList();
      loadSchoolReports();
    }else{st.textContent='❌ '+(d.msg||'خطأ');st.style.color='#ef4444';}
  }catch(e){st.textContent='❌ خطأ في الاتصال';st.style.color='#ef4444';}
}
async function srDelete(id,title){
  if(!confirm('هل أنت متأكد من حذف التقرير:\n«'+title+'»؟'))return;
  var d=await api('/web/api/school-reports/'+id,{method:'DELETE'});
  if(d&&d.ok){await srLoadList();loadSchoolReports();}
  else alert('❌ '+(d&&d.msg||'خطأ'));
}

/* ── WEEKLY REWARDS ── */
async function loadWeeklyReward(){
  var d=await api('/web/api/rewards/settings');
  if(d && d.ok){
    document.getElementById('wr-cfg-enabled').value = d.enabled ? "1" : "0";
    document.getElementById('wr-cfg-day').value = d.day;
    document.getElementById('wr-cfg-hour').value = d.hour;
    document.getElementById('wr-cfg-min').value = d.minute;
    document.getElementById('wr-cfg-tpl').value = d.template;
  }
}
async function loadPerfectStudents(){
  var f=document.getElementById('wr-from').value;
  var t=document.getElementById('wr-to').value;
  if(!f || !t) return;
  ss('wr-status', '🔎 جاري الفحص...', 'in');
  var d=await api('/web/api/rewards/perfect-attendance?start='+f+'&end='+t);
  if(!d || !d.ok){ ss('wr-status', '❌ فشل الفحص', 'er'); return; }
  document.getElementById('wr-count').textContent = d.students.length;
  document.getElementById('wr-table').innerHTML = d.students.map(function(s){
    return '<tr><td>'+s.name+'</td><td>'+s.class_name+'</td><td>'+(s.phone||'-')+'</td></tr>';
  }).join('') || '<tr><td colspan="3" style="color:var(--mu);text-align:center">لا يوجد طلاب ملتزمون في هذه الفترة</td></tr>';
  document.getElementById('wr-send-btn').style.display = d.students.length > 0 ? 'inline-block' : 'none';
  ss('wr-status', '✅ تم العثور على ' + d.students.length + ' طالب ملتزم', 'ok');
}
async function runManualRewards(){
  if(!confirm('هل أنت متأكد من إرسال رسائل التعزيز لجميع هؤلاء الطلاب الآن؟')) return;
  ss('wr-status', '🚀 جاري بدء عملية الإرسال...', 'in');
  var r=await fetch('/web/api/rewards/send', {method:'POST'});
  var d=await r.json();
  if(d.ok){
    document.getElementById('wr-sent').textContent = d.results.sent;
    document.getElementById('wr-failed').textContent = d.results.failed;
    ss('wr-status', '✅ اكتمل الإرسال: تم إرسال ' + d.results.sent + ' بنجاح، وفشل ' + d.results.failed, 'ok');
  } else {
    ss('wr-status', '❌ فشل التشغيل: ' + d.msg, 'er');
  }
}
async function saveRewardSettings(){
  var data = {
    enabled: document.getElementById('wr-cfg-enabled').value === "1",
    day: parseInt(document.getElementById('wr-cfg-day').value),
    hour: parseInt(document.getElementById('wr-cfg-hour').value),
    minute: parseInt(document.getElementById('wr-cfg-min').value),
    template: document.getElementById('wr-cfg-tpl').value
  };
  ss('wr-cfg-st', '⏳ جاري الحفظ...', 'in');
  var r=await fetch('/web/api/rewards/save-settings', {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  var d=await r.json();
  ss('wr-cfg-st', d.ok ? '✅ تم حفظ الإعدادات بنجاح' : '❌ فشل الحفظ', d.ok ? 'ok' : 'er');
}

/* ── LEADERBOARD & POINTS ── */
async function loadTeacherBalance(){
  if(!_me || !_me.username) return;
  var card = document.getElementById('lb-balance-card');
  var remEl = document.getElementById('lb-remaining');
  var barEl = document.getElementById('lb-balance-bar');
  var noteEl = document.getElementById('lb-balance-note');
  if(!card || !remEl) return;

  if(_me.role === 'admin') {
      card.style.display = 'flex';
      card.style.background = 'linear-gradient(135deg, #475569, #1e293b)';
      remEl.textContent = '∞';
      if(noteEl) noteEl.innerHTML = 'مدير النظام — رصيد غير محدود';
      return;
  }

  var month = new Date().toISOString().slice(0,7);
  var d = await api('/web/api/teacher-balance?username='+encodeURIComponent(_me.username)+'&month='+month);
  if(!d || !d.ok){ card.style.display='none'; return; }

  var limit = d.limit || 100;
  var used = d.balance || 0;
  var remaining = d.remaining != null ? d.remaining : Math.max(0, limit - used);
  card.style.display = 'flex';
  remEl.textContent = remaining;
  var limitEl = document.getElementById('lb-limit-val');
  if(limitEl) limitEl.textContent = limit;
  if(barEl) barEl.style.width = Math.max(0, Math.min(100, (remaining/limit)*100)) + '%';
  if(noteEl) noteEl.innerHTML = 'الحد المسموح: ' + limit + ' نقطة شهرياً<br>تم استهلاك: ' + used;
  if(barEl) barEl.style.background = (remaining <= limit*0.2) ? '#f87171' : '#fff';
  if(remaining === 0) card.style.background = 'linear-gradient(135deg, #dc2626, #b91c1c)';
  else if(remaining <= 20) card.style.background = 'linear-gradient(135deg, #d97706, #b45309)';
  else card.style.background = 'linear-gradient(135deg, #1e40af, #3b82f6)';
}
async function loadLeaderboard(){
  var d=await api('/web/api/leaderboard'); if(!d||!d.ok) return;
  document.getElementById('lb-table').innerHTML = d.rows.map(function(r, i){
    var icon = (i===0)?'\ud83e\udd47':(i===1)?'\ud83e\udd48':(i===2)?'\ud83e\udd49':'';
    return '<tr><td>'+(i+1)+' '+icon+'</td><td>'+r.name+'</td><td>'+r.class_name+'</td>'+
           '<td><span class="badge bg" style="font-size:14px">'+r.points+' \u2b50</span></td>'+
           '<td><button class="btn bsm bp2" onclick="showAnForLb(\''+r.student_id+'\')">تحليل</button></td></tr>';
  }).join('') || '<tr><td colspan="5" style="color:var(--mu);text-align:center">لا توجد بيانات حالياً</td></tr>';
  loadTeacherBalance();
}
function showAnForLb(sid){
  analyzeStudent(sid);
}
async function loadLbStus(){
  var cid = document.getElementById('lb-cls').value; if(!cid) return;
  var d = await api('/web/api/class-students/'+cid); if(!d||!d.ok) return;
  document.getElementById('lb-stu').innerHTML = '<option value="">اختر</option>' +
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}
async function addPointsManual(){
  var sid = document.getElementById('lb-stu').value;
  var pts = document.getElementById('lb-pts').value;
  var reason = document.getElementById('lb-reason').value;
  if(!sid||!pts){ alert('أكمل البيانات'); return; }
  ss('lb-st', '⏳ جارٍ المنح...', 'in');
  var r=await fetch('/web/api/points/add', {method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:sid, points:parseInt(pts), reason:reason})});
  var d=await r.json();
  if(d.ok){ ss('lb-st', '✅ تم منح النقاط بنجاح', 'ok'); loadLeaderboard(); }
  else ss('lb-st', '❌ فشل: '+d.msg, 'er');
}
async function getPortalLink(sid){
  var st = document.getElementById('an-portal-st');
  st.textContent = '⏳ جاري التوليد...';
  var d = await api('/web/api/portal-link/'+sid);
  if(d && d.ok){
    st.innerHTML = '<a href="'+d.link+'" target="_blank" style="color:var(--pr);font-weight:700;margin-right:10px">🔗 فتح الرابط</a> ' +
                   '<button class="btn bsm bp1" onclick="navigator.clipboard.writeText(\''+d.link+'\');alert(\'تم نسخ الرابط\')">نسخ</button>';
  } else { st.textContent = '❌ فشل'; }
}

/* ── EXEMPTED STUDENTS ── */
async function loadExemptedStudents(){
  var d=await api('/web/api/exempted-students');if(!d||!d.ok)return;
  document.getElementById('ex-table').innerHTML=(d.rows||[]).map(function(r){
    var _dt = r.created_at || '';
    return '<tr><td>'+r.student_name+'</td><td>'+(r.class_name||'-')+'</td><td>'+(r.reason||'-')+'</td><td>'+(_dt?_dt.split('T')[0]:'-')+'</td>'+
      '<td><button class="btn bp3 bsm" onclick="removeExemptedStudent(\''+r.student_id+'\')"><i class="fas fa-trash"></i></button></td></tr>';
  }).join('')||'<tr><td colspan="5" style="color:#9CA3AF;text-align:center">لا يوجد طلاب مستثنون</td></tr>';
}
async function addExemptedStudent(){
  var cls=document.getElementById('ex-cls').value;
  var stu=document.getElementById('ex-stu').value;
  var reason=document.getElementById('ex-reason').value.trim();
  if(!stu){alert('اختر طالباً');return;}
  var sName = document.getElementById('ex-stu').options[document.getElementById('ex-stu').selectedIndex].text;
  var cName = document.getElementById('ex-cls').options[document.getElementById('ex-cls').selectedIndex].text;
  ss('ex-st','⏳ جارٍ الحفظ...','ai');
  var r=await fetch('/web/api/exempted-students/add',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({student_id:stu,student_name:sName,class_id:cls,class_name:cName,reason:reason})});
  var d=await r.json();
  if(d.ok){ss('ex-st','✅ تم الإضافة للقائمة','ok');loadExemptedStudents();document.getElementById('ex-reason').value='';}
  else ss('ex-st','❌ خطأ: '+d.msg,'er');
}
async function removeExemptedStudent(id){
  if(!confirm('هل تريد حذف الطالب من قائمة الاستثناء؟'))return;
  var r=await fetch('/web/api/exempted-students/'+id,{method:'DELETE'});
  var d=await r.json();if(d.ok)loadExemptedStudents();
}
async function loadClsForEx(){
  var cid=document.getElementById('ex-cls').value;if(!cid)return;
  var d=await api('/web/api/class-students/'+cid);if(!d||!d.ok)return;
  document.getElementById('ex-stu').innerHTML='<option value="">اختر طالباً</option>'+
    d.students.map(function(s){return '<option value="'+s.id+'">'+s.name+'</option>';}).join('');
}

async function loadStories(){
  var d=await api('/web/api/stories');
  if(!d || !d.ok) return;
  var html = (d.stories||[]).map(function(s){
    var fname = s.image_path.split(/[\\/]/).pop();
    return '<div class="card" style="padding:10px;text-align:center">' +
           '<img src="/data/school_stories/'+fname+'" style="width:100%;height:120px;object-fit:cover;border-radius:8px;margin-bottom:8px">' +
           '<div style="font-size:12px;font-weight:700;margin-bottom:5px">'+(s.title||'بدون عنوان')+'</div>' +
           '<button class="btn bsm bp3" onclick="deleteStory('+s.id+')">حذف</button></div>';
  }).join('');
  document.getElementById('ss-list').innerHTML = html || '<div style="grid-column:1/-1;text-align:center;color:var(--mu)">لا يوجد قصص منشورة</div>';
}
async function uploadStory(){
  var title = document.getElementById('ss-title').value;
  var fileInput = document.getElementById('ss-file');
  var chosen = fileInput.files;
  if(!chosen || !chosen.length){ alert('يرجى اختيار صورة أولاً'); return; }
  ss('ss-upload-st', '⏳ جاري رفع '+chosen.length+' صورة...', 'in');
  /* اسم الحقل 'files' متكرّراً — كل صورة تصير بطاقةً مستقلة بالعنوان نفسه */
  var fd = new FormData(); fd.append('title', title);
  for(var i=0;i<chosen.length;i++) fd.append('files', chosen[i]);
  try {
    var r = await fetch('/web/api/stories/add', {method:'POST', body:fd});
    var d = await r.json();
    if(d.ok){
      var msg = '✅ نُشرت ' + (d.saved||chosen.length) + ' صورة';
      if(d.rejected && d.rejected.length) msg += ' — تُجوهلت '+d.rejected.length+' (صيغة غير مدعومة)';
      ss('ss-upload-st', msg, 'ok');
      document.getElementById('ss-title').value = ''; fileInput.value = '';
      loadStories();
    } else ss('ss-upload-st', '❌ فشل الرفع: ' + (d.msg||'خطأ'), 'er');
  } catch(e){ ss('ss-upload-st', '❌ خطأ اتصال', 'er'); }
}
async function deleteStory(id){
  if(!confirm('حذف القصة؟')) return;
  try {
    var r = await fetch('/web/api/stories/delete/'+id, {method:'DELETE'});
    var d = await r.json(); if(d.ok) loadStories();
  } catch(e){ alert('❌ خطأ اتصال'); }
}
async function toBase64(file){
  if(!file) return null;
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.readAsDataURL(file);
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.onerror = error => reject(error);
  });
}

/* ══════════════════════════════════════════════════════
   إدارة الباصات — JavaScript
══════════════════════════════════════════════════════ */
function loadBusesList(){
  fetch('/web/api/buses').then(r=>r.json()).then(d=>{
    var tb=document.getElementById('buses-tbody');
    if(!d.ok){tb.innerHTML='<tr><td colspan="6" style="text-align:center;color:#dc2626">خطأ في التحميل</td></tr>';return;}
    if(!d.buses.length){tb.innerHTML='<tr><td colspan="6" style="text-align:center;color:#64748b">لا توجد باصات مسجّلة بعد</td></tr>';return;}
    tb.innerHTML=d.buses.map(function(b){return(
      '<tr>'+
      '<td><strong>'+b.name+'</strong></td><td>'+b.driver_name+'</td>'+
      '<td dir="ltr">'+b.driver_phone+'</td><td>'+(b.route||'—')+'</td>'+
      '<td><span style="background:#e0f2fe;color:#0369a1;padding:2px 8px;border-radius:10px;font-size:12px">'+
          '<span id="bus-stu-cnt-'+b.id+'">...</span> طالب</span></td>'+
      '<td style="display:flex;gap:5px;flex-wrap:wrap">'+
        '<button class="btn bsm" style="background:#e0f2fe;color:#0369a1" onclick="openBusModal('+b.id+')">✏️</button>'+
        '<button class="btn bsm" style="background:#dcfce7;color:#166534" onclick="openAssignModal('+b.id+',\''+b.name+'\')">👥 طلاب</button>'+
        '<button class="btn bsm" style="background:#fee2e2;color:#991b1b" onclick="deleteBusEntry('+b.id+',\''+b.name+'\')">🗑️</button>'+
      '</td></tr>'
    );}).join('');
    d.buses.forEach(function(b){
      fetch('/web/api/buses/'+b.id+'/students').then(r=>r.json()).then(function(s){
        var el=document.getElementById('bus-stu-cnt-'+b.id);
        if(el) el.textContent=s.student_ids?s.student_ids.length:0;
      });
    });
  });
}
function openBusModal(busId){
  document.getElementById('bus-edit-id').value=busId||'';
  document.getElementById('bus-modal-ttl').textContent=busId?'تعديل بيانات الباص':'إضافة باص';
  ['bus-f-name','bus-f-driver','bus-f-phone','bus-f-route','bus-form-msg'].forEach(function(id){document.getElementById(id).value='';});
  document.getElementById('bus-form-msg').textContent='';
  if(busId){fetch('/web/api/buses').then(r=>r.json()).then(function(d){var b=d.buses.find(function(x){return x.id===busId;});if(b){document.getElementById('bus-f-name').value=b.name;document.getElementById('bus-f-driver').value=b.driver_name;document.getElementById('bus-f-phone').value=b.driver_phone;document.getElementById('bus-f-route').value=b.route||'';}})}
  document.getElementById('bus-modal-ov').style.display='flex';
}
function closeBusModal(){document.getElementById('bus-modal-ov').style.display='none';}
function saveBusForm(){
  var id=document.getElementById('bus-edit-id').value;
  var name=document.getElementById('bus-f-name').value.trim();
  var driver=document.getElementById('bus-f-driver').value.trim();
  var phone=document.getElementById('bus-f-phone').value.trim();
  var route=document.getElementById('bus-f-route').value.trim();
  if(!name||!driver||!phone){document.getElementById('bus-form-msg').textContent='⚠️ يرجى تعبئة الحقول المطلوبة';return;}
  fetch(id?'/web/api/buses/'+id:'/web/api/buses',{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name,driver_name:driver,driver_phone:phone,route:route})})
  .then(r=>r.json()).then(function(d){if(d.ok){closeBusModal();loadBusesList();}else document.getElementById('bus-form-msg').textContent='❌ '+d.msg;});
}
function deleteBusEntry(id,name){
  if(!confirm('هل تريد حذف الباص "'+name+'"؟')) return;
  fetch('/web/api/buses/'+id,{method:'DELETE'}).then(r=>r.json()).then(function(d){if(d.ok)loadBusesList();});
}
var _assignAllStudents=[];
function openAssignModal(busId,busName){
  document.getElementById('assign-bus-id').value=busId;
  document.getElementById('assign-bus-lbl').textContent='الباص: '+busName;
  document.getElementById('assign-search').value='';
  document.getElementById('assign-list').innerHTML='<p style="text-align:center;color:#94a3b8;padding:20px">جارٍ التحميل...</p>';
  document.getElementById('assign-modal-ov').style.display='flex';
  Promise.all([fetch('/web/api/students').then(r=>r.json()),fetch('/web/api/buses/'+busId+'/students').then(r=>r.json())]).then(function(results){
    var assignedSet=new Set(results[1].student_ids||[]);
    _assignAllStudents=[];
    (results[0].classes||[]).forEach(function(cls){(cls.students||[]).forEach(function(s){_assignAllStudents.push({id:String(s.id),name:s.name,cls:cls.name,checked:assignedSet.has(String(s.id))});});});
    renderAssignList(_assignAllStudents);
  });
}
function renderAssignList(students){
  var cnt=students.filter(function(s){return s.checked;}).length;
  document.getElementById('assign-cnt').textContent='محدد: '+cnt+' / '+students.length;
  if(!students.length){document.getElementById('assign-list').innerHTML='<p style="text-align:center;color:#94a3b8;padding:20px">لا يوجد طلاب</p>';return;}
  document.getElementById('assign-list').innerHTML=students.map(function(s){return(
    '<label style="display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:8px;cursor:pointer;'+(s.checked?'background:#f0fdf4;':'')+'margin-bottom:2px">'+
    '<input type="checkbox" value="'+s.id+'" '+(s.checked?'checked':'')+' onchange="onAssignCheck(this)" style="width:16px;height:16px;accent-color:#16a34a">'+
    '<span><strong>'+s.name+'</strong> <span style="font-size:12px;color:#64748b">— '+s.cls+'</span></span></label>'
  );}).join('');
}
function filterAssignStudents(){var q=document.getElementById('assign-search').value.trim().toLowerCase();renderAssignList(q?_assignAllStudents.filter(function(s){return s.name.includes(q)||s.cls.includes(q);}):_assignAllStudents);}
function onAssignCheck(cb){var s=_assignAllStudents.find(function(x){return x.id===cb.value;});if(s)s.checked=cb.checked;var cnt=_assignAllStudents.filter(function(x){return x.checked;}).length;document.getElementById('assign-cnt').textContent='محدد: '+cnt+' / '+_assignAllStudents.length;cb.closest('label').style.background=cb.checked?'#f0fdf4':'';}
function selectAllAssign(val){_assignAllStudents.forEach(function(s){s.checked=val;});filterAssignStudents();}
function saveAssignStudents(){
  var busId=document.getElementById('assign-bus-id').value;
  var ids=_assignAllStudents.filter(function(s){return s.checked;}).map(function(s){return s.id;});
  fetch('/web/api/buses/'+busId+'/students',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({student_ids:ids})}).then(r=>r.json()).then(function(d){if(d.ok){closeAssignModal();loadBusesList();alert('✅ تم حفظ تعيين '+ids.length+' طالب/طالبة للباص');}});
}
function closeAssignModal(){document.getElementById('assign-modal-ov').style.display='none';}
function loadBusTodayView(){
  var dateEl=document.getElementById('bus-trip-date');var d=dateEl.value||today;dateEl.value=d;
  var grid=document.getElementById('bus-today-grid');grid.innerHTML='<p style="text-align:center;color:#94a3b8;padding:30px">جارٍ التحميل...</p>';
  fetch('/web/api/buses/daily-view?date='+d).then(r=>r.json()).then(function(data){
    var badge=document.getElementById('bus-day-badge');
    if(data.is_school_day){badge.textContent='يوم دراسة ✅';badge.style.background='#dcfce7';badge.style.color='#166534';}
    else{badge.textContent='إجازة / عطلة 🏖️';badge.style.background='#fee2e2';badge.style.color='#991b1b';}
    if(!data.buses||!data.buses.length){grid.innerHTML='<p style="text-align:center;color:#94a3b8;padding:30px">لا توجد باصات مسجّلة</p>';return;}
    grid.innerHTML=data.buses.map(function(bus){return renderBusCard(bus,d);}).join('');
  });
}
function renderBusCard(bus,d){
  function tripCard(trip,type,label,emoji,color){
    var btnSend='<button class="btn bsm" style="background:'+color+';color:#fff;font-size:12px" onclick="sendBusLink('+bus.id+',\''+type+'\',\''+d+'\')">'+emoji+' إرسال الرابط</button>';
    if(!trip||!trip.exists)return '<div style="flex:1;background:#f8fafc;border:2px dashed #cbd5e1;border-radius:10px;padding:14px;text-align:center"><div style="font-size:0.9rem;font-weight:bold;color:#64748b;margin-bottom:8px">'+label+'</div><div style="font-size:12px;color:#94a3b8;margin-bottom:8px">لم يُرسَل الرابط بعد</div>'+btnSend+'</div>';
    var total=trip.total||0,boarded=trip.boarded||0,nb=trip.not_boarded||0,pend=trip.pending||0;
    var pct=total>0?Math.round((boarded+nb)/total*100):0;
    var driverReady=trip.driver_ready_at?'<div style="font-size:11px;color:#16a34a;margin-top:4px">🚌 السائق وصل '+trip.driver_ready_at.substring(11,16)+'</div>':'';
    var openBtn=trip.token?'<a href="/bus/checkin/'+trip.token+'" target="_blank" class="btn bsm" style="background:#e0f2fe;color:#0369a1;font-size:12px;text-decoration:none">↗ صفحة السائق</a>':'';
    return '<div style="flex:1;background:#fff;border:2px solid '+color+'33;border-radius:10px;padding:14px">'+
      '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px"><span style="font-size:0.95rem;font-weight:bold;color:'+color+'">'+label+'</span>'+(trip.sent_at?'<span style="font-size:11px;color:#64748b">أُرسل '+trip.sent_at.substring(11,16)+'</span>':'<span style="font-size:11px;color:#f59e0b">لم يُرسَل</span>')+'</div>'+
      driverReady+'<div style="display:flex;justify-content:space-between;margin:8px 0;font-size:13px"><span style="color:#16a34a">✅ صعد: '+boarded+'</span><span style="color:#dc2626">❌ لم يصعد: '+nb+'</span><span style="color:#d97706">⏳ لم يُسجَّل: '+pend+'</span></div>'+
      '<div style="background:#e2e8f0;border-radius:4px;height:6px;margin-bottom:8px"><div style="background:'+color+';height:100%;width:'+pct+'%;border-radius:4px;transition:width .4s"></div></div>'+
      '<div style="display:flex;gap:6px;flex-wrap:wrap">'+btnSend+openBtn+'</div></div>';
  }
  return '<div style="background:#fff;border:1px solid #e2e8f0;border-radius:12px;margin-bottom:12px;padding:14px;box-shadow:0 1px 4px rgba(0,0,0,0.06)">'+
    '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px"><strong style="font-size:1rem">🚌 '+bus.name+'</strong><span style="font-size:12px;color:#64748b">السائق: '+bus.driver_name+' — '+bus.student_count+' طالب</span></div>'+
    '<div style="display:flex;gap:10px;flex-wrap:wrap">'+tripCard(bus.morning,'morning','رحلة الذهاب ☀️','📤','#2563eb')+tripCard(bus.afternoon,'afternoon','رحلة الإياب 🌤️','📤','#d97706')+'</div></div>';
}
function sendBusLink(busId,tripType,date){
  if(!confirm('هل تريد إرسال رابط رحلة '+(tripType==='morning'?'الذهاب':'الإياب')+' للسائق؟')) return;
  fetch('/web/api/buses/send-checkin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bus_id:busId,trip_type:tripType,date:date})}).then(r=>r.json()).then(function(d){if(d.ok)alert('✅ تم إرسال الرابط');else alert('❌ فشل الإرسال: '+d.msg+'\n\nالرابط:\n'+d.url);loadBusTodayView();});
}
function loadBusSchedCfg(){
  fetch('/web/api/buses/schedule-config').then(r=>r.json()).then(function(d){if(!d.ok)return;document.getElementById('bus-sched-enabled').value=d.enabled?'1':'0';document.getElementById('bus-morning-time').value=d.morning_time||'06:30';document.getElementById('bus-afternoon-time').value=d.afternoon_time||'12:30';});
}
function saveBusSchedCfg(){
  fetch('/web/api/buses/schedule-config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:document.getElementById('bus-sched-enabled').value==='1',morning_time:document.getElementById('bus-morning-time').value,afternoon_time:document.getElementById('bus-afternoon-time').value})}).then(r=>r.json()).then(function(d){var msg=document.getElementById('bus-sched-msg');msg.textContent=d.ok?'✅ تم الحفظ':'❌ فشل الحفظ';msg.style.color=d.ok?'#16a34a':'#dc2626';setTimeout(function(){msg.textContent='';},3000);});
}
var _dayNames=['الاثنين','الثلاثاء','الأربعاء','الخميس','الجمعة','السبت','الأحد'];
function loadHolidaysList(){
  fetch('/web/api/buses/holidays').then(r=>r.json()).then(function(d){
    var tb=document.getElementById('holidays-tbody');
    if(!d.holidays||!d.holidays.length){tb.innerHTML='<tr><td colspan="4" style="text-align:center;color:#64748b">لا توجد إجازات مسجّلة</td></tr>';return;}
    tb.innerHTML=d.holidays.map(function(h){return '<tr><td dir="ltr">'+h.date+'</td><td>'+_dayNames[new Date(h.date).getDay()]+'</td><td>'+(h.label||'—')+'</td><td><button class="btn bsm" style="background:#fee2e2;color:#991b1b" onclick="deleteHolidayEntry('+h.id+')">🗑️ حذف</button></td></tr>';}).join('');
  });
}
function addHolidayEntry(){
  var date=document.getElementById('holiday-date').value;var label=document.getElementById('holiday-label').value.trim();var msg=document.getElementById('holiday-msg');
  if(!date){msg.textContent='⚠️ يرجى تحديد التاريخ';msg.style.color='#dc2626';return;}
  fetch('/web/api/buses/holidays',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:date,label:label})}).then(r=>r.json()).then(function(d){if(d.ok){msg.textContent='✅ تمت الإضافة';msg.style.color='#16a34a';document.getElementById('holiday-date').value='';document.getElementById('holiday-label').value='';loadHolidaysList();}else{msg.textContent='❌ '+d.msg;msg.style.color='#dc2626';}setTimeout(function(){msg.textContent='';},3000);});
}
function deleteHolidayEntry(id){if(!confirm('حذف هذه الإجازة؟'))return;fetch('/web/api/buses/holidays/'+id,{method:'DELETE'}).then(r=>r.json()).then(function(d){if(d.ok)loadHolidaysList();});}
(function(){var _busInited=false;var _origShowTab=window.showTab;if(typeof _origShowTab==='function'){window.showTab=function(key){_origShowTab(key);if(key==='buses'&&!_busInited){_busInited=true;loadBusesList();document.getElementById('bus-trip-date').value=today;}};}})();
"""

    h = '<!DOCTYPE html><html lang="ar" dir="rtl"><head>'
    h += '<meta charset="UTF-8">'
    h += '<meta name="viewport" content="width=device-width,initial-scale=1">'
    h += '<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">'
    h += '<title>' + str(school) + ' — لوحة التحكم</title>'
    h += '<style>' + str(css) + '</style>'
    h += '</head><body>'
    h += '<div class="topbar">'
    h += '<div class="tb-l"><button id="mt" onclick="toggleSidebar()"><span></span><span></span><span></span></button>'
    h += '<h1><i class="fas fa-university" style="margin-left:8px;font-size:18px"></i> <span id="sc-name">' + str(school) + '</span></h1></div>'
    h += '<div class="tb-r"><div class="ub"><i class="fas fa-user-circle"></i> <span id="user-name">أهلاً بك...</span></div>'
    h += '<a href="/web/logout" class="lo">خروج</a></div></div>'
    h += '<div id="ov" onclick="closeSidebar()"></div>'
    h += '<div class="sidebar" id="sb">' + str(sidebar_html) + '</div>'
    h += '<div class="content"><div id="tc">' + str(content_html) + '</div></div>'
    h += '<script>' + str(js) + '</script>'
    h += '</body></html>'
    return h




# ═══════════════════════════════════════════════════════════════
# APIs إضافية للواجهة الجديدة
# ═══════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════
# APIs إضافية للواجهة الجديدة
# ═══════════════════════════════════════════════════════════════

# أسرارٌ لا تُعاد في /web/api/config: كان المسار يعيد الإعداد كاملاً لأي مستخدم
# داخل — والمعلّم منهم — وفيه مفتاح المدير ومفتاح نسخ تلجرام ومفتاح جلسة
# الواتساب السحابية. الصفحة لا تقرأ أياً منها (تقرأ الاسم والقوالب والأوقات)،
# و`save-config` يحدّث المفاتيح المُرسَلة وحدها، فلا يمحوها الإخفاء.
_CONFIG_SECRET_KEYS = ("cloud_token", "telegram_backup_token", "telegram_backup_chat",
                       "evolution_api_key", "evolution_webhook_token")


@router.get("/web/api/config", response_class=JSONResponse)
async def web_get_config(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        cfg = dict(load_config())
        for _k in _CONFIG_SECRET_KEYS:
            if _k in cfg:
                cfg[_k] = ""
        return JSONResponse(cfg)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/save-config", response_class=JSONResponse)
async def web_save_config(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        data = await req.json()
        cfg  = load_config()
        # التوقيت الصيفي والشتوي: لا يُكتب school_start_time مباشرةً فينفصل عن
        # التوقيت المختار — يمرّ بـapply_school_timing. والصفحة القديمة (بلا التوقيتين)
        # ترسل الوقت وحده فيصير وقتَ التوقيت المختار.
        _tk = ("school_timing", "school_start_time_summer", "school_start_time_winter",
               "school_start_time")
        timing = {k: data.pop(k) for k in _tk if k in data}
        cfg.update(data)
        if timing:
            from config_manager import apply_school_timing
            if set(timing) - {"school_start_time"}:
                apply_school_timing(cfg, season=timing.get("school_timing"),
                                    summer=timing.get("school_start_time_summer"),
                                    winter=timing.get("school_start_time_winter"))
            else:
                apply_school_timing(cfg, start=timing["school_start_time"])
        with open(CONFIG_JSON, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        global _CONFIG_CACHE, _CONFIG_MTIME
        _CONFIG_CACHE = cfg
        try: _CONFIG_MTIME = os.path.getmtime(CONFIG_JSON)
        except: pass
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/users", response_class=JSONResponse)
async def web_get_users(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "المدير فقط"}, status_code=403)
    try:
        users = get_all_users()
        # إذا كان حقل الجوال فارغاً، نحاول سحبه من teachers.json (مطابقة رقم الهوية = username)
        try:
            import json as _json
            with open(TEACHERS_JSON, encoding='utf-8') as _tf:
                _teachers = _json.load(_tf).get('teachers', [])
            _tid_map = {str(t.get('رقم الهوية','')).strip(): str(t.get('رقم الجوال','')).strip()
                        for t in _teachers if t.get('رقم الجوال')}
            for u in users:
                if not u.get('phone') and _tid_map.get(str(u.get('username','')).strip()):
                    u['phone'] = _tid_map[str(u['username']).strip()]
        except Exception:
            pass
        return JSONResponse({"ok": True, "users": users})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/add-user", response_class=JSONResponse)
async def web_add_user(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "المدير فقط"}, status_code=403)
    try:
        data = await req.json()
        ok, msg = create_user(
            data["username"], data["password"],
            data.get("role", "teacher"), data.get("full_name", ""))
        return JSONResponse({"ok": ok, "msg": msg})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/delete-user/{user_id}", response_class=JSONResponse)
async def web_delete_user(user_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    if user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "المدير فقط"}, status_code=403)
    try:
        delete_user(user_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/backups", response_class=JSONResponse)
async def web_get_backups(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        backups = get_backup_list()
        return JSONResponse({"ok": True, "backups": backups})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/create-backup", response_class=JSONResponse)
async def web_create_backup(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        ok, path, size = create_backup()
        if ok:
            return JSONResponse({"ok": True, "filename": path, "size_kb": size})
        return JSONResponse({"ok": False, "msg": path})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/download-backup/{filename:path}", response_class=JSONResponse)
async def web_download_backup(filename: str, request: Request):
    user = _get_current_user(request)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    # النسخ الاحتياطية تحوي قاعدة البيانات كاملة — للمدير فقط
    if user.get("role") != "admin":
        return JSONResponse({"error": "هذا الإجراء للمدير فقط"}, status_code=403)
    try:
        from fastapi.responses import FileResponse
        # الاسم فقط داخل مجلد النسخ — لا تُقبل مسارات مطلقة أو صعود بالمجلدات
        path = os.path.join(BACKUP_DIR, os.path.basename(filename))
        if not os.path.exists(path):
            return JSONResponse({"error": "الملف غير موجود"}, status_code=404)
        return FileResponse(path, filename=os.path.basename(path),
                            media_type="application/zip")
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.post("/web/api/restore-backup", response_class=JSONResponse)
async def web_restore_backup(req: Request):
    user = _get_current_user(req)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False, "msg": "هذا الإجراء للمدير فقط"}, status_code=403)
    try:
        data = await req.json()
        filename = str(data.get("filename", "")).strip()
        password = str(data.get("password", "")).strip()
        if not filename or not password:
            return JSONResponse({"ok": False, "msg": "بيانات مفقودة"})

        if authenticate(user["username"], password) is None:
            return JSONResponse({"ok": False, "msg": "كلمة المرور غير صحيحة"})

        # الاسم فقط داخل مجلد النسخ — لا تُقبل مسارات مطلقة
        fpath = os.path.join(BACKUP_DIR, os.path.basename(filename))
        if not os.path.exists(fpath):
            return JSONResponse({"ok": False, "msg": "ملف النسخة غير موجود"})

        # نسخة من الوضع الحالي قبل الاستعادة
        create_backup()

        # بيانٌ واحد مع `create_backup`: كان هنا سردٌ مستقل يستخرج القاعدة
        # وثلاثة JSON، فتبقى الوسائط في الحزمة ولا تعود أبداً.
        from database import restore_backup
        ok, msg, n = restore_backup(fpath)
        if not ok:
            return JSONResponse({"ok": False, "msg": msg}, status_code=500)
        load_students(force_reload=True)
        return JSONResponse({"ok": True, "restored": n, "msg": msg})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/delete-absence/{record_id}", response_class=JSONResponse)
async def web_delete_absence(record_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("DELETE FROM absences WHERE id=?", (record_id,))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/delete-tardiness/{record_id}", response_class=JSONResponse)
async def web_delete_tardiness_rec(record_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("DELETE FROM tardiness WHERE id=?", (record_id,))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/approve-permission/{perm_id}", response_class=JSONResponse)
async def web_approve_permission(perm_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute(
            "UPDATE permissions SET status='موافق', approved_by=?, approved_at=? WHERE id=?",
            (user["sub"], datetime.datetime.utcnow().isoformat(), perm_id))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/update-student-phone", response_class=JSONResponse)
async def web_update_student_phone(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        student_id = str(data["student_id"])
        phone      = str(data["phone"]).strip()
        store = load_students(force_reload=True)
        updated = False
        for cls in store["list"]:
            for s in cls["students"]:
                if str(s["id"]) == student_id:
                    s["phone"] = phone
                    updated = True
        if updated:
            import os as _os
            create_backup()
            _tmp = STUDENTS_JSON + ".tmp"
            with open(_tmp, "w", encoding="utf-8") as f:
                json.dump({"classes": store["list"]}, f, ensure_ascii=False, indent=2)
            _os.replace(_tmp, STUDENTS_JSON)
            load_students(force_reload=True)
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "msg": "الطالب غير موجود"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/absences-range", response_class=JSONResponse)
async def web_absences_range(request: Request, from_date: str = None,
                              to_date: str = None, class_id: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        start = from_date or now_riyadh_date()
        end   = to_date   or now_riyadh_date()
        rows  = query_absences_in_range(start, end, class_id or None)
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ملاحظة: كان هنا تعريف ثانٍ لـ /web/api/schedule محجوب بالتعريف الأول
# ولم يكن يُنفَّذ أبداً. دُمج في api_get_schedule أعلاه (السطر ~1269).


@router.post("/web/api/save-schedule", response_class=JSONResponse)
async def web_save_schedule_item(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        con  = get_db(); cur = con.cursor()
        cur.execute("""INSERT OR REPLACE INTO schedule
            (day_of_week, class_id, period, teacher_name)
            VALUES (?, ?, ?, ?)""",
            (int(data["day_of_week"]), data["class_id"],
             int(data["period"]), data.get("teacher_name", "")))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/tardiness-recipients", response_class=JSONResponse)
async def web_get_recipients(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        cfg  = load_config()
        recs = cfg.get("tardiness_recipients", [])
        return JSONResponse({"ok": True, "recipients": recs})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/add-tardiness-recipient", response_class=JSONResponse)
async def web_add_recipient(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        cfg  = load_config()
        recs = cfg.get("tardiness_recipients", [])
        recs.append({"name": data["name"], "phone": data["phone"],
                     "role": data.get("role", "")})
        cfg["tardiness_recipients"] = recs
        with open(CONFIG_JSON, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/counselor-sessions", response_class=JSONResponse)
async def web_counselor_sessions(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("SELECT * FROM counselor_sessions ORDER BY date DESC LIMIT 100")
        rows = [dict(r) for r in cur.fetchall()]; con.close()
        return JSONResponse({"ok": True, "sessions": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/add-counselor-session", response_class=JSONResponse)
async def web_add_counselor_session(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        con  = get_db(); cur = con.cursor()
        cur.execute("""INSERT INTO counselor_sessions
            (date, student_id, student_name, class_name, reason, notes, action_taken, created_at)
            VALUES (?,?,?,?,?,?,?,?)""",
            (data.get("date"), data.get("student_id"), data.get("student_name"),
             data.get("class_name"), data.get("reason"), data.get("notes"),
             data.get("action_taken"), datetime.datetime.utcnow().isoformat()))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── زيارات أولياء الأمور ─────────────────────────────────────

@router.get("/web/api/parent-visits", response_class=JSONResponse)
async def web_get_parent_visits(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        date_from = request.query_params.get("from")
        date_to   = request.query_params.get("to")
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        q = "SELECT * FROM parent_visits WHERE 1=1"
        params = []
        if date_from:
            q += " AND date>=?"; params.append(date_from)
        if date_to:
            q += " AND date<=?"; params.append(date_to)
        q += " ORDER BY date DESC, visit_time DESC LIMIT 500"
        cur.execute(q, params)
        rows = [dict(r) for r in cur.fetchall()]
        con.close()
        return JSONResponse({"ok": True, "visits": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/parent-visits", response_class=JSONResponse)
async def web_add_parent_visit(req: Request):
    user = _get_current_user(req)
    if not user:
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        required = ["date", "visit_time", "student_id", "student_name",
                    "class_name", "visit_reason", "received_by", "visit_result"]
        missing = [f for f in required if not data.get(f)]
        if missing:
            return JSONResponse({"ok": False, "msg": "حقول مطلوبة: " + ", ".join(missing)})
        data["created_by"] = user.get("sub", "")
        from database import insert_parent_visit
        new_id = insert_parent_visit(data)
        return JSONResponse({"ok": True, "id": new_id})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/parent-visits/{vid}", response_class=JSONResponse)
async def web_delete_parent_visit(vid: int, request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        from database import delete_parent_visit
        delete_parent_visit(vid)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/parent-visits/report", response_class=HTMLResponse)
async def web_parent_visits_report(request: Request):
    """تقرير زيارات أولياء الأمور — صفحة HTML جاهزة للطباعة."""
    user = _get_current_user(request)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")

    date_from   = request.query_params.get("from", "")
    date_to     = request.query_params.get("to",   "")
    filter_cls  = request.query_params.get("cls",  "")
    filter_rsn  = request.query_params.get("reason", "")
    filter_rcv  = request.query_params.get("rcv",  "")

    cfg         = load_config()
    school_name = cfg.get("school_name", "المدرسة")
    logo_tag    = logo_img_tag_from_config(cfg)

    # ── جلب البيانات ──────────────────────────────────────────
    con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
    q = "SELECT * FROM parent_visits WHERE 1=1"
    params = []
    if date_from: q += " AND date>=?"; params.append(date_from)
    if date_to:   q += " AND date<=?"; params.append(date_to)
    if filter_cls: q += " AND class_name=?"; params.append(filter_cls)
    if filter_rsn: q += " AND visit_reason=?"; params.append(filter_rsn)
    if filter_rcv: q += " AND received_by=?"; params.append(filter_rcv)
    q += " ORDER BY date ASC, visit_time ASC"
    cur.execute(q, params)
    rows = [dict(r) for r in cur.fetchall()]
    con.close()

    # ── إحصائيات ──────────────────────────────────────────────
    total = len(rows)
    reason_counts   = {}
    rcv_counts      = {}
    result_counts   = {}
    class_counts    = {}
    for r in rows:
        reason_counts[r["visit_reason"]]  = reason_counts.get(r["visit_reason"], 0) + 1
        rcv_counts[r["received_by"]]      = rcv_counts.get(r["received_by"], 0) + 1
        result_counts[r["visit_result"]]  = result_counts.get(r["visit_result"], 0) + 1
        class_counts[r["class_name"]]     = class_counts.get(r["class_name"], 0) + 1

    def _stat_rows(d):
        return "".join(
            f'<tr><td>{k}</td><td style="text-align:center;font-weight:700">{v}</td></tr>'
            for k, v in sorted(d.items(), key=lambda x: -x[1])
        )

    # ── صفوف الجدول التفصيلي ──────────────────────────────────
    detail_rows = ""
    for i, r in enumerate(rows, 1):
        detail_rows += (
            f'<tr>'
            f'<td style="text-align:center">{i}</td>'
            f'<td style="text-align:center">{r["date"]}</td>'
            f'<td style="text-align:center">{r["visit_time"]}</td>'
            f'<td>{r["student_name"]}</td>'
            f'<td style="text-align:center">{r["class_name"]}</td>'
            f'<td>{r.get("guardian_name","")}</td>'
            f'<td>{r["visit_reason"]}</td>'
            f'<td style="text-align:center">{r["received_by"]}</td>'
            f'<td>{r["visit_result"]}</td>'
            f'<td style="font-size:11px;color:#555">{r.get("notes","")}</td>'
            f'</tr>'
        )
    if not detail_rows:
        detail_rows = '<tr><td colspan="10" style="text-align:center;color:#999;padding:20px">لا توجد زيارات في هذه الفترة</td></tr>'

    period_label = ""
    if date_from and date_to:
        period_label = f"من {date_from} إلى {date_to}"
    elif date_from:
        period_label = f"من {date_from}"
    elif date_to:
        period_label = f"حتى {date_to}"
    else:
        period_label = "كامل السجل"

    html = f"""<!DOCTYPE html>
<html dir="rtl" lang="ar">
<head>
<meta charset="UTF-8">
<title>تقرير زيارات أولياء الأمور — {school_name}</title>
<style>
  @page {{ size: A4; margin: 18mm 14mm; }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: 'Segoe UI', Tahoma, Arial, sans-serif; direction: rtl;
         color: #1e293b; font-size: 12px; background: #fff; }}

  /* ── رأس التقرير ── */
  .header {{ display: flex; align-items: center; justify-content: space-between;
             border-bottom: 3px solid #1565C0; padding-bottom: 10px; margin-bottom: 16px; }}
  .header-center {{ text-align: center; flex: 1; }}
  .header-center h1 {{ font-size: 18px; color: #1565C0; font-weight: 700; margin-bottom: 4px; }}
  .header-center h2 {{ font-size: 13px; color: #475569; font-weight: 400; }}
  .header-side {{ min-width: 70px; text-align: center; }}
  .meta-bar {{ display: flex; gap: 24px; background: #EFF6FF; border: 1px solid #BFDBFE;
               border-radius: 8px; padding: 8px 14px; margin-bottom: 16px;
               font-size: 11.5px; flex-wrap: wrap; }}
  .meta-bar span {{ color: #1e40af; }}
  .meta-bar strong {{ color: #1e3a5f; margin-left: 4px; }}

  /* ── بطاقات الإحصاء ── */
  .stats-grid {{ display: grid; grid-template-columns: repeat(4,1fr); gap: 10px; margin-bottom: 16px; }}
  .stat-card {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px 8px;
                text-align: center; background: #f8fafc; }}
  .stat-card .val {{ font-size: 22px; font-weight: 700; color: #1565C0; line-height: 1.1; }}
  .stat-card .lbl {{ font-size: 10px; color: #64748b; margin-top: 3px; }}

  /* ── جداول الملخص ── */
  .summary-grid {{ display: grid; grid-template-columns: repeat(3,1fr); gap: 12px; margin-bottom: 18px; }}
  .sum-box h3 {{ font-size: 11px; font-weight: 700; color: #1565C0;
                 padding: 5px 8px; background: #EFF6FF; border-radius: 6px 6px 0 0;
                 border: 1px solid #BFDBFE; border-bottom: none; }}
  .sum-box table {{ width: 100%; border-collapse: collapse;
                    border: 1px solid #e2e8f0; border-radius: 0 0 6px 6px; overflow: hidden; }}
  .sum-box td {{ padding: 5px 8px; border-bottom: 1px solid #f1f5f9; font-size: 11px; }}
  .sum-box tr:last-child td {{ border-bottom: none; }}
  .sum-box tr:nth-child(even) {{ background: #f8fafc; }}

  /* ── الجدول التفصيلي ── */
  .section-title {{ font-size: 13px; font-weight: 700; color: #1565C0;
                    border-right: 4px solid #1565C0; padding-right: 8px;
                    margin-bottom: 10px; }}
  table.main {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
  table.main th {{ background: #1565C0; color: #fff; padding: 7px 5px;
                   text-align: center; font-weight: 600; border: 1px solid #1043a0; }}
  table.main td {{ padding: 6px 5px; border: 1px solid #e2e8f0; vertical-align: top; }}
  table.main tr:nth-child(even) {{ background: #f8fafc; }}
  table.main tr:hover {{ background: #EFF6FF; }}

  /* ── تذييل ── */
  .footer {{ margin-top: 18px; border-top: 1px solid #e2e8f0; padding-top: 8px;
             display: flex; justify-content: space-between; color: #94a3b8; font-size: 10px; }}

  /* ── طباعة ── */
  @media print {{
    body {{ font-size: 11px; }}
    .no-print {{ display: none !important; }}
    table.main {{ page-break-inside: auto; }}
    table.main tr {{ page-break-inside: avoid; }}
  }}

  /* ── شريط الطباعة (يختفي عند الطباعة) ── */
  .print-bar {{ position: fixed; top: 0; left: 0; right: 0; background: #1565C0;
               color: #fff; padding: 8px 20px; display: flex; gap: 10px;
               align-items: center; z-index: 999; box-shadow: 0 2px 8px rgba(0,0,0,.2); }}
  .print-bar button {{ padding: 6px 18px; border: none; border-radius: 6px; cursor: pointer;
                       font-size: 13px; font-family: Tahoma; font-weight: 700; }}
  .btn-print {{ background: #fff; color: #1565C0; }}
  .btn-close {{ background: rgba(255,255,255,.2); color: #fff; }}
  @media screen {{ body {{ padding-top: 48px; }} }}
</style>
</head>
<body>

<!-- شريط الطباعة -->
<div class="print-bar no-print">
  <button class="btn-print" onclick="window.print()">🖨️ طباعة / حفظ PDF</button>
  <button class="btn-close" onclick="window.close()">✕ إغلاق</button>
  <span style="margin-right:auto;font-size:12px;opacity:.8">
    يمكنك حفظ كـ PDF من خيارات الطباعة
  </span>
</div>

<!-- رأس التقرير -->
<div class="header">
  <div class="header-side"><div style="max-width:70px;max-height:70px;overflow:hidden">{logo_tag}</div></div>
  <div class="header-center">
    <h1>تقرير زيارات أولياء الأمور</h1>
    <h2>{school_name}</h2>
  </div>
  <div class="header-side" style="text-align:left;font-size:10px;color:#64748b">
    {now_riyadh_date()}
  </div>
</div>

<!-- شريط المعلومات -->
<div class="meta-bar">
  <div><strong>الفترة:</strong> <span>{period_label}</span></div>
  <div><strong>إجمالي الزيارات:</strong> <span>{total}</span></div>
  {'<div><strong>الفصل:</strong> <span>' + filter_cls + '</span></div>' if filter_cls else ''}
  {'<div><strong>سبب الزيارة:</strong> <span>' + filter_rsn + '</span></div>' if filter_rsn else ''}
  {'<div><strong>الجهة المستقبلة:</strong> <span>' + filter_rcv + '</span></div>' if filter_rcv else ''}
</div>

<!-- بطاقات الإحصاء -->
<div class="stats-grid">
  <div class="stat-card">
    <div class="val">{total}</div>
    <div class="lbl">إجمالي الزيارات</div>
  </div>
  <div class="stat-card">
    <div class="val">{len(reason_counts)}</div>
    <div class="lbl">أنواع الأسباب</div>
  </div>
  <div class="stat-card">
    <div class="val">{len(class_counts)}</div>
    <div class="lbl">فصل مشارك</div>
  </div>
  <div class="stat-card">
    <div class="val">{len(rcv_counts)}</div>
    <div class="lbl">جهة استقبال</div>
  </div>
</div>

<!-- جداول الملخص -->
<div class="summary-grid">
  <div class="sum-box">
    <h3>📋 توزيع أسباب الزيارات</h3>
    <table>{_stat_rows(reason_counts) or '<tr><td>—</td></tr>'}</table>
  </div>
  <div class="sum-box">
    <h3>🏢 الجهات المستقبلة</h3>
    <table>{_stat_rows(rcv_counts) or '<tr><td>—</td></tr>'}</table>
  </div>
  <div class="sum-box">
    <h3>✅ نتائج الزيارات</h3>
    <table>{_stat_rows(result_counts) or '<tr><td>—</td></tr>'}</table>
  </div>
</div>

<!-- الجدول التفصيلي -->
<div class="section-title">📄 سجل الزيارات التفصيلي</div>
<table class="main">
  <thead>
    <tr>
      <th style="width:30px">#</th>
      <th style="width:80px">التاريخ</th>
      <th style="width:50px">الوقت</th>
      <th style="width:110px">اسم الطالب</th>
      <th style="width:80px">الفصل</th>
      <th style="width:100px">ولي الأمر</th>
      <th style="width:100px">سبب الزيارة</th>
      <th style="width:80px">الجهة</th>
      <th style="width:110px">النتيجة</th>
      <th>ملاحظات</th>
    </tr>
  </thead>
  <tbody>{detail_rows}</tbody>
</table>

<!-- التذييل -->
<div class="footer">
  <span>نظام درب — DarbStu</span>
  <span>تاريخ الطباعة: {now_riyadh_date()}</span>
  <span>إجمالي السجلات: {total}</span>
</div>

</body>
</html>"""
    return HTMLResponse(content=html, headers={
        "Content-Security-Policy": "default-src 'self' 'unsafe-inline'; img-src * data:;"
    })


# ─── تحويلات الموجّه الطلابي ─────────────────────────────────
@router.get("/web/api/counselor-referrals", response_class=JSONResponse)
async def web_counselor_referrals(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("""SELECT * FROM counselor_referrals
                       ORDER BY created_at DESC LIMIT 500""")
        rows = [dict(r) for r in cur.fetchall()]; con.close()
        return JSONResponse({"ok": True, "referrals": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/counselor-referrals/{ref_id}", response_class=JSONResponse)
async def web_delete_referral(ref_id: int, request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("DELETE FROM counselor_referrals WHERE id=?", (ref_id,))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/refer-to-counselor", response_class=JSONResponse)
async def web_refer_to_counselor(request: Request):
    """يحوّل الطلاب المحددين للموجّه الطلابي — مرآة لـ _refer_to_counselor المكتبية."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        ref_type = (data.get("type") or data.get("ref_type") or "غياب").strip()
        students = data.get("students") or []
        if ref_type not in ("غياب", "تأخر", "هروب"):
            return JSONResponse({"ok": False, "msg": "نوع التحويل غير صحيح"})
        if not students:
            return JSONResponse({"ok": False, "msg": "لا يوجد طلاب محددون"})

        now_str  = datetime.datetime.now().isoformat()
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")
        month    = date_str[:7] + "%"

        con = get_db(); cur = con.cursor()
        count_new = 0; skipped = 0
        for s in students:
            sid   = str(s.get("id") or s.get("student_id") or "").strip()
            sname = (s.get("name") or s.get("student_name") or "").strip()
            sclass = (s.get("class_name") or s.get("class") or "").strip()
            cnt    = int(s.get("count") or s.get("absence_count") or 0)
            if not sid or not sname:
                continue

            if ref_type == "هروب":
                # الهارب موجود مسبقاً — نحدّث حالته إلى "مُحال"
                cur.execute("""UPDATE counselor_referrals SET status='مُحال'
                               WHERE student_id=? AND referral_type='هروب'""", (sid,))
                if cur.rowcount:
                    count_new += 1
                else:
                    skipped += 1
                continue

            # تجنّب التكرار: نفس الطالب + نفس النوع + نفس الشهر
            cur.execute("""SELECT id FROM counselor_referrals
                           WHERE student_id=? AND referral_type=? AND date LIKE ?""",
                        (sid, ref_type, month))
            if cur.fetchone():
                skipped += 1
                continue

            abs_c = cnt if ref_type == "غياب" else 0
            tard_c = cnt if ref_type == "تأخر" else 0
            cur.execute("""
                INSERT INTO counselor_referrals
                    (date, student_id, student_name, class_name, referral_type,
                     absence_count, tardiness_count, notes, referred_by, status, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (date_str, sid, sname, sclass, ref_type,
                  abs_c, tard_c, "", user.get("sub","الويب"), "جديد", now_str))
            count_new += 1

        con.commit(); con.close()
        return JSONResponse({"ok": True, "added": count_new, "skipped": skipped})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/counselor-profile/{student_id}", response_class=JSONResponse)
async def web_counselor_profile(student_id: str, request: Request):
    """ملف الطالب الإرشادي المجمّع: تحليل + جلسات + تحويلات."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        analysis = get_student_full_analysis(student_id)
        # تنظيف الحقول الثقيلة غير المطلوبة في الملف الإرشادي
        analysis.pop("monthly", None)
        analysis.pop("dow_count", None)

        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()

        # الجلسات الإرشادية
        cur.execute("""SELECT * FROM counselor_sessions
                       WHERE student_id=? ORDER BY date DESC""", (student_id,))
        sessions = [dict(r) for r in cur.fetchall()]

        # التحويلات
        cur.execute("""SELECT * FROM counselor_referrals
                       WHERE student_id=? ORDER BY created_at DESC""", (student_id,))
        referrals = [dict(r) for r in cur.fetchall()]

        # العقود السلوكية إن وُجدت
        contracts = []
        try:
            cur.execute("""SELECT * FROM behavioral_contracts
                           WHERE student_id=? ORDER BY date DESC""", (student_id,))
            contracts = [dict(r) for r in cur.fetchall()]
        except Exception:
            pass

        con.close()

        return JSONResponse({
            "ok": True,
            "analysis": analysis,
            "sessions": sessions,
            "referrals": referrals,
            "contracts": contracts
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── تنبيهات التأخر (مرآة لتنبيهات الغياب) ───────────────────
@router.get("/web/api/alerts-tardiness", response_class=JSONResponse)
async def web_alerts_tardiness(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        cfg = load_config()
        threshold = cfg.get("alert_tardiness_threshold", 3)
        import datetime as _dt
        month = _dt.datetime.now().strftime("%Y-%m")

        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("""
            SELECT student_id,
                   MAX(student_name) as student_name,
                   MAX(class_name)   as class_name,
                   COUNT(*)          as tardiness_count,
                   MAX(date)         as last_date
            FROM tardiness
            WHERE date LIKE ?
            GROUP BY student_id
            HAVING tardiness_count >= ?
            ORDER BY tardiness_count DESC
        """, (month + "%", threshold))
        rows = [dict(r) for r in cur.fetchall()]; con.close()

        # التحقق من المحوّلين مسبقاً هذا الشهر
        con2 = get_db(); cur2 = con2.cursor()
        cur2.execute("""SELECT student_id FROM counselor_referrals
                        WHERE referral_type='تأخر' AND date LIKE ?""",
                     (month + "%",))
        already_ref = {r[0] for r in cur2.fetchall()}
        con2.close()

        for r in rows:
            r["already_referred"] = r["student_id"] in already_ref

        return JSONResponse({"ok": True, "rows": rows, "threshold": threshold})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/results", response_class=JSONResponse)
async def web_get_results(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("SELECT * FROM student_results ORDER BY uploaded_at DESC LIMIT 500")
        rows = [dict(r) for r in cur.fetchall()]; con.close()
        return JSONResponse({"ok": True, "results": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/results", response_class=JSONResponse)
async def web_clear_results(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        clear_student_results()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/noor-export", response_class=JSONResponse)
async def web_noor_export(request: Request, date: str = None):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        import tempfile
        from fastapi.responses import FileResponse
        date_str = date or now_riyadh_date()
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx",
                                          prefix="noor_web_")
        tmp.close()
        export_to_noor_excel(date_str, tmp.name)
        return FileResponse(
            tmp.name,
            filename=f"noor_{date_str}.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ── تحديث /web/api/me لإرسال الاسم الكامل ────────────────────
# (نُعيد تعريفه بدون @app لأن الأصلي موجود — نستخدم middleware بدلاً)
# تُضاف name للـ me endpoint عبر الكود الأصلي — لا داعي لإعادة التعريف


# ═════════════════════════════════════════════════════════════
# APIs إضافية لدعم تبويبات الويب الكاملة
# ═════════════════════════════════════════════════════════════

@router.get("/web/api/check-whatsapp", response_class=JSONResponse)
async def web_check_whatsapp(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        ok = check_whatsapp_server_status()
        return JSONResponse({"ok": bool(ok), "msg": "متصل" if ok else "غير متصل"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/add-student", response_class=JSONResponse)
async def web_add_student(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        sid   = (data.get("student_id") or "").strip()
        name  = (data.get("name") or "").strip()
        cid   = (data.get("class_id") or "").strip()
        phone = (data.get("phone") or "").strip()
        if not sid or not name or not cid:
            return JSONResponse({"ok": False, "msg": "الرقم والاسم والفصل مطلوبة"})

        store = load_students(force_reload=True)
        classes = store.get("list", [])

        # التحقق من عدم التكرار
        for c in classes:
            for s in c.get("students", []):
                if str(s.get("id")) == sid:
                    return JSONResponse({"ok": False, "msg": f"الرقم {sid} مستخدم مسبقاً"})

        # البحث عن الفصل (قد يكون class_id أو اسم الفصل)
        target = None
        for c in classes:
            if c.get("id") == cid or c.get("name") == cid:
                target = c
                break
        if not target:
            return JSONResponse({"ok": False, "msg": "الفصل غير موجود"})

        target.setdefault("students", []).append({
            "id": sid, "name": name, "phone": phone
        })

        import json as _j, os as _os
        _tmp = STUDENTS_JSON + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as f:
            _j.dump({"classes": classes}, f, ensure_ascii=False, indent=2)
        _os.replace(_tmp, STUDENTS_JSON)

        global STUDENTS_STORE
        STUDENTS_STORE = None
        load_students(force_reload=True)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/students/{student_id}", response_class=JSONResponse)
async def web_delete_student(student_id: str, req: Request):
    user = _get_current_user(req)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح — للمدير والوكيل فقط"}, status_code=403)
    try:
        store = load_students(force_reload=True)
        found = False
        deleted_name = ""
        for cls in store["list"]:
            for i, s in enumerate(cls["students"]):
                if str(s["id"]) == str(student_id):
                    deleted_name = s.get("name", "")
                    del cls["students"][i]
                    found = True
                    break
            if found:
                break
        if not found:
            return JSONResponse({"ok": False, "msg": "الطالب غير موجود"})
        create_backup()
        import os as _os
        _tmp = STUDENTS_JSON + ".tmp"
        with open(_tmp, "w", encoding="utf-8") as f:
            json.dump({"classes": store["list"]}, f, ensure_ascii=False, indent=2)
        _os.replace(_tmp, STUDENTS_JSON)
        load_students(force_reload=True)
        from database import add_transferred_student
        add_transferred_student(student_id, deleted_name)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/import-students", response_class=JSONResponse)
async def web_import_students(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from fastapi import UploadFile
        import tempfile
        form = await request.form()
        upload = form.get("file")
        mode = (form.get("mode") or "generic").strip()
        if not upload:
            return JSONResponse({"ok": False, "msg": "لم يتم رفع ملف"})

        suffix = ".xlsx"
        fn = getattr(upload, "filename", "") or ""
        if fn.lower().endswith(".xls"):
            suffix = ".xls"

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, prefix="stu_import_")
        content = await upload.read()
        tmp.write(content); tmp.close()

        # وضع «إضافة فقط»: يدمج الجدد بالهوية دون لمس الموجودين — للأول
        # ثانوي الجدد. مستقلٌّ عن الاستبدال المعتاد.
        if mode == "noor_merge":
            from database import import_noor_add_only
            mres = import_noor_add_only(tmp.name)
            try: os.unlink(tmp.name)
            except Exception: pass
            load_students(force_reload=True)   # الذاكرة صُفّرت داخل الدالة
            return JSONResponse({
                "ok": True, "merge": True,
                "added": mres.get("added", 0),
                "kept": mres.get("kept", 0),
                "notes": mres.get("notes") or [],
            })

        if mode == "noor":
            result = import_students_from_excel_sheet2_format(tmp.name)
        else:
            # وضع عام — نحاول نفس دالة نور أولاً ثم نسجل الأعداد
            result = import_students_from_excel_sheet2_format(tmp.name)

        try: os.unlink(tmp.name)
        except Exception: pass

        # الدالة تُرجع {"classes": [...]} ولا تُرجع مفتاح "ok" إطلاقاً،
        # فكان الشرط القديم يفشل دائماً ويبلّغ «فشل الاستيراد» رغم نجاحه.
        cls_list = (result or {}).get("classes") or []
        if not cls_list:
            return JSONResponse({"ok": False,
                                 "msg": (result or {}).get("msg", "فشل الاستيراد")})

        global STUDENTS_STORE
        STUDENTS_STORE = None
        load_students(force_reload=True)
        return JSONResponse({
            "ok": True,
            "count": sum(len(c.get("students") or []) for c in cls_list),
            "classes": len(cls_list),
            "stage": result.get("_stage", ""),
            "skipped": result.get("_skipped", 0),
            "notes": result.get("_notes") or [],
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/upload-results", response_class=JSONResponse)
async def web_upload_results(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        form = await request.form()
        upload = form.get("file")
        year = (form.get("year") or "").strip()
        if not upload or not year:
            return JSONResponse({"ok": False, "msg": "العام الدراسي وملف PDF مطلوبان"})

        # حفظ في موقع ثابت مشترك بين التطبيق والويب
        results_dir = os.path.join(DATA_DIR, "results")
        os.makedirs(results_dir, exist_ok=True)
        safe_name = f"results_{year}.pdf"
        dest = os.path.join(results_dir, safe_name)
        content = await upload.read()
        with open(dest, "wb") as f:
            f.write(content)

        # فهرسة الـ PDF وحفظ النتائج في DB (نفس دوال التطبيق المكتبي)
        try:
            students = parse_results_pdf(dest)
            inserted, _ = save_results_to_db(students, year)
            return JSONResponse({
                "ok": True,
                "count": len(students),
                "inserted": inserted,
                "year": year,
                "path": safe_name
            })
        except ImportError as ie:
            return JSONResponse({"ok": False, "msg": f"يلزم تثبيت pdfplumber: {ie}"})
        except Exception as pe:
            return JSONResponse({"ok": False, "msg": f"فشل تحليل PDF: {pe}"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/save-noor-config", response_class=JSONResponse)
async def web_save_noor_config(request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        import json as _j
        cfg = load_config()
        cfg["noor_auto_export"] = bool(data.get("auto_export", False))
        cfg["noor_export_time"] = str(data.get("export_time", "13:00"))
        with open(CONFIG_JSON, "w", encoding="utf-8") as f:
            _j.dump(cfg, f, ensure_ascii=False, indent=2)
        invalidate_config_cache()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/class-report", response_class=JSONResponse)
async def web_class_report(request: Request, class_id: str = "", semester: str = ""):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        import datetime as _dt
        # نطاق تاريخ الفصل الدراسي
        today = _dt.date.today()
        yr = today.year
        # السنة الدراسية تبدأ في أغسطس (بداية الدوام السعودي غالباً منتصف أغسطس):
        # الشهر >= 8 → العام الحالي، وإلا العام السابق. فالفصل الأول يشمل أغسطس.
        acad_yr = yr if today.month >= 8 else yr - 1
        sem_ranges = {
            "1": (f"{acad_yr}-08-01",    f"{acad_yr+1}-01-31"),
            "2": (f"{acad_yr+1}-02-01",  f"{acad_yr+1}-06-30"),
            "3": (f"{acad_yr+1}-05-01",  f"{acad_yr+1}-08-31"),
        }
        date_from, date_to = sem_ranges.get(semester, ("1900-01-01", "2999-12-31"))

        store = load_students(force_reload=False)
        all_classes = store.get("list", [])

        # فلترة الفصل إذا طُلب
        if class_id:
            target_classes = [c for c in all_classes if c.get("id") == class_id or c.get("name") == class_id]
            if not target_classes:
                return JSONResponse({"ok": False, "msg": "الفصل غير موجود"})
        else:
            target_classes = all_classes

        # حساب الغياب والتأخر لكل طالب من قاعدة البيانات
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        abs_rows = cur.execute(
            "SELECT student_id, COUNT(DISTINCT date) as cnt FROM absences WHERE date BETWEEN ? AND ? AND student_id NOT IN (SELECT student_id FROM transferred_students) GROUP BY student_id",
            (date_from, date_to)
        ).fetchall()
        tard_rows = cur.execute(
            "SELECT student_id, COUNT(*) as cnt FROM tardiness WHERE date BETWEEN ? AND ? AND student_id NOT IN (SELECT student_id FROM transferred_students) GROUP BY student_id",
            (date_from, date_to)
        ).fetchall()
        con.close()
        abs_map  = {str(r["student_id"]): r["cnt"] for r in abs_rows}
        tard_map = {str(r["student_id"]): r["cnt"] for r in tard_rows}

        rows = []
        total_abs = 0; total_tard = 0; total_stu = 0
        for cls in target_classes:
            cls_name = cls.get("name", "")
            for s in cls.get("students", []):
                sid = str(s.get("id"))
                a = abs_map.get(sid, 0)
                t = tard_map.get(sid, 0)
                total_abs += a; total_tard += t; total_stu += 1
                rows.append({"id": sid, "name": s.get("name",""), "class_name": cls_name, "absences": a, "tardiness": t})
        rows.sort(key=lambda r: -r["absences"])

        n = max(total_stu, 1)
        return JSONResponse({
            "ok": True,
            "class_name": target_classes[0].get("name","") if len(target_classes) == 1 else "جميع الفصول",
            "students": total_stu,
            "total_absences": total_abs,
            "total_tardiness": total_tard,
            "avg_absent_per_student": round(total_abs / n, 2),
            "rows": rows
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/grade-analysis", response_class=JSONResponse)
async def web_grade_analysis(request: Request, class_id: str = ""):
    """يُرجع آخر تحليل محفوظ — يستخدم لعرض الكاش بعد الرفع."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        cache_dir = os.path.join(DATA_DIR, "grade_analysis")
        cache_file = os.path.join(cache_dir, "last_analysis.html")
        if os.path.exists(cache_file):
            with open(cache_file, "r", encoding="utf-8") as f:
                html = f.read()
            return JSONResponse({"ok": True, "html": html, "has_data": True})
        return JSONResponse({"ok": True, "html": "", "has_data": False})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/grade-analysis-upload", response_class=JSONResponse)
async def web_grade_analysis_upload(request: Request):
    """يستقبل ملف نتائج (PDF/Excel/CSV) ويحلّله بنفس محرّك التطبيق المكتبي."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        import tempfile
        form = await request.form()
        upload = form.get("file")
        if not upload:
            return JSONResponse({"ok": False, "msg": "لم يتم رفع ملف"})

        fn = getattr(upload, "filename", "") or "results.pdf"
        ext = os.path.splitext(fn)[1].lower() or ".pdf"
        if ext not in (".pdf", ".xlsx", ".xls", ".csv"):
            return JSONResponse({"ok": False, "msg": f"صيغة غير مدعومة: {ext}"})

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext, prefix="ga_")
        content = await upload.read()
        tmp.write(content); tmp.close()

        try:
            # التحليل بنفس محرّك التطبيق المكتبي
            students = _ga_parse_file(tmp.name)
            if not students:
                return JSONResponse({"ok": False, "msg": "لم يُعثر على بيانات طلاب في الملف"})

            # بناء HTML التفاعلي من النسخة المتقدمة
            html = _ga_build_html(students)

            # ملخص سريع للإحصائيات للكروت العلوية
            total_students = len(students)
            all_pcts = []
            for s in students:
                for sub in s.get("subjects", []):
                    if sub.get("max_score", 0) > 0:
                        all_pcts.append(sub["score"] / sub["max_score"] * 100)
            avg = round(sum(all_pcts) / len(all_pcts), 1) if all_pcts else 0
            pass_rate = round(sum(1 for p in all_pcts if p >= 50) / len(all_pcts) * 100, 1) if all_pcts else 0

            # حفظ كاش HTML والبيانات الخام للطباعة
            cache_dir = os.path.join(DATA_DIR, "grade_analysis")
            os.makedirs(cache_dir, exist_ok=True)
            with open(os.path.join(cache_dir, "last_analysis.html"), "w", encoding="utf-8") as f:
                f.write(html)
            
            # حفظ البيانات الخام (JSON) لتمكين إعادة توليد التقارير أو الطباعة
            with open(os.path.join(cache_dir, "last_analysis.json"), "w", encoding="utf-8") as f:
                json.dump(students, f, ensure_ascii=False, indent=2)

            return JSONResponse({
                "ok": True,
                "html": html,
                "students": total_students,
                "average": avg,
                "pass_rate": pass_rate
            })
        except Exception as e:
            import traceback
            return JSONResponse({"ok": False, "msg": str(e), "trace": traceback.format_exc()[:500]}, status_code=500)
        finally:
            try: os.unlink(tmp.name)
            except Exception: pass
    except Exception as e:
        import traceback
        return JSONResponse({"ok": False, "msg": str(e), "trace": traceback.format_exc()[:500]}, status_code=500)


@router.get("/web/api/grade-analysis-print")
async def web_grade_analysis_print(request: Request, subject: str = "الكل"):
    """يولد نسخة HTML مهيئة للطباعة (A4) لآخر تحليل نتائج."""
    # الصفحة تُفتح بـ window.open من اللوحة فتُرسل الكوكي تلقائياً —
    # لكنها تعرض درجات الطلاب، فلا تُخدَم لزائر غير مسجَّل.
    if not _get_current_user(request):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    try:
        cache_file = os.path.join(DATA_DIR, "grade_analysis", "last_analysis.json")
        if not os.path.exists(cache_file):
            return HTMLResponse("<html><body><h3>لم يتم إجراء أي تحليل بعد</h3></body></html>")
        
        with open(cache_file, "r", encoding="utf-8") as f:
            students = json.load(f)
        
        from grade_analysis import _ga_build_print_html
        html = _ga_build_print_html(students, sel_subject=subject)
        
        # إضافة سكريبت للطباعة التلقائية
        if "</body>" in html:
            html = html.replace("</body>", "<script>window.onload = function(){ window.print(); }</script></body>")
            
        return HTMLResponse(html)
    except Exception as e:
        return HTMLResponse(f"<html><body><h3>خطأ في تجهيز الطباعة: {str(e)}</h3></body></html>")


# ─── الموجّه الطلابي: نسخة مطابقة للتطبيق المكتبي ──────────
@router.get("/web/api/counselor-list", response_class=JSONResponse)
async def web_counselor_list(request: Request):
    """قائمة المحوّلين بنفس منطق _load_counselor_data المكتبية:
    - إزالة التكرار (نُبقي الأحدث لكل طالب)
    - حساب الغياب والتأخر الفعليَّين من جداول الأحداث
    - آخر إجراء من counselor_alerts
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("""
            SELECT student_id, student_name, class_name,
                   referral_type, absence_count, tardiness_count,
                   date, status, notes
            FROM counselor_referrals
            ORDER BY date DESC
        """)
        referrals = [dict(r) for r in cur.fetchall()]

        seen = set(); unique = []
        for ref in referrals:
            if ref["student_id"] not in seen:
                seen.add(ref["student_id"])
                unique.append(ref)

        rows = []
        for ref in unique:
            sid = ref["student_id"]
            cur.execute("SELECT COUNT(DISTINCT date) as c FROM absences WHERE student_id=?", (sid,))
            r = cur.fetchone(); abs_c = r["c"] if r else (ref.get("absence_count") or 0)
            cur.execute("SELECT COUNT(*) as c FROM tardiness WHERE student_id=?", (sid,))
            r = cur.fetchone(); tard_c = r["c"] if r else (ref.get("tardiness_count") or 0)
            try:
                cur.execute("""SELECT type, date FROM counselor_alerts
                               WHERE student_id=? ORDER BY date DESC LIMIT 1""", (sid,))
                last = cur.fetchone()
                last_action = f"{last['type']} ({last['date']})" if last else "لا يوجد"
            except Exception:
                last_action = "لا يوجد"

            rows.append({
                "student_id":   sid,
                "student_name": ref["student_name"],
                "class_name":   ref["class_name"],
                "absences":     abs_c,
                "tardiness":    tard_c,
                "last_action":  last_action,
                "referral_type": ref["referral_type"],
                "date":         ref["date"],
                "status":       ref.get("status") or "جديد",
            })
            
        # ── إضافة تحويلات المعلمين (student_referrals) غير المغلقة ──
        cur.execute("SELECT * FROM student_referrals WHERE status != 'resolved' ORDER BY created_at DESC")
        stu_refs = [dict(r) for r in cur.fetchall()]
        status_lbl = {
            "pending": "بانتظار الوكيل",
            "with_deputy": "مع الوكيل",
            "with_counselor": "للموجّه",
        }
        for sr in stu_refs:
            st = sr["status"]
            lbl = status_lbl.get(st, st)
            action = f"{lbl} | {sr.get('teacher_name', '')}"
            rows.append({
                "student_id":   sr["student_id"],
                "student_name": sr["student_name"],
                "class_name":   sr["class_name"],
                "absences":     0,
                "tardiness":    0,
                "last_action":  action,
                "referral_type": "تحويل معلم",  # لتمييزها في القائمة
                "date":         (sr.get("ref_date") or sr.get("created_at") or "")[:10],
                "status":       st,
                "ref_id":       sr["id"],
            })
            
        con.close()
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-add-manual", response_class=JSONResponse)
async def web_counselor_add_manual(request: Request):
    """إضافة طالب يدوياً للموجّه — مرآة لـ _open_add_student_dialog المكتبية."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        sid    = (data.get("student_id") or "").strip()
        sname  = (data.get("student_name") or "").strip()
        sclass = (data.get("class_name") or "").strip()
        reason = (data.get("reason") or "غياب").strip()
        notes  = (data.get("notes") or "").strip()
        force  = bool(data.get("force", False))

        if not sid or not sname:
            return JSONResponse({"ok": False, "msg": "الطالب مطلوب"})

        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()

        # حساب الغياب/التأخر الفعلي
        cur.execute("SELECT COUNT(DISTINCT date) as c FROM absences WHERE student_id=?", (sid,))
        r = cur.fetchone(); abs_c = r["c"] if r else 0
        cur.execute("SELECT COUNT(*) as c FROM tardiness WHERE student_id=?", (sid,))
        r = cur.fetchone(); tard_c = r["c"] if r else 0

        # التحقق من التكرار هذا الشهر
        now_str  = datetime.datetime.now().isoformat()
        date_str = now_str[:10]
        month_prefix = date_str[:7]
        cur.execute("""SELECT id FROM counselor_referrals
                       WHERE student_id=? AND date LIKE ?""", (sid, month_prefix + "%"))
        existing = cur.fetchone()
        if existing and not force:
            con.close()
            return JSONResponse({"ok": False, "duplicate": True,
                                  "msg": f"الطالب {sname} موجود بالفعل في قائمة الموجّه هذا الشهر"})

        cur.execute("""
            INSERT INTO counselor_referrals
                (date, student_id, student_name, class_name, referral_type,
                 absence_count, tardiness_count, notes, referred_by, status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (date_str, sid, sname, sclass, reason,
              abs_c, tard_c, notes, "إضافة يدوية - ويب", "جديد", now_str))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.delete("/web/api/counselor-delete-student/{student_id}", response_class=JSONResponse)
async def web_counselor_delete_student(student_id: str, request: Request):
    """حذف الطالب من قائمة الموجّه (كل سجلاته في counselor_referrals)."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("DELETE FROM counselor_referrals WHERE student_id=?", (student_id,))
        affected = cur.rowcount
        con.commit(); con.close()
        return JSONResponse({"ok": True, "deleted": affected})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/counselor-history/{student_id}", response_class=JSONResponse)
async def web_counselor_history(student_id: str, request: Request):
    """السجل الإرشادي الكامل لطالب: جلسات + تنبيهات + عقود."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        cur.execute("SELECT * FROM counselor_sessions WHERE student_id=? ORDER BY date DESC",
                    (student_id,))
        sessions = [dict(r) for r in cur.fetchall()]
        try:
            cur.execute("SELECT * FROM counselor_alerts WHERE student_id=? ORDER BY date DESC",
                        (student_id,))
            alerts = [dict(r) for r in cur.fetchall()]
        except Exception:
            alerts = []
        try:
            cur.execute("SELECT * FROM behavioral_contracts WHERE student_id=? ORDER BY date DESC",
                        (student_id,))
            contracts = [dict(r) for r in cur.fetchall()]
        except Exception:
            contracts = []
        con.close()
        return JSONResponse({
            "ok": True,
            "sessions": sessions,
            "alerts": alerts,
            "contracts": contracts
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-alert", response_class=JSONResponse)
async def web_counselor_add_alert(request: Request):
    """إضافة تنبيه/استدعاء جديد للطالب — مرآة لزر التنبيهات المكتبي."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        sid    = (data.get("student_id") or "").strip()
        sname  = (data.get("student_name") or "").strip()
        atype  = (data.get("type") or "تنبيه").strip()
        method = (data.get("method") or "اتصال هاتفي").strip()
        status = (data.get("status") or "تم").strip()
        if not sid:
            return JSONResponse({"ok": False, "msg": "الطالب مطلوب"})

        now_str = datetime.datetime.now().isoformat()
        date_str = now_str[:10]
        con = get_db(); cur = con.cursor()
        cur.execute("""INSERT INTO counselor_alerts
            (date, student_id, student_name, type, method, status, created_at)
            VALUES (?,?,?,?,?,?,?)""",
            (date_str, sid, sname, atype, method, status, now_str))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-contract", response_class=JSONResponse)
async def web_counselor_add_contract(request: Request):
    """إضافة عقد سلوكي للطالب."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        sid    = (data.get("student_id") or "").strip()
        sname  = (data.get("student_name") or "").strip()
        sclass = (data.get("class_name") or "").strip()
        subject     = (data.get("subject") or "").strip()
        period_from = (data.get("period_from") or "").strip()
        period_to   = (data.get("period_to") or "").strip()
        notes       = (data.get("notes") or "").strip()
        if not sid:
            return JSONResponse({"ok": False, "msg": "الطالب مطلوب"})

        now_str = datetime.datetime.now().isoformat()
        date_str = now_str[:10]
        con = get_db(); cur = con.cursor()
        cur.execute("""INSERT INTO behavioral_contracts
            (date, student_id, student_name, class_name, subject, period_from, period_to, notes, created_at)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (date_str, sid, sname, sclass, subject, period_from, period_to, notes, now_str))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── البنود الافتراضية للجلسة الإرشادية (مطابقة للتطبيق المكتبي) ──
_SESSION_DEFAULT_GOALS = [
    "الحد من غياب الطالب المتكرر بلا عذر",
    "أن يدرك الطالب أضرار الغياب على تحصيله الدراسي",
    "أن ينظم الطالب وقته ويجتهد في دراسته",
]
_SESSION_DEFAULT_DISCUSSIONS = [
    "حوار ونقاش وعصف ذهني مع الطالب حول أضرار الغياب",
    "معرفة أسباب الغياب ومساعدة الطالب للتغلب عليها",
    "استخدام أسلوب الضبط الذاتي وشرحه للطالب للحد من الغياب بلا عذر",
]
_SESSION_DEFAULT_RECS = [
    "التزام الطالب بالحضور للمدرسة وعدم غيابه إلا بعذر مقبول",
    "التزام الطالب بتنظيم الوقت والضبط الذاتي",
    "التأكيد على إدارة المدرسة بعدم التساهل في تطبيق لائحة المواظبة في جميع المراحل، وتكثيف التوعية الإعلامية لنشر ثقافة الانتباط، واحترام أوقات الدراسة، وجعل المدرسة بيئة جاذبة للطالب",
]


@router.get("/web/api/counselor-session-defaults", response_class=JSONResponse)
async def web_counselor_session_defaults(request: Request):
    """يُرجع البنود الافتراضية للجلسة + أرقام جوال المدير والوكيل."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    cfg = load_config()
    c1 = (cfg.get("counselor1_name", "") or "").strip()
    c2 = (cfg.get("counselor2_name", "") or "").strip()
    active = (cfg.get("active_counselor", "1") or "1").strip()
    # الاسم الافتراضي بناءً على الموجّه النشط
    if active == "2" and c2:
        default_name = c2
    else:
        default_name = c1 or c2 or "الموجّه الطلابي"
    return JSONResponse({
        "ok": True,
        "goals": _SESSION_DEFAULT_GOALS,
        "discussions": _SESSION_DEFAULT_DISCUSSIONS,
        "recommendations": _SESSION_DEFAULT_RECS,
        "counselor_name": default_name,
        "counselor1_name": c1,
        "counselor2_name": c2,
        "active_counselor": active,
        "school_name": cfg.get("school_name", "المدرسة"),
        "principal_phone": bool(cfg.get("principal_phone", "").strip()),
        "deputy_phone": bool(cfg.get("alert_admin_phone", "").strip()),
    })


def _persist_session(sid, sname, sclass, title, goals, discs, recs, notes_extra):
    """يحفظ الجلسة في DB — مرآة لـ _save_to_db المكتبية."""
    notes_db = ("الأهداف: " + "; ".join(goals) +
                "\nالمداولات: " + "; ".join(discs) +
                "\nالتوصيات: " + "; ".join(recs))
    if notes_extra:
        notes_db += "\nملاحظات: " + notes_extra
    action = "; ".join(recs) if recs else "تنبيه الطالب"
    date_db = datetime.datetime.now().strftime("%Y-%m-%d")
    con = get_db(); cur = con.cursor()
    cur.execute("""INSERT INTO counselor_sessions
        (date, student_id, student_name, class_name, reason, notes, action_taken, created_at)
        VALUES (?,?,?,?,?,?,?,?)""",
        (date_db, sid, sname, sclass, title, notes_db, action,
         datetime.datetime.now().isoformat()))
    con.commit(); con.close()


@router.post("/web/api/counselor-session-full", response_class=JSONResponse)
async def web_counselor_session_full(request: Request):
    """يحفظ جلسة إرشادية كاملة + اختياري إرسال للمدير/الوكيل عبر واتساب.
    action: 'save' | 'send_principal' | 'send_deputy' | 'send_both'
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        action = (data.get("action") or "save").strip()
        sid    = (data.get("student_id") or "").strip()
        sname  = (data.get("student_name") or "").strip()
        sclass = (data.get("class_name") or "").strip()
        title  = (data.get("title") or "الانضباط المدرسي").strip()
        goals  = [g for g in (data.get("goals") or []) if g and g.strip()]
        discs  = [d for d in (data.get("discussions") or []) if d and d.strip()]
        recs   = [r for r in (data.get("recommendations") or []) if r and r.strip()]
        notes_extra = (data.get("notes") or "").strip()
        date_str = (data.get("date") or "").strip() or datetime.datetime.now().strftime("%Y/%m/%d")

        if not sid or not sname:
            return JSONResponse({"ok": False, "msg": "بيانات الطالب مطلوبة"})

        cfg = load_config()
        # السماح للواجهة باختيار الموجّه (1 أو 2) أو إرسال الاسم مباشرة
        counselor_choice = (data.get("counselor_choice") or "").strip()
        counselor_name_in = (data.get("counselor_name") or "").strip()
        c1 = (cfg.get("counselor1_name", "") or "").strip()
        c2 = (cfg.get("counselor2_name", "") or "").strip()
        if counselor_name_in:
            counselor_name = counselor_name_in
        elif counselor_choice == "2":
            counselor_name = c2 or c1 or "الموجّه الطلابي"
        elif counselor_choice == "1":
            counselor_name = c1 or c2 or "الموجّه الطلابي"
        else:
            counselor_name = c1 or c2 or "الموجّه الطلابي"
        principal_phone = cfg.get("principal_phone", "").strip()
        deputy_phone    = cfg.get("alert_admin_phone", "").strip()

        # حفظ في DB
        _persist_session(sid, sname, sclass, title, goals, discs, recs, notes_extra)

        if action == "save":
            return JSONResponse({"ok": True, "saved": True})

        # بناء بيانات الجلسة لـ PDF
        session_data = {
            "student_name":    sname,
            "class_name":      sclass,
            "date":            date_str,
            "title":           title,
            "goals":           goals,
            "discussions":     discs,
            "recommendations": recs,
            "notes":           notes_extra,
            "counselor_name":  counselor_name,
        }

        try:
            pdf_bytes = generate_session_pdf(session_data)
        except Exception as pe:
            return JSONResponse({"ok": False, "msg": f"تعذّر إنشاء PDF: {pe}"})

        fname = f"جلسة_ارشادية_{sname}_{date_str.replace('/','-')}.pdf"

        targets = []
        if action in ("send_principal", "send_both"):
            if not principal_phone:
                return JSONResponse({"ok": False, "msg": "لم يُسجَّل جوال مدير المدرسة في الإعدادات"})
            targets.append((principal_phone, "مدير المدرسة"))
        if action in ("send_deputy", "send_both"):
            if not deputy_phone:
                return JSONResponse({"ok": False, "msg": "لم يُسجَّل جوال وكيل المدرسة في الإعدادات"})
            targets.append((deputy_phone, "وكيل المدرسة"))

        results = []
        sent_ok = 0
        for phone, role in targets:
            caption = f"📋 جلسة إرشادية — {sname} — {sclass} | {role}"
            ok, res = send_whatsapp_pdf(phone, pdf_bytes, fname, caption)
            results.append({"role": role, "ok": bool(ok), "msg": str(res)[:200]})
            if ok: sent_ok += 1

        all_ok = sent_ok > 0 or not targets
        fail_msgs = [r["msg"] for r in results if not r["ok"]]
        return JSONResponse({
            "ok": all_ok,
            "saved": True,
            "sent": sent_ok,
            "total": len(targets),
            "results": results,
            "msg": "" if all_ok else (fail_msgs[0] if fail_msgs else "فشل الإرسال")
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-session-pdf")
async def web_counselor_session_pdf(request: Request):
    """يُرجع PDF للجلسة الإرشادية للتحميل/الطباعة."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from fastapi.responses import Response
        data = await request.json()
        cfg = load_config()
        counselor_choice = (data.get("counselor_choice") or "").strip()
        counselor_name_in = (data.get("counselor_name") or "").strip()
        c1 = (cfg.get("counselor1_name", "") or "").strip()
        c2 = (cfg.get("counselor2_name", "") or "").strip()
        if counselor_name_in:
            counselor_name = counselor_name_in
        elif counselor_choice == "2":
            counselor_name = c2 or c1 or "الموجّه الطلابي"
        elif counselor_choice == "1":
            counselor_name = c1 or c2 or "الموجّه الطلابي"
        else:
            counselor_name = c1 or c2 or "الموجّه الطلابي"

        session_data = {
            "student_name":    (data.get("student_name") or "").strip(),
            "class_name":      (data.get("class_name") or "").strip(),
            "date":             (data.get("date") or datetime.datetime.now().strftime("%Y/%m/%d")),
            "title":            (data.get("title") or "الانضباط المدرسي").strip(),
            "goals":            [g for g in (data.get("goals") or []) if g and g.strip()],
            "discussions":      [d for d in (data.get("discussions") or []) if d and d.strip()],
            "recommendations":  [r for r in (data.get("recommendations") or []) if r and r.strip()],
            "notes":            (data.get("notes") or "").strip(),
            "counselor_name":   counselor_name,
        }
        pdf_bytes = generate_session_pdf(session_data)
        sname = session_data["student_name"] or "طالب"
        fname = f"جلسة_ارشادية_{sname}.pdf"
        # رؤوس HTTP لا تقبل إلا latin-1، فنستخدم RFC 5987 للأسماء العربية
        from urllib.parse import quote
        fname_ascii = "session.pdf"
        fname_enc = quote(fname, safe="")
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"inline; filename=\"{fname_ascii}\"; filename*=UTF-8''{fname_enc}"}
        )
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-contract-full", response_class=JSONResponse)
async def web_counselor_contract_full(request: Request):
    """يحفظ عقداً سلوكياً كاملاً + اختياري إرسال للمدير/الوكيل عبر واتساب.
    action: 'save' | 'send_principal' | 'send_deputy' | 'send_both'
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        action = (data.get("action") or "save").strip()
        sid    = (data.get("student_id") or "").strip()
        sname  = (data.get("student_name") or "").strip()
        sclass = (data.get("class_name") or "").strip()
        subject     = (data.get("subject") or "الانضباط السلوكي").strip()
        period_from = (data.get("period_from") or "").strip()
        period_to   = (data.get("period_to") or "").strip()
        notes       = (data.get("notes") or "").strip()
        date_str    = (data.get("date") or "").strip() or datetime.datetime.now().strftime("%Y-%m-%d")

        if not sid or not sname:
            return JSONResponse({"ok": False, "msg": "بيانات الطالب مطلوبة"})

        cfg = load_config()
        school = cfg.get("school_name", "المدرسة")
        counselor_choice = (data.get("counselor_choice") or "").strip()
        counselor_name_in = (data.get("counselor_name") or "").strip()
        c1 = (cfg.get("counselor1_name", "") or "").strip()
        c2 = (cfg.get("counselor2_name", "") or "").strip()
        if counselor_name_in:
            counselor_name = counselor_name_in
        elif counselor_choice == "2":
            counselor_name = c2 or c1 or "الموجّه الطلابي"
        elif counselor_choice == "1":
            counselor_name = c1 or c2 or "الموجّه الطلابي"
        else:
            counselor_name = c1 or c2 or "الموجّه الطلابي"
        principal_phone = cfg.get("principal_phone", "").strip()
        deputy_phone    = cfg.get("alert_admin_phone", "").strip()

        # حفظ في DB
        con = get_db(); cur = con.cursor()
        cur.execute("""INSERT INTO behavioral_contracts
            (date, student_id, student_name, class_name, subject, period_from, period_to, notes, created_at)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (date_str, sid, sname, sclass, subject, period_from, period_to, notes,
             datetime.datetime.now().isoformat()))
        con.commit(); con.close()

        if action == "save":
            return JSONResponse({"ok": True, "saved": True})

        contract_data = {
            "date":           date_str,
            "student_id":     sid,
            "student_name":   sname,
            "class_name":     sclass,
            "subject":        subject,
            "period_from":    period_from,
            "period_to":      period_to,
            "notes":          notes,
            "school_name":    school,
            "counselor_name": counselor_name,
        }
        try:
            pdf_bytes = generate_behavioral_contract_pdf(contract_data)
        except Exception as pe:
            return JSONResponse({"ok": False, "msg": f"تعذّر إنشاء PDF: {pe}"})

        fname = f"عقد_سلوكي_{sname}_{date_str}.pdf"

        targets = []
        if action in ("send_principal", "send_both"):
            if not principal_phone:
                return JSONResponse({"ok": False, "msg": "لم يُسجَّل جوال مدير المدرسة في الإعدادات"})
            targets.append((principal_phone, "مدير المدرسة"))
        if action in ("send_deputy", "send_both"):
            if not deputy_phone:
                return JSONResponse({"ok": False, "msg": "لم يُسجَّل جوال وكيل المدرسة في الإعدادات"})
            targets.append((deputy_phone, "وكيل المدرسة"))

        results = []
        sent_ok = 0
        for phone, role in targets:
            caption = f"📋 عقد سلوكي — {sname} — {sclass} | {role}"
            ok, res = send_whatsapp_pdf(phone, pdf_bytes, fname, caption)
            results.append({"role": role, "ok": bool(ok), "msg": str(res)[:200]})
            if ok: sent_ok += 1

        return JSONResponse({
            "ok": sent_ok > 0 or not targets,
            "saved": True,
            "sent": sent_ok,
            "total": len(targets),
            "results": results
        })
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/counselor-contract-pdf")
async def web_counselor_contract_pdf(request: Request):
    """يُرجع PDF للعقد السلوكي للتحميل/الطباعة."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from fastapi.responses import Response
        data = await request.json()
        cfg = load_config()
        counselor_choice = (data.get("counselor_choice") or "").strip()
        counselor_name_in = (data.get("counselor_name") or "").strip()
        c1 = (cfg.get("counselor1_name", "") or "").strip()
        c2 = (cfg.get("counselor2_name", "") or "").strip()
        if counselor_name_in:
            counselor_name_final = counselor_name_in
        elif counselor_choice == "2":
            counselor_name_final = c2 or c1 or "الموجّه الطلابي"
        elif counselor_choice == "1":
            counselor_name_final = c1 or c2 or "الموجّه الطلابي"
        else:
            counselor_name_final = c1 or c2 or "الموجّه الطلابي"
        contract_data = {
            "date":          (data.get("date") or datetime.datetime.now().strftime("%Y-%m-%d")),
            "student_id":    (data.get("student_id") or "").strip(),
            "student_name":  (data.get("student_name") or "").strip(),
            "class_name":    (data.get("class_name") or "").strip(),
            "subject":       (data.get("subject") or "الانضباط السلوكي").strip(),
            "period_from":   (data.get("period_from") or "").strip(),
            "period_to":     (data.get("period_to") or "").strip(),
            "notes":         (data.get("notes") or "").strip(),
            "school_name":   cfg.get("school_name", "المدرسة"),
            "counselor_name": counselor_name_final,
        }
        pdf_bytes = generate_behavioral_contract_pdf(contract_data)
        sname = contract_data["student_name"] or "طالب"
        fname = f"عقد_سلوكي_{sname}.pdf"
        from urllib.parse import quote
        fname_ascii = "contract.pdf"
        fname_enc = quote(fname, safe="")
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"inline; filename=\"{fname_ascii}\"; filename*=UTF-8''{fname_enc}"}
        )
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ==================== المسارات الجديدة (التحويلات ونماذج المعلم) ====================

@router.post("/web/api/create-referral", response_class=JSONResponse)
async def web_create_referral(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        data["teacher_name"] = user.get("full_name", user.get("username", ""))
        data["teacher_username"] = user.get("username", "")
        data["ref_date"] = now_riyadh_date()
        
        # التوافقية مع الـ Desktop app
        if "action1" in data and "teacher_action1" not in data:
            data["teacher_action1"] = data.pop("action1")
        if "action2" in data and "teacher_action2" not in data:
            data["teacher_action2"] = data.pop("action2")
            
        ref_id = create_student_referral(data)
        
        # Notify Deputy
        try:
            from database import get_deputy_phones
            phones = get_deputy_phones()
            cfg = load_config()
            if not phones and cfg.get("principal_phone"):
                phones = [cfg.get("principal_phone")]
            
            msg = (
                f"🔔 *تنبيه: تحويل طالب جديد*\n\n"
                f"الطالب: {data.get('student_name', '')}\n"
                f"الفصل: {data.get('class_name', '')}\n"
                f"المعلم: {data['teacher_name']}\n"
                f"التاريخ: {now_riyadh_date()}\n"
                f"رقم التحويل: {ref_id}\n\n"
                f"يرجى مراجعة نظام درب لاتخاذ الإجراء المناسب."
            )
            for ph in phones:
                try: send_whatsapp_message(ph, msg)
                except: pass
        except Exception:
            pass
            
        return JSONResponse({"ok": True, "ref_id": ref_id})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/referral-history", response_class=JSONResponse)
async def web_referral_history(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        rows = get_referrals_for_teacher(user.get("username", ""))
        return JSONResponse({"ok": True, "referrals": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/all-referrals", response_class=JSONResponse)
async def web_all_referrals(request: Request, status: str = None):
    user = _get_current_user(request)
    if not user or user.get("role") not in ["admin", "deputy", "supervisor", "counselor"]:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        rows = get_all_referrals(status)
        return JSONResponse({"ok": True, "referrals": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/referral/{ref_id}", response_class=JSONResponse)
async def web_get_referral(request: Request, ref_id: int):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        row = get_referral_by_id(ref_id)
        return JSONResponse({"ok": True, "referral": row})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/update-referral/{ref_id}", response_class=JSONResponse)
async def web_update_referral(request: Request, ref_id: int):
    user = _get_current_user(request)
    if not user or user.get("role") not in ["admin", "deputy", "supervisor"]:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        data["deputy_name"] = user.get("full_name", user.get("username", ""))
        data["deputy_date"] = now_riyadh_date()
        if data.get("refer_to_counselor"):
            data["status"] = "with_counselor"
            data["deputy_referred_date"] = now_riyadh_date()
            # Notify counselor
            try:
                from database import get_counselor_phones
                c_phones = get_counselor_phones()
                msg = f"🧠 *تحويل جديد للموجّه*\n\nالتحويل رقم: {ref_id}\nيرجى مراجعة نظام درب."
                for p in c_phones:
                    try: send_whatsapp_message(p, msg)
                    except: pass
            except: pass
        else:
            data["status"] = "with_deputy"
        update_referral_deputy(ref_id, data)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/close-referral/{ref_id}", response_class=JSONResponse)
async def web_close_referral(request: Request, ref_id: int):
    user = _get_current_user(request)
    if not user or user.get("role") not in ["admin", "deputy", "supervisor"]:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        close_referral(ref_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/update-counselor-referral/{ref_id}", response_class=JSONResponse)
async def web_update_counselor_referral(request: Request, ref_id: int):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        close_it = bool(data.get("close_it", False))
        
        # We enforce "resolved" or "with_counselor"
        data["status"] = "resolved" if close_it else "with_counselor"
        
        from database import update_referral_counselor, close_referral
        update_referral_counselor(ref_id, data)
        if close_it:
            close_referral(ref_id)
            
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/generate-teacher-form")
async def web_generate_teacher_form(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from fastapi.responses import Response
        data = await request.json()
        user_full_name = user.get("full_name") or user.get("username", "معلم")
        if not data.get("executor_name"):
            data["executor_name"] = user_full_name
        data["teacher_name"] = data["executor_name"]
        if not data.get("principal_name"):
            data["principal_name"] = load_config().get("principal_name", "")

        # معالجة الشواهد كـ Base64
        import base64, tempfile
        temp_files = []
        for key_b64, key_path in [("evidence_img_b64", "evidence_img"), ("img1_b64", "img1"), ("img2_b64", "img2")]:
            if data.get(key_b64):
                try:
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
                    tmp.write(base64.b64decode(data[key_b64]))
                    tmp.close()
                    data[key_path] = tmp.name
                    temp_files.append(tmp.name)
                except Exception: pass

        if data.get("form_type") == "lesson":
            pdf_bytes = generate_lesson_pdf(data)
        else:
            pdf_bytes = generate_program_pdf(data)
            
        for tf in temp_files:
            try: os.unlink(tf)
            except Exception: pass
            
        fname = f"نموذج_معلم_({data.get('form_type')}).pdf"
        from urllib.parse import quote
        fname_enc = quote(fname, safe="")
        return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": f"inline; filename*=UTF-8''{fname_enc}"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── CIRCULARS API ───────────────────────────────────────────────

@router.get("/web/api/circulars/list", response_class=JSONResponse)
async def web_list_circulars(request: Request):
    try:
        user = _get_current_user(request)
        if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
        rows = get_circulars(username=user["sub"], role=user["role"])
        return JSONResponse({"ok": True, "rows": rows})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/circulars/mark-read", response_class=JSONResponse)
async def web_mark_read(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    try:
        data = await req.json()
        mark_circular_as_read(int(data["id"]), user["sub"])
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/circulars/unread-count", response_class=JSONResponse)
async def web_unread_count(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"error": "غير مصرح"}, status_code=401)
    count = get_unread_circulars_count(user["sub"], user["role"])
    return JSONResponse({"ok": True, "count": count})

# ─── تقارير المعلمين ──────────────────────────────────────────────

@router.post("/web/api/teacher-reports/submit", response_class=JSONResponse)
async def web_submit_teacher_report(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import save_teacher_report
        import base64, tempfile
        data = await request.json()
        user_full_name = user.get("full_name") or user.get("username", "معلم")
        if not data.get("executor_name"):
            data["executor_name"] = user_full_name
        data["teacher_name"] = data["executor_name"]
        if not data.get("principal_name"):
            data["principal_name"] = load_config().get("principal_name", "")

        temp_files = []
        for key_b64, key_path in [("evidence_img_b64","evidence_img"),("img1_b64","img1"),("img2_b64","img2")]:
            if data.get(key_b64):
                try:
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
                    tmp.write(base64.b64decode(data[key_b64])); tmp.close()
                    data[key_path] = tmp.name; temp_files.append(tmp.name)
                except Exception: pass

        if data.get("form_type") == "lesson":
            pdf_bytes = generate_lesson_pdf(data)
            title = f"تحضير درس — {data.get('subject','')} — {data.get('date','')}"
        else:
            pdf_bytes = generate_program_pdf(data)
            title = f"تقرير تنفيذ — {data.get('executor','المنفذ')} — {data.get('date','')}"

        for tf in temp_files:
            try: os.unlink(tf)
            except Exception: pass

        save_teacher_report(
            form_type      = data.get("form_type","lesson"),
            title          = title,
            submitted_by   = user["sub"],
            submitted_name = user_full_name,
            pdf_data       = pdf_bytes
        )
        return JSONResponse({"ok": True, "msg": "تم إرسال التقرير للإدارة"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/teacher-reports", response_class=JSONResponse)
async def web_get_teacher_reports(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin","deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import get_teacher_reports
        return JSONResponse({"ok": True, "reports": get_teacher_reports()})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/teacher-reports/unread-count", response_class=JSONResponse)
async def web_teacher_reports_unread(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "count": 0})
    if user["role"] not in ("admin","deputy"): return JSONResponse({"ok": True, "count": 0})
    try:
        from database import get_unread_teacher_reports_count
        return JSONResponse({"ok": True, "count": get_unread_teacher_reports_count()})
    except Exception:
        return JSONResponse({"ok": True, "count": 0})

@router.get("/web/api/teacher-reports/{report_id}/pdf")
async def web_teacher_report_pdf(report_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin","deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import get_teacher_report_pdf
        from fastapi.responses import Response
        pdf = get_teacher_report_pdf(report_id)
        if not pdf: return JSONResponse({"ok": False, "msg": "لم يُعثر على التقرير"}, status_code=404)
        return Response(content=pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f"inline; filename=report_{report_id}.pdf"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/teacher-reports/{report_id}/read", response_class=JSONResponse)
async def web_mark_teacher_report(report_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin","deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import mark_teacher_report_read
        mark_teacher_report_read(report_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/teacher-reports/{report_id}", response_class=JSONResponse)
async def web_delete_teacher_report(report_id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin","deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import delete_teacher_report
        delete_teacher_report(report_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/circulars/create", response_class=JSONResponse)
async def web_create_circular(request: Request, title: str = Form(...), content: str = Form(""), target_role: str = Form("all"), file: UploadFile = File(None)):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        fpath = None
        if file and file.filename:
            os.makedirs(os.path.join(DATA_DIR, "attachments", "circulars"), exist_ok=True)
            # اسم الملف يأتي من العميل — نأخذ basename فقط ونزيل أي محرف
            # يسمح بالخروج من المجلد، وإلا أمكن الكتابة فوق ملفات البرنامج.
            safe_name = os.path.basename(file.filename.replace("\\", "/")) or "file"
            safe_name = re.sub(r'[^\w؀-ۿ.\- ]', '_', safe_name)[:120]
            fpath = os.path.join("attachments", "circulars",
                                 f"{int(datetime.datetime.now().timestamp())}_{safe_name}")
            with open(os.path.join(DATA_DIR, fpath), "wb") as b:
                import shutil
                shutil.copyfileobj(file.file, b)
        
        from database import create_circular
        create_circular(title, content, target_role, fpath)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/circulars/delete/{id}", response_class=JSONResponse)
async def web_delete_circular(id: int, request: Request):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        from database import delete_circular
        delete_circular(id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/send-teacher-form", response_class=JSONResponse)
async def web_send_teacher_form(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        user_full_name = user.get("full_name") or user.get("username", "معلم")
        if not data.get("executor_name"):
            data["executor_name"] = user_full_name
        data["teacher_name"] = data["executor_name"]
        if not data.get("principal_name"):
            data["principal_name"] = load_config().get("principal_name", "")

        # معالجة الشواهد كـ Base64
        import base64, tempfile
        temp_files = []
        for key_b64, key_path in [("evidence_img_b64", "evidence_img"), ("img1_b64", "img1"), ("img2_b64", "img2")]:
            if data.get(key_b64):
                try:
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
                    tmp.write(base64.b64decode(data[key_b64]))
                    tmp.close()
                    data[key_path] = tmp.name
                    temp_files.append(tmp.name)
                except Exception: pass

        if data.get("form_type") == "lesson":
            pdf_bytes = generate_lesson_pdf(data)
            caption = f"📘 نموذج تحضير درس\nالمنفذ: {data['executor_name']}\nالمادة: {data.get('subject','')}\nالتاريخ: {data.get('date','')}"
        else:
            pdf_bytes = generate_program_pdf(data)
            caption = f"📊 تقرير تنفيذ برنامج\nالمنفذ: {data['executor_name']}\nالتاريخ: {data.get('date','')}"
            
        for tf in temp_files:
            try: os.unlink(tf)
            except Exception: pass
            
        cfg = load_config()
        principal_phone = cfg.get("principal_phone", "").strip()
        if not principal_phone:
            return JSONResponse({"ok": False, "msg": "لم يُسجّل جوال مدير المدرسة في الإعدادات"})
            
        fname = f"form_{data.get('form_type')}.pdf"
        ok, res = send_whatsapp_pdf(principal_phone, pdf_bytes, fname, caption)
        if ok:
            return JSONResponse({"ok": True, "msg": "تم الإرسال لمدير المدرسة بنجاح"})
        else:
            return JSONResponse({"ok": False, "msg": "فشل إرسال رسالة الواتساب"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

# ─── REWARDS API ────────────────────────────────────────────────

@router.get("/web/api/rewards/perfect-attendance", response_class=JSONResponse)
async def api_perfect_attendance(request: Request, start: str, end: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from alerts_service import get_perfect_attendance_students
        students = get_perfect_attendance_students(start, end)
        return JSONResponse({"ok": True, "students": students})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/rewards/send", response_class=JSONResponse)
async def api_run_rewards(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False, "msg": "غير مصرح للمدير فقط"}, status_code=401)
    try:
        from alerts_service import run_weekly_rewards
        # تشغيل في خلفية (أو بشكل متزامن للويب لسهولة المتابعة)
        res = run_weekly_rewards()
        return JSONResponse({"ok": True, "results": res})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/rewards/settings", response_class=JSONResponse)
async def api_get_reward_settings(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    cfg = load_config()
    return JSONResponse({
        "ok": True,
        "enabled": cfg.get("weekly_reward_enabled", False),
        "day":     cfg.get("weekly_reward_day", 4),
        "hour":    cfg.get("weekly_reward_hour", 14),
        "minute":  cfg.get("weekly_reward_minute", 0),
        "template": cfg.get("weekly_reward_template", "")
    })

@router.post("/web/api/rewards/save-settings", response_class=JSONResponse)
async def api_save_reward_settings(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin":
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        data = await request.json()
        cfg = load_config()
        cfg["weekly_reward_enabled"] = bool(data.get("enabled"))
        cfg["weekly_reward_day"]     = int(data.get("day", 4))
        cfg["weekly_reward_hour"]    = int(data.get("hour", 14))
        cfg["weekly_reward_minute"]  = int(data.get("minute", 0))
        cfg["weekly_reward_template"] = data.get("template", "").strip()
        
        from config_manager import save_config
        save_config(cfg)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── POINTS & LEADERBOARD API ────────────────────────────────────

@router.get("/web/api/leaderboard", response_class=JSONResponse)
async def api_get_leaderboard(request: Request, limit: int = 20):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    from database import get_points_leaderboard
    rows = get_points_leaderboard(limit)
    return JSONResponse({"ok": True, "rows": rows})


@router.get("/web/api/teacher-balance", response_class=JSONResponse)
async def api_get_teacher_balance(request: Request, username: str, month: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        from database import get_teacher_points_balance
        used = get_teacher_points_balance(username, month)
        return JSONResponse({"ok": True, "balance": used})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})





@router.get("/web/api/portal-link/{student_id}", response_class=JSONResponse)
async def api_get_portal_link(request: Request, student_id: str):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    from database import get_or_create_portal_token
    token = get_or_create_portal_token(student_id)
    base_url = str(request.base_url).rstrip("/")
    return JSONResponse({"ok": True, "link": f"{base_url}/p/{token}"})


@router.post("/web/api/send-portal-link", response_class=JSONResponse)
async def api_send_portal_link(request: Request):
    """يولّد رابط بوابة ولي الأمر لطالب واحد ويرسله عبر الواتساب."""
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    try:
        body = await request.json()
        student_id   = str(body.get("student_id", "")).strip()
        student_name = str(body.get("student_name", "")).strip()
        phone        = str(body.get("phone", "")).strip()

        if not phone:
            return JSONResponse({"ok": False, "msg": "لا يوجد رقم جوال"})

        from database import get_or_create_portal_token
        from whatsapp_service import send_whatsapp_message
        from constants import CLOUDFLARE_DOMAIN

        token    = get_or_create_portal_token(student_id)
        base_url = f"https://{CLOUDFLARE_DOMAIN}"
        link     = f"{base_url}/p/{token}"

        _terms = get_terms()
        msg = (
            f"{_terms['guardian']}: {student_name}\n\n"
            f"يسعدنا إطلاعكم على رابط بوابة المتابعة المدرسية الخاص بـ{_terms['son']}،\n"
            f"يمكنكم من خلاله الاطلاع على الغياب والتأخر والإجراءات المتخذة.\n\n"
            f"🔗 رابط المتابعة:\n{link}\n\n"
            f"الرابط خاص بـ{_terms['son']} ولا يُشارَك مع أحد."
        )
        ok, status = send_whatsapp_message(phone, msg)
        return JSONResponse({"ok": ok, "msg": status})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── تأكيد أرقام أولياء الأمور ───────────────────────────────────
# حملة رسالةٍ لكل وليّ أمر تطلب الرد وحفظ رقم المدرسة — انظر
# contact_confirm.py. الدوال متزامنة (def) عمداً: الملخّص يقرأ كشف الطلاب
# ويسأل خادم الواتساب، فيجري في مجمّع الخيوط ولا يحجز حلقة الخادم.
def _cc_allowed(request: Request, roles=("admin", "deputy")):
    user = _get_current_user(request)
    return user if user and user.get("role") in roles else None


@router.get("/web/api/contact-confirm/status")
def contact_confirm_status(request: Request):
    if not _cc_allowed(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import contact_confirm
        return JSONResponse({"ok": True, **contact_confirm.summary()})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/contact-confirm/start")
def contact_confirm_start(request: Request):
    user = _cc_allowed(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import contact_confirm
        by = user.get("name") or user.get("username") or ""
        return JSONResponse({"ok": True, **contact_confirm.start(by)})
    except ValueError as e:                 # تجربةٌ تعمل الآن
        return JSONResponse({"ok": False, "msg": str(e)})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/contact-confirm/stop")
def contact_confirm_stop(request: Request):
    if not _cc_allowed(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import contact_confirm
        return JSONResponse({"ok": True, **contact_confirm.stop()})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/contact-confirm/reset")
def contact_confirm_reset(request: Request):
    # محو التقدّم يعيد الإرسال لمن وصلتهم الرسالة — للمدير وحده
    if not _cc_allowed(request, ("admin",)):
        return JSONResponse({"ok": False, "msg": "البدء من جديد للمدير فقط"},
                            status_code=403)
    try:
        import contact_confirm
        ok, msg = contact_confirm.reset()
        return JSONResponse({"ok": ok, "msg": msg, **contact_confirm.summary()})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/contact-confirm/test")
async def contact_confirm_test(request: Request):
    """تجربة حقيقية إلى رقم المدير وحده قبل الإرسال لأولياء الأمور."""
    user = _cc_allowed(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        import contact_confirm
        from starlette.concurrency import run_in_threadpool
        by = user.get("name") or user.get("username") or ""
        res = await run_in_threadpool(contact_confirm.start_test,
                                      str(body.get("phone") or ""),
                                      body.get("count") or 1, by)
        return JSONResponse({"ok": True, **res})
    except ValueError as e:                 # رقم غير صالح أو حملة تعمل
        return JSONResponse({"ok": False, "msg": str(e)})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/contact-confirm/test/stop")
def contact_confirm_test_stop(request: Request):
    if not _cc_allowed(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import contact_confirm
        return JSONResponse({"ok": True, **contact_confirm.stop(contact_confirm.TEST)})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# حملةٌ جارية تُستأنف بعد إعادة تشغيل البرنامج، بعد مهلةٍ يستقرّ فيها الخادم
try:
    import contact_confirm as _cc_boot
    _cc_boot.schedule_resume()
except Exception as _cc_e:
    print(f"[CONTACT-CONFIRM] تعذّر تحميل الحملة: {_cc_e}")


# ─── PARENT PORTAL (SNAP-VIEW) ───────────────────────────────────

# ═══════════════════════════════════════════════════════════════
#  مناداة ولي الأمر
# ═══════════════════════════════════════════════════════════════
# ولي الأمر يقف عند البوابة فيضغط زراً في صفحته الثابتة، فيظهر ابنه في
# أعلى شاشة الاستقبال بشريط أحمر. الرمز في الرابط هو الهوية — لا حساب
# ولا كلمة مرور، وهو ثابت لكل طالب فلا يتغير الرابط أبداً.

def _call_student_context(student_id):
    """اسم الطالب وفصله وحالته اليوم — للعرض في شاشة الاستقبال."""
    ctx = {"name": "", "class_id": "", "class_name": "", "status": ""}
    try:
        store = load_students() or {}
        for c in (store.get("list") or []):
            for s in (c.get("students") or []):
                if str(s.get("id")) == str(student_id):
                    ctx["name"] = s.get("name", "")
                    ctx["class_id"] = c.get("id", "")
                    ctx["class_name"] = c.get("name", "")
                    return ctx
    except Exception:
        pass
    return ctx


@router.post("/p/{token}/call", response_class=JSONResponse)
async def parent_portal_call(token: str, request: Request):
    """يبدأ ولي الأمر النداء. بلا مصادقة — الرمز نفسه هو الإذن."""
    student_id = get_student_id_by_portal_token(token)
    if not student_id:
        return JSONResponse({"ok": False, "error": "الرابط غير صالح"}, status_code=404)

    note = ""
    try:
        body = await request.json()
        note = str((body or {}).get("note", ""))[:200]
    except Exception:
        pass

    ctx = _call_student_context(student_id)
    res = create_parent_call(student_id, ctx["name"], ctx["class_id"], ctx["class_name"],
                             note=note, source="portal")
    if not res.get("created"):
        if res.get("reason") == "already_waiting":
            return JSONResponse({"ok": True, "already": True,
                                 "msg": "نداؤك مُسجَّل والمدرسة تراه الآن",
                                 "call": res.get("call")})
        if res.get("reason") == "cooldown":
            mins = max(1, int(res.get("wait_seconds", 0) / 60) + 1)
            return JSONResponse({"ok": False, "cooldown": True,
                                 "error": f"تم استلام ابنك للتو. يمكنك النداء مجدداً بعد {mins} دقيقة."},
                                status_code=429)
        return JSONResponse({"ok": False, "error": "تعذّر تسجيل النداء"}, status_code=400)

    return JSONResponse({"ok": True, "created": True,
                         "msg": "وصل نداؤك — سيخرج ابنك بعد قليل بإذن الله",
                         "call": res["call"]})


@router.get("/p/{token}/call-status", response_class=JSONResponse)
async def parent_portal_call_status(token: str):
    """يتابع ولي الأمر حالة ندائه دون تكرار الضغط."""
    student_id = get_student_id_by_portal_token(token)
    if not student_id:
        return JSONResponse({"ok": False, "error": "الرابط غير صالح"}, status_code=404)
    calls = get_parent_calls(date=now_riyadh_date(), student_id=student_id)
    waiting = next((c for c in calls if c["status"] == "waiting"), None)
    last_done = next((c for c in calls if c["status"] == "done"), None)
    return JSONResponse({"ok": True,
                         "waiting": bool(waiting),
                         "called_at": (waiting or {}).get("called_at", ""),
                         "last_done_at": (last_done or {}).get("handled_at", "")})


@router.get("/web/api/parent-calls/signal", response_class=JSONResponse)
async def web_parent_calls_signal(request: Request, date: str = None):
    """
    بصمة خفيفة لحالة النداءات — استعلام واحد على فهرس، بلا خلطة حضور.

    كانت الشاشة تسحب اللوحة كاملة كل ١٥ ثانية، وكل سحبة تُعيد حساب
    `reconcile_daily_attendance` للمدرسة كلها. فتقصير المهلة ليصل النداء
    أسرع كان يضاعف أثقل عملية في النظام على كل جهاز مفتوح.
    الآن تُستطلع هذه البصمة كل ثانيتين (استعلام مفهرس على جدول صغير)،
    ولا تُسحب اللوحة إلا إذا تغيّرت فعلاً — أسرعُ للمدرسة وأخفُّ للخادم
    في آن واحد.
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False}, status_code=401)
    target = (date or "").strip() or now_riyadh_date()
    try:
        con = get_db(); cur = con.cursor()
        cur.execute(
            "SELECT COUNT(*), COALESCE(MAX(id),0),"
            " SUM(CASE WHEN status='waiting' THEN 1 ELSE 0 END),"
            " COALESCE(MAX(handled_at),'')"
            " FROM parent_calls WHERE date=?", (target,))
        n, mx, waiting, last = cur.fetchone()
        con.close()
        return JSONResponse({"ok": True,
                             "sig": "%s:%s:%s:%s" % (n, mx, waiting or 0, last),
                             "waiting": int(waiting or 0)})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/parent-calls", response_class=JSONResponse)
async def web_parent_calls(request: Request, date: str = None):
    """شاشة الاستقبال: من في المدرسة الآن، والمنادَون في المقدمة.

    الحضور من الخلطة الموحّدة لا من جدول الغياب وحده، فالطالب قد يكون
    حاضراً ببصمة ولم يسجّله معلم بعد.
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "error": "غير مصرح"}, status_code=401)

    target = (date or "").strip() or now_riyadh_date()
    try:
        from attendance_blend import reconcile_daily_attendance
        blend = reconcile_daily_attendance(target)
        roster = blend.get("students") or []
    except Exception:
        roster = []

    calls = get_parent_calls(date=target)
    waiting = {c["student_id"]: c for c in calls if c["status"] == "waiting"}
    done_ids = {c["student_id"] for c in calls if c["status"] == "done"}

    # داخل المدرسة = حاضر أو متأخر. الغائب والهارب ليسا فيها.
    inside = []
    for s in roster:
        if s.get("status") not in ("حاضر", "متأخر"):
            continue
        sid = str(s.get("id"))
        w = waiting.get(sid)
        inside.append({
            "student_id": sid, "student_name": s.get("name", ""),
            "class_id": s.get("class_id", ""), "class_name": s.get("class_name", ""),
            "status": s.get("status", ""), "source": s.get("source", ""),
            "called": bool(w),
            "call_id": (w or {}).get("id"),
            "called_at": (w or {}).get("called_at", ""),
            "note": (w or {}).get("note", ""),
            "handled_today": sid in done_ids,
        })

    # المنادَون أولاً، والأقدم نداءً قبل الأحدث — من انتظر أطول يُخدم أولاً
    inside.sort(key=lambda r: (0 if r["called"] else 1,
                               r["called_at"] if r["called"] else "",
                               r["class_name"], r["student_name"]))

    # نداءات لطلاب ليسوا ضمن الحاضرين — تُعرض ولا تُخفى، فقد يكون
    # الحضور لم يُسجَّل بعد أو الطالب غائب وولي أمره لا يعلم.
    inside_ids = {r["student_id"] for r in inside}
    orphan = [{"student_id": c["student_id"], "student_name": c["student_name"],
               "class_name": c["class_name"], "call_id": c["id"],
               "called_at": c["called_at"], "note": c["note"]}
              for c in calls if c["status"] == "waiting" and c["student_id"] not in inside_ids]

    return JSONResponse({
        "ok": True, "date": target,
        "counts": {"inside": len(inside), "waiting": len(waiting),
                   "done": len(done_ids), "not_inside": len(orphan)},
        "students": inside, "calls_not_inside": orphan,
    })


@router.post("/web/api/parent-calls/{call_id}/status", response_class=JSONResponse)
async def web_parent_call_status(call_id: int, request: Request):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "error": "غير مصرح"}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    st = str((body or {}).get("status", "done")).strip()
    if st not in ("done", "cancelled", "waiting"):
        return JSONResponse({"ok": False, "error": "حالة غير معروفة"}, status_code=400)
    n = set_parent_call_status(call_id, st, user.get("username", ""))
    return JSONResponse({"ok": bool(n), "updated": n})


@router.get("/web/api/parent-calls/stats", response_class=JSONResponse)
async def web_parent_call_stats(request: Request, date_from: str = None,
                                date_to: str = None, limit: int = 20):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "error": "غير مصرح"}, status_code=401)
    rows = get_parent_call_stats(date_from, date_to, limit)
    return JSONResponse({"ok": True, "count": len(rows), "rows": rows})


def _portal_gradebook_card(student_id: str) -> str:
    """
    بطاقة دفتر المتابعة في بوابة ولي الأمر الحيّة.

    تُعرض الدرجة ومتوسط الفصل والمستوى والملاحظات. **ولا تُعرض المعالجة
    المقترحة**: تلك اقتراحاتٌ للمعلّم («تحويل للموجّه»، «عقد سلوكي») لم
    تقرّرها المدرسة، وعرضُها على الوالد يجعلها وعداً لم يُقطع.

    تُخفى كلها بـ portal_show_gradebook=false في config.json.
    """
    try:
        if not load_config().get("portal_show_gradebook", True):
            return ""
        data = _tt.student_across_subjects(str(student_id))
    except Exception:
        return ""
    if not data.get("ok") or not data.get("rows"):
        return ""

    rows = ""
    for r in data["rows"]:
        tot = "—" if r["total"] is None else r["total"]
        avg = "—" if r["class_avg"] is None else r["class_avg"]
        rows += (
            '<div class="absence-item">'
            '<span><b>%s</b> <span style="font-size:11px;opacity:.6">ف%s</span></span>'
            '<span style="display:flex;align-items:center;gap:8px">'
            '<span style="font-size:11px;color:#64748B">الفصل %s</span>'
            '<span style="background:%s;color:%s;padding:2px 8px;border-radius:9px;'
            'font-size:11px;font-weight:700">%s</span>'
            '<b style="font-size:15px">%s</b></span></div>'
            % (r["subject"], r["period"], avg,
               r["tier_bg"], r["tier_color"], r["tier"], tot))

    notes, seen = "", set()
    for r in data["rows"]:
        for f in r.get("flags", []):
            if (r["subject"], f) in seen:
                continue
            seen.add((r["subject"], f))
            notes += ('<div style="font-size:12px;background:#FFFBEB;color:#92400E;'
                      'border-right:3px solid #F59E0B;padding:6px 9px;border-radius:5px;'
                      'margin:5px 0"><b>%s:</b> %s</div>' % (r["subject"], f))

    avg_txt = "" if data.get("average") is None else \
        ' — المعدل العام %s' % data["average"]
    return (
        '<div class="section-title"><i class="fas fa-book-open" '
        'style="color:#0891B2"></i> الدرجات ومتابعة المعلمين</div>'
        '<div class="card" style="padding:10px">'
        '<p style="font-size:12px;opacity:.65;margin:0 0 8px;text-align:center">'
        'درجات أعمال السنة كما رصدها المعلمون حتى اليوم%s — وهي غير نهائية.</p>'
        '%s%s</div>' % (avg_txt, rows, notes))


@router.get("/p/{token}", response_class=HTMLResponse)
async def web_parent_portal(token: str):
    from database import (get_student_id_by_portal_token, get_student_total_points,
                          get_active_stories)
    from alerts_service import get_student_full_analysis
    student_id = get_student_id_by_portal_token(token)
    if not student_id:
        return HTMLResponse("<h1>404 - الرابط غير صالح</h1><p>عذراً، هذا الرابط غير موجود أو تم إبطاله.</p>", status_code=404)
    
    analysis = get_student_full_analysis(student_id)
    points = get_student_total_points(student_id)
    stories = get_active_stories()
    cfg = load_config()
    school = cfg.get("school_name", "مدرسة درب")

    # دفتر المتابعة — الدرجات وحدها دون المعالجة المقترحة
    gradebook_html = _portal_gradebook_card(student_id)

    # بناء قسم قصص المدرسة (Carousel)
    stories_html = ""
    if stories:
        slides = ""
        for i, s in enumerate(stories):
            active = "active" if i == 0 else ""
            slides += f"""
            <div class="slide {active}" style="background-image: url('/data/school_stories/{os.path.basename(s['image_path'])}')">
                <div class="slide-caption">{s['title'] or ''}</div>
            </div>"""
        
        stories_html = f"""
        <div class="section-title"><i class="fas fa-camera-retro" style="color: #E91E63"></i> قصص المدرسة</div>
        <div class="card" style="padding: 0; overflow: hidden; height: 250px; position: relative;">
            <div class="carousel">
                {slides}
            </div>
            <div class="carousel-dots">
                {"".join([f'<div class="dot {"active" if i==0 else ""}" onclick="showSlide({i})"></div>' for i in range(len(stories))])}
            </div>
        </div>
        """

    # بطاقة المناداة تُبنى خارج الـ f-string عمداً: الصفحة كلها f-string،
    # وأي قوس في JS بداخلها يلزمه تضعيف، وهو مصدر أخطاء صامتة.
    call_card = """
        <div class="card" id="callCard" style="border:2px solid #E11D48;background:#FFF1F2">
            <div style="font-weight:700;color:#9F1239;margin-bottom:6px">
                <i class="fas fa-bell"></i> وصلت إلى المدرسة؟
            </div>
            <p style="margin:0 0 12px;font-size:13px;color:#7F1D1D;line-height:1.7">
                اضغط الزر ليظهر اسم ابنك أمام موظف الاستقبال فوراً، فيُرسَل إليك دون انتظار.
            </p>
            <button id="callBtn" onclick="sendCall()" style="width:100%;padding:16px;border:0;
                border-radius:12px;background:#E11D48;color:#fff;font-size:17px;font-weight:700;
                cursor:pointer;font-family:inherit">
                أنا في الخارج — نادِ ابني
            </button>
            <div id="callMsg" style="margin-top:10px;font-size:13px;text-align:center;color:#7F1D1D"></div>
        </div>
        <script>
        var CALL_TOKEN = "__TOKEN__";
        function setMsg(t, color){
            var el = document.getElementById("callMsg");
            el.textContent = t; el.style.color = color || "#7F1D1D";
        }
        function markWaiting(at){
            var b = document.getElementById("callBtn");
            b.disabled = true; b.style.background = "#9CA3AF"; b.style.cursor = "default";
            b.textContent = "نداؤك مُسجَّل";
            setMsg("المدرسة ترى نداءك الآن" + (at ? " (" + at.slice(11,16) + ")" : ""), "#065F46");
        }
        async function sendCall(){
            var b = document.getElementById("callBtn");
            b.disabled = true; setMsg("جارٍ الإرسال...");
            try{
                var r = await fetch("/p/" + CALL_TOKEN + "/call", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({})
                });
                var d = await r.json();
                if(d.ok){ markWaiting((d.call || {}).called_at || ""); }
                else { setMsg(d.error || "تعذّر الإرسال", "#B91C1C"); b.disabled = false; }
            }catch(e){
                setMsg("تعذّر الاتصال — تحقق من الشبكة", "#B91C1C"); b.disabled = false;
            }
        }
        async function checkCall(){
            try{
                var r = await fetch("/p/" + CALL_TOKEN + "/call-status");
                var d = await r.json();
                if(d.ok && d.waiting){ markWaiting(d.called_at); }
            }catch(e){}
        }
        checkCall();
        setInterval(checkCall, 20000);
        </script>
""".replace("__TOKEN__", token)

    # تحويل البيانات لعرضها بشكل جذاب
    html = f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>بوابة ولي الأمر - {analysis.get('name', 'طالب')}</title>
    <link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
    <style>
        :root {{ --pr: #1565C0; --bg: #F8FAFC; --txt: #1E293B; --sh: 0 4px 6px -1px rgba(0,0,0,0.1); }}
        body {{ font-family: 'Cairo', sans-serif; background: var(--bg); color: var(--txt); margin: 0; padding: 20px; }}
        .container {{ max-width: 500px; margin: 0 auto; }}
        .header {{ text-align: center; margin-bottom: 30px; }}
        .card {{ background: #fff; border-radius: 20px; padding: 20px; box-shadow: var(--sh); margin-bottom: 20px; border: 1px solid #E2E8F0; }}
        .profile-header {{ display: flex; align-items: center; gap: 15px; margin-bottom: 15px; }}
        .avatar {{ width: 60px; height: 60px; background: #E0F2FE; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 24px; color: var(--pr); }}
        .student-name {{ font-weight: 900; font-size: 20px; margin: 0; }}
        .class-name {{ color: #64748B; font-size: 14px; margin: 0; }}
        .stats-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 15px; }}
        .stat-item {{ padding: 15px; border-radius: 15px; text-align: center; color: #fff; }}
        .stat-blue {{ background: linear-gradient(135deg, #3B82F6, #1E40AF); }}
        .stat-orange {{ background: linear-gradient(135deg, #F97316, #C2410C); }}
        .stat-red {{ background: linear-gradient(135deg, #EF4444, #B91C1C); }}
        .stat-green {{ background: linear-gradient(135deg, #10B981, #047857); }}
        .stat-value {{ font-size: 28px; font-weight: 900; margin-bottom: 5px; }}
        .stat-label {{ font-size: 12px; opacity: 0.9; }}
        .section-title {{ font-weight: 700; font-size: 16px; margin: 20px 0 10px; display: flex; align-items: center; gap: 8px; }}
        .absence-item {{ display: flex; justify-content: space-between; padding: 12px; border-bottom: 1px solid #F1F5F9; font-size: 14px; }}
        .absence-item:last-child {{ border-bottom: none; }}
        .points-badge {{ background: #FEF3C7; color: #92400E; padding: 4px 12px; border-radius: 20px; font-weight: 700; font-size: 14px; }}
        
        /* Carousel Styles */
        .carousel {{ height: 100%; width: 100%; position: relative; }}
        .slide {{ position: absolute; inset: 0; background-size: cover; background-position: center; opacity: 0; transition: opacity 0.5s ease; }}
        .slide.active {{ opacity: 1; }}
        .slide-caption {{ position: absolute; bottom: 0; left: 0; right: 0; background: rgba(0,0,0,0.5); color: #fff; padding: 10px; font-size: 13px; text-align: center; backdrop-filter: blur(4px); }}
        .carousel-dots {{ position: absolute; bottom: 40px; left: 0; right: 0; display: flex; justify-content: center; gap: 8px; }}
        .dot {{ width: 8px; height: 8px; border-radius: 50%; background: rgba(255,255,255,0.5); cursor: pointer; }}
        .dot.active {{ background: #fff; width: 20px; border-radius: 10px; }}
        
        .footer {{ text-align: center; color: #94A3B8; font-size: 12px; margin-top: 40px; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1 style="font-size: 24px; margin-bottom: 5px; color: var(--pr);">{school}</h1>
            <p style="margin:0; opacity:0.7">بوابة ولي الأمر الذكية</p>
        </div>

        <div class="card">
            <div class="profile-header">
                <div class="avatar"><i class="fas fa-user-graduate"></i></div>
                <div>
                    <h2 class="student-name">{analysis.get('name', 'طالب')}</h2>
                    <p class="class-name">{analysis.get('class_name', 'فصل')} — <span class="points-badge">{points} نقطة تميز ⭐</span></p>
                </div>
            </div>
        </div>

{call_card}

        <div class="stats-grid">
            <div class="stat-item stat-blue">
                <div class="stat-value">{analysis.get('total_absences', 0)}</div>
                <div class="stat-label">أيام غياب كلي</div>
            </div>
            <div class="stat-item stat-orange">
                <div class="stat-value">{analysis.get('total_tardiness', 0)}</div>
                <div class="stat-label">حالات تأخر</div>
            </div>
            <div class="stat-item stat-green">
                <div class="stat-value">{analysis.get('attendance_rate', '100')}%</div>
                <div class="stat-label">نسبة الانضباط</div>
            </div>
            <div class="stat-item stat-red">
                <div class="stat-value">{analysis.get('unexcused_days', 0)}</div>
                <div class="stat-label">غياب غير مبرر</div>
            </div>
        </div>

        {stories_html}

        {gradebook_html}

        <div class="section-title"><i class="fas fa-history" style="color: var(--pr)"></i> آخر المسجلات</div>
        <div class="card" style="padding: 10px;">
            {"".join([f'<div class="absence-item"><span>📅 {r["date"]}</span> <span style="color:#C62828">غياب</span></div>' for r in (analysis.get('absence_rows', [])[:5])])}
            {f'<p style="text-align:center; opacity:0.5; font-size:13px; padding:10px">لا يوجد غياب مسجل مؤخراً</p>' if not analysis.get('absence_rows') else ''}
        </div>

        <div class="section-title"><i class="fas fa-medal" style="color: #D97706"></i> سجل التميز</div>
        <div class="card" style="padding: 10px;">
             {"".join([f'<div class="absence-item"><span>🌟 {r["points"]} نقطة</span> <span style="font-size:12px; color:#64748B">{r["reason"]}</span></div>' for r in (analysis.get('points_history', [])[:3])])}
             {f'<p style="text-align:center; opacity:0.5; font-size:13px; padding:10px">ابدأ في جمع النقاط لتظهر هنا!</p>' if not analysis.get('points_history') else ''}
        </div>

        <div class="footer">
            <p>جميع الحقوق محفوظة © {datetime.datetime.now().year} DarbStu</p>
        </div>
    </div>
    
    <script>
        let currentSlide = 0;
        const slides = document.querySelectorAll('.slide');
        const dots = document.querySelectorAll('.dot');
        
        function showSlide(n) {{
            if (slides.length === 0) return;
            slides[currentSlide].classList.remove('active');
            dots[currentSlide].classList.remove('active');
            currentSlide = (n + slides.length) % slides.length;
            slides[currentSlide].classList.add('active');
            dots[currentSlide].classList.add('active');
        }}
        
        if (slides.length > 1) {{
            setInterval(() => showSlide(currentSlide + 1), 5000);
        }}
    </script>
</body>
</html>"""
    return HTMLResponse(html)

# ─── ADMIN POINTS MANAGEMENT ───

@router.get("/web/api/admin/points-logs", response_class=JSONResponse)
async def api_admin_points_logs(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    from database import get_admin_points_logs
    return JSONResponse({"ok": True, "logs": get_admin_points_logs()})

@router.get("/web/api/admin/points-usage", response_class=JSONResponse)
async def api_admin_points_usage(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    month = request.query_params.get("month", datetime.date.today().isoformat()[:7])
    from database import get_teachers_points_usage
    return JSONResponse({"ok": True, "usage": get_teachers_points_usage(month)})

@router.delete("/web/api/admin/points-delete/{record_id}", response_class=JSONResponse)
async def api_admin_points_delete(request: Request, record_id: int):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    from database import delete_points_record
    delete_points_record(record_id)
    return JSONResponse({"ok": True})

@router.post("/web/api/admin/points-settings", response_class=JSONResponse)
async def api_admin_save_points_settings(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    data = await request.json()
    limit = data.get("limit", 100)
    from config_manager import load_config, save_config
    cfg = load_config()
    cfg["monthly_points_limit"] = int(limit)
    save_config(cfg)
    return JSONResponse({"ok": True})

@router.post("/web/api/admin/points-adjust", response_class=JSONResponse)
async def api_admin_points_adjust(request: Request):
    user = _get_current_user(request)
    if not user or user["role"] != "admin": return JSONResponse({"ok": False}, status_code=401)
    data = await request.json()
    username = data.get("username")
    points = data.get("points", 0)
    reason = data.get("reason", "")
    from database import adjust_teacher_balance
    adjust_teacher_balance(username, points, reason)
    return JSONResponse({"ok": True})

# ─── SCHOOL STORIES API ──────────────────────────────────────────

@router.get("/web/api/stories", response_class=JSONResponse)
async def api_get_stories(request: Request):
    user = _get_current_user(request)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    from database import get_active_stories
    return JSONResponse({"ok": True, "stories": get_active_stories()})

_STORY_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


@router.post("/web/api/stories/add", response_class=JSONResponse)
async def api_add_story(request: Request, title: str = Form(None),
                        file: UploadFile = File(None),
                        files: List[UploadFile] = File(None)):
    """
    ينشر قصةً أو أكثر. كل صورة تصير بطاقةً مستقلة تحمل العنوان نفسه —
    فالجدول يخزّن مساراً واحداً لكل سطر، وبوابة وليّ الأمر تعرضها
    كـ«كاروسيل» أصلاً، فلا حاجة لتغيير البنية لدعم عدة صور.

    ‏`file` المفردة باقية عمداً: صفحةٌ محفوظة في متصفّح مدرسة من نسخة
    سابقة ما زالت ترسلها، وحذفها كان يُعطّل النشر عندها بلا سبب ظاهر.
    """
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy", "activity_leader"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)

    try:
        from constants import DATA_DIR
        import shutil

        incoming = [f for f in (list(files or []) + ([file] if file else []))
                    if f is not None and getattr(f, "filename", "")]
        if not incoming:
            return JSONResponse({"ok": False, "msg": "لم تُرفَع أي صورة"})

        stories_dir = os.path.join(DATA_DIR, "school_stories")
        os.makedirs(stories_dir, exist_ok=True)

        from database import add_school_story
        saved, rejected = 0, []
        stamp = int(datetime.datetime.now().timestamp())
        for idx, up in enumerate(incoming):
            ext = os.path.splitext(up.filename)[1].lower()
            if ext not in _STORY_EXTS:
                rejected.append(up.filename)
                continue
            # الفهرس ضروري: الطابع الزمني بالثواني يتكرّر حين تُرفع عدة
            # صور معاً، فيدهس بعضُها بعضاً وتبقى صورةٌ واحدة.
            fname = f"story_{stamp}_{idx}{ext}"
            fpath = os.path.join(stories_dir, fname)
            with open(fpath, "wb") as buffer:
                shutil.copyfileobj(up.file, buffer)
            add_school_story(title, fpath)
            saved += 1

        if not saved:
            return JSONResponse({"ok": False,
                                 "msg": "صيغة غير مدعومة — الصور فقط "
                                        "(jpg/png/webp/gif)"})
        return JSONResponse({"ok": True, "saved": saved,
                             "rejected": rejected})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.delete("/web/api/stories/delete/{story_id}", response_class=JSONResponse)
async def api_delete_story(request: Request, story_id: int):
    user = _get_current_user(request)
    if not user or user["role"] not in ("admin", "deputy", "activity_leader"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    
    try:
        from database import get_db
        con = get_db(); cur = con.cursor()
        cur.execute("SELECT image_path FROM school_stories WHERE id = ?", (story_id,))
        row = cur.fetchone()
        con.close()
        
        if row:
            fpath = row[0]
            if fpath and os.path.exists(fpath):
                try: os.remove(fpath)
                except: pass

        from database import delete_school_story
        delete_school_story(story_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)



# ─── WhatsApp Browser Connect ────────────────────────────────────────────────

@router.get("/web/api/wa/qr")
async def wa_qr_proxy(request: Request):
    """بروكسي لـ QR من خادم Node.js — متاح فقط للمدير والوكيل."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import urllib.request as _ur, json as _j
        r = _ur.urlopen("http://localhost:3000/qr", timeout=3)
        data = _j.loads(r.read())

        # نرسم الرمز في الخادم ونُرسله صورة جاهزة.
        # كانت الصفحة تعتمد على مكتبة QRCode من CDN خارجي، فلا يظهر
        # الرمز إطلاقاً على أي جهاز بلا إنترنت أو خلف حجب — والنظام
        # مصمَّم أساساً ليعمل داخل شبكة المدرسة.
        if data.get("qr"):
            try:
                import qrcode as _qr, io as _io, base64 as _b64
                img = _qr.make(data["qr"])
                buf = _io.BytesIO()
                img.save(buf, format="PNG")
                data["qr_png"] = ("data:image/png;base64,"
                                  + _b64.b64encode(buf.getvalue()).decode())
            except Exception as _e:
                print(f"[WA-QR] تعذّر رسم الرمز في الخادم: {_e}")

        return JSONResponse({"ok": True, **data})
    except Exception as e:
        return JSONResponse({"ok": False, "ready": False, "qr": None, "msg": str(e)})


@router.get("/web/api/wa/status")
async def wa_status_proxy(request: Request):
    """بروكسي لحالة خادم واتساب."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import urllib.request as _ur, json as _j
        r = _ur.urlopen("http://localhost:3000/status", timeout=3)
        data = _j.loads(r.read())
        return JSONResponse({"ok": True, **data})
    except Exception as e:
        return JSONResponse({"ok": False, "ready": False, "msg": str(e)})


@router.post("/web/api/wa/start", response_class=JSONResponse)
def wa_start_server(request: Request):
    """تشغيل خادم واتساب — للمدير والوكيل فقط.

    متزامنة (def) عمداً: التشغيل قد يُصلح server.js ثم يوقف الخادم القديم وينتظر
    خروج متصفحه (حتى ٢٠ ثانية)، ولو جرى في حلقة الخادم لتجمّدت اللوحة كلها.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from whatsapp_service import start_whatsapp_server
        start_whatsapp_server()
        return JSONResponse({"ok": True, "msg": "جارٍ التشغيل..."})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/wa/reset", response_class=JSONResponse)
def wa_reset_session(request: Request):
    """حذف جلسة واتساب المحفوظة لإجبار QR جديد.

    متزامنة (def) عمداً: الإيقاف ينتظر خروج المتصفح حتى ٢٠ ثانية، ولو جرى في
    حلقة الخادم لتجمّدت اللوحة كلها طوال ذلك.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        # يُوقف خادم هذه المرحلة ثم يحذف جلستها وحدها: الحذف والخادم حيّ لا
        # يكفي، و«تشغيل الخادم» يتخطّاه لأنه «يعمل أصلاً» فلا يظهر رمز جديد
        from whatsapp_service import reset_wa_session
        reset_wa_session()
        return JSONResponse({"ok": True, "msg": "تم حذف الجلسة وإيقاف الخادم — اضغط «تشغيل الخادم» لطلب رمز QR جديد"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/wa/restart", response_class=JSONResponse)
def wa_restart_server(request: Request):
    """
    إعادة تشغيل خادم واتساب بالجلسة نفسها — بلا مسح QR.

    لما يقول الخادم «متصل» والرسائل تفشل (getChat) والمدير بعيد عن المدرسة:
    «تشغيل الخادم» لا يفعل شيئاً لخادمٍ حيّ، و«فرض QR جديد» يحتاج جوال المدرسة.
    """
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        from whatsapp_service import request_restart
        ok, msg = request_restart()
        return JSONResponse({"ok": ok, "msg": msg})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


# ─── مزوّد الواتساب من اللوحة: محلي · سحابي · تلقائي ────────────────────
# نظير بطاقة «مزوّد الواتساب» في «إدارة الواتساب» بالبرنامج المكتبي، بقواعدها
# نفسها. ومفتاح الجلسة لا يغادر الخادم أبداً: الصفحة تعرف أنه محفوظ فقط، والحقل
# الفارغ عند الحفظ يُبقي المفتاح القائم.
_WA_PROV_NAMES = {"local": "الخادم المحلي (جهاز المدرسة)",
                  "evolution": "الخادم السحابي (Evolution API)",
                  "auto": "الوضع التلقائي (محلي مع تحويل سحابي للطوارئ)"}


def _wa_manager(request):
    user = _get_current_user(request)
    return user if user and user.get("role") in ("admin", "deputy") else None


def _wa_provider_view():
    import wa_evolution
    cfg = load_config()
    s = wa_evolution.settings(cfg)
    return {"ok": True, "provider": wa_evolution.provider(cfg), "url": s["url"],
            "instance": s["instance"], "key_set": bool(s["key"])}


def _wa_provider_save(body):
    """يحفظ المزوّد وإعداده. في خيط: ضبط استقبال الردود نداءٌ عبر الإنترنت."""
    import wa_evolution
    prov = str(body.get("provider") or "").strip().lower()
    if prov not in wa_evolution.PROVIDERS:
        return {"ok": False, "msg": "مزوّد غير معروف"}
    cfg = load_config()
    cur = wa_evolution.settings(cfg)
    url = str(body.get("url") or "").strip().rstrip("/") or cur["url"]
    inst = str(body.get("instance") or "").strip() or cur["instance"]
    key = str(body.get("key") or "").strip() or cur["key"]
    if prov != "local":
        if not (url and inst and key):
            return {"ok": False, "msg": "السحابي والتلقائي يحتاجان رابط الخادم واسم الجلسة ومفتاحها. "
                                        "تجدها في بيانات تجهيز المدرسة للواتساب السحابي."}
        if (not url.startswith("https://") and not body.get("allow_insecure")
                and not url.startswith(("http://127.", "http://localhost"))):
            return {"ok": False, "confirm": "insecure",
                    "msg": "الرابط ليس https — سيعبر مفتاح الجلسة الإنترنت مكشوفاً. متابعة؟"}
    cfg.update({"whatsapp_provider": prov, "evolution_server_url": url,
                "evolution_instance_name": inst, "evolution_api_key": key})
    save_config(cfg)
    invalidate_config_cache()
    out = _wa_provider_view()
    out["msg"] = "حُفظ: " + _WA_PROV_NAMES[prov]
    if prov != "local":
        out["webhook_ok"], out["webhook_msg"] = wa_evolution.ensure_webhook()
    return out


@router.get("/web/api/wa/provider")
async def wa_provider_get(request: Request):
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        return JSONResponse(_wa_provider_view())
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/wa/provider", response_class=JSONResponse)
async def wa_provider_set(request: Request):
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        from starlette.concurrency import run_in_threadpool
        return JSONResponse(await run_in_threadpool(
            _wa_provider_save, body if isinstance(body, dict) else {}))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


# ── المفتاح الرئيسي للإرسال لأولياء الأمور — كان في المكتبي وحده ──────────
# يوقف كل ما يخرج تلقائياً لأولياء الأمور (ومنه إشعار جهاز البصمة) والبوتَ الذي
# يستقبل ردودهم، ولا يمسّ الإرسال اليدوي ولا ما يصل الإدارة. والضبط الفردي لكل
# مهمة يبقى، فالتشغيل يعيد كل شيء كما كان (config_manager.set_bots_master).
_PARENT_TASK_NAMES = (("absence_bot_enabled", "رسائل الغياب"),
                      ("permission_bot_enabled", "رسائل الاستئذان"),
                      ("alert_enabled", "الإشعارات الذكية"),
                      ("tardiness_auto_send_enabled", "رابط التأخر المجدوَل"),
                      ("weekly_reward_enabled", "مكافأة الحضور الأسبوعية"))


def _parent_sending_view():
    cfg = load_config()
    items = [{"key": k, "name": n, "on": bool(cfg.get(k, False))} for k, n in _PARENT_TASK_NAMES]
    if cfg.get("biometric_devices"):
        items.append({"key": "biometric_notify_parent", "name": "إشعارات جهاز البصمة",
                      "on": bool(cfg.get("biometric_notify_parent", True))})
    return {"ok": True, "master": bool(cfg.get("bots_master_enabled", True)), "items": items}


@router.get("/web/api/wa/parent-sending", response_class=JSONResponse)
async def wa_parent_sending_get(request: Request):
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        return JSONResponse(_parent_sending_view())
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/wa/parent-sending", response_class=JSONResponse)
async def wa_parent_sending_set(request: Request):
    user = _wa_manager(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    # قيمةٌ منطقية صريحة: النصّ "false" صحيحٌ في بايثون فكان سيُشغّل بدل أن يوقف
    if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
        return JSONResponse({"ok": False, "msg": "قيمة غير صالحة"}, status_code=400)
    try:
        from starlette.concurrency import run_in_threadpool
        from config_manager import set_bots_master
        # يحفظ ثم ينادي خادم الواتساب لبوت الردود — قد يطول ثوانيَ
        if not await run_in_threadpool(set_bots_master, body["on"]):
            return JSONResponse({"ok": False, "msg": "تعذّر حفظ الإعداد"})
        print("[BOTS] %s الإرسال لأولياء الأمور من الويب — %s"
              % ("تشغيل" if body["on"] else "إيقاف", user.get("sub", "")))
        out = _parent_sending_view()
        out["msg"] = ("شُغّل الإرسال لأولياء الأمور — عادت المهام كما كانت" if body["on"]
                      else "أُوقف الإرسال التلقائي لأولياء الأمور")
        return JSONResponse(out)
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.get("/web/api/wa/cloud", response_class=JSONResponse)
def wa_cloud_state(request: Request, qr: int = 0):
    """
    حالة الجلسة السحابية، ورمز ربطها إن طُلب ولم تكن متصلة.

    متزامنة (def) عمداً: نداءٌ إلى الخادم السحابي عبر الإنترنت قد يطول ثوانيَ.
    """
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import wa_evolution
        if not wa_evolution.configured():
            return JSONResponse({"ok": False, "state": None,
                                 "msg": "إعداد الخادم السحابي ناقص — أدخل الرابط واسم الجلسة "
                                        "والمفتاح ثم احفظ المزوّد"})
        st = wa_evolution.state(fresh=True)
        if st == "open":
            return JSONResponse({"ok": True, "state": "open",
                                 "msg": "الواتساب السحابي متصل وجاهز"})
        if not qr:
            return JSONResponse({"ok": st is not None, "state": st, "msg": (
                "تعذّر بلوغ الخادم السحابي — تحقق من الرابط والإنترنت" if st is None
                else "الجلسة السحابية غير مربوطة — اضغط «عرض رمز الربط» وامسحه")})
        res = wa_evolution.fetch_qr()
        png = str(res.get("base64") or "")
        if png and not png.startswith("data:"):
            png = "data:image/png;base64," + png
        return JSONResponse({"ok": res.get("state") is not None, "state": res.get("state"),
                             "qr_png": png, "msg": res.get("msg", "")})
    except Exception as e:
        return JSONResponse({"ok": False, "state": None, "msg": str(e)})


def _wa_cloud_activate(body):
    """جلسة هذه المدرسة من سيرفر درب الطلاب بتوقيع مفتاح نفقها — في خيط: نداءان عبر الإنترنت."""
    import wa_evolution
    res = wa_evolution.activate(str(body.get("provider") or ""))
    if not res.get("ok"):
        return {"ok": False, "msg": res.get("msg", "")}
    out = _wa_provider_view()
    out.update(msg=res["msg"], webhook_ok=res["webhook_ok"], webhook_msg=res["webhook_msg"])
    return out


@router.post("/web/api/wa/cloud/activate", response_class=JSONResponse)
async def wa_cloud_activate(request: Request):
    """زرّ «تفعيل الواتساب السحابي» — بلا مفتاح تكتبه المدرسة."""
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        from starlette.concurrency import run_in_threadpool
        return JSONResponse(await run_in_threadpool(
            _wa_cloud_activate, body if isinstance(body, dict) else {}))
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.post("/web/api/wa/cloud/logout", response_class=JSONResponse)
def wa_cloud_logout(request: Request):
    """يفصل رقم الواتساب عن الجلسة السحابية — متزامنة: نداءٌ عبر الإنترنت."""
    if not _wa_manager(request):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import wa_evolution
        ok = wa_evolution.logout()
        return JSONResponse({"ok": ok, "msg": "فُصلت الجلسة — امسح الرمز الجديد" if ok
                             else "تعذّر فصل الجلسة"})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


def _evo_handle(payload):
    try:
        import wa_evolution
        res = wa_evolution.handle_webhook(payload)
        if not res.startswith("ignored"):
            print(f"[EVO-BOT] {res}")
    except Exception as e:
        print(f"[EVO-BOT] تعذّرت معالجة رسالة واردة: {e}")


@router.post("/api/wa/evolution-webhook/{token}", response_class=JSONResponse)
async def evolution_webhook(token: str, request: Request):
    """
    الرسائل الواردة من الخادم السحابي (Evolution) — بوت الأعذار والاستئذان.

    بلا جلسة دخول: يأتي من سيرفرنا عبر نفق المدرسة. يُصدَّق برمزٍ سريّ في الرابط
    وبمفتاح الجلسة الذي يرسله Evolution في الجسم. والمعالجة في خيط: Evolution
    ينتظر الردّ، والمعالجة تكتب في القاعدة وتردّ على وليّ الأمر عبر الإنترنت.
    """
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False}, status_code=400)
    import wa_evolution
    if not wa_evolution.verify_webhook(token, payload if isinstance(payload, dict) else {}):
        return JSONResponse({"ok": False}, status_code=403)
    threading.Thread(target=_evo_handle, args=(payload,), daemon=True).start()
    return JSONResponse({"ok": True})


@router.get("/web/api/wa/bots")
async def wa_bots_status(request: Request):
    """حالة البوتات الثلاثة: الغياب/الاستئذان من الإعدادات، والأعذار من خادم Node (وفي السحابي من ملفه)."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    cfg = load_config()
    try:
        import wa_evolution
        prov = wa_evolution.provider(cfg)
    except Exception:
        prov = "local"
    excuse = None
    if prov != "evolution":
        try:
            import urllib.request as _ur, json as _j
            r = _ur.urlopen("http://localhost:3000/bot-config", timeout=2)
            excuse = bool(_j.loads(r.read()).get("bot_enabled", False))
        except Exception:
            excuse = None
    if excuse is None and prov != "local":
        # السحابي، والتلقائي والمحلي متوقف: الحالة من ملفها الذي يقرؤه البوت
        try:
            excuse = bool(wa_evolution.bot_config()["bot_enabled"])
        except Exception:
            excuse = None
    excuse = bool(excuse)   # الخادم غير متصل — يُعرض موقوفاً
    return JSONResponse({
        "ok": True,
        "absence":    bool(cfg.get("absence_bot_enabled", False)),
        "permission": bool(cfg.get("permission_bot_enabled", False)),
        "excuse":     excuse,
    })


@router.post("/web/api/wa/bots/toggle", response_class=JSONResponse)
async def wa_bots_toggle(request: Request):
    """تشغيل/إيقاف بوت — الغياب/الاستئذان في الإعدادات، والأعذار عبر خادم Node (وفي السحابي في ملفه)."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        body = await request.json()
        bot = str(body.get("bot", ""))
        enabled = bool(body.get("enabled"))
        if bot in ("absence", "permission"):
            key = "absence_bot_enabled" if bot == "absence" else "permission_bot_enabled"
            cfg = load_config(); cfg[key] = enabled; save_config(cfg)
            invalidate_config_cache()
        elif bot == "excuse":
            import wa_evolution
            prov = wa_evolution.provider()
            if prov != "local":
                # لا خادم Node في السحابي يحفظ الحالة — تُكتب في ملفها الذي يقرؤه
                # بوت السحابي وserver.js معاً (كما في المكتبي)
                if not wa_evolution.write_bot_config(enabled=enabled):
                    return JSONResponse({"ok": False, "msg": "تعذّر حفظ حالة البوت"})
            if prov != "evolution":
                import urllib.request as _ur, json as _j
                req = _ur.Request("http://localhost:3000/bot-toggle",
                                  data=_j.dumps({"enabled": enabled}).encode(),
                                  headers={"Content-Type": "application/json"}, method="POST")
                try:
                    _ur.urlopen(req, timeout=3)
                except Exception:
                    if prov == "local":
                        raise
                    # التلقائي والمحلي متوقف: حُفظت في الملف، ويقرؤها الخادم حين يعمل
        else:
            return JSONResponse({"ok": False, "msg": "بوت غير معروف"})
        return JSONResponse({"ok": True, "bot": bot, "enabled": enabled})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)})


@router.get("/web/whatsapp-connect", response_class=HTMLResponse)
async def wa_connect_page(request: Request):
    """صفحة ربط واتساب — للمدير والوكيل فقط."""
    user = _get_current_user(request)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/login")
    if user.get("role") not in ("admin", "deputy"):
        return HTMLResponse(
            "<h2 style='text-align:center;margin-top:60px;font-family:Tahoma'>"
            "غير مصرح لك بالوصول لهذه الصفحة</h2>", status_code=403)

    html = """<!DOCTYPE html>
<html dir="rtl" lang="ar">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ربط واتساب — درب</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:Tahoma,Arial,sans-serif;background:#f0f4f8;min-height:100vh;
       display:flex;flex-direction:column;align-items:center;justify-content:center}
  .card{background:#fff;border-radius:16px;padding:32px 36px;
        box-shadow:0 4px 28px rgba(0,0,0,.11);max-width:460px;width:95%;text-align:center}
  h1{font-size:1.25rem;color:#1e3a5f;margin-bottom:4px}
  .sub{color:#64748b;font-size:.88rem;margin-bottom:22px}

  /* شارة الحالة */
  #badge,#c-badge{display:inline-flex;align-items:center;gap:8px;padding:8px 20px;
         border-radius:999px;font-size:.92rem;font-weight:700;margin-bottom:18px;
         transition:all .3s}
  .b-init    {background:#f1f5f9;color:#475569}
  .b-starting{background:#fef3c7;color:#92400e}
  .b-waiting {background:#fef3c7;color:#92400e}
  .b-scanning{background:#dbeafe;color:#1e40af}
  .b-ok      {background:#d1fae5;color:#065f46}
  .b-error   {background:#fee2e2;color:#991b1b}

  .dot{width:10px;height:10px;border-radius:50%;flex-shrink:0}
  .d-grey  {background:#9ca3af}
  .d-yellow{background:#f59e0b;animation:blink 1s infinite}
  .d-blue  {background:#3b82f6;animation:blink .8s infinite}
  .d-green {background:#22c55e;animation:pulse 1.2s infinite}
  .d-red   {background:#ef4444}
  @keyframes blink{0%,100%{opacity:1}50%{opacity:.3}}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}

  /* منطقة QR */
  #qr-area,#c-qr-area{min-height:230px;display:flex;flex-direction:column;align-items:center;
           justify-content:center;background:#f8fafc;border-radius:12px;
           border:2px dashed #cbd5e1;margin-bottom:16px;padding:16px;gap:10px}
  #qr-area canvas,#qr-area img,#c-qr-area img{max-width:210px;max-height:210px}
  #qr-area .qr-icon,#c-qr-area .qr-icon{font-size:2.8rem}
  #qr-area .qr-msg,#c-qr-area .qr-msg{font-size:.85rem;color:#64748b}

  /* رسالة */
  #msg,#c-msg{color:#475569;font-size:.87rem;line-height:1.7;margin-bottom:14px}

  /* أزرار */
  .btns{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin-bottom:16px}
  .btn{padding:8px 18px;border:none;border-radius:8px;cursor:pointer;
       font-family:Tahoma;font-size:.88rem;font-weight:700;transition:opacity .2s}
  .btn:hover{opacity:.85}
  .btn:disabled{opacity:.4;cursor:default}
  .btn-primary{background:#1565C0;color:#fff}
  .btn-warn   {background:#f59e0b;color:#fff}
  .btn-danger {background:#dc2626;color:#fff}
  .btn-ghost  {background:#f1f5f9;color:#475569}

  /* خطوات */
  .steps{text-align:right;background:#f8fafc;border-radius:10px;
         padding:12px 16px;color:#374151;font-size:.85rem;line-height:2.1;
         border:1px solid #e2e8f0;margin-bottom:18px}
  .steps strong{color:#1565C0}

  .back{display:inline-block;padding:8px 20px;background:#1565C0;color:#fff;
        border-radius:8px;text-decoration:none;font-size:.88rem}
  #spinner{display:none;width:28px;height:28px;border:3px solid #e2e8f0;
           border-top-color:#1565C0;border-radius:50%;animation:spin .7s linear infinite}
  @keyframes spin{to{transform:rotate(360deg)}}

  /* بوتات الواتساب */
  .bots{text-align:right;margin:14px 0;border-top:1px solid #e2e8f0;padding-top:14px}
  .bots-h{font-weight:700;color:#1565C0;margin-bottom:10px;font-size:.92rem}
  .bot-row{display:flex;align-items:center;justify-content:space-between;gap:10px;
           padding:9px 12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;margin-bottom:8px}
  .bot-info b{display:block;font-size:.85rem;color:#1f2937}
  .bot-info small{color:#6b7280;font-size:.72rem}
  .bot-tgl{padding:7px 14px;border:none;border-radius:8px;cursor:pointer;font-family:Tahoma;
           font-weight:700;font-size:.8rem;min-width:98px;transition:opacity .2s}
  .bot-tgl:hover{opacity:.85}.bot-tgl:disabled{opacity:.5;cursor:default}
  .bot-on{background:#059669;color:#fff}
  .bot-off{background:#e5e7eb;color:#64748b}

  /* مزوّد الواتساب: محلي · سحابي · تلقائي */
  .prov{text-align:right;background:#f0fdfa;border:1px solid #99f6e4;border-radius:12px;
        padding:14px 16px;margin-bottom:18px}
  .prov-h{font-weight:700;color:#0f766e;font-size:.95rem;margin-bottom:4px}
  .prov-sub{color:#64748b;font-size:.78rem;line-height:1.7;margin-bottom:8px}
  .prov-opt{display:flex;align-items:center;gap:8px;font-size:.86rem;color:#1f2937;
            padding:5px 0;cursor:pointer}
  .prov-opt input{accent-color:#0f766e;width:16px;height:16px;flex-shrink:0;margin:0}
  .prov-fields{display:grid;gap:8px;margin:10px 0 12px;transition:opacity .2s}
  .prov-fields label{display:grid;gap:3px;font-size:.78rem;color:#475569}
  .prov-fields input{font-family:Tahoma;font-size:.85rem;padding:7px 10px;border:1px solid #cbd5e1;
                     border-radius:8px;background:#fff;direction:ltr;text-align:left;width:100%}
  .prov-fields input:disabled{background:#f1f5f9;color:#94a3b8}
  .prov-fields input:focus{outline:2px solid #5eead4;outline-offset:0;border-color:#0f766e}
  .btn-teal{background:#0f766e;color:#fff}
  .btn-out {background:#fff;color:#991b1b;border:1px solid #fecaca}
  #prov-msg{font-size:.8rem;line-height:1.7;margin-top:8px}
  #prov-msg:empty{display:none}
  .pm-ok{color:#166534}.pm-warn{color:#92400e}.pm-err{color:#991b1b}.pm-wait{color:#475569}
  .sec-h{font-weight:700;color:#1e3a5f;font-size:.9rem;margin:2px 0 10px}
  .prov-acts{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 6px}
  .prov-hint{font-size:.76rem;color:#64748b;line-height:1.6;margin-bottom:6px}
  #prov-state{font-size:.8rem;font-weight:700;margin:4px 0 6px}
  #prov-state:empty{display:none}
  .ps-on{color:#166534}.ps-off{color:#92400e}
  .prov-manual{margin:4px 0 8px}
  .prov-manual summary{cursor:pointer;font-size:.78rem;color:#475569;padding:4px 0;list-style-position:inside}
  .prov-manual[open] summary{margin-bottom:4px}
  .sec-sep{border-top:1px solid #e2e8f0;margin:4px 0 16px}

  /* المفتاح الرئيسي للإرسال لأولياء الأمور */
  .mst{text-align:right;border-radius:12px;padding:14px 16px;margin-bottom:18px;
       border:1px solid #e2e8f0;background:#f8fafc}
  .mst.on{background:#f0fdf4;border-color:#bbf7d0}
  .mst.off{background:#fef2f2;border-color:#fecaca}
  .mst-h{font-weight:700;color:#1e3a5f;font-size:.95rem;margin-bottom:4px}
  .mst-state{font-size:.88rem;font-weight:700;margin-bottom:4px;color:#475569}
  .mst.on .mst-state{color:#166534}
  .mst.off .mst-state{color:#991b1b}
  .mst-sub{color:#64748b;font-size:.78rem;line-height:1.7;margin-bottom:10px}
  #mst-msg{font-size:.8rem;line-height:1.7;margin-top:8px}
  #mst-msg:empty{display:none}
</style>
</head>
<body>
<div class="card">
  <div style="font-size:2rem;margin-bottom:6px">📱</div>
  <h1>ربط واتساب المدرسة</h1>
  <p class="sub">امسح رمز QR بتطبيق واتساب لربط الحساب</p>

  <div class="mst" id="mst">
    <div class="mst-h">🛑 الإرسال لأولياء الأمور</div>
    <div class="mst-state" id="mst-state">جارٍ التحقق...</div>
    <p class="mst-sub" id="mst-detail">يوقف كل ما يُرسل تلقائياً لأولياء الأمور دفعةً واحدة — للإجازات والاختبارات.</p>
    <button class="btn btn-ghost" id="btn-mst" onclick="toggleMaster()" disabled>…</button>
    <div id="mst-msg"></div>
  </div>

  <div class="prov" id="prov">
    <div class="prov-h">☁️ مزوّد الواتساب</div>
    <p class="prov-sub">المحلي يرسل من جهاز المدرسة كما كان. السحابي يرسل من خادم درب الطلاب برقمٍ تربطه المدرسة مرة واحدة بمسح رمز. والتلقائي يرسل محلياً، ويحوّل إلى السحابي إن توقف المحلي أو بلغ سقفه اليومي. للبدء: اختر السحابي أو التلقائي، ثم «تفعيل الواتساب السحابي»، ثم امسح الرمز.</p>
    <label class="prov-opt"><input type="radio" name="prov" value="local" onchange="provChanged()">💻 الخادم المحلي (جهاز المدرسة)</label>
    <label class="prov-opt"><input type="radio" name="prov" value="evolution" onchange="provChanged()">☁️ الخادم السحابي (Evolution API)</label>
    <label class="prov-opt"><input type="radio" name="prov" value="auto" onchange="provChanged()">🔄 الوضع التلقائي (محلي مع تحويل سحابي للطوارئ)</label>
    <div id="prov-state"></div>
    <div class="prov-acts">
      <button class="btn btn-teal" id="btn-activate" onclick="activateCloud()">⚡ تفعيل الواتساب السحابي</button>
      <button class="btn btn-ghost" id="btn-prov-save" onclick="saveProvider(false)">💾 حفظ المزوّد</button>
    </div>
    <div class="prov-hint">«تفعيل» يجلب جلسة هذه المدرسة من سيرفر درب الطلاب — بلا مفتاح تكتبه — ثم يظهر رمز الربط. و«حفظ المزوّد» للتبديل بعد التفعيل.</div>
    <details class="prov-manual" id="prov-manual">
    <summary>⚙️ إعداد يدوي (للدعم الفني)</summary>
    <div class="prov-fields" id="prov-fields">
      <label>رابط الخادم السحابي<input type="url" id="evo-url" autocomplete="off" spellcheck="false"></label>
      <label>اسم الجلسة<input type="text" id="evo-inst" autocomplete="off" spellcheck="false"></label>
      <label>مفتاح الجلسة<input type="password" id="evo-key" autocomplete="new-password"></label>
    </div>
    </details>
    <div id="prov-msg"></div>
  </div>

  <div id="local-sec">
  <div class="sec-h" id="local-h" style="display:none">💻 الخادم المحلي — الأساسي</div>
  <div id="badge" class="b-init">
    <div class="dot d-grey" id="dot"></div>
    <span id="badge-txt">جارٍ التحقق...</span>
  </div>

  <div id="qr-area">
    <div id="spinner"></div>
    <div id="qr-div"></div>
    <div class="qr-icon" id="qr-icon" style="display:none"></div>
    <div class="qr-msg" id="qr-sub"></div>
  </div>

  <p id="msg"></p>

  <div class="btns" id="btns">
    <button class="btn btn-primary" id="btn-start" onclick="waStart()">▶ تشغيل الخادم</button>
    <button class="btn btn-warn"    id="btn-reset" onclick="waReset()" style="display:none">🔄 فرض QR جديد</button>
    <button class="btn btn-primary" id="btn-restart" onclick="waRestart()" style="display:none">🔁 إعادة تشغيل الخادم</button>
    <button class="btn btn-ghost"   id="btn-refresh" onclick="poll()">↻ تحديث</button>
  </div>

  <div class="steps">
    <strong>خطوات الربط:</strong><br>
    ١- اضغط "تشغيل الخادم" إذا كان الخادم غير متصل<br>
    ٢- انتظر ظهور رمز QR (قد يستغرق دقيقة)<br>
    ٣- افتح واتساب ← الأجهزة المرتبطة ← ربط جهاز<br>
    ٤- امسح رمز QR الظاهر أعلاه<br>
    ⚠️ إن قال «متصل» والرسائل تفشل: اضغط «إعادة تشغيل الخادم» — يعود بالجلسة نفسها دون مسح QR
  </div>
  </div>

  <div id="cloud-sec" style="display:none">
    <div class="sec-sep" id="cloud-sep"></div>
    <div class="sec-h" id="cloud-h">☁️ الخادم السحابي</div>
    <div id="c-badge" class="b-init">
      <div class="dot d-grey" id="c-dot"></div>
      <span id="c-badge-txt">جارٍ التحقق...</span>
    </div>
    <div id="c-qr-area">
      <img id="c-qr" alt="رمز ربط الواتساب السحابي" width="210" height="210"
           style="display:none;background:#fff;padding:6px;border-radius:8px">
      <div class="qr-icon" id="c-icon" style="display:none"></div>
      <div class="qr-msg" id="c-sub"></div>
    </div>
    <p id="c-msg"></p>
    <div class="btns">
      <button class="btn btn-teal"  id="btn-c-qr" onclick="cloudRefresh(true)">🔗 عرض رمز الربط</button>
      <button class="btn btn-ghost" id="btn-c-check" onclick="cloudRefresh(false)">🔍 فحص الاتصال السحابي</button>
      <button class="btn btn-out"   id="btn-c-logout" onclick="cloudLogout()">🚪 فصل الجلسة</button>
    </div>
    <div class="steps">
      <strong>خطوات الربط السحابي:</strong><br>
      ١- اختر «الخادم السحابي» أو «التلقائي»، وأدخل بيانات الجلسة، ثم «حفظ المزوّد»<br>
      ٢- اضغط «عرض رمز الربط»<br>
      ٣- افتح واتساب ← الأجهزة المرتبطة ← ربط جهاز<br>
      ٤- امسح الرمز الظاهر أعلاه — يتجدد وحده حتى يُمسح
    </div>
  </div>

  <div class="bots" id="bots">
    <div class="bots-h">🤖 البوتات التلقائية (تعمل عند اتصال الواتساب)</div>
    <div class="bot-row">
      <div class="bot-info"><b>بوت رسائل الغياب</b><small>يُرسل رسالة غياب لولي الأمر تلقائياً عند التسجيل</small></div>
      <button class="bot-tgl bot-off" id="bot-absence" onclick="toggleBot('absence')">—</button>
    </div>
    <div class="bot-row">
      <div class="bot-info"><b>بوت رسائل الاستئذان</b><small>يُرسل طلب موافقة لولي الأمر تلقائياً</small></div>
      <button class="bot-tgl bot-off" id="bot-permission" onclick="toggleBot('permission')">—</button>
    </div>
    <div class="bot-row">
      <div class="bot-info"><b>بوت ردود الأعذار</b><small>يردّ على أولياء الأمور ويقبل الأعذار عبر واتساب تلقائياً</small></div>
      <button class="bot-tgl bot-off" id="bot-excuse" onclick="toggleBot('excuse')">—</button>
    </div>
  </div>

  <a class="back" href="/web/dashboard">← العودة للوحة التحكم</a>
</div>

<script>
var _connected=false, _lastQR='', _qrInst=null, _pollTimer=null;
// المزوّد المحفوظ — يقرّر أيّ القسمين يُعرض ويُفحص (انظر applySections)
var PROV_SAVED='local';

function setBadge(cls,dotCls,txt){
  var b=document.getElementById('badge');
  b.className=cls;
  document.getElementById('dot').className='dot '+dotCls;
  document.getElementById('badge-txt').textContent=txt;
}
function setMsg(txt){ document.getElementById('msg').textContent=txt; }
function showSpinner(v){
  document.getElementById('spinner').style.display=v?'block':'none';
}
function showIcon(icon,sub){
  document.getElementById('qr-icon').style.display=icon?'block':'none';
  document.getElementById('qr-icon').textContent=icon||'';
  document.getElementById('qr-sub').textContent=sub||'';
}
function showQRDiv(v){
  document.getElementById('qr-div').style.display=v?'block':'none';
}

function renderQR(txt,png){
  if(txt===_lastQR)return;
  _lastQR=txt;
  showSpinner(false);
  showIcon('','');
  showQRDiv(true);
  var wrap=document.getElementById('qr-div');
  wrap.innerHTML='';

  // الأصل: صورة يرسمها الخادم — تعمل بلا إنترنت وبلا أي مكتبة خارجية.
  if(png){
    var im=document.createElement('img');
    im.src=png; im.width=210; im.height=210;
    im.alt='رمز واتساب';
    im.style.background='#fff'; im.style.padding='6px'; im.style.borderRadius='8px';
    wrap.appendChild(im);
    return;
  }

  // احتياط: مكتبة CDN إن توفّرت
  if(typeof QRCode!=='undefined'){
    _qrInst=new QRCode(wrap,{text:txt,width:210,height:210,
      colorDark:'#000',colorLight:'#fff',correctLevel:QRCode.CorrectLevel.M});
    return;
  }

  wrap.innerHTML='<div style="padding:14px;color:#c62828;font-size:13px">'+
    'تعذّر رسم رمز QR. حدّث الصفحة، وإن تكرر فامسح الرمز من التطبيق على جهاز المدرسة.'+
    '</div>';
}

function schedulePoll(ms){
  clearTimeout(_pollTimer);
  _pollTimer=setTimeout(poll,ms);
}

async function poll(){
  if(_connected||PROV_SAVED==='evolution')return;
  try{
    var r=await fetch('/web/api/wa/qr');
    var d=await r.json();
    showRestart(!!d.ok);

    // ── الخادم لا يعمل (ok=false أو خطأ في الاتصال بـ Node.js) ──
    if(!d.ok){
      setBadge('b-error','d-red','الخادم غير متصل');
      showSpinner(false);
      showIcon('🔴','خادم واتساب لا يعمل');
      showQRDiv(false);
      setMsg('خادم واتساب لا يعمل. اضغط "تشغيل الخادم" ثم انتظر.');
      document.getElementById('btn-start').style.display='';
      document.getElementById('btn-reset').style.display='none';
      schedulePoll(5000);
      return;
    }

    // ── متصل ✅ ──
    if(d.ready){
      _connected=true;
      clearTimeout(_pollTimer);
      setBadge('b-ok','d-green','متصل ✅');
      showSpinner(false);
      showIcon('✅','واتساب متصل وجاهز');
      showQRDiv(false);
      setMsg('تم الربط بنجاح! يمكنك الآن إرسال رسائل واتساب من النظام.');
      document.getElementById('btn-start').style.display='none';
      document.getElementById('btn-reset').style.display='';
      return;
    }

    // ── الخادم يعمل وفيه QR ──
    if(d.qr){
      setBadge('b-scanning','d-blue','بانتظار المسح...');
      renderQR(d.qr, d.qr_png);
      setMsg('امسح رمز QR بتطبيق واتساب. ينتهي صلاحيته بعد دقيقة.');
      document.getElementById('btn-start').style.display='none';
      document.getElementById('btn-reset').style.display='';
      schedulePoll(3000);
      return;
    }

    // ── الخادم يعمل لكن لا يوجد QR بعد (جلسة محفوظة تُحمَّل) ──
    setBadge('b-starting','d-yellow','الخادم يبدأ...');
    showSpinner(true);
    showIcon('','');
    showQRDiv(false);
    setMsg('الخادم يعمل ويحاول الاتصال. قد تكون هناك جلسة محفوظة، انتظر أو اضغط "فرض QR جديد".');
    document.getElementById('btn-start').style.display='none';
    document.getElementById('btn-reset').style.display='';
    schedulePoll(3000);

  }catch(e){
    showRestart(false);
    setBadge('b-error','d-red','خطأ في الاتصال');
    showSpinner(false);
    showIcon('⚠️','');
    showQRDiv(false);
    setMsg('تعذّر الوصول للخادم: '+e.message);
    schedulePoll(5000);
  }
}

async function waStart(){
  var btn=document.getElementById('btn-start');
  btn.disabled=true; btn.textContent='⏳ جارٍ التشغيل...';
  setBadge('b-starting','d-yellow','جارٍ التشغيل...');
  showSpinner(true); showQRDiv(false);
  setMsg('جارٍ تشغيل خادم واتساب، يرجى الانتظار...');
  try{
    await fetch('/web/api/wa/start',{method:'POST'});
  }catch(e){}
  setTimeout(function(){ btn.disabled=false; btn.textContent='▶ تشغيل الخادم'; poll(); }, 4000);
}

async function waReset(){
  if(!confirm('سيتم حذف الجلسة المحفوظة وستحتاج لمسح QR جديد. هل تريد المتابعة؟'))return;
  var btn=document.getElementById('btn-reset');
  btn.disabled=true; btn.textContent='⏳...';
  try{
    var r=await fetch('/web/api/wa/reset',{method:'POST'});
    var d=await r.json();
    if(d.ok){ setMsg('تم حذف الجلسة. اضغط "تشغيل الخادم".'); }
    else     { setMsg('خطأ: '+d.msg); }
  }catch(e){ setMsg('خطأ: '+e.message); }
  _lastQR=''; _connected=false;
  btn.disabled=false; btn.textContent='🔄 فرض QR جديد';
  document.getElementById('btn-start').style.display='';
  showRestart(false);
  schedulePoll(1000);
}

function showRestart(v){var b=document.getElementById('btn-restart');if(b)b.style.display=v?'':'none';}
async function waRestart(){
  if(!confirm('سيُعاد تشغيل خادم الواتساب بالجلسة نفسها، فلا يلزم مسح QR. تتوقف الرسائل دقيقة أو دقيقتين. هل تريد المتابعة؟'))return;
  var btn=document.getElementById('btn-restart');
  btn.disabled=true; btn.textContent='⏳ جارٍ إعادة التشغيل...';
  try{
    var r=await fetch('/web/api/wa/restart',{method:'POST'});
    var d=await r.json();
    setMsg(d.msg||(d.ok?'جارٍ إعادة التشغيل':'تعذّرت إعادة التشغيل'));
  }catch(e){ setMsg('خطأ: '+e.message); }
  _lastQR=''; _connected=false;
  setTimeout(function(){ btn.disabled=false; btn.textContent='🔁 إعادة تشغيل الخادم'; poll(); }, 6000);
}

// ── البوتات التلقائية ──
var BOTS={absence:false,permission:false,excuse:false};
var BOT_NAMES={absence:'الغياب',permission:'الاستئذان',excuse:'الأعذار'};
function renderBot(k){
  var b=document.getElementById('bot-'+k); if(!b)return;
  b.className='bot-tgl '+(BOTS[k]?'bot-on':'bot-off');
  b.textContent=BOTS[k]?'🟢 مُشغّل':'⏸ موقوف';
}
async function loadBots(){
  try{
    var r=await fetch('/web/api/wa/bots'); var d=await r.json();
    if(d.ok){ BOTS.absence=!!d.absence; BOTS.permission=!!d.permission; BOTS.excuse=!!d.excuse; }
  }catch(e){}
  renderBot('absence'); renderBot('permission'); renderBot('excuse');
}
async function toggleBot(k){
  var b=document.getElementById('bot-'+k); var nv=!BOTS[k];
  b.disabled=true; b.textContent='⏳...';
  try{
    var r=await fetch('/web/api/wa/bots/toggle',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({bot:k,enabled:nv})});
    var d=await r.json();
    if(d.ok){ BOTS[k]=nv; }
    else { botMsg('تعذّر تغيير بوت '+BOT_NAMES[k]+': '+(d.msg||'')); }
  }catch(e){ botMsg('خطأ في الاتصال ببوت '+BOT_NAMES[k]); }
  b.disabled=false; renderBot(k);
}

// رسالة البوتات في القسم الظاهر: المحلي يُخفى في السحابي فيضيع ما يُكتب فيه
function botMsg(t){ if(PROV_SAVED==='evolution') setCMsg(t); else setMsg(t); }

// ── مزوّد الواتساب: محلي · سحابي · تلقائي ──
// الأقسام تتبع المحفوظ لا المختار: الاختيار بلا حفظ لا يغيّر شيئاً في الإرسال.
var _cOpen=false, _cQrAt=0, _cTimer=null, _cBusy=false, _cHasQr=false, _cWantQr=false;
function provSel(){ var r=document.querySelector('input[name=prov]:checked'); return r?r.value:'local'; }
function setProvMsg(t,cls){ var m=document.getElementById('prov-msg'); m.textContent=t||''; m.className=cls?'pm-'+cls:''; }
function provChanged(){
  var cloud=provSel()!=='local';
  ['evo-url','evo-inst','evo-key'].forEach(function(id){ document.getElementById(id).disabled=!cloud; });
  document.getElementById('prov-fields').style.opacity=cloud?'1':'.6';
}
function applySections(){
  var showLocal=PROV_SAVED!=='evolution', showCloud=PROV_SAVED!=='local', both=showLocal&&showCloud;
  document.getElementById('local-sec').style.display=showLocal?'':'none';
  document.getElementById('cloud-sec').style.display=showCloud?'':'none';
  document.getElementById('local-h').style.display=both?'':'none';
  document.getElementById('cloud-sep').style.display=both?'':'none';
  document.getElementById('cloud-h').textContent=both?'☁️ الخادم السحابي — للطوارئ':'☁️ الخادم السحابي';
  if(showLocal){ if(!_connected) schedulePoll(200); } else { clearTimeout(_pollTimer); }
  if(showCloud){ cloudSchedule(300); } else { clearTimeout(_cTimer); }
}
function fillProvider(d){
  PROV_SAVED=d.provider||'local';
  var el=document.querySelector('input[name=prov][value="'+PROV_SAVED+'"]'); if(el) el.checked=true;
  document.getElementById('evo-url').value=d.url||'';
  document.getElementById('evo-inst').value=d.instance||'';
  var k=document.getElementById('evo-key'); k.value='';
  k.placeholder=d.key_set?'محفوظ — اتركه فارغاً للإبقاء عليه':'أدخل مفتاح الجلسة';
  var ps=document.getElementById('prov-state');
  if(d.key_set){ ps.textContent='✅ الخدمة السحابية مُفعَّلة لهذه المدرسة (الجلسة: '+(d.instance||'')+')'; ps.className='ps-on'; }
  else{ ps.textContent='لم تُفعَّل الخدمة السحابية لهذه المدرسة بعد'; ps.className='ps-off'; }
  provChanged();
}
/* المفتاح الرئيسي للإرسال لأولياء الأمور — هذه الكتلة نصٌّ بايثون عادي:
   لا شرطة مائلة فيها (كانت تصير سطراً حقيقياً داخل نصّ جافاسكربت). */
function mstRender(d){
  var box=document.getElementById('mst'),st=document.getElementById('mst-state'),
      det=document.getElementById('mst-detail'),b=document.getElementById('btn-mst');
  if(!box||!d||!d.ok)return;
  var on=(d.items||[]).filter(function(i){return i.on;}).map(function(i){return i.name;});
  box.className='mst '+(d.master?'on':'off');
  b.disabled=false;
  if(d.master){
    st.textContent='✅ مُشغَّل';
    det.textContent=on.length?('يعمل تلقائياً الآن: '+on.join('، ')+'.')
      :'المفتاح مُشغَّل، لكن كل المهام التلقائية لأولياء الأمور مطفأة فردياً.';
    b.textContent='⛔ إيقاف الإرسال لأولياء الأمور';b.className='btn btn-danger';b.setAttribute('data-on','1');
  }else{
    st.textContent='⛔ موقوف';
    det.textContent='لا تخرج رسالة تلقائية لوليّ أمر — ومنها إشعارات جهاز البصمة — ولا يُستقبل ردّهم. '
      +'الإرسال اليدوي والتقرير اليومي للإدارة يعملان كالمعتاد، وعند التشغيل يعود كل شيء كما كان.';
    b.textContent='▶ تشغيل الإرسال لأولياء الأمور';b.className='btn btn-primary';b.setAttribute('data-on','0');
  }
}
async function loadMaster(){
  try{var r=await fetch('/web/api/wa/parent-sending');mstRender(await r.json());}catch(e){}
}
async function toggleMaster(){
  var b=document.getElementById('btn-mst'),m=document.getElementById('mst-msg');
  var turnOn=b.getAttribute('data-on')!=='1';
  if(!turnOn&&!confirm('إيقاف كل ما يُرسل تلقائياً لأولياء الأمور، ومنه إشعارات جهاز البصمة؟ الإرسال اليدوي يبقى يعمل.'))return;
  b.disabled=true;m.className='pm-wait';m.textContent='⏳ جارٍ الحفظ...';
  try{
    var r=await fetch('/web/api/wa/parent-sending',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({on:turnOn})});
    var d=await r.json();
    if(d&&d.ok){mstRender(d);m.className='pm-ok';m.textContent=d.msg||'';}
    else{m.className='pm-err';m.textContent=(d&&d.msg)||'تعذّر الحفظ';b.disabled=false;}
  }catch(e){m.className='pm-err';m.textContent='تعذّر الاتصال بالخادم';b.disabled=false;}
}
async function loadProvider(){
  try{
    var r=await fetch('/web/api/wa/provider'); var d=await r.json();
    if(d.ok) fillProvider(d); else { setProvMsg('تعذّر تحميل المزوّد: '+(d.msg||''),'err'); provChanged(); }
  }catch(e){ setProvMsg('تعذّر تحميل المزوّد: '+e.message,'err'); provChanged(); }
  applySections();
}
async function saveProvider(allowInsecure){
  var btn=document.getElementById('btn-prov-save');
  var body={provider:provSel(), url:document.getElementById('evo-url').value.trim(),
            instance:document.getElementById('evo-inst').value.trim(),
            key:document.getElementById('evo-key').value.trim(), allow_insecure:!!allowInsecure};
  btn.disabled=true; btn.textContent='⏳ جارٍ الحفظ...';
  setProvMsg(body.provider==='local'?'':'⏳ جارٍ الحفظ وضبط استقبال ردود أولياء الأمور...','wait');
  var d;
  try{
    var r=await fetch('/web/api/wa/provider',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    d=await r.json();
  }catch(e){ d={ok:false,msg:e.message}; }
  btn.disabled=false; btn.textContent='💾 حفظ المزوّد';
  if(!d.ok && d.confirm==='insecure'){ setProvMsg('',''); if(confirm(d.msg)) saveProvider(true); return; }
  if(!d.ok){ setProvMsg('❌ '+(d.msg||'تعذّر الحفظ'),'err'); return; }
  fillProvider(d);
  if(d.provider!=='local' && d.webhook_ok===false) setProvMsg('✅ '+d.msg+' — ⚠️ '+d.webhook_msg,'warn');
  else setProvMsg('✅ '+d.msg,'ok');
  _cOpen=false; _cQrAt=0; _connected=false; _lastQR='';
  applySections(); loadBots();
}

// ── التفعيل: جلسة المدرسة من سيرفر درب الطلاب بتوقيع مفتاح نفقها ──
async function activateCloud(){
  var btn=document.getElementById('btn-activate');
  btn.disabled=true; btn.textContent='⏳ جارٍ التفعيل...';
  setProvMsg('⏳ جارٍ طلب جلسة هذه المدرسة من سيرفر درب الطلاب...','wait');
  var d;
  try{
    var r=await fetch('/web/api/wa/cloud/activate',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:provSel()})});
    d=await r.json();
  }catch(e){ d={ok:false,msg:e.message}; }
  btn.disabled=false; btn.textContent='⚡ تفعيل الواتساب السحابي';
  if(!d.ok){ setProvMsg('❌ '+(d.msg||'تعذّر التفعيل'),'err'); return; }
  fillProvider(d);
  if(d.webhook_ok===false) setProvMsg('✅ '+d.msg+' — ⚠️ '+d.webhook_msg,'warn');
  else setProvMsg('✅ '+d.msg+' — امسح الرمز أدناه','ok');
  _cOpen=false; _cQrAt=0; _connected=false; _lastQR='';
  applySections(); loadBots();
}

// ── الجلسة السحابية: كل ٦ ثوانٍ أثناء انتظار المسح، وكل دقيقة بعد الاتصال ──
function cloudSchedule(ms){ clearTimeout(_cTimer); _cTimer=setTimeout(function(){ cloudRefresh(false); },ms); }
function setCBadge(cls,dotCls,t){
  document.getElementById('c-badge').className=cls;
  document.getElementById('c-dot').className='dot '+dotCls;
  document.getElementById('c-badge-txt').textContent=t;
}
function setCView(icon,sub,png){
  var im=document.getElementById('c-qr');
  if(png){ im.src=png; im.style.display=''; } else { im.removeAttribute('src'); im.style.display='none'; }
  _cHasQr=!!png;
  var ic=document.getElementById('c-icon'); ic.textContent=icon||''; ic.style.display=icon?'block':'none';
  document.getElementById('c-sub').textContent=sub||'';
}
function setCMsg(t){ document.getElementById('c-msg').textContent=t||''; }
function renderCloud(d){
  _cOpen=(d.state==='open');
  if(_cOpen){ setCBadge('b-ok','d-green','متصل ✅'); setCView('✅','الجلسة السحابية متصلة',''); setCMsg(d.msg); return; }
  if(d.qr_png){ setCBadge('b-scanning','d-blue','بانتظار المسح...'); setCView('','',d.qr_png); setCMsg(d.msg); return; }
  if(!d.ok){ setCBadge('b-error','d-red','غير متصل'); setCView('🔴','',''); setCMsg(d.msg); return; }
  // غير مربوطة ولا رمز في هذا الطلب: يبقى الرمز المعروض إن وُجد
  if(!_cHasQr){ setCBadge('b-waiting','d-yellow','غير مربوط'); setCView('📱','',''); setCMsg(d.msg); }
}
async function cloudRefresh(forceQr){
  if(PROV_SAVED==='local') return;
  if(_cBusy){ if(forceQr) _cWantQr=true; return; }   // ضغطةٌ أثناء فحصٍ جارٍ تُنفَّذ بعده
  _cBusy=true;
  var wantQr=forceQr||(!_cOpen && Date.now()-_cQrAt>18000);
  if(forceQr) document.getElementById('btn-c-qr').disabled=true;
  var d;
  try{
    var r=await fetch('/web/api/wa/cloud'+(wantQr?'?qr=1':''));
    d=await r.json();
  }catch(e){ d={ok:false,state:null,msg:'تعذّر الوصول: '+e.message}; }
  if(wantQr) _cQrAt=Date.now();
  renderCloud(d);
  document.getElementById('btn-c-qr').disabled=false;
  _cBusy=false;
  if(_cWantQr){ _cWantQr=false; cloudRefresh(true); return; }
  if(PROV_SAVED!=='local') cloudSchedule(_cOpen?60000:6000);
}
async function cloudLogout(){
  if(!confirm('سيُفصل رقم الواتساب عن الخادم السحابي ويلزم مسح رمز جديد. متابعة؟')) return;
  var btn=document.getElementById('btn-c-logout'); btn.disabled=true;
  try{
    var r=await fetch('/web/api/wa/cloud/logout',{method:'POST'}); var d=await r.json();
    setCMsg(d.msg||'');
  }catch(e){ setCMsg('خطأ: '+e.message); }
  btn.disabled=false; _cOpen=false; _cQrAt=0;
  setTimeout(function(){ cloudRefresh(true); },1500);
}

// ابدأ فور تحميل الصفحة: المزوّد أولاً — يقرّر أيّ القسمين يُعرض ويُفحص
showSpinner(true); showQRDiv(false);
loadMaster();
loadProvider();
loadBots();
</script>
</body>
</html>"""
    return HTMLResponse(content=html, headers={
        "Content-Security-Policy":
            "default-src * 'unsafe-inline' 'unsafe-eval' data: blob:;"
    })


@router.get("/web/api/partial-absences", response_class=JSONResponse)
async def web_partial_absences(request: Request, date: str = "", min_period: int = 2):
    user = _get_current_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    if user.get("role") not in ("admin", "deputy", "staff", "counselor"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    if not date:
        date = now_riyadh_date()
    try:
        from database import get_partial_absences
        rows = get_partial_absences(date, min_period)
        return JSONResponse({"ok": True, "rows": rows, "date": date})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


def _clear_escape_referral(date: str, student_id: str) -> int:
    """
    يحذف تسجيل الهروب لهذا الطالب في هذا اليوم.

    مصدران لحالة واحدة: الجدول يقرأ من partial_absence_status، وتقرير
    الهاربين يقرأ من counselor_referrals. من يكتب في الأول وينسى الثاني
    يترك الطالب هارباً في التقرير ومستأذناً في الجدول — وهذا ما حدث.
    """
    try:
        con = get_db(); cur = con.cursor()
        cur.execute("DELETE FROM counselor_referrals WHERE student_id=? "
                    "AND date=? AND referral_type='هروب'", (student_id, date))
        n = cur.rowcount
        con.commit(); con.close()
        return int(n or 0)
    except Exception as e:
        print(f"[ESCAPE] تعذّر حذف تسجيل الهروب: {e}")
        return 0


@router.post("/web/api/partial-absences/status", response_class=JSONResponse)
async def web_set_partial_absence_status(req: Request):
    user = _get_current_user(req)
    if not user:
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=401)
    if user.get("role") not in ("admin", "deputy", "staff", "counselor"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        data       = await req.json()
        student_id = str(data.get("student_id", "")).strip()
        status     = str(data.get("status", "غير محدد")).strip()
        date       = str(data.get("date", "")).strip()
        notes      = str(data.get("notes", "")).strip()
        if not student_id or not date:
            return JSONResponse({"ok": False, "msg": "student_id و date مطلوبان"})
        from database import set_partial_absence_status
        set_partial_absence_status(date, student_id, status, notes)
        # تسجيل الطالب هارباً يُنشئ سطراً في counselor_referrals، ومنه
        # يُبنى «تقرير الهاربين». وكان التراجع يغيّر الحالة في الجدول
        # ولا يمسّ السطر، فيبقى الطالب في التقرير هارباً إلى الأبد.
        if status != "هارب":
            _clear_escape_referral(date, student_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/partial-absences/mark-permitted", response_class=JSONResponse)
async def web_mark_permitted(req: Request):
    """تسجيل الطالب كمستأذن في جدول الاستئذان."""
    user = _get_current_user(req)
    if not user or user.get("role") not in ("admin", "deputy", "staff"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        data        = await req.json()
        student_id  = str(data.get("student_id", "")).strip()
        student_name= str(data.get("student_name", "")).strip()
        class_name  = str(data.get("class_name", "")).strip()
        date        = str(data.get("date", "")).strip()
        periods     = str(data.get("absent_periods", "")).strip()
        if not student_id or not date:
            return JSONResponse({"ok": False, "msg": "بيانات ناقصة"})

        # جلب class_id و parent_phone من قاعدة البيانات
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        row = cur.execute(
            "SELECT class_id FROM absences WHERE student_id=? AND date=? LIMIT 1",
            (student_id, date)
        ).fetchone()
        class_id = row["class_id"] if row else ""

        # جلب جوال ولي الأمر من students.json إن وُجد
        parent_phone = ""
        try:
            store = load_students(force_reload=False)
            for cls in store.get("list", []):
                for s in cls.get("students", []):
                    if str(s.get("id")) == student_id:
                        parent_phone = s.get("phone", "") or s.get("parent_phone", "")
                        break
        except Exception:
            pass

        # التحقق من عدم وجود استئذان مسبق لنفس الطالب في نفس اليوم
        existing = cur.execute(
            "SELECT id FROM permissions WHERE student_id=? AND date=?",
            (student_id, date)
        ).fetchone()
        con.close()
        if existing:
            from database import set_partial_absence_status
            set_partial_absence_status(date, student_id, "مستأذن")
            _clear_escape_referral(date, student_id)
            return JSONResponse({"ok": True, "msg": "مسجَّل مسبقاً في الاستئذان"})

        reason = f"غياب جزئي — الحصص: {periods}"
        from alerts_service import insert_permission
        insert_permission(date, student_id, student_name, class_id, class_name,
                          parent_phone, reason=reason, approved_by=user.get("sub", "الويب"))
        from database import set_partial_absence_status
        set_partial_absence_status(date, student_id, "مستأذن")
        # الطالب صار مستأذناً — لم يعد هارباً في التقرير
        _clear_escape_referral(date, student_id)
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/partial-absences/mark-escaped", response_class=JSONResponse)
async def web_mark_escaped(req: Request):
    """تسجيل الطالب كهارب في الإشعارات الذكية (counselor_referrals)."""
    user = _get_current_user(req)
    if not user or user.get("role") not in ("admin", "deputy", "staff"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        data         = await req.json()
        student_id   = str(data.get("student_id", "")).strip()
        student_name = str(data.get("student_name", "")).strip()
        class_name   = str(data.get("class_name", "")).strip()
        date         = str(data.get("date", "")).strip()
        periods      = str(data.get("absent_periods", "")).strip()
        if not student_id or not date:
            return JSONResponse({"ok": False, "msg": "بيانات ناقصة"})

        now_str = datetime.datetime.utcnow().isoformat()
        con = get_db(); cur = con.cursor()
        # تجنب التكرار
        existing = cur.execute(
            "SELECT id FROM counselor_referrals WHERE student_id=? AND date=? AND referral_type='هروب'",
            (student_id, date)
        ).fetchone()
        if not existing:
            cur.execute("""
                INSERT INTO counselor_referrals
                    (date, student_id, student_name, class_name, referral_type,
                     absence_count, notes, referred_by, status, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (date, student_id, student_name, class_name, "هروب",
                  0, f"هروب من المدرسة — الحصص الغائبة: {periods}",
                  user.get("sub", "الويب"), "جديد", now_str))
            con.commit()
        con.close()
        from database import set_partial_absence_status
        set_partial_absence_status(date, student_id, "هارب")
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.get("/web/api/escaped-report", response_class=JSONResponse)
async def web_escaped_report(request: Request, month: str = ""):
    """تقرير الطلاب الهاربين من الحصول على الكاش."""
    user = _get_current_user(request)
    if not user or user.get("role") not in ("admin", "deputy", "staff", "counselor"):
        return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
    try:
        import datetime as _dt
        if not month:
            month = _dt.datetime.now().strftime("%Y-%m")
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        # التقرير يُصحّح نفسه: يستبعد من غُيِّرت حالته بعد التسجيل.
        # الاعتماد على حذف السطر وحده يترك السجلات التي أُنشئت قبل إصلاح
        # الحذف عالقةً إلى الأبد، ويكفي أن يفشل الحذف مرة ليعود الخلل.
        # الحالة في partial_absence_status هي المرجع، وغيابها يعني «هارب».
        rows = cur.execute("""
            SELECT r.date, r.student_id, r.student_name, r.class_name,
                   r.notes, r.status, r.created_at
            FROM counselor_referrals r
            LEFT JOIN partial_absence_status p
                   ON p.student_id = r.student_id AND p.date = r.date
            WHERE r.referral_type = 'هروب' AND r.date LIKE ?
              AND COALESCE(p.status, 'هارب') = 'هارب'
            ORDER BY r.date DESC, r.class_name, r.student_name
        """, (month + "%",)).fetchall()
        con.close()
        return JSONResponse({"ok": True, "rows": [dict(r) for r in rows], "month": month})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── تقارير المدرسة ──────────────────────────────────────────────────

_SR_CAT_ROLES = {
    "admin":         ["admin"],
    "educational":   ["admin", "deputy"],
    "school_affairs":["admin", "deputy"],
    "guidance":      ["admin", "counselor"],
    "activity":      ["admin", "activity_leader"],
    "achievement":   ["admin", "deputy", "teacher"],
}

@router.get("/web/api/school-reports/counts", response_class=JSONResponse)
async def web_sr_counts(req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        rows = cur.execute("SELECT category, COUNT(*) as cnt FROM school_reports GROUP BY category").fetchall()
        con.close()
        return JSONResponse({"ok": True, "counts": {r["category"]: r["cnt"] for r in rows}})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/school-reports", response_class=JSONResponse)
async def web_sr_list(req: Request, category: str = ""):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        rows = cur.execute(
            "SELECT * FROM school_reports WHERE category=? ORDER BY uploaded_at DESC", (category,)
        ).fetchall()
        con.close()
        return JSONResponse({"ok": True, "rows": [dict(r) for r in rows]})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.post("/web/api/school-reports/upload", response_class=JSONResponse)
async def web_sr_upload(req: Request,
                         file: UploadFile = File(...),
                         category: str    = Form(...),
                         title: str       = Form(...),
                         report_date: str = Form(""),
                         description: str = Form("")):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    allowed_roles = _SR_CAT_ROLES.get(category, ["admin"])
    if user.get("role") not in allowed_roles:
        return JSONResponse({"ok": False, "msg": "غير مصرح لرفع تقارير في هذا القسم"}, status_code=403)
    try:
        import uuid, os as _os
        _os.makedirs(SCHOOL_REPORTS_DIR, exist_ok=True)
        ext   = _os.path.splitext(file.filename or "file")[1][:10]
        fname = uuid.uuid4().hex + ext
        fpath = _os.path.join(SCHOOL_REPORTS_DIR, fname)
        content = await file.read()
        if len(content) > 20 * 1024 * 1024:
            return JSONResponse({"ok": False, "msg": "الحد الأقصى لحجم الملف 20 ميغابايت"})
        with open(fpath, "wb") as f:
            f.write(content)
        import datetime as _dt
        con = get_db(); cur = con.cursor()
        cur.execute("""INSERT INTO school_reports
                       (category,title,description,report_date,file_path,file_name,file_size,uploaded_by,uploaded_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (category, title, description, report_date, fname,
                     file.filename, len(content),
                     user.get("username", ""), _dt.datetime.now().isoformat()))
        con.commit(); con.close()
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)

@router.get("/web/api/school-reports/file/{report_id}")
async def web_sr_file(report_id: int, req: Request):
    user = _get_current_user(req)
    if not user: return Response("غير مصرح", status_code=401)
    import os as _os
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        row = cur.execute("SELECT * FROM school_reports WHERE id=?", (report_id,)).fetchone()
        con.close()
        if not row: return Response("التقرير غير موجود", status_code=404)
        fpath = _os.path.join(SCHOOL_REPORTS_DIR, row["file_path"])
        if not _os.path.exists(fpath): return Response("الملف غير موجود على الخادم", status_code=404)
        from fastapi.responses import FileResponse
        return FileResponse(fpath, filename=row["file_name"])
    except Exception as e:
        return Response(str(e), status_code=500)

@router.delete("/web/api/school-reports/{report_id}", response_class=JSONResponse)
async def web_sr_delete(report_id: int, req: Request):
    user = _get_current_user(req)
    if not user: return JSONResponse({"ok": False}, status_code=401)
    import os as _os
    try:
        con = get_db(); con.row_factory = sqlite3.Row; cur = con.cursor()
        row = cur.execute("SELECT * FROM school_reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            con.close()
            return JSONResponse({"ok": False, "msg": "التقرير غير موجود"})
        allowed_roles = _SR_CAT_ROLES.get(row["category"], ["admin"])
        if user.get("role") not in allowed_roles:
            con.close()
            return JSONResponse({"ok": False, "msg": "غير مصرح"}, status_code=403)
        fpath = _os.path.join(SCHOOL_REPORTS_DIR, row["file_path"])
        cur.execute("DELETE FROM school_reports WHERE id=?", (report_id,))
        con.commit(); con.close()
        try: _os.remove(fpath)
        except: pass
        return JSONResponse({"ok": True})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


# ─── امتداد Chrome: نقل الغياب إلى نور ──────────────────────

_EXT_CORS = {
    "Access-Control-Allow-Origin":  "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
}

@router.get("/web/api/my-extension-token", response_class=JSONResponse)
async def my_extension_token(request: Request):
    """
    يُعيد رابط السيرفر ورمز الأمان لمن سجّل دخوله في الموقع.
    للأجهزة التي لا يعمل عليها البرنامج محلياً.
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse(
            {"ok": False, "error": "غير مصرح — سجّل دخولك في موقع DarbStu أولاً"},
            status_code=401, headers=_EXT_CORS,
        )
    cfg        = load_config()
    cloud_url  = cfg.get("cloud_url", "").strip().rstrip("/")
    token      = cfg.get("cloud_token", "").strip()
    host       = request.headers.get("host", "localhost:8000")
    server_url = cloud_url or f"http://{host}"
    return JSONResponse(
        {"ok": True, "server_url": server_url, "token": token},
        headers=_EXT_CORS,
    )

@router.options("/web/api/noor-absence")
async def api_noor_absence_preflight():
    return Response(status_code=204, headers=_EXT_CORS)

@router.get("/web/api/noor-absence", response_class=JSONResponse)
async def api_noor_absence(request: Request, date: str = None):
    """
    يُرجع قائمة الغائبين مجمّعةً حسب الفصل — لامتداد Chrome.
    المصادقة: Authorization: Bearer <cloud_token>
    """
    user = _get_current_user(request)
    if not user:
        return JSONResponse(
            {"ok": False, "error": "غير مصرح — أرسل Authorization: Bearer <token>"},
            status_code=401, headers=_EXT_CORS,
        )
    target_date = (date or "").strip() or now_riyadh_date()
    try:
        rows = query_absences(date_filter=target_date)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500, headers=_EXT_CORS)

    by_class: dict = {}
    for r in rows:
        cname = r.get("class_name") or r.get("class_id") or "غير محدد"
        by_class.setdefault(cname, []).append({
            "student_id":   str(r.get("student_id", "")),
            "student_name": r.get("student_name", ""),
        })
    groups = [{"class_name": cls, "students": sts} for cls, sts in by_class.items()]
    return JSONResponse(
        {"ok": True, "date": target_date, "total": len(rows), "groups": groups},
        headers=_EXT_CORS,
    )


# ===================== main =====================

if __name__ == "__main__":
    pass


# ═══════════════════════════════════════════════════════════════
#  إنهاء الفصل والسنة — من الويب
# ═══════════════════════════════════════════════════════════════
# كانت هذه في التطبيق المكتبي وحده، فمن يدير مدرسته من الويب لا
# يجدها. والحمايات نفسها هنا: مدير فقط، وكلمة مروره، ونسخة احتياطية
# قبل أي حذف.

@router.get("/web/api/promotion-plan", response_class=JSONResponse)
async def web_promotion_plan(request: Request):
    user = _get_current_user(request)
    if not user or user.get("role") != "admin":
        return JSONResponse({"ok": False, "msg": "هذا الإجراء للمدير فقط"},
                            status_code=403)
    try:
        from database import build_promotion_plan
        plan = build_promotion_plan()
        return JSONResponse({"ok": True, **plan,
                             "orphans": [c.get("id") for c in plan.get("orphans", [])]})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


def _verify_admin_pw(user, pw):
    """يتحقق أن الطالب للإجراء مديرٌ وأن كلمة مروره صحيحة."""
    if not user or user.get("role") != "admin":
        return "هذا الإجراء للمدير فقط"
    if not pw:
        return "كلمة المرور مطلوبة"
    if authenticate(user.get("username", ""), pw) is None:
        return "كلمة المرور غير صحيحة"
    return None


@router.post("/web/api/end-term", response_class=JSONResponse)
async def web_end_term(request: Request):
    user = _get_current_user(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    err = _verify_admin_pw(user, (data.get("password") or "").strip())
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=403)

    try:
        from database import create_backup, clear_yearly_data
        ok, path, _ = create_backup()
        if not ok:
            return JSONResponse({"ok": False,
                                 "msg": f"فشل النسخ الاحتياطي: {path}"},
                                status_code=500)
        clear_yearly_data(reset_type="term")
        global STUDENTS_STORE
        STUDENTS_STORE = None
        load_students(force_reload=True)
        return JSONResponse({"ok": True, "backup": os.path.basename(str(path)),
                             "msg": "أُنهي الفصل الدراسي وصُفِّرت سجلاته."})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)


@router.post("/web/api/end-year", response_class=JSONResponse)
async def web_end_year(request: Request):
    user = _get_current_user(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    err = _verify_admin_pw(user, (data.get("password") or "").strip())
    if err:
        return JSONResponse({"ok": False, "msg": err}, status_code=403)

    try:
        from database import (create_backup, clear_yearly_data,
                              build_promotion_plan, apply_promotion_plan)
        ok, path, _ = create_backup()
        if not ok:
            return JSONResponse({"ok": False,
                                 "msg": f"فشل النسخ الاحتياطي: {path}"},
                                status_code=500)
        plan = build_promotion_plan()
        res = apply_promotion_plan(
            plan, graduate_top=bool(data.get("graduate_top", True)))
        clear_yearly_data(reset_type="year")
        global STUDENTS_STORE
        STUDENTS_STORE = None
        load_students(force_reload=True)
        return JSONResponse({"ok": True, "backup": os.path.basename(str(path)),
                             **res})
    except Exception as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=500)
