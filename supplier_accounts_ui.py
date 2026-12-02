"""
หน้าจอจัดการบัญชีซัพพลายเออร์ — ดู/ค้นหา/เพิ่ม/แก้/ลบ + นำเข้า Excel (รวมเข้ากับของเดิม)
ข้อมูลที่เก็บใช้เติมชื่อ/ธนาคาร/เลขบัญชีตอน Export KBank (ดู supplier_accounts.py)
"""
import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QLineEdit, QComboBox, QFileDialog, QMessageBox, QAbstractItemView)

import activity_log
import supplier_accounts as sa

COLS = ["ชื่อบริษัท (ตามชื่อในคิว/FlowAccount)", "ชื่อผู้รับเงิน (ถ้าไม่ใช้ชื่อบริษัท)", "ธนาคาร", "เลขที่บัญชี", "สาขา", "สถานะ"]
BANK_CHOICES = ["Kbank", "SCB", "BBL", "KTB", "BAY", "TTB", "UOB", "GSB", "GHB", "BAAC", "KK", "TISCO", "CIMB", "LH"]


def _btn(text, color, slot):
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(f"QPushButton{{background:{color};color:white;border:none;border-radius:5px;"
                    "padding:6px 12px;font-weight:600;}QPushButton:disabled{background:#cbd5e1;}")
    b.clicked.connect(slot)
    return b


def row_status(company: str, bank: str, account: str) -> str:
    if not (company or "").strip():
        return "⚠️ ยังไม่มีชื่อบริษัท"
    digits = sa.account_digits(account)
    if not digits:
        return "⚠️ ยังไม่มีเลขบัญชี"
    if len(digits) < 10:
        return "⚠️ เลขบัญชีสั้นกว่า 10 หลัก"
    if not sa.bank_code(bank):
        return "⚠️ ธนาคารยังไม่รองรับ"
    return "✅ พร้อมใช้"


