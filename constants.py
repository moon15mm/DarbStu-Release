# -*- coding: utf-8 -*-
"""
constants.py — كل الثوابت والمتغيرات العامة المشتركة
"""
import os, re, sys, datetime, socket, threading

# ── Lazy imports globals ──────────────────────────────────────────
HtmlFrame         = None
DateEntry         = None
Figure            = None
FigureCanvasTkAgg = None
matplotlib        = None
arabic_reshaper   = None
get_display       = None

def _ensure_matplotlib():
    global matplotlib, Figure, FigureCanvasTkAgg, arabic_reshaper, get_display
    if matplotlib is not None:
        return
    import matplotlib as _mpl
    from matplotlib.figure import Figure as _Fig
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg as _FCA
    _mpl.rcParams['font.family'] = ['Tahoma', 'Arial', 'DejaVu Sans']
    _mpl.rcParams['axes.unicode_minus'] = False
    matplotlib = _mpl; Figure = _Fig; FigureCanvasTkAgg = _FCA
    try:
        import arabic_reshaper as _ar
        from bidi.algorithm import get_display as _gd
        arabic_reshaper = _ar; get_display = _gd
    except ImportError:
        pass

def _ensure_tkinterweb():
    global HtmlFrame
    if HtmlFrame is not None:
        return
    from tkinterweb import HtmlFrame as _HF
    HtmlFrame = _HF

def _ensure_tkcalendar():
    global DateEntry
    if DateEntry is not None:
        return
    from tkcalendar import DateEntry as _DE
    DateEntry = _DE

# عند التشغيل كـ EXE مجمّع → مجلد الـ EXE، وإلا مجلد السكريبت
BASE_DIR            = (os.path.dirname(sys.executable)
                       if getattr(sys, 'frozen', False)
                       else os.path.dirname(os.path.abspath(__file__)))

# ── جذر بيانات المرحلة النشطة ─────────────────────────────────
# مدرسة بمرحلتين (متوسط + ثانوي) على جهاز واحد: البرنامج واحد،
# والبيانات معزولة في stages/<id>/. انظر stage_manager.py.
#
# ⚠️ بلا DARB_STAGE يُرجع BASE_DIR نفسه — فتبقى مسارات كل مدرسة قائمة
#    مطابقةً حرفاً بحرف. هذا الشرط يحرسه tools/check_stage_isolation.py.
#
# مكرّرة عمداً في provisioning.py: ذاك الملف لا يستورد شيئاً من
# المشروع لأنه يعمل قبل الاستيرادات الثقيلة.
def _stage_root() -> str:
    _sid = os.environ.get('DARB_STAGE', '').strip().lower()
    if not _sid:
        return BASE_DIR
    # نفس حصر المحارف في stage_manager — لا يُبنى مسار خارج stages/
    if not re.match(r'^[a-z0-9_-]{1,32}$', _sid):
        return BASE_DIR
    return os.path.join(BASE_DIR, 'stages', _sid)

STAGE_ID   = os.environ.get('DARB_STAGE', '').strip().lower()
STAGE_ROOT = _stage_root()

# ── قراءة الدومين من config.json عند الاستيراد ────────────────
def _read_saved_domain() -> str:
    """يقرأ cloudflare_domain مباشرة من config.json بدون config_manager."""
    try:
        import json as _j
        _p = os.path.join(STAGE_ROOT, 'data', 'config.json')
        if os.path.exists(_p):
            return _j.load(open(_p, 'r', encoding='utf-8')).get('cloudflare_domain', '')
    except Exception:
        pass
    return ''


def _stage_port() -> int:
    """
    منفذ هذه المرحلة. مدرسة بمرحلة واحدة تبقى على ٨٠٠٠ كما كانت.

    المرحلتان تحتاجان منفذين مختلفين وإلا قتل مُنظِّف الإقلاع في main
    خادمَ الأولى عند تشغيل الثانية (يقتل ما يستمع على PORT).
    """
    _env = os.environ.get('ABSENTEE_PORT', '')
    if _env.strip().isdigit():
        return int(_env)
    if STAGE_ID:
        try:
            import json as _j
            _p = os.path.join(BASE_DIR, 'stages.json')
            _raw = _j.load(open(_p, 'r', encoding='utf-8'))
            _items = _raw.get('stages') if isinstance(_raw, dict) else _raw
            for _i, _s in enumerate(_items or []):
                if str(_s.get('id', '')).strip().lower() == STAGE_ID:
                    return int(_s.get('port') or (8000 + _i))
        except Exception:
            pass
    return 8000


