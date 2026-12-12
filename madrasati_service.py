# -*- coding: utf-8 -*-
"""
madrasati_service.py — الترحيل الآلي للغياب إلى منصة مدرستي.

المبادئ التصميمية:
  1. المصدر الأساسي للغياب: الغياب الصباحي أو البصمة، مع بقاء إدخال
     المعلم للحصة حلاً بديلاً عند الحاجة.
  2. الأصل أن جميع الطلاب حاضرون، والغياب هو الاستثناء (لا يُعدَّل
     في مدرستي إلا الغائبون فقط).
  3. حالة العذر الافتراضية عند الترحيل: «بعذر» (مع خيار «بدون عذر» أو
     «حسب سجل الأعذار في درب الطلاب»).
  4. بيانات دخول المعلم تُشفَّر محلياً بمفتاح الجهاز (Fernet) ولا تُعرض
     أو تُسجَّل كنص صريح أبداً، وتُحفظ جلسة Playwright لتقليل تكرار
     التحقق الثنائي.
"""
import base64
import datetime
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from constants import (
    BIOMETRIC_PERIOD,
    BIOMETRIC_TEACHER_ID,
    DATA_DIR,
    now_riyadh_date,
)

# مجلد حفظ جلسات Playwright لكل معلم (Storage State)
SESSIONS_DIR = os.path.join(DATA_DIR, "madrasati_sessions")

# أوضاع العذر المدعومة — الافتراضي: "excused" (بعذر)
EXCUSE_MODES = ("excused", "unexcused", "auto")
DEFAULT_EXCUSE_MODE = "excused"

_DAY_NAMES = {
    0: "الأحد",
    1: "الاثنين",
    2: "الثلاثاء",
    3: "الأربعاء",
    4: "الخميس",
}

_PERIOD_AR = {
    1: "الأولى",
    2: "الثانية",
    3: "الثالثة",
    4: "الرابعة",
    5: "الخامسة",
    6: "السادسة",
    7: "السابعة",
    8: "الثامنة",
}

_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}


# ══════════════════════════════════════════════════════════════════
#  تطبيع الأسماء العربية ومطابقتها
# ══════════════════════════════════════════════════════════════════
def normalize_arabic_name(name: str) -> str:
    """يوحّد الاسم العربي لمطابقة أسماء الطلاب بين درب الطلاب ومدرستي."""
    if not name:
        return ""
    s = str(name).strip()
    s = re.sub(r"[أإآا]", "ا", s)
    s = re.sub(r"[ةه]", "ه", s)
    s = re.sub(r"[يى]", "ي", s)
    s = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", s)
    s = re.sub(r"\bعبد\s+", "عبد", s)
    s = re.sub(r"\bابو\s+", "ابو", s)
    s = re.sub(r"\bام\s+", "ام", s)
    s = re.sub(r"\bآل\s+", "ال", s)
    s = re.sub(r"\bال\s+", "ال", s)
    s = re.sub(r"\bبن\s+", "", s)
    s = re.sub(r"\bابن\s+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def names_match(name_a: str, name_b: str) -> bool:
    """يتحقق من تطابق اسمين عربيين بعد التطبيع (تطابق كامل أو 3 مقاطع)."""
    a = normalize_arabic_name(name_a)
    b = normalize_arabic_name(name_b)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    pa = a.split()
    pb = b.split()
    if len(pa) >= 3 and len(pb) >= 3:
        # الاسم الأول + الثاني + الأخير
        return pa[0] == pb[0] and pa[1] == pb[1] and pa[-1] == pb[-1]
    return False


# ══════════════════════════════════════════════════════════════════
#  تشفير كلمات مرور المعلمين محلياً بمفتاح الجهاز
# ══════════════════════════════════════════════════════════════════
def _get_fernet():
    from cryptography.fernet import Fernet
    import security as _sec

    raw_secret = _sec.get_secret("madrasati").encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(raw_secret).digest())
    return Fernet(key)