class KbankCompaniesDialog(QDialog):
    """บริษัทผู้จ่ายเงินของ KBank: เพิ่ม / ลบ / เลือกใช้ (ซิงก์ทุกเครื่อง)
    แต่ละรายการ = ชื่อบริษัทที่ลงทะเบียนกับ KBank (Company Name) + เลขบัญชีหักเงิน 10 หลัก
    ตอน Export KBank ใช้รายการที่ติ๊ก 'ใช้' เป็นผู้จ่าย"""

    def __init__(self, parent=None):
        super().__init__(parent)
        import kbank_settings as ks
        self._ks = ks
        self.setWindowTitle("⚙️ บริษัท / บัญชีหักเงิน KBank")
        self.resize(900, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            "บริษัทที่ใช้จ่ายผ่าน KBank — ติ๊ก 'ใช้' ที่รายการที่ต้องการให้ Export KBank ใช้ (ใช้ได้ทีละ 1 รายการ)\n"
            "ชื่อบริษัทต้องตรงกับที่ลงทะเบียนกับ KBank • เลขบัญชีหักเงิน 10 หลัก • ตั้งครั้งเดียว ใช้ร่วมกันทุกเครื่อง"))
        top = QHBoxLayout()
        top.addWidget(_btn("➕ เพิ่มบริษัท", "#2563eb", self._add))
        top.addWidget(_btn("🗑 ลบที่เลือก", "#dc2626", self._delete))
        top.addStretch()
        lay.addLayout(top)
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["ใช้", "ชื่อเรียก (ในโปรแกรม)", "ชื่อบริษัทที่ลงทะเบียน KBank (Company Name)", "บัญชีหักเงิน (10 หลัก)"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 50), (1, 170), (3, 170)):
            self.tbl.setColumnWidth(c, w)
        self.tbl.itemChanged.connect(self._changed)
        lay.addWidget(self.tbl, 1)
        bot = QHBoxLayout()
        bot.addStretch()
        bot.addWidget(_btn("💾 บันทึก", "#16a34a", self._save))
        bot.addWidget(_btn("ปิด", "#64748b", self.reject))
        lay.addLayout(bot)
        self._loading = True
        cur = ks.get_default()
        for lb, v in ks.profiles().items():
            self._append(lb, v.get("name", ""), v.get("account", ""), lb == cur)
        self._loading = False
        self._deleted = []

    def _append(self, label, name, account, use=False):
        i = self.tbl.rowCount()
        self.tbl.insertRow(i)
        chk = QTableWidgetItem()
        chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        chk.setCheckState(Qt.CheckState.Checked if use else Qt.CheckState.Unchecked)
        self.tbl.setItem(i, 0, chk)
        self.tbl.setItem(i, 1, QTableWidgetItem(label))
        self.tbl.setItem(i, 2, QTableWidgetItem(name))
        self.tbl.setItem(i, 3, QTableWidgetItem(account))

    def _changed(self, item):
        if self._loading or item.column() != 0 or item.checkState() != Qt.CheckState.Checked:
            return
        self._loading = True                      # ใช้ได้ทีละ 1 รายการ
        for i in range(self.tbl.rowCount()):
            if i != item.row():
                self.tbl.item(i, 0).setCheckState(Qt.CheckState.Unchecked)
        self._loading = False

    def _add(self):
        self._loading = True
        self._append("", "", "", self.tbl.rowCount() == 0)
        self._loading = False
        i = self.tbl.rowCount() - 1
        self.tbl.setCurrentCell(i, 1)
        self.tbl.editItem(self.tbl.item(i, 1))

    def _delete(self):
        rows = sorted({ix.row() for ix in self.tbl.selectedIndexes()}, reverse=True)
        if not rows:
            QMessageBox.information(self, "ยังไม่ได้เลือก", "คลิกเลือกแถวที่ต้องการลบก่อน")
            return
        if QMessageBox.question(self, "ลบ", f"ลบ {len(rows)} รายการที่เลือก?") != QMessageBox.StandardButton.Yes:
            return
        for i in rows:
            lb = self.tbl.item(i, 1).text().strip()
            if lb:
                self._deleted.append(lb)
            self.tbl.removeRow(i)

    def _save(self):
        t = lambda i, c: (self.tbl.item(i, c).text() if self.tbl.item(i, c) else "").strip()     # noqa: E731
        rows, use = [], ""
        for i in range(self.tbl.rowCount()):
            lb, name, acc = t(i, 1), t(i, 2), self._ks.account_digits(t(i, 3))
            if not (lb or name or acc):
                continue
            if not lb or not name or len(acc) != 10:
                QMessageBox.warning(self, "ข้อมูลไม่ครบ", f"แถว {i + 1}: ต้องมีชื่อเรียก ชื่อบริษัท และเลขบัญชีหักเงิน 10 หลัก")
                return
            rows.append((lb, name, acc))
            if self.tbl.item(i, 0).checkState() == Qt.CheckState.Checked:
                use = lb
        if len({r[0] for r in rows}) != len(rows):
            QMessageBox.warning(self, "ชื่อเรียกซ้ำ", "ชื่อเรียกซ้ำกัน — ตั้งให้ต่างกัน")
            return
        for lb in self._deleted:
            if lb not in {r[0] for r in rows}:
                self._ks.delete_company(lb)
        for lb, name, acc in rows:
            self._ks.set_company(lb, name, acc)
        if use:
            self._ks.set_default(use)
        activity_log.log("ตั้งค่าบริษัทผู้จ่าย KBank", f"บันทึก {len(rows)} บริษัท • ใช้: {use or '-'}")
        self.accept()