PORT           = _stage_port()

_saved_domain     = _read_saved_domain()
STATIC_DOMAIN     = f'https://{_saved_domain}' if _saved_domain else ''
CLOUDFLARE_DOMAIN = _saved_domain
MY_STATIC_DOMAIN  = _saved_domain
ngrok = None

APP_TITLE           = 'تسجيل غياب الطلاب'
APP_VERSION         = '3.6.80'

# وسمٌ في `absences.teacher_id` لغيابٍ كتبه «اعتماد غياب من لم يبصم»
# في صفحة الحضور الموحّد. يُقرأ من ثلاث وحدات (attendance_blend و
# monitor_service و database) فمكانه هنا: تعريفه في إحداها يُنشئ دورة
# استيراد، وتكراره حرفياً يجعل تغييره يُصلح موضعاً ويترك موضعين.
#
# ولغيابٍ كهذا `period = 0` عمداً — ليست حصةً دراسية بل بصمة بوابة.
# صفرٌ يُسقطه حلقةُ التغطية (range(1,8)) وإحصاءَ أكثر الحصص غياباً
# (تتخطّى القيم الكاذبة)، فلا يُحسب تسجيلاً لحصةٍ لم تُسجَّل.
BIOMETRIC_TEACHER_ID = 'BIOMETRIC'
BIOMETRIC_PERIOD     = 0

# المفتاح العام لتذاكر «إعادة تعيين كلمة مدير المدرسة» (Ed25519، base64).
# آمنٌ أن يكون علنياً — يتحقق فقط، ولا يوقّع. المفتاح الخاص عند المزوّد
# وحده وخارج المستودع تماماً.
#
# لماذا وُجد: مدرسةٌ تُنصَّب ويُكتب لها كلمة مرور في شاشة الإعداد، فإن
# نسيها من نصّبها فلا سبيل لإنقاذها عن بُعد — والمدارس بلا بايثون، ولا
# شيء في أداة الإدارة لكلمات المرور. حدث هذا في مدرسة السبطة.
#
# ولماذا توقيع ولا يكفي النفق: خادم المدرسة يستمع على الشبكة المحلية،
# فنقطةٌ بلا توقيع يستطيع أي معلّم على شبكة المدرسة استدعاءها فيصير
# مديراً. التوقيع هو ما يجعل الأمر سلطةَ المزوّد وحده.
ADMIN_RESET_PUBKEY = '/4bD7LwGxI1gRCkJKzcwxp4BY85Qr+Pl9kcZSe8Xsbo='
UPDATE_URL          = 'https://raw.githubusercontent.com/moon15mm/DarbStu-Release/main/version.json'
UPDATE_DOWNLOAD_URL = 'https://github.com/moon15mm/DarbStu-Release/archive/refs/heads/main.zip'

# ─── قناة التحديث الموقَّعة ────────────────────────────────────
# البيان يُوقَّع بمفتاح Ed25519 خاص لا يغادر خادم darbstu.com، ويُتحقق
# منه هنا قبل كتابة أي ملف. من يملك المستودع على GitHub لا يستطيع
# حقن كود، لأنه لا يملك المفتاح. المفتاح العام آمن أن يكون علنياً.
UPDATE_MANIFEST_URL = 'https://darbstu.com/update/manifest.json'
UPDATE_PUBKEY       = 'JU3zbYeDT60ZZ/nXcNxO2PD6oIjmU7r0+o9TBXPbdLs='
# ⚠️ من STAGE_ROOT لا BASE_DIR — وهو BASE_DIR نفسه بلا مراحل.
# هنا يقع العزل كله: كل ما تحت DATA_DIR و DB_PATH ينعزل تبعاً لهما.
DB_PATH             = os.path.join(STAGE_ROOT, 'absences.db')
DATA_DIR            = os.path.join(STAGE_ROOT, 'data')
STUDENTS_JSON       = os.path.join(DATA_DIR, 'students.json')
USERS_JSON          = os.path.join(DATA_DIR, 'users.json')
TARDINESS_JSON      = os.path.join(DATA_DIR, 'tardiness.db')
BACKUP_DIR            = os.path.join(DATA_DIR, 'backups')
INBOX_ATTACHMENTS_DIR = os.path.join(DATA_DIR, 'inbox_attachments')
SCHOOL_REPORTS_DIR    = os.path.join(DATA_DIR, 'school_reports')
TEACHERS_JSON         = os.path.join(DATA_DIR, 'teachers.json')
CONFIG_JSON         = os.path.join(DATA_DIR, 'config.json')
HOST                = '127.0.0.1'
TZ_OFFSET           = datetime.timedelta(hours=3)
STUDENTS_STORE      = None
WHATS_PATH          = os.path.join(BASE_DIR, 'my-whatsapp-server')

