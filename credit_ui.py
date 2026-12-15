"""ป็อปอัพเตือนซัพพลายเออร์ที่ค้างจ่ายใกล้ถึง/เกินวงเงินเครดิต (มีปุ่มปิด) — ใช้ซ้ำหลายหน้าจอ"""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


def _line(r: dict) -> str:
    icon = "🔴" if r["status"] == "over" else "🟠"
    if r["status"] == "over":
        tail = f"<span style='color:#dc2626'>เกินวงเงิน {-r['remaining']:,.2f} บาท</span>"
    else:
        tail = f"เหลือสั่งเพิ่มได้ {r['remaining']:,.2f} บาท"
    return (f"<p style='margin:4px 0'>{icon} <b>{r['name']}</b><br>"
            f"&nbsp;&nbsp;&nbsp;&nbsp;ค้างจ่าย {r['used']:,.2f} จากวงเงิน {r['limit']:,.2f} "
            f"({r['pct']:.0f}%) — {tail}</p>")


def show_warning(parent, rows: list, intro: str, check_text: str = "", check_default: bool = False) -> bool:
    """แสดงรายชื่อซัพที่ 🟠 ใกล้เต็ม / 🔴 เกินวงเงิน แล้วรอผู้ใช้กด 'ปิด'
    check_text ไม่ว่าง = มีช่องติ๊กให้เลือก (คืนค่าที่ติ๊ก) — ไม่มี = คืน False"""
    dlg = QDialog(parent)
    dlg.setWindowTitle("⚠ ซัพพลายเออร์ใกล้เต็ม / เกินวงเงินเครดิต")
    dlg.setMinimumWidth(520)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(18, 16, 18, 14)
    lay.setSpacing(10)

    head = QLabel("⚠ ซัพพลายเออร์ใกล้เต็ม / เกินวงเงินเครดิต")
    head.setStyleSheet("font-size:15px;font-weight:800;color:#b45309;")
    lay.addWidget(head)
    note = QLabel(intro)
    note.setWordWrap(True)
    note.setStyleSheet("font-size:12px;color:#334155;")
    lay.addWidget(note)

    body = QLabel("".join(_line(r) for r in rows))
    body.setTextFormat(Qt.TextFormat.RichText)
    body.setWordWrap(True)
    body.setStyleSheet("font-size:13px;color:#0f172a;background:#fffbeb;border:1px solid #fde68a;"
                       "border-radius:6px;padding:8px 10px;")
    lay.addWidget(body)

    mean = QLabel("🟠 ใกล้เต็ม = ค้างจ่ายถึงเกณฑ์เตือน สั่งของเพิ่มได้น้อย   "
                  "🔴 เกินวงเงิน = ซัพอาจไม่รับออเดอร์เพิ่ม ควรจ่ายใบค้างก่อน")
    mean.setWordWrap(True)
    mean.setStyleSheet("font-size:11px;color:#64748b;")
    lay.addWidget(mean)

    chk = None
    if check_text:
        chk = QCheckBox(check_text)
        chk.setChecked(check_default)
        chk.setStyleSheet("font-size:12px;font-weight:600;color:#1d4ed8;")
        lay.addWidget(chk)

    row = QHBoxLayout()
    row.addStretch()
    btn = QPushButton("ปิด")
    btn.setDefault(True)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet("QPushButton{padding:6px 28px;border:none;border-radius:5px;background:#2563eb;"
                      "color:white;font-weight:700;font-size:13px;}QPushButton:hover{background:#1d4ed8;}")
    btn.clicked.connect(dlg.accept)
    row.addWidget(btn)
    lay.addLayout(row)
    dlg.exec()
    return bool(chk and chk.isChecked())