class SupplierAccountsDialog(QDialog):
    def __init__(self, queue_names=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("📋 บัญชีซัพพลายเออร์ (ใช้เติมตอน Export KBank)")
        self.resize(1100, 640)
        self._queue_names = [n for n in (queue_names or []) if n]
        self._loading = False
        self._dirty = False
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("ค้นหา ชื่อ / เลขบัญชี ...")
        self.ed_search.textChanged.connect(self._filter)
        top.addWidget(self.ed_search, 1)
        top.addWidget(_btn("➕ เพิ่มซัพพลายเออร์", "#2563eb", self._add_row))
        top.addWidget(_btn("🗑 ลบที่เลือก", "#dc2626", self._delete_rows))
        top.addWidget(_btn("📥 นำเข้า Excel (รวมเข้ากับของเดิม)", "#0d9488", self._import))
        self.btn_queue = _btn("➕ เพิ่มชื่อจากคิวที่ยังไม่มีบัญชี", "#7c3aed", self._add_from_queue)
        top.addWidget(self.btn_queue)
        top.addWidget(_btn("⚙️ บริษัท / บัญชีหักเงิน", "#475569", lambda: KbankCompaniesDialog(self).exec()))
        lay.addLayout(top)

        self.lbl = QLabel("")
        self.lbl.setStyleSheet("color:#475569;")
        lay.addWidget(self.lbl)

        self.tbl = QTableWidget(0, len(COLS))
        self.tbl.setHorizontalHeaderLabels(COLS)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c, w in ((2, 110), (3, 150), (4, 90), (5, 200)):
            self.tbl.setColumnWidth(c, w)
        self.tbl.itemChanged.connect(self._item_changed)
        lay.addWidget(self.tbl, 1)

        bot = QHBoxLayout()
        bot.addStretch()
        bot.addWidget(_btn("💾 บันทึก", "#16a34a", self._save))
        bot.addWidget(_btn("ปิด", "#64748b", self.close))
        lay.addLayout(bot)

        self._load(sa.load_rows())

    # ── ข้อมูล ↔ ตาราง ──
    def _load(self, rows):
        self._loading = True
        self.tbl.setRowCount(0)
        for r in rows:
            self._append(r)
        self._loading = False
        self._refresh_info()

    def _append(self, r):
        i = self.tbl.rowCount()
        self.tbl.insertRow(i)
        for c, key in enumerate(("company", "payee")):
            self.tbl.setItem(i, c, QTableWidgetItem(r.get(key, "")))
        cb = QComboBox()
        cb.setEditable(True)
        cb.addItems(BANK_CHOICES)
        cb.setCurrentText(r.get("bank", ""))
        cb.currentTextChanged.connect(lambda *_: self._row_edited())
        self.tbl.setCellWidget(i, 2, cb)
        self.tbl.setItem(i, 3, QTableWidgetItem(r.get("account", "")))
        self.tbl.setItem(i, 4, QTableWidgetItem(r.get("branch", "")))
        st = QTableWidgetItem("")
        st.setFlags(st.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.tbl.setItem(i, 5, st)
        self._update_status(i)

    def _row(self, i) -> dict:
        t = lambda c: (self.tbl.item(i, c).text() if self.tbl.item(i, c) else "").strip()     # noqa: E731
        return {"company": t(0), "payee": t(1), "bank": self.tbl.cellWidget(i, 2).currentText().strip(),
                "account": t(3), "branch": t(4)}

    def _rows(self) -> list:
        return [self._row(i) for i in range(self.tbl.rowCount())]

    def _update_status(self, i):
        r = self._row(i)
        self.tbl.item(i, 5).setText(row_status(r["company"], r["bank"], r["account"]))

    def _item_changed(self, item):
        if self._loading or item.column() == 5:
            return
        self._dirty = True
        self._update_status(item.row())
        self._refresh_info()

    def _row_edited(self):
        if self._loading:
            return
        self._dirty = True
        for i in range(self.tbl.rowCount()):
            self._update_status(i)
        self._refresh_info()

    def _refresh_info(self):
        n = self.tbl.rowCount()
        bad = sum(1 for i in range(n) if not self.tbl.item(i, 5).text().startswith("✅"))
        pend = sa.pending_count()
        self.lbl.setText(f"ทั้งหมด {n} ราย • พร้อมใช้ {n - bad} • ต้องแก้ {bad}"
                         + ("   (ยังไม่ได้บันทึก)" if self._dirty else "")
                         + f"   ☁️ ซิงก์ทุกเครื่อง" + (f" (รอส่งขึ้น cloud {pend} รายการ)" if pend else ""))
        self.btn_queue.setEnabled(bool(self._queue_names))

    def _filter(self, text):
        q = (text or "").strip().lower()
        for i in range(self.tbl.rowCount()):
            r = self._row(i)
            blob = " ".join([r["company"], r["payee"], r["bank"], r["account"]]).lower()
            self.tbl.setRowHidden(i, bool(q) and q not in blob)

    # ── ปุ่ม ──
    def _add_row(self):
        self._loading = True
        self._append({"company": "", "payee": "", "bank": "Kbank", "account": "", "branch": ""})
        self._loading = False
        self._dirty = True
        i = self.tbl.rowCount() - 1
        self.tbl.scrollToBottom()
        self.tbl.setCurrentCell(i, 0)
        self.tbl.editItem(self.tbl.item(i, 0))
        self._refresh_info()

    def _delete_rows(self):
        rows = sorted({ix.row() for ix in self.tbl.selectedIndexes()}, reverse=True)
        if not rows:
            QMessageBox.information(self, "ยังไม่ได้เลือก", "คลิกเลือกแถวที่ต้องการลบก่อน")
            return
        if QMessageBox.question(self, "ลบ", f"ลบ {len(rows)} แถวที่เลือก?") != QMessageBox.StandardButton.Yes:
            return
        for i in rows:
            self.tbl.removeRow(i)
        self._dirty = True
        self._refresh_info()

    def _import(self):
        desk = os.path.join(os.path.expanduser("~"), "Desktop")
        path, _ = QFileDialog.getOpenFileName(self, "เลือกไฟล์ 'เลขที่บัญชีซัพพลายเออร์' (Excel)", desk, "Excel (*.xlsx *.xlsm)")
        if not path:
            return
        try:
            new = sa.read_xlsx(path)
        except Exception as exc:                       # noqa: BLE001
            QMessageBox.critical(self, "❌ นำเข้าไม่สำเร็จ", str(exc))
            return
        merged, added, updated = sa.merge_rows(self._rows(), new)
        self._load(merged)
        self._dirty = True
        self._refresh_info()
        QMessageBox.information(self, "นำเข้าแล้ว (ยังไม่ได้บันทึก)",
                                f"เพิ่มใหม่ {added} ราย • อัปเดตชื่อเดิม {updated} ราย\nตรวจแล้วกด 💾 บันทึก")

    def _add_from_queue(self):
        have = {sa.canon(r["company"]) for r in self._rows() if r["company"]}
        names = []
        for n in self._queue_names:
            if sa.canon(n) and sa.canon(n) not in have and n.strip() not in names:
                names.append(n.strip())
        if not names:
            QMessageBox.information(self, "ครบแล้ว", "ผู้ขายในคิวทุกรายมีในรายการแล้ว")
            return
        self._loading = True
        for n in names:
            self._append({"company": n, "payee": "", "bank": "Kbank", "account": "", "branch": ""})
        self._loading = False
        self._dirty = True
        self._refresh_info()
        QMessageBox.information(self, "เพิ่มแล้ว", f"เพิ่มชื่อจากคิว {len(names)} ราย — กรอกธนาคาร/เลขบัญชีให้ครบ แล้วกด 💾 บันทึก")

    def _save(self) -> bool:
        rows = [r for r in self._rows() if r["company"]]
        by = {}
        for r in rows:
            by.setdefault(sa.canon(r["company"]), set()).add(sa.account_digits(r["account"]))
        conflict = [k for k, v in by.items() if len(v) > 1]
        if conflict:
            if QMessageBox.question(self, "ชื่อซ้ำคนละบัญชี",
                                    f"มี {len(conflict)} ชื่อที่ซ้ำกันแต่เลขบัญชีไม่เหมือนกัน\n"
                                    "ชื่อพวกนี้จะไม่ถูกเติมอัตโนมัติ (กันโอนผิดบัญชี)\nบันทึกต่อไหม?") != QMessageBox.StandardButton.Yes:
                return False
        sa.save_rows(rows)
        activity_log.log("แก้บัญชีซัพพลายเออร์", f"บันทึก {len(rows)} ราย")
        self._dirty = False
        self._refresh_info()
        QMessageBox.information(self, "บันทึกแล้ว", f"บันทึกบัญชีซัพพลายเออร์ {len(rows)} ราย")
        return True

    def closeEvent(self, ev):
        if self._dirty:
            a = QMessageBox.question(self, "ยังไม่ได้บันทึก", "มีการแก้ไขที่ยังไม่ได้บันทึก — บันทึกก่อนปิด?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                                     | QMessageBox.StandardButton.Cancel)
            if a == QMessageBox.StandardButton.Cancel:
                ev.ignore()
                return
            if a == QMessageBox.StandardButton.Yes and not self._save():
                ev.ignore()
                return
        super().closeEvent(ev)
