"""
หน้าจอ PO Match — ใบวางบิลซัพพลายเออร์ → จับคู่ PO → สร้าง EXP + แนบเอกสารเข้า FlowAccount

ลำดับใช้งาน
1) เลือกใบวางบิล (หน้าสีของซัพพลายเออร์) และใบกำกับแผ่นใน (ถ้ามี)
2) กด 'จับคู่ PO'  แล้วตรวจ/เลือก PO และจำนวนที่ส่งรอบนี้
3) ตรวจวันที่รับวางบิล + เครดิต แล้วกด 'สร้าง EXP + แนบเอกสาร' (ยืนยันก่อนทุกครั้ง)
"""
import re
from datetime import date

from PyQt6.QtCore import Qt, QThread, pyqtSignal, QDate, QLocale, QTimer
from PyQt6.QtGui import QPixmap, QBrush, QColor
from PyQt6.QtWidgets import (
    QWidget, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView, QFileDialog, QMessageBox, QComboBox, QLineEdit, QDateEdit,
    QSpinBox, QDoubleSpinBox, QDialogButtonBox, QScrollArea, QProgressDialog, QApplication)

import activity_log
import flowaccount as fa
import po_match as pm
import po_accounts as pa
from config import load_config

MAX_DOCS = 3000      # จำนวน PO / EXP ล่าสุดต่อบริษัทที่ดึงมาเทียบ

STATUS_TEXT = {
    pm.READY: ("✅ พร้อมสร้าง", "#dcfce7"),
    pm.CONFIRM: ("🟡 ตรวจก่อน", "#fef9c3"),
    pm.ITEMS: ("🟠 เลือกรายการ", "#ffedd5"),
    pm.PICK: ("🔴 เลือก PO", "#fee2e2"),
    pm.EXISTS: ("🔵 มี EXP แล้ว", "#dbeafe"),
    pm.OVER: ("⛔ เกินยอดคงเหลือ", "#fecaca"),
    pm.BLOCK: ("⛔ สร้างเอง", "#fecaca"),
    "created": ("✔ สร้างแล้ว", "#bbf7d0"),
    "attached": ("✔ แนบแล้ว", "#bbf7d0"),
    "failed": ("❌ ไม่สำเร็จ", "#fecaca"),
}


def money(v) -> str:
    return f"{pm.num(v):,.2f}"


def th_date(iso: str) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
        return d.strftime("%d/%m/%Y")
    except ValueError:
        return "-"


def companies() -> list:
    cfg = load_config()
    comps = [c for c in (cfg.get("companies") or []) if c.get("client_id")]
    if comps:
        return comps
    return [{"client_id": cfg.get("flowaccount_api_key"), "client_secret": cfg.get("flowaccount_secret_key"),
             "label": cfg.get("company_name", ""), "support_code": ""}]


def tag(docs: list, c: dict) -> list:
    for d in docs:
        d["_co_id"] = c.get("client_id")
        d["_co_name"] = c.get("label", "")
    return docs


def creds(co_id: str) -> dict:
    for c in companies():
        if c.get("client_id") == co_id:
            return c
    raise fa.FlowAccountError("ไม่พบคีย์ของบริษัทนี้ในตั้งค่า")


def button(text: str, color: str, slot) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(
        f"QPushButton{{padding:6px 14px;border:none;border-radius:5px;background:{color};"
        "color:white;font-size:12px;font-weight:600;}QPushButton:disabled{background:#cbd5e1;}")
    b.clicked.connect(lambda *_: slot())
    return b


def image_panel(image, width: int = 380) -> QScrollArea:
    buf = pm.page_jpeg(image, 2000)
    pix = QPixmap()
    pix.loadFromData(buf)
    lbl = QLabel()
    lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
    if not pix.isNull():
        lbl.setPixmap(pix.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation))
    area = QScrollArea()
    area.setWidget(lbl)
    area.setWidgetResizable(True)
    return area


# ═════════════ งานเบื้องหลัง ═════════════

class BusyDialog(QProgressDialog):
    """หน้าต่างรอ ที่ปิดเองไม่ได้ (กันกด Esc ระหว่างกำลังสร้างเอกสาร)"""

    def reject(self):
        pass

    def closeEvent(self, ev):
        ev.ignore()


class OcrWorker(QThread):
    done = pyqtSignal(list, list)      # [(page, parsed)], notes
    progress = pyqtSignal(str)

    def __init__(self, paths, kind, parent=None):
        super().__init__(parent)
        self.paths, self.kind = paths, kind

    def run(self):
        out, notes = [], []
        for path in self.paths:
            try:
                pages = pm.load_pages([path])
                for page in pages:
                    self.progress.emit(f"กำลังอ่าน {page['name']} ...")
                    lines = pm.ocr_lines(page["image"])
                    parsed = (pm.parse_billing(lines, page["image"].size) if self.kind == "billing"
                              else pm.parse_invoice(lines))
                    out.append((page, parsed))
            except Exception as exc:            # noqa: BLE001
                notes.append(f"อ่านไม่ได้: {path}\n{exc}")
        self.done.emit(out, notes)


class DataWorker(QThread):
    done = pyqtSignal(list, list, list)     # pos, expenses, errors
    progress = pyqtSignal(str)

    def run(self):
        pos, exps, errors = [], [], []
        self.categories, self.guessers = {}, {}
        pa.refresh()                                   # ความจำหมวดบัญชีจาก cloud (เงียบถ้าออฟไลน์)
        for c in companies():
            try:
                self.progress.emit(f"ดึงใบสั่งซื้อ {c.get('label', '')} ...")
                p = fa.get_all_purchase_orders(c["client_id"], c["client_secret"], max_records=MAX_DOCS)
                self.progress.emit(f"ดึงค่าใช้จ่าย {c.get('label', '')} ...")
                e = fa.get_all_expenses(c["client_id"], c["client_secret"], max_records=MAX_DOCS)
                pos += tag(p, c)
                exps += tag(e, c)
                try:
                    self.categories[c["client_id"]] = fa.get_expense_categories(c["client_id"], c["client_secret"])
                except Exception:               # noqa: BLE001
                    self.categories[c["client_id"]] = []
                self.guessers[c["client_id"]] = pa.Guesser(e)
            except Exception as exc:            # noqa: BLE001
                errors.append(f"{c.get('label', '')}: {exc}")
        self.done.emit(pos, exps, errors)