def encrypt_password(plain: str) -> str:
    """يشفّر كلمة المرور محلياً بمفتاح الجهاز."""
    if not plain:
        return ""
    return _get_fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_password(token: str) -> str:
    """يفك تشفير كلمة المرور للاستخدام الداخلي فقط."""
    if not token:
        return ""
    return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")


def _safe_teacher_key(teacher_key: str) -> str:
    return hashlib.sha256(str(teacher_key or "").strip().encode("utf-8")).hexdigest()[:20]


def session_file_for(teacher_key: str) -> str:
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    return os.path.join(SESSIONS_DIR, f"{_safe_teacher_key(teacher_key)}.json")


# ══════════════════════════════════════════════════════════════════
#  جداول قاعدة البيانات (تُنشأ بأمان عند الطلب)
# ══════════════════════════════════════════════════════════════════
def init_madrasati_tables():
    from database import get_db

    con = get_db()
    try:
        cur = con.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS madrasati_accounts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                teacher_key   TEXT NOT NULL UNIQUE,
                teacher_name  TEXT NOT NULL,
                username      TEXT DEFAULT '',
                email         TEXT NOT NULL,
                password_enc  TEXT NOT NULL,
                session_valid INTEGER NOT NULL DEFAULT 0,
                last_sync_at  TEXT DEFAULT '',
                last_error    TEXT DEFAULT '',
                updated_at    TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS madrasati_sync_log (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                date          TEXT NOT NULL,
                period        INTEGER NOT NULL,
                class_id      TEXT NOT NULL,
                class_name    TEXT NOT NULL DEFAULT '',
                teacher_name  TEXT NOT NULL,
                excuse_mode   TEXT NOT NULL DEFAULT 'excused',
                absent_count  INTEGER NOT NULL DEFAULT 0,
                status        TEXT NOT NULL,
                detail        TEXT DEFAULT '',
                created_at    TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_madrasati_log_dp ON madrasati_sync_log(date, period)")
        con.commit()
    finally:
        con.close()


def save_teacher_account(
    teacher_name: str,
    email: str,
    password: str,
    username: str = "",
    teacher_key: str = "",
) -> Tuple[bool, str]:
    """يحفظ أو يحدّث بيانات دخول معلم لمنصة مدرستي بعد تشفير كلمة المرور."""
    init_madrasati_tables()
    t_name = str(teacher_name or "").strip()
    t_email = str(email or "").strip()
    t_user = str(username or "").strip()
    t_key = str(teacher_key or t_user or t_name).strip()

    if not t_name or not t_email:
        return False, "اسم المعلم وإيميل مدرستي مطلوبان."
    if not password:
        return False, "كلمة المرور مطلوبة."

    enc = encrypt_password(password)
    now = datetime.datetime.now().isoformat(timespec="seconds")

    from database import get_db
    con = get_db()
    try:
        cur = con.cursor()
        # البحث بالاسم أو بالمفتاح لتفادي التكرار بين ربط الإدارة وربط المعلم
        cur.execute(
            "SELECT id FROM madrasati_accounts WHERE teacher_key=? OR teacher_name=?",
            (t_key, t_name),
        )
        row = cur.fetchone()
        if row:
            cur.execute(
                """UPDATE madrasati_accounts
                   SET teacher_key=?, teacher_name=?, username=?, email=?,
                       password_enc=?, last_error='', updated_at=?
                   WHERE id=?""",
                (t_key, t_name, t_user, t_email, enc, now, row[0]),
            )
        else:
            cur.execute(
                """INSERT INTO madrasati_accounts
                   (teacher_key, teacher_name, username, email, password_enc,
                    session_valid, updated_at)
                   VALUES (?, ?, ?, ?, ?, 0, ?)""",
                (t_key, t_name, t_user, t_email, enc, now),
            )
        con.commit()
    finally:
        con.close()
    return True, "تم حفظ بيانات مدرستي وتشفيرها بنجاح."


def get_teacher_account(teacher_name: str = "", username: str = "") -> Optional[Dict[str, Any]]:
    """يسترجع بيانات حساب المعلم (بدون كلمة المرور الصريحة في القاموس العام)."""
    init_madrasati_tables()
    from database import get_db
    con = get_db()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        if username and teacher_name:
            cur.execute(
                "SELECT * FROM madrasati_accounts WHERE username=? OR teacher_key=? OR teacher_name=? LIMIT 1",
                (username, username, teacher_name),
            )
        elif username:
            cur.execute(
                "SELECT * FROM madrasati_accounts WHERE username=? OR teacher_key=? LIMIT 1",
                (username, username),
            )
        else:
            cur.execute(
                "SELECT * FROM madrasati_accounts WHERE teacher_name=? OR teacher_key=? LIMIT 1",
                (teacher_name, teacher_name),
            )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def list_teacher_accounts_summary() -> List[Dict[str, Any]]:
    """قائمة مختصرة بحسابات المعلمين المربوطة (دون كشف كلمات المرور)."""
    init_madrasati_tables()
    from database import get_db
    con = get_db()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        cur.execute(
            """SELECT id, teacher_key, teacher_name, username, email,
                      session_valid, last_sync_at, last_error, updated_at
               FROM madrasati_accounts ORDER BY teacher_name"""
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        con.close()


def _update_account_status(account_id: int, session_valid: bool, error: str = ""):
    from database import get_db
    con = get_db()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        con.execute(
            """UPDATE madrasati_accounts
               SET session_valid=?, last_error=?, last_sync_at=?
               WHERE id=?""",
            (1 if session_valid else 0, str(error or "")[:300], now, account_id),
        )
        con.commit()
    finally:
        con.close()


def _log_sync(
    date_str: str,
    period: int,
    class_id: str,
    class_name: str,
    teacher_name: str,
    excuse_mode: str,
    absent_count: int,
    status: str,
    detail: str = "",
):
    init_madrasati_tables()
    from database import get_db
    con = get_db()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        con.execute(
            """INSERT INTO madrasati_sync_log
               (date, period, class_id, class_name, teacher_name,
                excuse_mode, absent_count, status, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                date_str, int(period), str(class_id), str(class_name),
                str(teacher_name), str(excuse_mode), int(absent_count),
                str(status), str(detail or "")[:400], now,
            ),
        )
        con.commit()
    finally:
        con.close()


def get_sync_logs(date_str: str = None, period: int = None, limit: int = 100) -> List[Dict[str, Any]]:
    init_madrasati_tables()
    d = date_str or now_riyadh_date()
    from database import get_db
    con = get_db()
    con.row_factory = sqlite3.Row
    try:
        q = "SELECT * FROM madrasati_sync_log WHERE date=?"
        params: List[Any] = [d]
        if period is not None:
            q += " AND period=?"
            params.append(int(period))
        q += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = con.execute(q, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════
#  تجميع الغياب وفق القاعدة المعتمدة:
#  الأساس: الغياب الصباحي أو البصمة | البديل: إدخال المعلم للحصة
#  الأصل: الجميع حاضر، والغياب استثناء | العذر الافتراضي: «بعذر»
# ══════════════════════════════════════════════════════════════════
def collect_period_absences(
    date_str: str,
    period: int,
    class_id: str = None,
    excuse_mode: str = DEFAULT_EXCUSE_MODE,
) -> List[Dict[str, Any]]:
    """
    يُرجع قائمة الطلاب الغائبين فقط لفصلٍ (أو كل الفصول) في تاريخ وحصة محددة.

    الأولوية:
      1. الغياب الصباحي أو البصمة (period=0 / BIOMETRIC_PERIOD / BIOMETRIC_TEACHER_ID / الحصة الأولى العامة).
      2. إدخال المعلم لنفس الحصة (period) كحل بديل.

    حالة العذر:
      - "excused" (الافتراضي): جميع الغائبين يُرحَّلون «بعذر».
      - "unexcused": جميع الغائبين يُرحَّلون «بدون عذر».
      - "auto": «بعذر» لمن لديه سجل في جدول excuses لهذا اليوم، و«بدون عذر» للبقية.
    """
    if excuse_mode not in EXCUSE_MODES:
        excuse_mode = DEFAULT_EXCUSE_MODE

    from database import get_db
    con = get_db()
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        q = "SELECT * FROM absences WHERE date=?"
        p: List[Any] = [date_str]
        if class_id:
            q += " AND class_id=?"
            p.append(str(class_id))
        rows = [dict(r) for r in cur.execute(q, p).fetchall()]

        # المستثنون لا يُحسبون غائبين
        try:
            exempted = {r[0] for r in cur.execute("SELECT student_id FROM exempted_students").fetchall()}
        except Exception:
            exempted = set()

        # الأعذار المسجلة في اليوم (تُستخدم فقط في وضع auto)
        excused_ids = set()
        if excuse_mode == "auto":
            try:
                excused_ids = {
                    r[0] for r in cur.execute(
                        "SELECT student_id FROM excuses WHERE date=?", (date_str,)
                    ).fetchall()
                }
            except Exception:
                excused_ids = set()
    finally:
        con.close()

    by_student: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = str(r.get("student_id") or "")
        if not sid or sid in exempted:
            continue

        r_period = r.get("period")
        r_tid = str(r.get("teacher_id") or "")
        is_biometric = (r_tid == BIOMETRIC_TEACHER_ID)
        is_morning = (r_period in (None, 0, 1)) and not is_biometric
        is_this_period = (r_period == int(period))

        if not (is_biometric or is_morning or is_this_period):
            continue

        source = "biometric" if is_biometric else ("morning" if is_morning else "teacher_period")
        priority = 1 if is_biometric else (2 if is_morning else 3)

        prev = by_student.get(sid)
        if prev is None or priority < prev["_priority"]:
            if excuse_mode == "excused":
                exc_status = "excused"
            elif excuse_mode == "unexcused":
                exc_status = "unexcused"
            else:
                exc_status = "excused" if sid in excused_ids else "unexcused"

            by_student[sid] = {
                "student_id": sid,
                "student_name": r.get("student_name") or "",
                "class_id": r.get("class_id") or "",
                "class_name": r.get("class_name") or "",
                "source": source,
                "excuse_status": exc_status,  # "excused" | "unexcused"
                "_priority": priority,
            }

    result = sorted(by_student.values(), key=lambda x: x["student_name"])
    for item in result:
        item.pop("_priority", None)
    return result


def build_period_sync_plan(
    period: int,
    date_str: str = None,
    excuse_mode: str = DEFAULT_EXCUSE_MODE,
) -> Dict[str, Any]:
    """يبني خطة الترحيل لحصة معينة (المعلمون المجدولون + الغياب + حالة الحسابات)."""
    d = date_str or now_riyadh_date()
    dt = datetime.date.fromisoformat(d)
    dow = (dt.weekday() + 1) % 7  # الأحد=0 .. الخميس=4

    from alerts_service import load_schedule
    from database import load_students

    schedule = load_schedule(dow) or {}
    store = load_students() or {}
    class_names = {c["id"]: c.get("name", c["id"]) for c in store.get("list", [])}

    items: List[Dict[str, Any]] = []
    for (cid, p), t_name in schedule.items():
        if int(p) != int(period):
            continue
        t_name_clean = str(t_name or "").strip()
        if not t_name_clean:
            continue
        acc = get_teacher_account(teacher_name=t_name_clean)
        absentees = collect_period_absences(d, int(period), class_id=cid, excuse_mode=excuse_mode)
        items.append({
            "class_id": cid,
            "class_name": class_names.get(cid, cid),
            "teacher_name": t_name_clean,
            "has_account": bool(acc),
            "email": acc["email"] if acc else "",
            "session_valid": bool(acc and acc.get("session_valid")),
            "absent_count": len(absentees),
            "absentees": absentees,
        })

    items.sort(key=lambda x: (x["teacher_name"], x["class_name"]))
    return {
        "ok": True,
        "date": d,
        "day_name": _DAY_NAMES.get(dow, ""),
        "period": int(period),
        "period_name": _PERIOD_AR.get(int(period), str(period)),
        "excuse_mode": excuse_mode,
        "items": items,
    }


# ══════════════════════════════════════════════════════════════════
#  محرك أتمتة Playwright لمنصة مدرستي
# ══════════════════════════════════════════════════════════════════
MADRASATI_HOME_URL = "https://schools.madrasati.sa/"


def _launch_browser(playwright_obj, headless: bool = True):
    """يشغّل متصفح Edge أو Chrome المثبت على ويندوز لتجنب تنزيل Chromium ضخم."""
    for channel in ("msedge", "chrome", None):
        try:
            kw: Dict[str, Any] = {"headless": headless}
            if channel:
                kw["channel"] = channel
            return playwright_obj.chromium.launch(**kw)
        except Exception:
            continue
    raise RuntimeError("تعذّر تشغيل المتصفح (Edge/Chrome/Chromium) عبر Playwright.")


def _login_microsoft_madrasati(page, email: str, password: str, timeout_ms: int = 35000) -> Tuple[bool, str]:
    """ينفذ تسجيل الدخول في بوابة مايكروسوفت / مدرستي إذا لم تكن الجلسة نشطة."""
    page.goto(MADRASATI_HOME_URL, wait_until="domcontentloaded", timeout=timeout_ms)
    time.sleep(1.5)

    # إن كنا داخل مدرستي بالفعل (الجلسة صالحة)
    if "schools.madrasati.sa" in page.url and "login" not in page.url.lower():
        return True, "الجلسة نشطة"

    # النقر على زر «الدخول بحساب مايكروسوفت» إن وُجد في الصفحة الرئيسية
    for sel in (
        "a:has-text('حساب مايكروسوفت')",
        "a:has-text('تسجيل الدخول')",
        "button:has-text('تسجيل الدخول')",
        "a[href*='login']",
    ):
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=2000):
                loc.click()
                break
        except Exception:
            pass

    # شاشة البريد (i0116)
    try:
        email_input = page.locator("input[name='loginfmt'], input[type='email']").first
        if email_input.is_visible(timeout=10000):
            email_input.fill(email)
            page.locator("#idSIButton9, input[type='submit']").first.click()
            time.sleep(1.2)
    except Exception:
        pass

    # شاشة كلمة المرور (i0118)
    try:
        pw_input = page.locator("input[name='passwd'], input[type='password']").first
        if pw_input.is_visible(timeout=10000):
            pw_input.fill(password)
            page.locator("#idSIButton9, input[type='submit']").first.click()
            time.sleep(1.5)
    except Exception:
        pass

    # فحص أخطاء كلمة المرور أو طلب التحقق الثنائي (MFA)
    body_txt = ""
    try:
        body_txt = page.locator("body").inner_text(timeout=3000)
    except Exception:
        pass

    if any(k in body_txt for k in ("كلمة المرور غير صحيحة", "password is incorrect", "account or password")):
        return False, "كلمة المرور أو الإيميل غير صحيح"

    if any(k in body_txt for k in ("Approve sign in request", "Enter code", "Authenticator", "التحقق", "رمز التحقق")):
        # في الوضع المرئي ننتظر المعلم يكمل التحقق، في الخفي نبلغه فوراً
        return False, "يتطلب تحققاً ثنائياً (MFA) — افتح التحقق التفاعلي لمرة واحدة لحفظ الجلسة"

    # شاشة «البقاء قيد تسجيل الدخول؟» (KMSI)
    try:
        stay_btn = page.locator("#idSIButton9, input[value='Yes'], input[value='نعم']").first
        if stay_btn.is_visible(timeout=4000):
            stay_btn.click()
            time.sleep(1.5)
    except Exception:
        pass

    try:
        page.wait_for_url("*madrasati.sa*", timeout=15000)
    except Exception:
        pass

    if "madrasati.sa" in page.url and "login" not in page.url.lower():
        return True, "تم تسجيل الدخول بنجاح"
    return False, f"تعذّر إتمام الدخول (الرابط الحالي: {page.url[:80]})"


def verify_teacher_login(teacher_name: str, interactive: bool = False) -> Tuple[bool, str]:
    """
    يتحقق من دخول المعلم ويحفظ ملف جلسته.
    عند interactive=True يفتح نافذة متصفح مرئية ليتمكن المعلم من تجاوز MFA لمرة واحدة.
    """
    acc = get_teacher_account(teacher_name=teacher_name)
    if not acc:
        return False, "لا يوجد حساب مدرستي محفوظ لهذا المعلم."

    try:
        pw = decrypt_password(acc["password_enc"])
    except Exception:
        return False, "تعذّر فك تشفير كلمة المرور المحفوظة."

    sess_path = session_file_for(acc["teacher_key"])
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "مكتبة playwright غير مثبتة."

    with sync_playwright() as p:
        browser = _launch_browser(p, headless=not interactive)
        try:
            ctx_kw: Dict[str, Any] = {}
            if os.path.exists(sess_path):
                ctx_kw["storage_state"] = sess_path
            ctx = browser.new_context(**ctx_kw)
            page = ctx.new_page()

            ok, msg = _login_microsoft_madrasati(page, acc["email"], pw)
            if not ok and interactive and "تحققاً ثنائياً" in msg:
                # ننتظر حتى 90 ثانية في الوضع التفاعلي لإكمال التحقق يدوياً
                try:
                    page.wait_for_url("*schools.madrasati.sa*", timeout=90000)
                    ok, msg = True, "تم تجاوز التحقق وحفظ الجلسة"
                except Exception:
                    pass

            if ok:
                ctx.storage_state(path=sess_path)
                _update_account_status(acc["id"], True, "")
                return True, msg
            _update_account_status(acc["id"], False, msg)
            return False, msg
        finally:
            browser.close()


def _mark_attendance_on_page(page, absentees: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """
    ينفّذ الرصد داخل صفحة تحضير الحصة (ManageLecture / AttendStudents):
    - الأصل الجميع «حاضر».
    - للغائبين فقط: ينقر «غائب» ثم ينتظر ~350ms ثم ينقر «بعذر» أو «بدون عذر».
    - ينقر زر «حفظ» / «حفظ التحضير» السفلي.
    """
    absent_specs = [
        {
            "norm": normalize_arabic_name(a["student_name"]),
            "excuse_ar": "بعذر" if a.get("excuse_status", "excused") == "excused" else "بدون عذر",
        }
        for a in absentees
    ]

    # تمرير قائمة الغائبين إلى داخل الصفحة لتنفيذ النقر بدقة وسرعة
    js_result = page.evaluate(
        """async (absentSpecs) => {
            const norm = (str) => {
                if (!str) return '';
                let s = String(str).trim()
                    .replace(/[أإآا]/g, 'ا')
                    .replace(/[ةه]/g, 'ه')
                    .replace(/[يى]/g, 'ي')
                    .replace(/[\\u064B-\\u065F\\u0670\\u0640]/g, '')
                    .replace(/\\bعبد\\s+/g, 'عبد')
                    .replace(/\\bابو\\s+/g, 'ابو')
                    .replace(/\\bام\\s+/g, 'ام')
                    .replace(/\\bآل\\s+/g, 'ال')
                    .replace(/\\bال\\s+/g, 'ال')
                    .replace(/\\bبن\\s+/g, '')
                    .replace(/\\bابن\\s+/g, '');
                return s.replace(/\\s+/g, ' ').trim();
            };

            const matchSpec = (rowNorm) => {
                for (const sp of absentSpecs) {
                    if (!sp.norm) continue;
                    if (rowNorm.includes(sp.norm) || sp.norm.includes(rowNorm)) return sp;
                    const pa = sp.norm.split(' ');
                    const pb = rowNorm.split(' ');
                    if (pa.length >= 3 && pb.length >= 3 &&
                        pa[0] === pb[0] && pa[1] === pb[1] && pb[pb.length - 1] === pb[pb.length - 1]) {
                        return sp;
                    }
                }
                return null;
            };

            const clickTextInRow = (row, txt) => {
                const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT, null, false);
                let node;
                while ((node = walker.nextNode())) {
                    if ((node.nodeValue || '').trim() === txt) {
                        const el = node.parentElement;
                        if (el && el.offsetWidth > 0 && el.offsetHeight > 0) {
                            el.click();
                            return true;
                        }
                    }
                }
                return false;
            };

            const rows = Array.from(document.querySelectorAll('tr')).filter(r => {
                const t = r.textContent || '';
                return t.includes('حاضر') && t.includes('غائب');
            });
            if (!rows.length) return { ok: false, msg: 'لم يُعثر على جدول الطلاب في الصفحة' };

            let presentCount = 0;
            let absentCount = 0;
            for (const row of rows) {
                const firstCell = row.querySelector('td');
                const rowName = norm(firstCell ? firstCell.innerText : row.innerText);
                const spec = matchSpec(rowName);
                if (!spec) {
                    clickTextInRow(row, 'حاضر');
                    presentCount++;
                } else {
                    clickTextInRow(row, 'غائب');
                    await new Promise(r => setTimeout(r, 350));
                    clickTextInRow(row, spec.excuse_ar);
                    absentCount++;
                }
            }

            // زر الحفظ السفلي
            const btns = Array.from(document.querySelectorAll('input[type="submit"], button, input[type="button"], a.btn'));
            let saveBtn = null;
            for (const b of btns) {
                const val = (b.value || b.textContent || '').trim();
                if (val === 'حفظ' || val === 'حفظ التحضير' || val === 'حفظ التغييرات' || (val.startsWith('حفظ') && !val.includes('الكل'))) {
                    saveBtn = b;
                    if (b.type === 'submit' || b.classList.contains('btn-success')) break;
                }
            }
            if (!saveBtn) return { ok: false, msg: 'تم التأشير ولكن لم يُعثر على زر الحفظ' };
            saveBtn.click();
            return { ok: true, presentCount, absentCount };
        }""",
        absent_specs,
    )

    if not js_result or not js_result.get("ok"):
        return False, (js_result or {}).get("msg", "فشل تنفيذ الرصد في الصفحة")

    time.sleep(2.0)
    return True, f"تم الحفظ (حاضر: {js_result.get('presentCount', 0)} | غائب: {js_result.get('absentCount', 0)})"


def sync_single_teacher_period(
    item: Dict[str, Any],
    date_str: str,
    period: int,
    excuse_mode: str = DEFAULT_EXCUSE_MODE,
) -> Dict[str, Any]:
    """يرحّل غياب حصة واحدة لمعلم واحد إلى منصة مدرستي."""
    teacher_name = item["teacher_name"]
    class_id = item["class_id"]
    class_name = item.get("class_name", class_id)
    absentees = item.get("absentees", [])

    acc = get_teacher_account(teacher_name=teacher_name)
    if not acc:
        _log_sync(date_str, period, class_id, class_name, teacher_name,
                  excuse_mode, len(absentees), "no_account", "لم يربط المعلم حساب مدرستي")
        return {"teacher_name": teacher_name, "class_name": class_name,
                "status": "no_account", "detail": "لا يوجد حساب مدرستي مربوط"}

    try:
        pw = decrypt_password(acc["password_enc"])
    except Exception:
        return {"teacher_name": teacher_name, "class_name": class_name,
                "status": "failed", "detail": "فشل فك تشفير كلمة المرور"}

    sess_path = session_file_for(acc["teacher_key"])
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"teacher_name": teacher_name, "class_name": class_name,
                "status": "failed", "detail": "مكتبة playwright غير مثبتة"}

    period_word = _PERIOD_AR.get(int(period), str(period))
    with sync_playwright() as p:
        browser = _launch_browser(p, headless=True)
        try:
            ctx_kw: Dict[str, Any] = {}
            if os.path.exists(sess_path):
                ctx_kw["storage_state"] = sess_path
            ctx = browser.new_context(**ctx_kw)
            page = ctx.new_page()

            ok, msg = _login_microsoft_madrasati(page, acc["email"], pw)
            if not ok:
                _update_account_status(acc["id"], False, msg)
                _log_sync(date_str, period, class_id, class_name, teacher_name,
                          excuse_mode, len(absentees), "auth_failed", msg)
                return {"teacher_name": teacher_name, "class_name": class_name,
                        "status": "auth_failed", "detail": msg}

            ctx.storage_state(path=sess_path)

            # الانتقال إلى صفحة الجدول المدرسي
            page.goto("https://schools.madrasati.sa/SchoolSchedule",
                      wait_until="domcontentloaded", timeout=30000)
            time.sleep(1.5)

            # محاولة فتح الحصة المطلوبة في اليوم الحالي
            opened = False
            for sel in (
                f"a[href*='ManageLecture']:has-text('{period_word}')",
                f"a[href*='AttendStudents']:has-text('{period_word}')",
                f"a:has-text('رصد الغياب')",
            ):
                try:
                    loc = page.locator(sel).first
                    if loc.is_visible(timeout=2500):
                        loc.click()
                        opened = True
                        break
                except Exception:
                    pass

            if not opened:
                msg = f"تعذّر العثور على رابط الحصة {period_word} في جدول المعلم"
                _log_sync(date_str, period, class_id, class_name, teacher_name,
                          excuse_mode, len(absentees), "schedule_not_found", msg)
                return {"teacher_name": teacher_name, "class_name": class_name,
                        "status": "schedule_not_found", "detail": msg}

            time.sleep(1.5)
            # إذا كانت صفحة ManageLecture تحوي رابطاً فرعياً لـ AttendStudents
            try:
                attend_btn = page.locator("a[href*='AttendStudents'], a:has-text('رصد الغياب'), button:has-text('رصد الغياب')").first
                if attend_btn.is_visible(timeout=2500):
                    attend_btn.click()
                    time.sleep(1.5)
            except Exception:
                pass

            ok_mark, mark_msg = _mark_attendance_on_page(page, absentees)
            status = "success" if ok_mark else "failed"
            _update_account_status(acc["id"], True, "" if ok_mark else mark_msg)
            _log_sync(date_str, period, class_id, class_name, teacher_name,
                      excuse_mode, len(absentees), status, mark_msg)
            return {"teacher_name": teacher_name, "class_name": class_name,
                    "status": status, "detail": mark_msg}
        except Exception as e:
            err = str(e)[:250]
            _log_sync(date_str, period, class_id, class_name, teacher_name,
                      excuse_mode, len(absentees), "failed", err)
            return {"teacher_name": teacher_name, "class_name": class_name,
                    "status": "failed", "detail": err}
        finally:
            browser.close()


def start_period_sync_job(
    period: int,
    date_str: str = None,
    excuse_mode: str = DEFAULT_EXCUSE_MODE,
    only_teachers: Optional[List[str]] = None,
) -> str:
    """يطلق مهمة خلفية لترحيل غياب الحصة لجميع المعلمين (أو المحددين) ويعيد job_id."""
    if excuse_mode not in EXCUSE_MODES:
        excuse_mode = DEFAULT_EXCUSE_MODE
    d = date_str or now_riyadh_date()
    plan = build_period_sync_plan(int(period), d, excuse_mode=excuse_mode)
    items = plan.get("items", [])
    if only_teachers:
        allow = set(only_teachers)
        items = [it for it in items if it["teacher_name"] in allow]

    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "date": d,
            "period": int(period),
            "excuse_mode": excuse_mode,
            "total": len(items),
            "done": 0,
            "running": True,
            "results": [],
        }

    def _worker():
        for it in items:
            res = sync_single_teacher_period(it, d, int(period), excuse_mode=excuse_mode)
            with _JOBS_LOCK:
                _JOBS[job_id]["results"].append(res)
                _JOBS[job_id]["done"] += 1
        with _JOBS_LOCK:
            _JOBS[job_id]["running"] = False

    threading.Thread(target=_worker, daemon=True).start()
    return job_id


def get_job_status(job_id: str) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        j = _JOBS.get(job_id)
        if not j:
            return None
        return {
            **j,
            "results": list(j["results"]),
        }