ROLES = {
    'admin':   {'label': 'مدير',       'tabs': 'all',    'color': '#7c3aed'},
    'deputy':  {'label': 'وكيل',       'tabs': 'most',   'color': '#1d4ed8'},
    'staff':   {'label': 'إداري',      'tabs': 'most',   'color': '#2563eb'},
    'counselor': {'label': 'موجه طلابي', 'tabs': 'most', 'color': '#059669'},
    'health':    {'label': 'موجه صحي',  'tabs': 'most', 'color': '#0d9488'},
    'activity_leader': {'label': 'رائد نشاط', 'tabs': 'limited', 'color': '#d97706'},
    'teacher': {'label': 'معلم',       'tabs': 'limited','color': '#065f46'},
    'lab':     {'label': 'محضر',       'tabs': 'limited','color': '#0891b2'},
    'guard':   {'label': 'حارس',       'tabs': 'view',   'color': '#92400e'},
}

ROLE_TABS = {
    'admin':   None,
    'deputy':  ['لوحة المراقبة','المراقبة الحية','روابط الفصول','تسجيل الغياب','تسجيل التأخر',
                'طلب استئذان','سجل الغياب','سجل التأخر','الأعذار','الاستئذان','إدارة الغياب',
                'الموجّه الطلابي','استلام تحويلات','التقارير / الطباعة','تقرير الفصل','تقرير الإدارة',
                'تحليل طالب','أكثر الطلاب غياباً','تقرير الرسائل','الإشعارات الذكية','إرسال رسائل الغياب',
                'إرسال رسائل التأخر','روابط بوابة أولياء الأمور','تأكيد أرقام أولياء الأمور','التعاميم والنشرات','قصص المدرسة','تعزيز الحضور الأسبوعي',
                'لوحة الصدارة (النقاط)','إدارة الطلاب','إدارة المعلمين','إدارة الإداريين','إضافة طالب','إدارة الفصول','إدارة الجوالات',
                'الطلاب المستثنون','نشر النتائج','تصدير نور','ترحيل مدرستي','زيارات أولياء الأمور','هروب واستئذان',
                'تقارير المدرسة','إدارة الباصات'],
    'staff':   ['لوحة المراقبة','المراقبة الحية','روابط الفصول','تسجيل الغياب','تسجيل التأخر',
                'طلب استئذان','سجل الغياب','سجل التأخر','الأعذار','الاستئذان','التعاميم والنشرات',
                'إدارة الطلاب','إضافة طالب','إدارة الجوالات','الطلاب المستثنون','قصص المدرسة',
                'لوحة الصدارة (النقاط)', 'تحليل طالب','زيارات أولياء الأمور'],
    'counselor': ['لوحة المراقبة','المراقبة الحية','روابط الفصول','سجل الغياب','سجل التأخر','الأعذار',
                  'الموجّه الطلابي','تحليل طالب','أكثر الطلاب غياباً','الإشعارات الذكية',
                  'التعاميم والنشرات','قصص المدرسة','تعزيز الحضور الأسبوعي','لوحة الصدارة (النقاط)',
                  'زيارات أولياء الأمور','تقارير المدرسة'],
    # الموجّه الصحي: يرى الغياب والأعذار ليتابع الحالات الصحية، ويستقبل
    # أولياء الأمور. لا يرصد غياباً ولا يرسل رسائل — دوره متابعة لا تسجيل.
    'health':  ['لوحة المراقبة','المراقبة الحية','سجل الغياب','سجل التأخر','الأعذار',
                'تحليل طالب','أكثر الطلاب غياباً','الطلاب المستثنون',
                'التعاميم والنشرات','قصص المدرسة','زيارات أولياء الأمور',
                'تقارير المدرسة','نماذج المعلم'],
    'activity_leader': ['لوحة المراقبة','التعاميم والنشرات','قصص المدرسة','لوحة الصدارة (النقاط)',
                        'تحليل طالب','نماذج المعلم','تقارير المدرسة'],
    # ‏«لوحة المراقبة» محذوفة عمداً: تعرض غياب المدرسة كلها وحضورها
    # وحالة الواتساب والنسخ الاحتياطية — بيانات إدارة لا تخصّ معلماً.
    'teacher': ['دفتر المتابعة','تحويل طالب','نماذج المعلم','تحليل النتائج',
                'التعاميم والنشرات','لوحة الصدارة (النقاط)', 'تحليل طالب','تقارير المدرسة'],
    'lab':     ['لوحة المراقبة','نماذج المعلم','التعاميم والنشرات', 'لوحة الصدارة (النقاط)', 'تحليل طالب'],
    'guard':   ['لوحة المراقبة','تسجيل التأخر','المراقبة الحية', 'لوحة الصدارة (النقاط)', 'تحليل طالب'],
}

