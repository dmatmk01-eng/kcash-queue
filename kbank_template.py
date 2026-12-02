"""
ใส่รายการจ่ายลงเทมเพลต KBank Excel (K-Cash Connect Payment .xlsm)

แก้เฉพาะค่าในชีต Transaction ตรง ๆ ในไฟล์ (zip/XML) — ไม่ผ่าน openpyxl เพื่อไม่ให้ macro, ปุ่ม,
data validation และการป้องกันชีตของเทมเพลตเสียหาย  ไฟล์ที่ได้เป็น .xlsm เหมือนต้นฉบับ

คอลัมน์ในชีต Transaction (แถวข้อมูลเริ่มที่แถว 8)
  A รหัสผู้รับเงิน  B รหัสธนาคาร  C สาขา  D เลขบัญชี  E ชื่อผู้รับเงิน  F จำนวนเงิน
  G เลขที่อ้างอิงรายการ (Bene Ref)  N รายละเอียดรายการ (I คำนวณจาก N เอง)
ส่วนหัว: C3 เลขที่อ้างอิงกลุ่มรายการ  C5 วันที่มีผล (DDMMYYYY ค.ศ.)
"""
import os
import re
import sys
import zipfile
from xml.sax.saxutils import escape

SHEET = "xl/worksheets/sheet1.xml"        # ชีต Transaction
WORKBOOK = "xl/workbook.xml"
FIRST_ROW = 8
MAX_ROWS = 64990


class TemplateError(Exception):
    pass


def default_template() -> str:
    """เทมเพลตที่ฝังมากับโปรแกรม (โฟลเดอร์ kbank/)"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "kbank", "KBank_Excel_Template.xlsm")


def _cell_re(ref: str):
    return re.compile(r'<c r="%s"(?P<attrs>[^>]*?)(?:/>|>(?P<body>.*?)</c>)' % ref, re.S)


def _set_cell(xml: str, ref: str, value) -> str:
    """ตั้งค่าเซลล์ (ข้อความ/ตัวเลข/ว่าง) โดยคงสไตล์เดิมไว้"""
    m = _cell_re(ref).search(xml)
    if not m:
        raise TemplateError(f"ไม่พบเซลล์ {ref} ในเทมเพลต — ไฟล์ไม่ใช่เทมเพลต KBank ที่รองรับ")
    sm = re.search(r'\ss="(\d+)"', m.group("attrs"))
    s = f' s="{sm.group(1)}"' if sm else ""
    if value is None or value == "":
        new = f'<c r="{ref}"{s}/>'
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        v = repr(round(float(value), 2)) if isinstance(value, float) else str(value)
        if v.endswith(".0"):
            v = v[:-2]
        new = f'<c r="{ref}"{s}><v>{v}</v></c>'
    else:
        text = escape(str(value))
        sp = ' xml:space="preserve"' if text != text.strip() else ""
        new = f'<c r="{ref}"{s} t="inlineStr"><is><t{sp}>{text}</t></is></c>'
    return xml[:m.start()] + new + xml[m.end():]


def check_template(path: str) -> None:
    if not os.path.exists(path):
        raise TemplateError("ไม่พบเทมเพลต KBank ที่มากับโปรแกรม — ติดตั้งโปรแกรมใหม่หรืออัปเดตเวอร์ชันล่าสุด")
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if SHEET not in names or WORKBOOK not in names:
                raise TemplateError("ไฟล์นี้ไม่ใช่เทมเพลต KBank Excel")
            wb = z.read(WORKBOOK).decode("utf-8", "replace")
            if 'name="Transaction"' not in wb:
                raise TemplateError("ไม่พบชีต Transaction ในไฟล์นี้")
    except zipfile.BadZipFile:
        raise TemplateError("เปิดไฟล์เทมเพลตไม่ได้ (ไฟล์เสียหรือไม่ใช่ Excel)")


def fill(template_path: str, out_path: str, rows: list, effective_ddmmyyyy: int,
         batch_ref: str = "", company_name: str = "", debit_account: str = "") -> int:
    """rows: [{vendor_id, bank_code, branch, account, name, amount, bene_ref, detail}] → จำนวนแถวที่ใส่"""
    check_template(template_path)
    if len(rows) > MAX_ROWS:
        raise TemplateError(f"รายการเกินที่เทมเพลตรองรับ ({MAX_ROWS})")
    with zipfile.ZipFile(template_path) as zin:
        xml = zin.read(SHEET).decode("utf-8")
        wb = zin.read(WORKBOOK).decode("utf-8")
        xml = _set_cell(xml, "C5", int(effective_ddmmyyyy))
        if batch_ref:
            xml = _set_cell(xml, "C3", batch_ref)
        if company_name:
            xml = _set_cell(xml, "C2", company_name)          # ชื่อบริษัทที่ลงทะเบียนกับ KBank
        if debit_account:
            xml = _set_cell(xml, "C4", str(debit_account))    # บัญชีหักเงิน (ข้อความ 10 หลัก)
        for i, r in enumerate(rows):
            n = FIRST_ROW + i
            for col, key in (("A", "vendor_id"), ("B", "bank_code"), ("C", "branch"), ("D", "account"),
                             ("E", "name"), ("F", "amount"), ("G", "bene_ref"), ("N", "detail")):
                v = r.get(key)
                if key == "amount":
                    v = round(float(v or 0), 2)
                xml = _set_cell(xml, f"{col}{n}", v)
        # ให้ Excel คำนวณยอดรวม/สูตรใหม่ตอนเปิด
        if "fullCalcOnLoad" not in wb:
            wb = re.sub(r"<calcPr ", '<calcPr fullCalcOnLoad="1" ', wb, count=1)
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == SHEET:
                    data = xml.encode("utf-8")
                elif item.filename == WORKBOOK:
                    data = wb.encode("utf-8")
                zout.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)
    return len(rows)


def rows_from_expenses(exps: list, vendor_of, doc_of, amount_of) -> list:
    """1 เอกสาร = 1 แถว (Bene Ref = เลขเอกสาร) เรียงตามลำดับที่จัดคิว — เหมือนที่ฝ่ายบัญชีทำเอง"""
    out = []
    for e in exps:
        out.append({"name": (vendor_of(e) or "").strip(), "amount": round(float(amount_of(e) or 0), 2),
                    "bene_ref": doc_of(e) or "", "detail": ""})
    return out