class CreateWorker(QThread):
    """สร้าง EXP ทีละแถว + แนบเอกสาร — เช็คซ้ำกับข้อมูลล่าสุดก่อนสร้างทุกครั้ง"""
    progress = pyqtSignal(str)
    row_done = pyqtSignal(object, str, str, object)     # row, สถานะ, ข้อความ, EXP ที่สร้าง

    def __init__(self, jobs, expenses, doc_date, credit_days, billing_no, parent=None, made=None, catalogs=None):
        super().__init__(parent)
        self.jobs = jobs                  # [(row, action, files)]  action: create | attach
        self.expenses = list(expenses)
        self.doc_date, self.credit_days, self.billing_no = doc_date, credit_days, billing_no
        self._made = made if made is not None else set()     # EXP ที่โปรแกรมสร้างเองในรอบใช้งานนี้
        self._categories = {}
        self.catalogs = catalogs or {}

    def run(self):
        for i, (row, action, files) in enumerate(self.jobs, 1):
            self.progress.emit(f"{i}/{len(self.jobs)}  {row.get('inv_no') or money(row['amount'])}")
            try:
                if action == "create":
                    self._create(row, files)
                else:
                    exp = row["existing"]
                    c = creds(exp.get("_co_id") or row["po"].get("_co_id"))
                    failed = self._attach(c, row, exp, files)
                    self.row_done.emit(row, "failed" if failed else "attached",
                                       failed or f"แนบเข้า {pm.serial(exp)} แล้ว", None)
            except Exception as exc:                    # noqa: BLE001
                self.row_done.emit(row, "failed", str(exc)[:300], None)

    def _create(self, row, files):
        po = row["po"]
        c = creds(po.get("_co_id"))
        cid, sec = c["client_id"], c["client_secret"]
        # ข้อมูลล่าสุด: PO ฉบับเต็ม + EXP ล่าสุด (อาจมีคนสร้างไปแล้วระหว่างนี้)
        detail = fa.get_purchase_order_detail(cid, sec, pm.doc_id(po))
        if pm.is_void(detail):
            raise ValueError("PO ถูกยกเลิกแล้ว")
        if [(pm.num(i.get("quantity")), pm.num(i.get("total"))) for i in detail.get("items") or []] != \
                [(pm.num(i.get("quantity")), pm.num(i.get("total"))) for i in po.get("items") or []]:
            raise ValueError("รายการใน PO ถูกแก้หลังจากจับคู่ — กด 'จับคู่ PO' ใหม่")
        detail["_co_id"], detail["_co_name"] = po.get("_co_id"), po.get("_co_name")
        latest = tag(fa.get_expenses(cid, sec, page=1, limit=200), c)
        by_id = {str(pm.doc_id(e)): e for e in self.expenses if e.get("_co_id") == cid}
        by_id.update({str(pm.doc_id(e)): e for e in latest})
        company_exps = sorted(by_id.values(), key=lambda e: str(e.get("publishedOn") or ""), reverse=True)
        known_serials = {pm.serial(e) for e in company_exps}
        unseen = [r.get("documentSerial") for r in detail.get("referencedToMe") or []
                  if str(r.get("documentType")) == "13" and r.get("documentSerial") not in known_serials]
        if unseen:
            raise ValueError(f"PO นี้มี {', '.join(unseen)} ผูกอยู่ แต่ไม่อยู่ในข้อมูลที่ดึงมา — ตรวจใน FlowAccount ก่อน")
        linked = pm.expenses_of_po(detail, company_exps)
        new_dup = [e for e in linked
                   if abs(pm.num(e.get("grandTotal")) - row["amount"]) <= 0.05
                   and str(pm.doc_id(e)) not in row.get("known_exp", set())
                   and str(pm.doc_id(e)) not in self._made]
        if new_dup:
            raise ValueError(f"มีคนสร้าง {pm.serial(new_dup[0])} ยอดนี้ไปแล้ว — ไม่สร้างซ้ำ")
        used = sum(pm.num(e.get("grandTotal")) for e in linked)
        if used + row["amount"] > pm.num(detail.get("grandTotal")) + pm.AMOUNT_TOL:
            raise ValueError(f"เกินยอดคงเหลือของ PO (ออก EXP แล้ว {used:,.2f})")
        if cid not in self._categories:
            self._categories[cid] = fa.get_expense_categories(cid, sec)
        code = row.get("acct_code")
        if not code:
            raise ValueError("ยังไม่ได้เลือกหมวดบัญชี")
        cat = self.catalogs.get(cid) or pa.account_catalog(self._categories[cid], company_exps)
        body = pm.build_expense(dict(row, po=detail), company_exps, self.doc_date, self.credit_days,
                                self.billing_no, self._categories[cid], account_code=code, catalog=cat)
        try:
            made = fa.create_expense(cid, sec, body)
        except fa.FlowAccountError as exc:
            if "CategoryId" in str(exc):
                raise ValueError("FlowAccount ไม่รับหมวดบัญชีนี้ผ่านระบบ (เป็นบัญชีที่ไม่มีหมวดแบบธุรกิจ) — "
                                 "ลองเลือกหมวดที่มีชื่อแบบธุรกิจ (กดสลับรายการหมวด) หรือสร้าง EXP ในเว็บ")
            raise
        except Exception as exc:
            raise ValueError(f"ไม่ได้รับคำตอบจาก FlowAccount — ตรวจในระบบก่อนลองใหม่ ({exc})")
        exp = dict(body)
        exp.update(made)
        exp.update({"_co_id": cid, "_co_name": c.get("label", ""),
                    "referencedByMe": made.get("referencedByMe") or []})
        self._made.add(str(pm.doc_id(exp)))
        self.expenses.append(exp)
        activity_log.log("PO Match สร้าง EXP",
                         f"{pm.serial(exp)} จาก {pm.serial(detail)} ยอด {row['amount']:,.2f}", c.get("label", ""))
        failed = self._attach(c, row, exp, files)
        self.row_done.emit(row, "created",
                           f"สร้าง {pm.serial(exp)} แล้ว" + (f" แต่{failed}" if failed else " + แนบเอกสารแล้ว"), exp)

    def _attach(self, c, row, exp, files) -> str:
        """แนบไฟล์ที่ยังไม่เคยแนบ — คืนข้อความถ้ามีไฟล์ไม่สำเร็จ"""
        done = row.setdefault("attached", set())
        errors = []
        for fname, data in files:
            key = (str(pm.doc_id(exp)), fname)
            if key in done:
                continue
            try:
                full = f"{pm.serial(exp)}_{fname}"
                mime = "image/jpeg" if full.lower().endswith(".jpg") else "application/pdf"
                fa.upload_attachment(c["client_id"], c["client_secret"], "expense", pm.doc_id(exp),
                                     data, full, mime)
                done.add(key)
            except Exception as exc:            # noqa: BLE001
                errors.append(f"{fname}: {str(exc)[:80]}")
        return ("แนบไฟล์ไม่สำเร็จ — " + "; ".join(errors)) if errors else ""