# ── من يرى بيانات المدرسة الشاملة؟ ───────────────────────────────
# حذفُ التبويب من ROLE_TABS وحده **لا يحمي شيئاً**: النقاط التي تغذّيه
# تفحص تسجيل الدخول لا الدور، فيبلغها المعلّم بنداءٍ مباشر. ثم إنّ
# `get_user_allowed_tabs` **تدمج** المحفوظ مع الافتراضي، فمعلّمٌ عُدّلت
# صلاحياته قبل اليوم يحتفظ بالتبويب رغم حذفه. لذلك المنع بالدور.
MONITOR_TABS = ('لوحة المراقبة', 'المراقبة الحية')
MONITOR_DENIED_ROLES = {'teacher'}


def monitor_allowed(role: str) -> bool:
    """هل يحقّ لهذا الدور رؤية بيانات المدرسة الشاملة؟"""
    return str(role or '') not in MONITOR_DENIED_ROLES


def strip_monitor_tabs(role: str, tabs):
    """يُسقط تبويبات المراقبة من قائمةٍ محفوظة لدورٍ ممنوع."""
    if tabs is None or monitor_allowed(role):
        return tabs
    return [t for t in tabs if t not in MONITOR_TABS]


CURRENT_USER = {'username': '', 'role': 'admin', 'label': 'مدير'}

def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)

def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0)
        s.connect(("10.255.255.255", 1)); ip = s.getsockname()[0]
    except Exception: ip = "127.0.0.1"
    finally:
        try: s.close()
        except: pass
    return ip

def now_riyadh_date():
    utc_now = datetime.datetime.now(datetime.timezone.utc)
    ry_now = utc_now.astimezone(datetime.timezone(TZ_OFFSET))
    return ry_now.date().isoformat()

def navbar_html(base_url: str) -> str:
    return f'''\n<div style="background-color: #007bff; padding: 12px; text-align: center;">
        <a href="{base_url}/mobile"
           style="color: white; text-decoration: none; font-weight: bold; font-size: 18px; display: inline-block; padding: 8px 16px; border-radius: 6px; background-color: #0056b3;">
            🏠 الصفحة الرئيسية
        </a>
    </div>
    '''

def debug_on() -> bool:
    return os.environ.get("ABSENTEE_DEBUG", "0") == "1"


def public_base_url() -> str:
    """
    النطاق العام محلولاً **وقت التشغيل** — لا وقت الاستيراد كـSTATIC_DOMAIN.

    المشكلة: STATIC_DOMAIN يُحسب مرة عند استيراد الوحدة من cloudflare_domain
    فقط. فلو جُهّز النفق بعد الإقلاع، أو خُزّن النطاق في إعدادات النفق دون
    cloudflare_domain، بقيت الروابط محليّةً حتى إعادة التشغيل. هذه الدالة
    تقرأ النطاق الآن من مصدرين: cloudflare_domain ثم نطاق النفق، فيعمل
    الرابط متى توفّر أيٌّ منهما. وضع التطوير يُبقي المحلي (للاختبار).
    """
    if debug_on():
        return "http://%s:%d" % (local_ip(), PORT)
    dom = _read_saved_domain()                      # cloudflare_domain الآن
    if not dom:
        try:
            from provisioning import get_public_domain
            dom = get_public_domain()               # نطاق النفق
        except Exception:
            dom = ""
    dom = (dom or "").replace("https://", "").replace("http://", "").strip("/")
    if dom:
        return "https://" + dom
    return "http://%s:%d" % (local_ip(), PORT)
