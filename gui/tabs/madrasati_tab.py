# -*- coding: utf-8 -*-
"""
gui/tabs/madrasati_tab.py — تبويب الترحيل الآلي للغياب إلى منصة مدرستي.
"""
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from constants import now_riyadh_date


class MadrasatiTabMixin:
    """Mixin: MadrasatiTabMixin"""

    def _build_madrasati_sync_tab(self):
        frame = self.madrasati_sync_frame
        frame.config(bg="#f8fafc")

        hdr = tk.Frame(frame, bg="#0f766e", height=50)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Label(
            hdr,
            text="🎓 الترحيل الآلي إلى منصة مدرستي (إصدار محلي تجريبي)",
            bg="#0f766e",
            fg="white",
            font=("Tahoma", 13, "bold"),
        ).pack(side="right", padx=16, pady=12)

        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True, padx=14, pady=12)

        # ── 1. بطاقة التحكم والترحيل بضغطة زر ─────────────────────────
        ctrl_lf = ttk.LabelFrame(body, text=" 🚀 ترحيل غياب الحصة إلى مدرستي ", padding=10)
        ctrl_lf.pack(fill="x", pady=(0, 10))

        row1 = ttk.Frame(ctrl_lf)
        row1.pack(fill="x", pady=4)

        ttk.Label(row1, text="التاريخ:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 4))
        self._mad_date_var = tk.StringVar(value=now_riyadh_date())
        ttk.Entry(row1, textvariable=self._mad_date_var, width=13).pack(side="right", padx=(0, 12))

        ttk.Label(row1, text="الحصة:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 4))
        self._mad_period_var = tk.IntVar(value=1)
        period_cb = ttk.Combobox(
            row1,
            textvariable=self._mad_period_var,
            values=[1, 2, 3, 4, 5, 6, 7],
            width=5,
            state="readonly",
        )
        period_cb.pack(side="right", padx=(0, 14))

        # خيار نوع العذر (الافتراضي: بعذر)
        ttk.Label(row1, text="حالة الغياب:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 6))
        self._mad_excuse_var = tk.StringVar(value="excused")
        ttk.Radiobutton(
            row1, text="بعذر (الافتراضي)", variable=self._mad_excuse_var, value="excused"
        ).pack(side="right", padx=4)
        ttk.Radiobutton(
            row1, text="بدون عذر", variable=self._mad_excuse_var, value="unexcused"
        ).pack(side="right", padx=4)
        ttk.Radiobutton(
            row1, text="حسب سجل الأعذار", variable=self._mad_excuse_var, value="auto"
        ).pack(side="right", padx=4)

        row2 = ttk.Frame(ctrl_lf)
        row2.pack(fill="x", pady=(6, 2))

        self._mad_status_lbl = ttk.Label(
            row2,
            text="الأصل: الجميع حاضر، والترحيل للغائبين فقط (من الغياب الصباحي/البصمة، أو إدخال المعلم كبديل).",
            font=("Tahoma", 9),
            foreground="#475569",
        )
        self._mad_status_lbl.pack(side="right")

        btn_row = ttk.Frame(ctrl_lf)
        btn_row.pack(fill="x", pady=(6, 0))

        self._mad_last_failed = []
        self._mad_job_id = None

        def _preview():
            def _do():
                try:
                    import madrasati_service as ms
                    plan = ms.build_period_sync_plan(
                        period=int(self._mad_period_var.get()),
                        date_str=self._mad_date_var.get().strip() or None,
                        excuse_mode=self._mad_excuse_var.get(),
                    )
                    self.root.after(0, lambda: _render_plan(plan))
                except Exception as e:
                    self.root.after(0, lambda: messagebox.showerror("خطأ", str(e), parent=self.root))
            threading.Thread(target=_do, daemon=True).start()

        def _render_plan(plan):
            for iid in self._mad_tree.get_children():
                self._mad_tree.delete(iid)
            items = plan.get("items") or []
            for it in items:
                acc_txt = "✅ مربوط (جلسة جاهزة)" if it["session_valid"] else (
                    "🔑 مربوط (بانتظار الدخول)" if it["has_account"] else "⛔ غير مربوط"
                )
                srcs = {a.get("source", "") for a in it.get("absentees", [])}
                src_txt = "بصمة/صباحي" if ("biometric" in srcs or "morning" in srcs) else (
                    "إدخال المعلم" if "teacher_period" in srcs else "لا يوجد غياب"
                )
                self._mad_tree.insert(
                    "",
                    "end",
                    values=(
                        it["teacher_name"],
                        it["class_name"],
                        it["absent_count"],
                        src_txt,
                        acc_txt,
                        "جاهز للمعاينة",
                    ),
                )
            self._mad_status_lbl.config(
                text=f"الحصة {plan.get('period_name')} ({plan.get('date')}): {len(items)} حصة مجدولة.",
                foreground="#0f766e",
            )

        def _poll_job(job_id):
            import madrasati_service as ms
            st = ms.get_job_status(job_id)
            if not st:
                return
            res_map = {(r["teacher_name"], r["class_name"]): r for r in st.get("results", [])}
            failed_teachers = []
            for iid in self._mad_tree.get_children():
                vals = list(self._mad_tree.item(iid, "values"))
                r = res_map.get((vals[0], vals[1]))
                if r:
                    st_code = r.get("status", "")
                    icon = "✅" if st_code == "success" else ("⛔" if st_code == "no_account" else "❌")
                    vals[5] = f"{icon} {r.get('detail', st_code)}"
                    self._mad_tree.item(iid, values=vals)
                    if st_code not in ("success", "no_account"):
                        failed_teachers.append(vals[0])
            self._mad_last_failed = list(dict.fromkeys(failed_teachers))
            self._mad_status_lbl.config(
                text=f"التقدم: {st.get('done', 0)} / {st.get('total', 0)} — "
                     + ("جارٍ التنفيذ..." if st.get("running") else "اكتمل الترحيل."),
                foreground="#0369a1" if st.get("running") else "#166534",
            )
            if st.get("running"):
                self.root.after(1500, lambda: _poll_job(job_id))

        def _run_sync(only_teachers=None):
            _preview()
            def _launch():
                import madrasati_service as ms
                jid = ms.start_period_sync_job(
                    period=int(self._mad_period_var.get()),
                    date_str=self._mad_date_var.get().strip() or None,
                    excuse_mode=self._mad_excuse_var.get(),
                    only_teachers=only_teachers,
                )
                self._mad_job_id = jid
                self.root.after(800, lambda: _poll_job(jid))
            threading.Thread(target=_launch, daemon=True).start()

        def _retry_failed():
            if not self._mad_last_failed:
                messagebox.showinfo("تنبيه", "لا توجد عمليات فاشلة لإعادة محاولتها.", parent=self.root)
                return
            _run_sync(only_teachers=self._mad_last_failed)

        tk.Button(
            btn_row,
            text="🔍 معاينة الحصة",
            bg="#0284c7",
            fg="white",
            font=("Tahoma", 9, "bold"),
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
            command=_preview,
        ).pack(side="right", padx=(0, 6))

        tk.Button(
            btn_row,
            text="🚀 ترحيل غياب الحصة إلى مدرستي",
            bg="#0f766e",
            fg="white",
            font=("Tahoma", 9, "bold"),
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
            command=lambda: _run_sync(None),
        ).pack(side="right", padx=(0, 6))

        tk.Button(
            btn_row,
            text="🔁 إعادة المحاولة للفاشلين",
            bg="#d97706",
            fg="white",
            font=("Tahoma", 9, "bold"),
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
            command=_retry_failed,
        ).pack(side="right")

        # ── 2. جدول متابعة الترحيل ────────────────────────────────────
        tbl_lf = ttk.LabelFrame(body, text=" 📊 حالة المعلمين ونتيجة الترحيل ", padding=8)
        tbl_lf.pack(fill="both", expand=True, pady=(0, 10))

        cols = ("teacher", "class_name", "absent", "source", "account", "result")
        self._mad_tree = ttk.Treeview(tbl_lf, columns=cols, show="headings", height=8)
        headers = [
            ("teacher", "المعلم", 170),
            ("class_name", "الفصل", 120),
            ("absent", "الغائبون", 70),
            ("source", "مصدر الغياب", 110),
            ("account", "حساب مدرستي", 150),
            ("result", "النتيجة", 240),
        ]
        for cid, title, w in headers:
            self._mad_tree.heading(cid, text=title)
            self._mad_tree.column(cid, width=w, anchor="center")
        self._mad_tree.pack(fill="both", expand=True)

        # ── 3. ربط حسابات المعلمين لمرة واحدة ──────────────────────────
        acc_lf = ttk.LabelFrame(body, text=" 🔐 ربط حساب معلم في مدرستي (مرة واحدة) ", padding=10)
        acc_lf.pack(fill="x")

        ar1 = ttk.Frame(acc_lf)
        ar1.pack(fill="x", pady=4)

        ttk.Label(ar1, text="المعلم:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 4))
        self._mad_tch_var = tk.StringVar()
        self._mad_tch_cb = ttk.Combobox(ar1, textvariable=self._mad_tch_var, width=24)
        self._mad_tch_cb.pack(side="right", padx=(0, 10))

        ttk.Label(ar1, text="إيميل مدرستي:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 4))
        self._mad_email_var = tk.StringVar()
        ttk.Entry(ar1, textvariable=self._mad_email_var, width=26).pack(side="right", padx=(0, 10))

        ttk.Label(ar1, text="كلمة المرور:", font=("Tahoma", 9, "bold")).pack(side="right", padx=(0, 4))
        self._mad_pw_var = tk.StringVar()
        ttk.Entry(ar1, textvariable=self._mad_pw_var, width=18, show="*").pack(side="right", padx=(0, 6))

        def _load_teachers_list():
            try:
                from database import load_teachers
                rows = (load_teachers() or {}).get("teachers", []) or []
                names = sorted({(t.get("اسم المعلم") or t.get("full_name") or "").strip() for t in rows if t})
                self._mad_tch_cb["values"] = [n for n in names if n]
            except Exception:
                pass

        def _save_acc():
            t_name = self._mad_tch_var.get().strip()
            email = self._mad_email_var.get().strip()
            pw = self._mad_pw_var.get()
            import madrasati_service as ms
            ok, msg = ms.save_teacher_account(teacher_name=t_name, email=email, password=pw)
            if ok:
                self._mad_pw_var.set("")
                messagebox.showinfo("تم", msg, parent=self.root)
            else:
                messagebox.showerror("خطأ", msg, parent=self.root)

        def _verify_interactive():
            t_name = self._mad_tch_var.get().strip()
            if not t_name:
                messagebox.showwarning("تنبيه", "اختر اسم المعلم أولاً.", parent=self.root)
                return
            self._mad_status_lbl.config(
                text=f"⏳ جارٍ فتح نافذة تحقق لمرة واحدة للمعلم {t_name}...",
                foreground="#0369a1",
            )
            def _do():
                import madrasati_service as ms
                ok, msg = ms.verify_teacher_login(t_name, interactive=True)
                self.root.after(0, lambda: (
                    self._mad_status_lbl.config(
                        text=("✅ " if ok else "❌ ") + msg,
                        foreground="#166534" if ok else "#b91c1c",
                    ),
                    messagebox.showinfo("نتيجة التحقق", msg, parent=self.root) if ok
                    else messagebox.showerror("تعذّر التحقق", msg, parent=self.root),
                ))
            threading.Thread(target=_do, daemon=True).start()

        ar2 = ttk.Frame(acc_lf)
        ar2.pack(fill="x", pady=(6, 0))
        tk.Button(
            ar2, text="💾 حفظ البيانات (مشفّرة)", bg="#1d4ed8", fg="white",
            font=("Tahoma", 9, "bold"), relief="flat", padx=12, pady=4,
            cursor="hand2", command=_save_acc,
        ).pack(side="right", padx=(0, 6))
        tk.Button(
            ar2, text="🔓 اختبار الدخول وحفظ الجلسة (تفاعلي)", bg="#475569", fg="white",
            font=("Tahoma", 9, "bold"), relief="flat", padx=12, pady=4,
            cursor="hand2", command=_verify_interactive,
        ).pack(side="right")

        frame.after(400, _load_teachers_list)