# ═════════════ หน้าต่างเลือก PO / จำนวน ═════════════

class PickPoDialog(QDialog):
    COLS = ["เลขที่ PO", "วันที่", "ยอด PO", "ออก EXP แล้ว", "คงเหลือ", "บริษัท", "โปรเจกต์ / รายการ"]

    def __init__(self, row, pos, expenses, image=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"เลือก PO — {row.get('inv_no') or ''} ยอด {money(row['amount'])}")
        self.resize(1250 if image is not None else 900, 600)
        self.picked = None
        outer = QHBoxLayout(self)
        if image is not None:
            panel = image_panel(image)
            panel.setFixedWidth(405)
            outer.addWidget(panel)
        lay = QVBoxLayout()
        outer.addLayout(lay, 1)
        inv = row.get("invoice") or {}
        info = QLabel(f"<b>บิล {row.get('inv_no') or '-'}</b> วันที่ {th_date(row.get('date'))} • "
                      f"<b>{money(row['amount'])} บาท</b>"
                      + (f" • เลข PO ที่อ่านจากใบกำกับ: <b>{inv.get('po_raw')}</b>" if inv.get("po_raw") else ""))
        lay.addWidget(info)
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 ค้นหา เลข PO / โปรเจกต์ / สินค้า / ผู้ขาย / ยอด")
        self.search.textChanged.connect(self._fill)
        lay.addWidget(self.search)

        amt = row["amount"]
        self._rows = []
        for p in pos:
            if pm.is_void(p):
                continue
            used = sum(pm.num(e.get("grandTotal")) for e in pm.expenses_of_po(p, expenses)) \
                if (p.get("contactName") == row.get("_vendor")) else None
            self._rows.append((p, used))
        raw = inv.get("po_raw") or ""

        def key(item):
            p, used = item
            total = pm.num(p.get("grandTotal"))
            near = pm._distance(raw, pm.serial(p)) if raw else 99
            remain = total - (used or 0)
            return (p.get("contactName") != row.get("_vendor"), near > 2, abs(total - amt) > pm.AMOUNT_TOL,
                    remain < amt - pm.AMOUNT_TOL, [-ord(ch) for ch in str(p.get("publishedOn") or "")[:10]])
        self._rows.sort(key=key)
        self._expenses = expenses

        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels(self.COLS)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.tbl.cellDoubleClicked.connect(lambda *_: self._ok())
        lay.addWidget(self.tbl, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("✅ ใช้ PO ที่เลือก")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("ยกเลิก")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill()

    def _fill(self, *_):
        q = self.search.text().strip().lower()
        shown = []
        for p, used in self._rows:
            desc = " ".join(str(i.get("name") or i.get("description") or "") for i in p.get("items") or [])
            blob = f"{pm.serial(p)} {p.get('projectName')} {desc} {p.get('contactName')} {pm.num(p.get('grandTotal')):.2f}"
            if q and q not in blob.lower():
                continue
            shown.append((p, used, desc))
            if len(shown) >= 200:
                break
        self._shown = shown
        self.tbl.setRowCount(0)
        for p, used, desc in shown:
            if used is None:
                used = sum(pm.num(e.get("grandTotal")) for e in pm.expenses_of_po(p, self._expenses))
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            total = pm.num(p.get("grandTotal"))
            vals = [pm.serial(p), th_date(p.get("publishedOn")), money(total), money(used), money(total - used),
                    p.get("_co_name", ""), f"{p.get('projectName') or ''} • {desc}".replace("\n", " ")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setToolTip(f"{p.get('contactName')}\n{v}")
                self.tbl.setItem(r, c, it)

    def _ok(self):
        i = self.tbl.currentRow()
        if 0 <= i < len(self._shown) and self.tbl.selectedItems():
            self.picked = self._shown[i][0]
            self.accept()


class ItemsDialog(QDialog):
    """เลือกจำนวนที่ส่งรอบนี้ของแต่ละบรรทัดใน PO ให้ยอดตรงกับบิล"""

    def __init__(self, row, image=None, parent=None):
        super().__init__(parent)
        self.po, self.amount = row["po"], row["amount"]
        self.setWindowTitle(f"จำนวนที่ส่งรอบนี้ — {pm.serial(self.po)}")
        self.resize(1200 if image is not None else 820, 560)
        outer = QHBoxLayout(self)
        if image is not None:
            panel = image_panel(image)
            panel.setFixedWidth(405)
            outer.addWidget(panel)
        lay = QVBoxLayout()
        outer.addLayout(lay, 1)
        lay.addWidget(QLabel(f"ใส่จำนวนที่ส่งตามใบกำกับ ให้ยอดรวมตรงกับ <b>{money(self.amount)} บาท</b> "
                             f"(บิล {row.get('inv_no') or '-'})"))
        items = self.po.get("items") or []
        self.tbl = QTableWidget(len(items), 5)
        self.tbl.setHorizontalHeaderLabels(["สินค้า", "สั่ง", "ราคา/หน่วย", "ยอดเต็ม", "ส่งรอบนี้"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.setColumnWidth(4, 120)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        start = row.get("qtys") or [0] * len(items)
        self.spins = []
        for r, it in enumerate(items):
            text = (it.get("description") or it.get("name") or "").split("\n")
            vals = [" ".join(text[:2])[:90], f"{pm.num(it.get('quantity')):,.2f}",
                    money(it.get("pricePerUnit")), money(it.get("total"))]
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                cell.setToolTip(it.get("description") or v)
                self.tbl.setItem(r, c, cell)
            sp = QDoubleSpinBox()
            sp.setLocale(QLocale(QLocale.Language.English))
            sp.setDecimals(2)
            sp.setMaximum(pm.num(it.get("quantity")))
            sp.setValue(start[r])
            sp.valueChanged.connect(self._update)
            self.tbl.setCellWidget(r, 4, sp)
            self.spins.append(sp)
        lay.addWidget(self.tbl, 1)
        bar = QHBoxLayout()
        bar.addWidget(button("รับครบทุกบรรทัด", "#475569",
                             lambda: [s.setValue(s.maximum()) for s in self.spins]))
        bar.addWidget(button("ล้าง", "#475569", lambda: [s.setValue(0) for s in self.spins]))
        self.lbl = QLabel("")
        bar.addWidget(self.lbl, 1)
        lay.addLayout(bar)
        self.bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setText("✅ ใช้จำนวนนี้")
        self.bb.button(QDialogButtonBox.StandardButton.Cancel).setText("ยกเลิก")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self._update()

    def qtys(self) -> list:
        return [s.value() for s in self.spins]

    def _update(self, *_):
        total = pm.totals(self.po, self.qtys())["grandTotal"]
        diff = total - self.amount
        ok = abs(diff) <= pm.AMOUNT_TOL and total > 0
        self.lbl.setText(f"ยอดรวม (รวมภาษี) <b>{money(total)}</b> • ต่างจากบิล {diff:+,.2f}")
        self.lbl.setStyleSheet(f"color:{'#15803d' if ok else '#b91c1c'};font-size:13px;")
        self.bb.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)


# ═════════════ แท็บหลัก ═════════════

class PoMatchTab(QWidget):
    status_message = pyqtSignal(str)

    COLS = ["✓", "เลขที่บิล", "วันที่บิล", "ยอดวางบิล", "PO ที่จับคู่", "ยอด PO", "ออก EXP แล้ว",
            "หมวดบัญชี", "สถานะ", "หมายเหตุ", "PO", "รายการ", "ใบกำกับ"]

    def __init__(self):
        super().__init__()
        self.billing_pages = []      # [{name, image}]
        self.rows = []
        self.invoices = []           # [parsed + page]
        self.pos, self.expenses = [], []
        self._billing_total = 0.0
        self._filling = False
        self._made = set()
        self.categories, self.catalogs, self.guessers = {}, {}, {}
        self.acct_view = pa.get_view()
        self._build()

    # ── หน้าจอ ──
    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        bar = QHBoxLayout()
        self.btn_billing = button("📄 1. เลือกใบวางบิล", "#16a34a", self.pick_billing)
        self.btn_invoice = button("🧾 2. ใบกำกับแผ่นใน (ถ้ามี)", "#0d9488", self.pick_invoices)
        self.btn_match = button("🔗 3. จับคู่ PO", "#2563eb", self.run_match)
        self.btn_create = button("➕ 4. สร้าง EXP + แนบเอกสาร", "#7c3aed", self.create_selected)
        self.btn_view_bill = button("🖼 ดูใบวางบิล", "#475569", self.view_billing)
        self.btn_clear = button("ล้าง", "#94a3b8", self.clear)
        for b in (self.btn_billing, self.btn_invoice, self.btn_match, self.btn_create,
                  self.btn_view_bill, self.btn_clear):
            bar.addWidget(b)
        bar.addStretch()
        lay.addLayout(bar)

        head = QHBoxLayout()
        head.addWidget(QLabel("ผู้ขาย:"))
        self.cb_vendor = QComboBox()
        self.cb_vendor.setMinimumWidth(300)
        self.cb_vendor.activated.connect(lambda *_: self._rematch(reset_picks=True))
        head.addWidget(self.cb_vendor)
        head.addWidget(QLabel("บริษัทเรา:"))
        self.cb_company = QComboBox()
        self.cb_company.addItem("ทุกบริษัท", "")
        self.cb_company.activated.connect(lambda *_: self._company_changed())
        head.addWidget(self.cb_company)
        head.addWidget(QLabel("เลขใบวางบิล:"))
        self.ed_billno = QLineEdit()
        self.ed_billno.setFixedWidth(130)
        head.addWidget(self.ed_billno)
        head.addStretch()
        lay.addLayout(head)

        head2 = QHBoxLayout()
        head2.addWidget(QLabel("วันที่รับวางบิล (ใช้เป็นวันที่ EXP):"))
        self.de = QDateEdit(QDate.currentDate())
        self.de.setCalendarPopup(True)
        self.de.setDisplayFormat("dd/MM/yyyy")
        self.de.setLocale(QLocale(QLocale.Language.English))     # เลขอารบิก + ปี ค.ศ.
        self.de.dateChanged.connect(self._update_due)
        head2.addWidget(self.de)
        self.lbl_date_src = QLabel("")
        head2.addWidget(self.lbl_date_src)
        head2.addWidget(QLabel("เครดิต (วัน):"))
        self.sp_credit = QSpinBox()
        self.sp_credit.setRange(0, 365)
        self.sp_credit.setLocale(QLocale(QLocale.Language.English))
        self.sp_credit.setValue(30)
        self.sp_credit.valueChanged.connect(self._update_due)
        head2.addWidget(self.sp_credit)
        self.lbl_due = QLabel("")
        self.lbl_due.setStyleSheet("font-weight:700;")
        head2.addWidget(self.lbl_due)
        head2.addStretch()
        head2.addWidget(QLabel("รายการหมวด:"))
        self.btn_view = button("", "#0f766e", self._toggle_view)
        head2.addWidget(self.btn_view)
        self._update_view_button()
        lay.addLayout(head2)

        self.lbl_summary = QLabel("เลือกใบวางบิลของซัพพลายเออร์เพื่อเริ่ม (รูป หรือ PDF)")
        self.lbl_summary.setStyleSheet("color:#475569;font-size:12px;padding:3px 0;")
        self.lbl_summary.setWordWrap(True)
        lay.addWidget(self.lbl_summary)

        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels(self.COLS)
        self.tbl.verticalHeader().setVisible(False)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        for c, w in enumerate([34, 110, 85, 95, 120, 95, 95, 230, 130, 0, 80, 80, 80]):
            if w:
                self.tbl.setColumnWidth(c, w)
        self.tbl.setStyleSheet("QTableWidget{border:1px solid #e2e8f0;font-size:12px;}")
        self.tbl.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tbl, 1)
        self._update_due()
        self._update_buttons()

    def _update_due(self, *_):
        due = self.de.date().addDays(self.sp_credit.value())
        self.lbl_due.setText(f"ครบกำหนด {due.toString('dd/MM/yyyy')}")

    def _update_buttons(self):
        has = bool(self.rows)
        self.btn_invoice.setEnabled(has)
        self.btn_match.setEnabled(has)
        self.btn_view_bill.setEnabled(bool(self.billing_pages))
        self.btn_create.setEnabled(any(r.get("checked") for r in self.rows))

    def clear(self):
        self.billing_pages, self.rows, self.invoices = [], [], []
        self._billing_total = 0.0
        self.cb_vendor.clear()
        self.ed_billno.clear()
        self.lbl_date_src.setText("")
        self.de.setDate(QDate.currentDate())
        self.sp_credit.setValue(30)
        self.tbl.setRowCount(0)
        self.lbl_summary.setText("เลือกใบวางบิลของซัพพลายเออร์เพื่อเริ่ม (รูป หรือ PDF)")
        self._update_buttons()

    # ── เลือกไฟล์ / OCR ──
    def _choose(self, title):
        paths, _ = QFileDialog.getOpenFileNames(
            self, title, "", "รูป/PDF (*.pdf *.png *.jpg *.jpeg *.bmp *.webp);;ทุกไฟล์ (*)")
        return paths

    def _run_worker(self, worker, title):
        dlg = BusyDialog(title, None, 0, 0, self)
        dlg.setWindowTitle("กำลังทำงาน")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setCancelButton(None)
        worker.progress.connect(dlg.setLabelText)
        worker.finished.connect(dlg.accept)
        self._worker = worker
        worker.start()
        dlg.exec()
        worker.wait()
        QApplication.processEvents()      # ให้ผลจากงานเบื้องหลังมาถึงครบก่อนสรุป

    def pick_billing(self):
        paths = self._choose("เลือกใบวางบิลของซัพพลายเออร์ (หลายหน้าได้ — ใบเดียวกัน)")
        if not paths:
            return
        self.clear()
        w = OcrWorker(paths, "billing", self)
        w.done.connect(self._billing_read)
        self._run_worker(w, "กำลังอ่านใบวางบิล...")

    def _billing_read(self, results, notes):
        for page, b in results:
            self.billing_pages.append(page)
            for r in b["rows"]:
                self.rows.append(dict(r, checked=False, status=pm.PICK, note="ยังไม่ได้จับคู่", po=None))
            self._billing_total = max(self._billing_total, b["total"])
            if b["bill_no"] and not self.ed_billno.text():
                self.ed_billno.setText(b["bill_no"])
            if b["supplier"] and self.cb_vendor.count() == 0:
                self.cb_vendor.addItem(b["supplier"])
            if b["receive_date"] and not self.lbl_date_src.text():
                d = QDate.fromString(b["receive_date"], "yyyy-MM-dd")
                self.de.setDate(d)
                self.lbl_date_src.setText("🟡 อ่านจากลายมือบนใบ ตรวจอีกครั้ง")
        if self.rows and not self.lbl_date_src.text():
            self.lbl_date_src.setText("🔴 อ่านวันรับวางบิลไม่ได้ — เลือกวันเอง")
        self._render()
        if notes:
            QMessageBox.warning(self, "ตรวจไฟล์ที่เลือก", "\n".join(notes))
        if results and not self.rows:
            QMessageBox.information(self, "ไม่พบรายการ",
                "อ่านรายการในใบวางบิลไม่ได้ — ใช้รูปที่ตรง ชัด และเห็นตารางทั้งใบ")

    def pick_invoices(self):
        paths = self._choose("เลือกใบกำกับ/ใบส่งของแผ่นใน (เลือกได้หลายไฟล์)")
        if not paths:
            return
        w = OcrWorker(paths, "invoice", self)
        w.done.connect(self._invoices_read)
        self._run_worker(w, "กำลังอ่านใบกำกับ...")

    def _invoices_read(self, results, notes):
        for page, inv in results:
            self.invoices.append(dict(inv, page=page))
        left = pm.attach_invoices(self.rows, self.invoices)
        if left:
            notes.append("ใบกำกับที่จับเข้าแถวใบวางบิลไม่ได้ (เลขบิล/ยอดไม่ตรง):\n" + "\n".join(
                f"• {i['page']['name']}  ยอด {money(i['total'])}  {i['po_raw'] or ''}" for i in left))
        if self.pos:
            self._rematch()
        else:
            self._render()
        if notes:
            QMessageBox.warning(self, "ตรวจไฟล์ที่เลือก", "\n\n".join(notes))

    # ── จับคู่ ──
    def run_match(self):
        w = DataWorker(self)
        w.done.connect(lambda p, e, er, w=w: self._data_ready(p, e, er, getattr(w, "categories", {}),
                                                              getattr(w, "guessers", {})))
        self._run_worker(w, "กำลังดึงใบสั่งซื้อและค่าใช้จ่ายจาก FlowAccount...")

    def _data_ready(self, pos, exps, errors, categories=None, guessers=None):
        if errors:
            QMessageBox.warning(self, "ดึงข้อมูลไม่ครบ",
                "\n".join(errors) + "\n\nบริษัทที่ดึงไม่ได้จะไม่ถูกจับคู่ และไม่ควรสร้าง EXP จนกว่าจะดึงได้ครบ")
        if not pos:
            return
        self.pos, self.expenses = pos, exps
        self.categories = categories or {}
        self.guessers = guessers or {}
        self.catalogs = {}
        for c in companies():
            cid = c.get("client_id")
            mine = [e for e in exps if e.get("_co_id") == cid]
            self.catalogs[cid] = pa.account_catalog(self.categories.get(cid, []), mine)
        current = self.cb_company.currentData()
        self.cb_company.clear()
        self.cb_company.addItem("ทุกบริษัท", "")
        for c in companies():
            self.cb_company.addItem(c.get("label", ""), c.get("client_id"))
        i = self.cb_company.findData(current)
        self.cb_company.setCurrentIndex(max(i, 0))
        self._fill_vendors()
        self._rematch()

    def _company_pos(self) -> list:
        co = self.cb_company.currentData()
        return [p for p in self.pos if not co or p.get("_co_id") == co]

    def _fill_vendors(self):
        read = self.cb_vendor.currentText()
        ranked = pm.vendor_ranking(self._company_pos(), read)
        self.cb_vendor.clear()
        for _score, name in ranked:
            self.cb_vendor.addItem(name)
        if ranked and ranked[0][0] < 0.75:
            self.status_message.emit("ชื่อผู้ขายไม่ตรงชัดเจน — ตรวจช่อง 'ผู้ขาย'")

    def _company_changed(self):
        if not self.pos:
            return
        self._fill_vendors()
        self._rematch(reset_picks=True)

    def _rematch(self, reset_picks=False):
        if not self.pos:
            return
        if reset_picks:
            for r in self.rows:
                if not r.get("created"):
                    r.pop("forced_po", None)
                    r.pop("manual_qtys", None)
        vendor = self.cb_vendor.currentText()
        for r in self.rows:
            r["_vendor"] = vendor
        pm.match_all(self.rows, pm.vendor_pos(self._company_pos(), vendor), self.expenses)
        for r in self.rows:
            if not r.get("created"):
                r.pop("result", None)
                r.pop("result_note", None)
                self._set_account(r)
                # ติ๊กให้เฉพาะที่มั่นใจ (และมีหมวดบัญชีแล้ว)
                r["checked"] = r["status"] == pm.READY and bool(r.get("acct_code"))
        self._render()

    # ── หมวดบัญชี ──
    def _catalog_of(self, po) -> dict:
        return self.catalogs.get((po or {}).get("_co_id")) or {}

    def _set_account(self, r):
        """เสนอ/ใส่หมวดบัญชีของแถว — ที่ผู้ใช้เลือกเองแล้ว (PO เดิม) ไม่เปลี่ยน"""
        po = r.get("po")
        if not po or r.get("status") in (pm.EXISTS, pm.BLOCK, pm.OVER):
            r.pop("acct_code", None)
            r.pop("acct_hint", None)
            return
        key = pm.serial(po)
        if r.get("acct_src") == "manual" and r.get("acct_po") == key and r.get("acct_code"):
            return
        cat = self._catalog_of(po)
        s = pa.suggest(po, cat, [e for e in self.expenses if e.get("_co_id") == po.get("_co_id")],
                       self.guessers.get(po.get("_co_id")))
        r["acct_po"], r["acct_src"], r["acct_hint"] = key, s["source"], s["note"]
        r["acct_suggest"] = s["code"] if s["source"] == "guess" else ""
        r["acct_code"] = s["code"] if s["fill"] else ""

    def _acct_combo(self, r) -> QComboBox:
        cat = self._catalog_of(r.get("po"))
        cb = QComboBox()
        cb.setStyleSheet("QComboBox{font-size:11px;}")
        cur = r.get("acct_code") or ""
        cb.addItem("— เลือกหมวดบัญชี —", "")
        if r.get("acct_suggest") and r["acct_suggest"] in cat:
            cb.addItem("💡 แนะนำ: " + pa.label(cat[r["acct_suggest"]], self.acct_view), r["acct_suggest"])
        if cur == pa.SENTINEL_PO:
            cb.addItem("ตามรหัสบัญชีของแต่ละรายการใน PO", pa.SENTINEL_PO)
        for code, ent in cat.items():
            if self.acct_view == "biz" and not ent.get("biz") and code != cur:
                continue
            cb.addItem(pa.label(ent, self.acct_view), code)
        i = cb.findData(cur)
        cb.setCurrentIndex(i if i >= 0 else 0)
        if not cur:
            cb.setStyleSheet("QComboBox{font-size:11px;border:1px solid #dc2626;}")
        cb.setToolTip(r.get("acct_hint", ""))
        cb.setMaxVisibleItems(25)
        cb.activated.connect(lambda _i, x=r, c=cb: self._acct_chosen(x, c.currentData()))
        return cb

    def _acct_chosen(self, r, code):
        r["acct_code"] = code or ""
        r["acct_src"] = "manual" if code else r.get("acct_src")
        if code and r.get("status") == pm.READY:
            r["checked"] = True
        elif not code:
            r["checked"] = False
        QTimer.singleShot(0, self._render)

    def _toggle_view(self):
        self.acct_view = "biz" if self.acct_view == "acct" else "acct"
        pa.set_view(self.acct_view)
        self._update_view_button()
        self._render()

    def _update_view_button(self):
        self.btn_view.setText("ผังนักบัญชี (รหัส) ⇄ ธุรกิจ" if self.acct_view == "acct" else "ธุรกิจ ⇄ ผังนักบัญชี (รหัส)")
        self.btn_view.setToolTip("สลับรายการหมวดในช่อง 'หมวดบัญชี' ระหว่างชื่อแบบนักบัญชี (มีรหัส) กับชื่อแบบธุรกิจ")

    # ── ตาราง ──
    def _render(self):
        self._filling = True
        self.tbl.setRowCount(0)
        for i, r in enumerate(self.rows):
            self.tbl.insertRow(i)
            state = r.get("result") or r.get("status")
            label, color = STATUS_TEXT.get(state, ("", "#ffffff"))
            po = r.get("po")
            exists = r.get("existing")
            chk = QTableWidgetItem()
            can = self._can_tick(r)
            flags = Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.ItemIsUserCheckable if can else Qt.ItemFlag.NoItemFlags)
            chk.setFlags(flags)
            if can:
                chk.setCheckState(Qt.CheckState.Checked if r.get("checked") else Qt.CheckState.Unchecked)
            self.tbl.setItem(i, 0, chk)
            vals = [r.get("inv_no", ""), th_date(r.get("date")), money(r["amount"]),
                    pm.serial(po) if po else "-", money(po.get("grandTotal")) if po else "-",
                    money(r.get("used")) if po else "-", "", label, r.get("result_note") or r.get("note", "")]
            for c, v in enumerate(vals, start=1):
                it = QTableWidgetItem(v)
                editable = c in (1, 3) and not r.get("created")
                if not editable:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c in (3, 5, 6):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                it.setBackground(QBrush(QColor(color)))
                it.setForeground(QBrush(QColor("#0f172a")))
                tip = v
                if c == 4 and po:
                    tip = f"{po.get('contactName')}\n{po.get('projectName') or ''}\n{po.get('_co_name', '')}"
                if c == 6 and exists:
                    tip = f"{pm.serial(exists)} {money(exists.get('grandTotal'))}"
                if c == 7:
                    it.setBackground(QBrush(QColor("#ffffff")))
                it.setToolTip(tip)
                self.tbl.setItem(i, c, it)
            if self.pos and not r.get("created"):
                if po and "acct_code" in r:
                    self.tbl.setCellWidget(i, 7, self._acct_combo(r))
                self.tbl.setCellWidget(i, 10, self._cell_button("เลือก PO", lambda _=False, x=r: self.pick_po(x)))
                if po and not pm.unsupported_reason(po) and r.get("status") != pm.EXISTS:
                    self.tbl.setCellWidget(i, 11, self._cell_button("จำนวน", lambda _=False, x=r: self.pick_items(x)))
            if r.get("invoice"):
                self.tbl.setCellWidget(i, 12, self._cell_button("🖼 ดู", lambda _=False, x=r: self.view_invoice(x)))
        self._filling = False
        self._update_summary()
        self._update_buttons()

    def _cell_button(self, text, slot):
        b = QPushButton(text)
        b.setStyleSheet("QPushButton{padding:1px 6px;border:1px solid #2563eb;border-radius:4px;"
                        "background:white;color:#2563eb;font-size:11px;}")
        b.clicked.connect(slot)
        return b

    @staticmethod
    def _can_tick(r) -> bool:
        if r.get("result") in ("attached",):
            return False
        if r.get("created"):
            return bool(r.get("result") == "created" and r.get("attach_failed"))
        if r.get("status") == pm.EXISTS:
            return True
        return r.get("status") in (pm.READY, pm.CONFIRM) and bool(r.get("qtys")) and bool(r.get("acct_code"))

    def _update_summary(self):
        if not self.rows:
            return
        total = sum(r["amount"] for r in self.rows)
        text = f"{len(self.rows)} รายการ รวม {money(total)} บาท"
        if self._billing_total:
            if abs(total - self._billing_total) <= 0.01:
                text += " ✅ ตรงกับยอดรวมบนใบวางบิล"
            else:
                text += f" ⚠️ ยอดรวมบนใบ {money(self._billing_total)} — ต่าง {total - self._billing_total:+,.2f} ตรวจแถวที่อ่านได้"
        picked = [r for r in self.rows if r.get("checked")]
        if picked:
            text += f" • ติ๊ก {len(picked)} รายการ {money(sum(r['amount'] for r in picked))} บาท"
        self.lbl_summary.setText(text)

    def _item_changed(self, item):
        if self._filling:
            return
        i, c = item.row(), item.column()
        if not (0 <= i < len(self.rows)):
            return
        r = self.rows[i]
        if c == 0:
            r["checked"] = item.checkState() == Qt.CheckState.Checked
            self._update_summary()
            self._update_buttons()
            return
        if c == 1:
            r["inv_no"] = item.text().strip()
        elif c == 3:
            try:
                v = float(re.sub(r"[,\s]", "", item.text()))
                if v <= 0:
                    raise ValueError
                r["amount"] = round(v, 2)
                r.pop("manual_qtys", None)
            except ValueError:
                pass
        else:
            return
        if self.invoices:
            pm.attach_invoices(self.rows, self.invoices)
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, self._rematch if self.pos else self._render)

    def pick_po(self, row):
        image = (row.get("invoice") or {}).get("page", {}).get("image")
        dlg = PickPoDialog(row, self._company_pos(), self.expenses, image, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.picked is None:
            return
        po = dlg.picked
        if po.get("contactName") != self.cb_vendor.currentText():
            if QMessageBox.question(self, "ผู้ขายไม่ตรง",
                    f"PO นี้เป็นของ\n{po.get('contactName')}\n\nไม่ตรงกับผู้ขายบนใบวางบิล ยืนยันใช้?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                return
        row["forced_po"] = po
        row.pop("manual_qtys", None)
        self._rematch_keep_ticks(row)
        if row.get("status") == pm.ITEMS:
            self.pick_items(row)

    def pick_items(self, row):
        if not row.get("po"):
            return
        image = (row.get("invoice") or {}).get("page", {}).get("image")
        dlg = ItemsDialog(row, image, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        row["forced_po"] = row["po"]
        row["manual_qtys"] = (pm.serial(row["po"]), dlg.qtys())
        self._rematch_keep_ticks(row)

    def _rematch_keep_ticks(self, changed):
        ticks = {id(r): r.get("checked") for r in self.rows}
        self._rematch()
        for r in self.rows:
            if r is not changed and self._can_tick(r):
                r["checked"] = ticks[id(r)]
        self._render()

    def view_billing(self):
        self._show_images([p["image"] for p in self.billing_pages], "ใบวางบิล")

    def view_invoice(self, row):
        self._show_images([row["invoice"]["page"]["image"]], f"ใบกำกับ {row.get('inv_no', '')}")

    def _show_images(self, images, title):
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(780, 760)
        lay = QHBoxLayout(dlg)
        for im in images[:3]:
            lay.addWidget(image_panel(im, 720 if len(images) == 1 else 460))
        dlg.exec()

    # ── สร้าง EXP ──
    def _files_for(self, row) -> list:
        no = re.sub(r"[^\w\-]", "", self.ed_billno.text()) or "billing"
        files = [(f"ใบวางบิล_{no}{'' if len(self.billing_pages) == 1 else f'_{n}'}.jpg", pm.page_jpeg(p["image"]))
                 for n, p in enumerate(self.billing_pages, 1)]
        if row.get("invoice"):
            inv_no = re.sub(r"[^\w\-]", "", row.get("inv_no", "")) or "invoice"
            files.append((f"ใบกำกับ_{inv_no}.jpg", pm.page_jpeg(row["invoice"]["page"]["image"])))
        return files

    def create_selected(self):
        picked = [r for r in self.rows if r.get("checked") and self._can_tick(r)]
        if not picked:
            QMessageBox.information(self, "ยังไม่ได้เลือก", "ติ๊กรายการที่ต้องการก่อน")
            return
        jobs, lines = [], []
        for r in picked:
            attach_only = r.get("created") or r.get("status") == pm.EXISTS
            action = "attach" if attach_only else "create"
            jobs.append((r, action, self._files_for(r)))
            if attach_only:
                lines.append(f"📎 แนบเข้า {pm.serial(r['existing'])}  {money(r['amount'])}")
            else:
                ent = self._catalog_of(r["po"]).get(r.get("acct_code"))
                acct = pa.label(ent) if ent else ("ตามรหัสใน PO" if r.get("acct_code") == pa.SENTINEL_PO else "-")
                lines.append(f"➕ สร้าง EXP จาก {pm.serial(r['po'])} ({r['po'].get('_co_name', '')})  "
                             f"{money(r['amount'])}  บิล {r.get('inv_no') or '-'}  หมวด: {acct}"
                             + ("  ⚠️ ตรวจก่อน" if r.get("status") == pm.CONFIRM else ""))
        n_new = sum(1 for _, a, _ in jobs if a == "create")
        import credit_limits
        import credit_ui
        risky = credit_limits.risky([r["po"].get("contactName") or "" for r, a, _ in jobs if a == "create"])
        if risky:       # ผู้ขายค้างจ่ายใกล้ถึง/เกินวงเงินเครดิต → เตือนก่อนสร้าง EXP (ไม่บล็อก)
            credit_ui.show_warning(self, risky, "ผู้ขายของ PO ที่กำลังจะสร้าง EXP ค้างจ่ายใกล้ถึง/เกินวงเงินเครดิต:")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("⚠️ ยืนยันทำรายการใน FlowAccount")
        box.setText(f"ผู้ขาย: {self.cb_vendor.currentText()}\n"
                    f"สร้าง EXP ใหม่ {n_new} ใบ • แนบเข้าใบเดิม {len(jobs) - n_new} ใบ\n"
                    f"วันที่เอกสาร {self.de.date().toString('dd/MM/yyyy')} • เครดิต {self.sp_credit.value()} วัน • "
                    f"{self.lbl_due.text()}\n\n"
                    "เป็นเอกสารจริงในบัญชี — ยืนยันดำเนินการ?")
        box.setInformativeText("\n".join(lines[:12]) + (f"\n... และอีก {len(lines) - 12} รายการ" if len(lines) > 12 else ""))
        if len(lines) > 12:
            box.setDetailedText("\n".join(lines))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        self._results = []
        w = CreateWorker(jobs, self.expenses, self.de.date().toString("yyyy-MM-dd"),
                         self.sp_credit.value(), self.ed_billno.text().strip(), self, made=self._made,
                         catalogs=self.catalogs)
        w.row_done.connect(self._row_done)
        self._run_worker(w, "กำลังสร้าง EXP และแนบเอกสาร...")
        self._render()
        QMessageBox.information(self, "เสร็จแล้ว", "\n".join(self._results) or "ไม่มีผลลัพธ์")

    def _row_done(self, row, state, message, exp):
        row["checked"] = False
        row["result_note"] = message
        if state == "created":
            if row.get("acct_src") == "manual" and row.get("po"):
                pa.remember(row["po"].get("contactName") or "",
                            [(i.get("name") or i.get("description") or "") for i in row["po"].get("items") or []],
                            row.get("acct_code"))
            row["created"] = True
            row["existing"] = exp
            row["result"] = "created"
            row["attach_failed"] = "ไม่สำเร็จ" in message
            self.expenses.append(exp)
        elif state == "attached":
            row["result"] = "attached"
            row["attach_failed"] = False
        else:
            if row.get("created"):          # แนบซ้ำยังไม่สำเร็จ — ยังเป็นรายการที่สร้างแล้ว
                row["result"], row["attach_failed"] = "created", True
            else:
                row["result"] = "failed"
        self._results.append(f"• {row.get('inv_no') or money(row['amount'])}: {message}")
