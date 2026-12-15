"""
Utility functions: CSV export, statement parser, Line message, date helpers.
"""
import csv
import io
import re
from datetime import date, datetime, timedelta as _td
from difflib import SequenceMatcher

import doc_currency


# ───────────────────── date helpers ─────────────────────

def today_str() -> str:
    return date.today().strftime("%Y-%m-%d")


def fmt_date(d: str) -> str:
    """แปลง ISO date เป็น DD/MM/YYYY."""
    if not d:
        return "-"
    try:
        return datetime.strptime(d[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return d


def fmt_amount(amount) -> str:
    try:
        return f"{float(amount):,.2f}"
    except (TypeError, ValueError):
        return str(amount)


# ───────────────────── bank CSV ─────────────────────

def build_bank_csv(expenses: list, cfg: dict) -> str:
    """
    สร้าง CSV โอนเงินแบบ SCB/Krungthai generic format:
    Ref, Beneficiary Name, Account No, Amount, Date, Note
    """
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\r\n")
    _prefetch_accounts(expenses)

    writer.writerow(["ลำดับ", "ชื่อผู้รับ", "เลขบัญชี", "จำนวนเงิน (บาท)", "วันครบกำหนด", "เลขที่เอกสาร", "หมายเหตุ"])

    for i, exp in enumerate(expenses, 1):
        writer.writerow([
            i,
            _vendor_name(exp),
            _vendor_account(exp),
            fmt_amount(_amount(exp)),
            fmt_date(exp.get("dueDate") or exp.get("due_date") or ""),
            _doc_serial(exp),
            exp.get("remarks") or exp.get("projectName") or exp.get("note") or "",
        ])

    return output.getvalue()


def build_bank_excel(expenses: list, cfg: dict, path: str) -> None:
    """
    สร้างไฟล์ Excel (.xlsx) จัดรูปแบบสวยงาม อ่านง่าย:
    - หัวตารางสีเขียว ตัวหนา
    - ความกว้างคอลัมน์พอดี
    - จำนวนเงินจัดชิดขวา + คั่นหลักพัน
    - แถวรวมยอดท้ายตาราง
    - เส้นขอบทุกช่อง + สลับสีแถว
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Payment"
    _prefetch_accounts(expenses)

    headers = ["ลำดับ", "ชื่อผู้รับ", "แบรนด์", "เลขบัญชี",
               "จำนวนเงิน (บาท)", "วันครบกำหนด", "เลขที่เอกสาร", "หมายเหตุ"]

    # ── สไตล์ ──
    green       = "16A34A"
    green_light = "DCFCE7"
    thin        = Side(style="thin", color="CBD5E1")
    border      = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_font   = Font(name="Tahoma", size=11, bold=True, color="FFFFFF")
    cell_font   = Font(name="Tahoma", size=10, color="0F172A")
    head_fill   = PatternFill("solid", fgColor=green)
    alt_fill    = PatternFill("solid", fgColor="F8FAFC")
    total_fill  = PatternFill("solid", fgColor=green_light)
    center      = Alignment(horizontal="center", vertical="center")
    left        = Alignment(horizontal="left",   vertical="center")
    right       = Alignment(horizontal="right",  vertical="center")

    # ── หัวข้อบริษัท ──
    company = cfg.get("company_name", "")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    c = ws.cell(row=1, column=1, value=f"รายการโอนเงิน — {company}")
    c.font = Font(name="Tahoma", size=14, bold=True, color="15803D")
    c.alignment = left
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    c = ws.cell(row=2, column=1, value=f"วันที่ออกเอกสาร: {fmt_date(today_str())}")
    c.font = Font(name="Tahoma", size=10, color="64748B")
    c.alignment = left

    # ── หัวตาราง ──
    head_row = 4
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=head_row, column=col, value=h)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = center
        cell.border = border

    # ── ข้อมูล ──
    total = 0.0
    r = head_row
    for i, exp in enumerate(expenses, 1):
        r += 1
        amt = _amount(exp)
        total += amt
        row_vals = [
            i,
            _vendor_name(exp),
            exp.get("_brand_name") or exp.get("brandCode") or "",
            _vendor_account(exp),
            amt,
            fmt_date(exp.get("dueDate") or exp.get("due_date") or ""),
            _doc_serial(exp),
            exp.get("remarks") or exp.get("projectName") or exp.get("note") or "",
        ]
        for col, val in enumerate(row_vals, 1):
            cell = ws.cell(row=r, column=col, value=val)
            cell.font = cell_font
            cell.border = border
            if col == 1:
                cell.alignment = center
            elif col == 5:
                cell.alignment = right
                cell.number_format = "#,##0.00"
            elif col == 6:
                cell.alignment = center
            else:
                cell.alignment = left
            if i % 2 == 0:
                cell.fill = alt_fill

    # ── แถวรวมยอด ──
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)
    c = ws.cell(row=r, column=1, value=f"รวม {len(expenses)} รายการ")
    c.font = Font(name="Tahoma", size=11, bold=True, color="15803D")
    c.alignment = right
    c.fill = total_fill
    c.border = border
    c = ws.cell(row=r, column=5, value=total)
    c.font = Font(name="Tahoma", size=11, bold=True, color="15803D")
    c.alignment = right
    c.number_format = "#,##0.00"
    c.fill = total_fill
    c.border = border
    for col in range(6, len(headers) + 1):
        cell = ws.cell(row=r, column=col)
        cell.fill = total_fill
        cell.border = border

    # ── ความกว้างคอลัมน์ ──
    widths = [7, 28, 14, 18, 16, 14, 16, 24]
    for col, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = w

    ws.row_dimensions[head_row].height = 22
    ws.freeze_panes = ws.cell(row=head_row + 1, column=1)

    wb.save(path)


def _due_iso(e: dict) -> str:
    return (e.get("dueDate") or e.get("due_date") or "")[:10]


def _holiday_config():
    """อ่านวันหยุดจาก config (วันหยุดประจำสัปดาห์ + วันหยุดพิเศษ)"""
    try:
        from config import load_config
        c = load_config()
        weekly = set(c.get("weekly_off_days") or [6])
        hol = set(c.get("holidays") or [])
        return weekly, hol
    except Exception:
        return {6}, set()


def _is_day_off(d, weekly=None, hol=None) -> bool:
    if weekly is None or hol is None:
        weekly, hol = _holiday_config()
    return d.weekday() in weekly or d.isoformat() in hol


def _next_business_day(d):
    weekly, hol = _holiday_config()
    d = d + _td(days=1)
    while _is_day_off(d, weekly, hol):   # ข้ามวันหยุดประจำสัปดาห์ + วันหยุดพิเศษ
        d = d + _td(days=1)
    return d


def distribute_into_days(expenses: list, limit: float, start=None, boost=None) -> list:
    """
    กระจาย expense ลงแต่ละวันแบบ best-fit (เต็มวงเงิน/วัน, ข้ามเสาร์-อาทิตย์,
    เกินกำหนดก่อน) — คืน list ของ {'date': date, 'items': [exp]}
    boost(e) = True → จัดขึ้นก่อน (เช่น ซัพที่ใกล้เต็มวงเงินเครดิต)
    """
    limit = float(limit or 0)
    today_iso = date.today().isoformat()

    def priority(e):
        if boost and boost(e):
            return (-2, _due_iso(e) or "9999-12-31")
        name = (_vendor_name(e) or "").replace(" ", "")
        if "พชร" in name and "รัชนาทสกุล" in name:
            return (-1, "")          # นายพชร รัชนาทสกุล → จัดคิวก่อนเสมอ
        due = _due_iso(e)
        if due and due < today_iso:
            return (0, due)
        elif due:
            return (1, due)
        return (2, "9999-12-31")

    remaining = sorted([e for e in expenses if _amount(e) > 0], key=priority)
    groups = []
    while remaining:
        day, total, rest = [], 0.0, []
        for e in remaining:
            amt = _baht(e)
            if limit > 0 and day and (total + amt) > limit:
                rest.append(e)
                continue
            day.append(e)
            total += amt
        groups.append(day)
        remaining = rest

    return assign_dates(groups, start)


def _advance_business_days(start, n):
    """เลื่อนไป n วันทำการจาก start"""
    d = start
    for _ in range(n):
        d = _next_business_day(d)
    return d


def distribute_tiered(expenses: list, normal_limit: float,
                      urgent_daily_limit: float = 20_000,
                      small_pay_days: int = 7,
                      urgent_pay_days: int = 2,
                      start=None) -> dict:
    """
    กระจาย expense ออกเป็น 3 กอง:
      normal  — >10k สะสม normal_limit/วัน
      small   — ≤10k จ่ายใน small_pay_days วันทำการ
      urgent  — manual เลือก ≤20k จ่ายใน urgent_pay_days วันทำการ (วงเงิน urgent_daily_limit/วัน)

    Returns: {
      "normal": [{"date": date, "items": [...]}, ...],
      "small":  [{"date": date, "items": [...]}],
      "urgent": [{"date": date, "items": [...]}, ...],
    }
    """
    from expense_tiers import classify_expenses, TIER_NORMAL, TIER_SMALL, TIER_URGENT

    classified = classify_expenses(expenses, amount_fn=_baht)

    normal_groups = distribute_into_days(classified[TIER_NORMAL], normal_limit, start)

    s = start or date.today()
    weekly, hol = _holiday_config()
    while _is_day_off(s, weekly, hol):
        s = _next_business_day(s)

    small_items = sorted(classified[TIER_SMALL], key=lambda e: _amount(e))
    small_deadline = _advance_business_days(s, small_pay_days)
    small_groups = [{"date": s, "items": small_items, "deadline": small_deadline}] if small_items else []

    urgent_items = sorted(classified[TIER_URGENT], key=lambda e: _amount(e))
    urgent_deadline = _advance_business_days(s, urgent_pay_days)
    urgent_groups = []
    if urgent_items:
        u_limit = float(urgent_daily_limit or 20_000)
        u_remaining = list(urgent_items)
        u_day = s
        while u_remaining:
            day_items, total, rest = [], 0.0, []
            for e in u_remaining:
                amt = _baht(e)
                if u_limit > 0 and day_items and (total + amt) > u_limit:
                    rest.append(e)
                    continue
                day_items.append(e)
                total += amt
            if day_items:
                urgent_groups.append({"date": u_day, "items": day_items, "deadline": urgent_deadline})
            u_remaining = rest
            u_day = _next_business_day(u_day)

    return {
        "normal": normal_groups,
        "small": small_groups,
        "urgent": urgent_groups,
    }


def assign_dates(groups: list, start=None) -> list:
    """ใส่วันที่ให้แต่ละกลุ่ม (ข้ามวันหยุด) — คืน [{'date': date, 'items': [...]}]"""
    result, d = [], (start or date.today())
    while _is_day_off(d):              # วันแรกถ้าตรงวันหยุด → เลื่อนเป็นวันทำการ
        d = _next_business_day(d)
    for grp in (groups or [[]]):
        result.append({"date": d, "items": grp})
        d = _next_business_day(d)
    return result


def _exp_brand(e: dict) -> str:
    return e.get("_brand_name") or e.get("brandCode") or ""


def _exp_remark(e: dict) -> str:
    # หมายเหตุที่ผู้ใช้พิมพ์เอง (ลูกค้าขอเพิ่ม) มาก่อนเสมอ
    return (e.get("_custom_remark") or e.get("remarks")
            or e.get("projectName") or e.get("note") or "")


def _exp_link(e: dict) -> str:
    """ลิงก์เอกสารสำหรับ Export (ข้อ 1)
    ใช้ลิงก์ "แชร์/เปิดดูเอกสาร" ที่ผู้ใช้วางเองก่อน (ถ้ามี) ไม่งั้นใช้ลิงก์หน้าแก้ไข"""
    shared = (e.get("_share_url") or "").strip()
    if shared:
        return shared
    sc  = e.get("_support_code") or ""
    rid = e.get("recordId") or e.get("documentId") or ""
    if sc and rid:
        return f"https://advance.flowaccount.com/{sc}/business/expenses/{rid}"
    return ""


def _group_by_tier(items: list) -> tuple:
    """แยกรายการออกเป็น 3 กลุ่ม: (normal, small, urgent)"""
    normal, small, urgent = [], [], []
    for e in items:
        tag = e.get("_tier_tag", "")
        if tag == "รายการด่วน":
            urgent.append(e)
        elif tag == "รายการย่อย":
            small.append(e)
        else:
            normal.append(e)
    return normal, small, urgent


def _tier_summary(items: list) -> str:
    """สร้างข้อความสรุปยอดแยก tier เช่น 'ปกติ 6 รายการ 150,000 | ย่อย 3 รายการ 5,000 | ด่วน 1 รายการ 1,007'"""
    normal, small, urgent = _group_by_tier(items)
    parts = []
    if normal:
        parts.append(f"ปกติ {len(normal)} รายการ {fmt_amount(sum(_baht(e) for e in normal))}")
    if small:
        parts.append(f"ย่อย {len(small)} รายการ {fmt_amount(sum(_baht(e) for e in small))}")
    if urgent:
        parts.append(f"ด่วน {len(urgent)} รายการ {fmt_amount(sum(_baht(e) for e in urgent))}")
    return " | ".join(parts)


def _exp_edit_link(e: dict) -> str:
    """ลิงก์หน้า 'แก้ไขเอกสาร' ใน FlowAccount (เปิดเพื่อแก้ไขใบ) — ข้อ 5"""
    sc  = e.get("_support_code") or ""
    rid = e.get("documentId") or e.get("recordId") or ""
    if not (sc and rid):
        return ""
    seg = {"po": "purchase-orders", "gr": "purchases"}.get(
        e.get("_doctype", "expense"), "expenses")
    return f"https://advance.flowaccount.com/{sc}/business/{seg}/{rid}"


def _tier_badge(e: dict) -> str:
    tag = e.get("_tier_tag", "")
    if tag == "รายการย่อย":
        return "🔵 รายการย่อย"
    if tag == "รายการด่วน":
        return "🔴 รายการด่วน"
    try:
        import expense_tiers
        amt = _baht(e)
        tier = expense_tiers.get_tier(
            str(e.get("recordId") or e.get("documentId") or e.get("id") or ""), amt)
        if tier == expense_tiers.TIER_SMALL:
            return "🔵 รายการย่อย"
        if tier == expense_tiers.TIER_URGENT:
            return "🔴 รายการด่วน"
    except Exception:
        pass
    return ""


def build_bank_excel_multiday(days: list, cfg: dict, path: str) -> None:
    """สร้าง Excel จัดกลุ่มตามวันจ่าย (หลายวัน) — มีหัววัน + ยอดรวมแต่ละวัน + ยอดรวมใหญ่"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook(); ws = wb.active; ws.title = "Payment"
    _prefetch_accounts([e for d in days for e in d["items"]])
    try:
        ws.page_setup.orientation = "landscape"     # พิมพ์แนวนอน
        ws.page_setup.fitToWidth = 1
    except Exception:
        pass
    headers = ["ลำดับ", "วันครบกำหนด", "แบรนด์", "เลขที่เอกสาร", "ชื่อผู้รับ",
               "ชื่อโปรเจ็ค/รายละเอียด", "จำนวนเงิน", "สกุลเงิน", "ธนาคาร", "เลขบัญชี", "หมายเหตุ",
               "ลิงก์", "ลิงก์แก้ไขใบ"]
    AMT_COL = 7                                  # คอลัมน์ 'จำนวนเงิน'
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    thai = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]

    company = cfg.get("company_name", "")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    c = ws.cell(1, 1, f"คิวจ่ายเงิน (หลายวัน) — {company}")
    c.font = Font(name="Tahoma", size=14, bold=True, color="15803D")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    c = ws.cell(2, 1, f"วันที่ออกเอกสาร: {fmt_date(today_str())}")
    c.font = Font(name="Tahoma", size=10, color="64748B")

    r = 3
    grand = 0.0
    for di, day in enumerate(days, 1):
        items = day["items"]
        if not items:
            continue
        day_total = sum(_baht(e) for e in items)
        grand += day_total
        d = day["date"]
        tier_info = _tier_summary(items)
        # หัววัน
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(headers))
        day_label = (f"📅 วันที่ {di}  ({thai[d.weekday()]} {fmt_date(d.isoformat())})"
                     f"   —   {len(items)} รายการ   รวม {fmt_amount(day_total)} บาท")
        if tier_info:
            day_label += f"   ({tier_info})"
        cell = ws.cell(r, 1, day_label)
        cell.font = Font(name="Tahoma", size=11, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="16A34A")
        cell.alignment = Alignment(horizontal="left", vertical="center")
        # หัวตาราง
        r += 1
        for col, h in enumerate(headers, 1):
            hc = ws.cell(r, col, h)
            hc.font = Font(name="Tahoma", size=10, bold=True, color="15803D")
            hc.fill = PatternFill("solid", fgColor="DCFCE7")
            hc.alignment = Alignment(horizontal="center", vertical="center")
            hc.border = border
        # จัดกลุ่มตาม tier
        t_normal, t_small, t_urgent = _group_by_tier(items)
        has_multi = sum(1 for g in (t_normal, t_small, t_urgent) if g) > 1
        tier_groups = []
        if t_normal:
            if has_multi:
                n_total = sum(_baht(e) for e in t_normal)
                tier_groups.append(("🟢 รายการปกติ", t_normal,
                    f"🟢 รายการปกติ — {len(t_normal)} รายการ • {fmt_amount(n_total)} บาท",
                    ("DCFCE7", "15803D")))
            else:
                tier_groups.append(("", t_normal, None, None))
        if t_small:
            s_total = sum(_baht(e) for e in t_small)
            tier_groups.append(("🔵 รายการย่อย", t_small,
                f"🔵 รายการย่อย — {len(t_small)} รายการ • {fmt_amount(s_total)} บาท",
                ("DBEAFE", "1D4ED8")))
        if t_urgent:
            u_total = sum(_baht(e) for e in t_urgent)
            tier_groups.append(("🔴 รายการด่วน", t_urgent,
                f"🔴 รายการด่วน — {len(t_urgent)} รายการ • {fmt_amount(u_total)} บาท",
                ("FEE2E2", "DC2626")))
        seq = 0
        for tier_label, tier_items, sub_header, sub_colors in tier_groups:
            if sub_header:
                r += 1
                ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(headers))
                sc = ws.cell(r, 1, sub_header)
                sc.font = Font(name="Tahoma", size=10, bold=True, italic=True,
                               color=sub_colors[1])
                sc.fill = PatternFill("solid", fgColor=sub_colors[0])
                sc.alignment = Alignment(horizontal="left", vertical="center")
            for e in tier_items:
                seq += 1
                r += 1
                badge = _tier_badge(e)
                date_val = fmt_date(e.get("dueDate") or e.get("due_date") or "")
                if badge:
                    date_val = f"{date_val}\n{badge}"
                row_vals = [seq, date_val,
                            _exp_brand(e), _doc_serial(e), _vendor_name(e),
                            _exp_project(e), _amount(e), _currency_cell(e), _vendor_bank(e), _vendor_account(e),
                            _exp_remark(e), "", ""]
                for col, val in enumerate(row_vals, 1):
                    cc = ws.cell(r, col, val)
                    cc.font = Font(name="Tahoma", size=10, color="0F172A")
                    cc.border = border
                    if col == 1:
                        cc.alignment = Alignment(horizontal="center", vertical="center")
                    elif col == 2 and badge:
                        cc.alignment = Alignment(horizontal="center", vertical="center",
                                                 wrap_text=True)
                        if "ด่วน" in badge:
                            cc.font = Font(name="Tahoma", size=10, color="DC2626")
                        else:
                            cc.font = Font(name="Tahoma", size=10, color="1D4ED8")
                    elif col == AMT_COL:
                        cc.alignment = Alignment(horizontal="right", vertical="center")
                        cc.number_format = "#,##0.00"
                    else:
                        cc.alignment = Alignment(horizontal="left", vertical="center")
                link = _exp_link(e)
                if link:
                    lc = ws.cell(r, len(headers) - 1)
                    lc.value = "เปิดดูเอกสาร"
                    lc.hyperlink = link
                    lc.font = Font(name="Tahoma", size=10, color="2563EB", underline="single")
                edit = _exp_edit_link(e)
                if edit:
                    ec = ws.cell(r, len(headers))
                    ec.value = "แก้ไขใบ"
                    ec.hyperlink = edit
                    ec.font = Font(name="Tahoma", size=10, color="DC2626", underline="single")
        # ยอดรวมวัน
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=AMT_COL - 1)
        cc = ws.cell(r, 1, f"รวมวันที่ {di}")
        cc.font = Font(name="Tahoma", size=10, bold=True, color="15803D")
        cc.alignment = Alignment(horizontal="right", vertical="center")
        cc = ws.cell(r, AMT_COL, day_total)
        cc.font = Font(name="Tahoma", size=10, bold=True, color="15803D")
        cc.number_format = "#,##0.00"
        cc.alignment = Alignment(horizontal="right", vertical="center")
        r += 1   # เว้นบรรทัด

    # ยอดรวมใหญ่
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=AMT_COL - 1)
    cc = ws.cell(r, 1, f"รวมทั้งหมด {sum(len(d['items']) for d in days)} รายการ ({len([d for d in days if d['items']])} วัน)")
    cc.font = Font(name="Tahoma", size=12, bold=True, color="15803D")
    cc.fill = PatternFill("solid", fgColor="DCFCE7")
    cc.alignment = Alignment(horizontal="right", vertical="center")
    cc = ws.cell(r, AMT_COL, grand)
    cc.font = Font(name="Tahoma", size=12, bold=True, color="15803D")
    cc.fill = PatternFill("solid", fgColor="DCFCE7")
    cc.number_format = "#,##0.00"
    cc.alignment = Alignment(horizontal="right", vertical="center")

    # เตือนเมื่อมีรายการต่างสกุลเงิน
    warn = doc_currency.warning([e for d in days for e in d["items"]], _amount)
    if warn:
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(headers))
        cc = ws.cell(r, 1, warn)
        cc.font = Font(name="Tahoma", size=11, bold=True, color="DC2626")
        cc.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r].height = 18 * (warn.count("\n") + 1)

    # ความกว้างคอลัมน์ (13 คอลัมน์)
    for col, w in enumerate([7, 14, 14, 18, 30, 30, 16, 18, 14, 20, 30, 14, 14], 1):
        ws.column_dimensions[get_column_letter(col)].width = w
    wb.save(path)


def build_bank_pdf_multiday(days: list, cfg: dict, path: str) -> None:
    """สร้าง PDF จัดกลุ่มตามวันจ่าย แนวนอน (ภาษาไทย ใช้ฟอนต์ Tahoma จากระบบ)"""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (SimpleDocTemplate, Table, TableStyle,
                                    Paragraph, Spacer)
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    import os as _os

    # ลงทะเบียนฟอนต์ไทยจากระบบ
    _prefetch_accounts([e for d in days for e in d["items"]])
    fname = "THSarabun"
    for fp in [r"C:\Windows\Fonts\tahoma.ttf", r"C:\Windows\Fonts\leelawui.ttf",
               r"C:\Windows\Fonts\angsau.ttf"]:
        if _os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont(fname, fp)); break
            except Exception:
                pass
    else:
        fname = "Helvetica"

    thai = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    styles = getSampleStyleSheet()
    title_st = ParagraphStyle("t", parent=styles["Title"], fontName=fname,
                              fontSize=15, textColor=colors.HexColor("#15803d"))
    sub_st   = ParagraphStyle("s", parent=styles["Normal"], fontName=fname,
                              fontSize=9, textColor=colors.HexColor("#64748b"))
    day_st   = ParagraphStyle("d", parent=styles["Normal"], fontName=fname,
                              fontSize=11, textColor=colors.white)
    cell_st  = ParagraphStyle("c", parent=styles["Normal"], fontName=fname, fontSize=8)
    cellr_st = ParagraphStyle("cr", parent=styles["Normal"], fontName=fname,
                              fontSize=8, alignment=2)
    link_st  = ParagraphStyle("lk", parent=styles["Normal"], fontName=fname,
                              fontSize=8, alignment=1)   # กึ่งกลาง

    # แนวนอน (landscape A4) — ความกว้างใช้งานจริง ~277mm
    doc = SimpleDocTemplate(path, pagesize=landscape(A4),
                            leftMargin=10*mm, rightMargin=10*mm,
                            topMargin=10*mm, bottomMargin=10*mm)
    elems = [Paragraph(f"คิวจ่ายเงิน (หลายวัน) — {cfg.get('company_name','')}", title_st),
             Paragraph(f"วันที่ออกเอกสาร: {fmt_date(today_str())}", sub_st),
             Spacer(1, 6)]

    headers = ["#", "วันครบกำหนด", "แบรนด์", "เลขที่เอกสาร", "ชื่อผู้รับ",
               "ชื่อโปรเจ็ค/รายละเอียด", "จำนวนเงิน", "สกุลเงิน", "ธนาคาร", "เลขบัญชี", "หมายเหตุ",
               "ลิงก์", "แก้ไขใบ"]
    col_w = [8*mm, 20*mm, 17*mm, 24*mm, 32*mm, 32*mm, 22*mm, 18*mm, 18*mm, 26*mm, 24*mm, 15*mm, 15*mm]
    # ให้เลขลำดับอยู่กึ่งกลาง ไม่ตัดบรรทัด (เลข 2 หลักขึ้นไปอยู่บรรทัดเดียว)
    num_st = ParagraphStyle("num", parent=cell_st, alignment=1)
    grand = 0.0

    tier_sub_st = ParagraphStyle("ts", parent=styles["Normal"], fontName=fname,
                                  fontSize=9, textColor=colors.white)

    for di, day in enumerate(days, 1):
        items = day["items"]
        if not items:
            continue
        day_total = sum(_baht(e) for e in items)
        grand += day_total
        d = day["date"]
        tier_info = _tier_summary(items)
        day_label = (f"วันที่ {di}  ({thai[d.weekday()]} {fmt_date(d.isoformat())})  —  "
                     f"{len(items)} รายการ   รวม {fmt_amount(day_total)} บาท")
        if tier_info:
            day_label += f"   ({tier_info})"
        hdr = Table([[Paragraph(day_label, day_st)]],
            colWidths=[sum(col_w)])
        hdr.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#16a34a")),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 6),
                                 ("TOPPADDING", (0, 0), (-1, -1), 4),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        elems.append(hdr)

        data = [[Paragraph(h, link_st if h in ("ลิงก์", "แก้ไขใบ") else cell_st)
                 for h in headers]]
        style_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcfce7")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ]
        t_normal, t_small, t_urgent = _group_by_tier(items)
        has_multi = sum(1 for g in (t_normal, t_small, t_urgent) if g) > 1
        tier_groups = []
        if t_normal:
            if has_multi:
                n_total = sum(_baht(e) for e in t_normal)
                tier_groups.append(("🟢 รายการปกติ", t_normal,
                    f"🟢 รายการปกติ — {len(t_normal)} รายการ • {fmt_amount(n_total)} บาท",
                    "#15803d"))
            else:
                tier_groups.append(("", t_normal, None, None))
        if t_small:
            s_total = sum(_baht(e) for e in t_small)
            tier_groups.append(("🔵 รายการย่อย", t_small,
                f"🔵 รายการย่อย — {len(t_small)} รายการ • {fmt_amount(s_total)} บาท",
                "#1d4ed8"))
        if t_urgent:
            u_total = sum(_baht(e) for e in t_urgent)
            tier_groups.append(("🔴 รายการด่วน", t_urgent,
                f"🔴 รายการด่วน — {len(t_urgent)} รายการ • {fmt_amount(u_total)} บาท",
                "#dc2626"))
        seq = 0
        for tier_label, tier_items, sub_hdr, sub_color in tier_groups:
            if sub_hdr:
                row_idx = len(data)
                data.append([Paragraph(sub_hdr, tier_sub_st)] + [""] * (len(headers) - 1))
                style_cmds.append(("SPAN", (0, row_idx), (-1, row_idx)))
                style_cmds.append(("BACKGROUND", (0, row_idx), (-1, row_idx),
                                   colors.HexColor(sub_color)))
            for e in tier_items:
                seq += 1
                link = _exp_link(e)
                link_para = (Paragraph(f'<link href="{link}"><font color="#2563eb"><u>เปิดดู</u></font></link>',
                                       link_st)
                             if link else Paragraph("-", link_st))
                edit = _exp_edit_link(e)
                edit_para = (Paragraph(f'<link href="{edit}"><font color="#dc2626"><u>แก้ไข</u></font></link>',
                                       link_st)
                             if edit else Paragraph("-", link_st))
                badge = _tier_badge(e)
                date_text = fmt_date(e.get("dueDate") or e.get("due_date") or "")
                if badge:
                    b_color = "#dc2626" if "ด่วน" in badge else "#1d4ed8"
                    date_text += f'<br/><font color="{b_color}" size="7">{badge}</font>'
                data.append([
                    Paragraph(str(seq), num_st),
                    Paragraph(date_text, cell_st),
                    Paragraph(_exp_brand(e), cell_st),
                    Paragraph(_doc_serial(e), cell_st),
                    Paragraph(_vendor_name(e), cell_st),
                    Paragraph(_exp_project(e), cell_st),
                    Paragraph(fmt_amount(_amount(e)), cellr_st),
                    Paragraph(_currency_pdf(e), cell_st),
                    Paragraph(_vendor_bank(e), cell_st),
                    Paragraph(_vendor_account(e), cell_st),
                    Paragraph(_exp_remark(e), cell_st),
                    link_para,
                    edit_para,
                ])
        last_row = len(data)
        data.append([Paragraph("รวมวันนี้", cellr_st), "", "", "", "", "",
                     Paragraph(fmt_amount(day_total), cellr_st), "", "", "", "", "", ""])
        style_cmds.append(("SPAN", (0, last_row), (5, last_row)))
        style_cmds.append(("BACKGROUND", (0, last_row), (-1, last_row), colors.HexColor("#f1f5f9")))
        t = Table(data, colWidths=col_w, repeatRows=1)
        t.setStyle(TableStyle(style_cmds))
        elems.append(t)
        elems.append(Spacer(1, 8))

    elems.append(Paragraph(
        f"รวมทั้งหมด {sum(len(d['items']) for d in days)} รายการ  •  "
        f"{fmt_amount(grand)} บาท", title_st))
    warn = doc_currency.warning([e for d in days for e in d["items"]], _amount)
    if warn:
        elems.append(Paragraph(warn.replace("⚠", "(!)").replace("\n", "<br/>"), ParagraphStyle(
            "warn", parent=cell_st, fontSize=11, textColor=colors.HexColor("#dc2626"))))
    doc.build(elems)


_GH_HEADERS = {"Accept": "application/vnd.github+json", "User-Agent": "KCash-Queue"}


def upload_html_github(html: str, token: str) -> str:
    """อัป HTML เป็น secret gist บน GitHub → คืนลิงก์ถาวร (ไม่หมดอายุ) เปิดบนมือถือได้
    ต้องมี token ที่มีสิทธิ์ 'gist'. render ผ่าน githack CDN (เร็ว)
    """
    import requests
    h = dict(_GH_HEADERS); h["Authorization"] = f"token {token}"
    r = requests.post(
        "https://api.github.com/gists",
        headers=h,
        json={"public": False,
              "description": "KCash Queue",
              "files": {"kcash_queue.html": {"content": html}}},
        timeout=40,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"GitHub {r.status_code}: {r.text[:160]}")
    data = r.json()
    owner = (data.get("owner") or {}).get("login", "")
    gid = data["id"]
    # statically.io = CDN render gist เร็ว ไม่มีหน้าเตือน
    sta = f"https://cdn.statically.io/gist/{owner}/{gid}/raw/kcash_queue.html"
    try:
        t = requests.get(sta, timeout=8, headers={"User-Agent": "KCash"})
        if t.ok and "<html" in t.text.lower():
            return sta
    except Exception:
        pass
    # statically ล่ม → ใช้ githack แทน (ยังเปิดได้ แต่มีหน้าเตือนรอบแรก)
    return f"https://gistcdn.githack.com/{owner}/{gid}/raw/kcash_queue.html"


def delete_all_kcash_gists(token: str) -> int:
    """ลบ gist ของ KCash (description == 'KCash Queue') ทั้งหมด → คืนจำนวนที่ลบ
    ลิงก์ Export Link เก่าทั้งหมดจะใช้งานไม่ได้หลังลบ
    """
    import requests
    h = dict(_GH_HEADERS); h["Authorization"] = f"token {token}"
    deleted = 0
    page = 1
    while True:
        r = requests.get(f"https://api.github.com/gists?per_page=100&page={page}",
                         headers=h, timeout=30)
        if not r.ok:
            break
        items = r.json()
        if not items:
            break
        for g in items:
            if (g.get("description") or "") == "KCash Queue":
                d = requests.delete(f"https://api.github.com/gists/{g['id']}",
                                    headers=h, timeout=20)
                if d.status_code == 204:
                    deleted += 1
        if len(items) < 100:
            break
        page += 1
    return deleted


def upload_html_temp(html: str, hours: str = "72h") -> str:
    """อัป HTML ขึ้น litterbox (ฝากชั่วคราว ฟรี) → คืนลิงก์สุ่มที่หมดอายุเอง
    hours: '1h' | '12h' | '24h' | '72h'  (สูงสุด 72 ชม.)
    เปิดบนมือถือได้ (render เป็นหน้าเว็บ) ลิงก์สุ่มเดาไม่ได้
    """
    import requests
    r = requests.post(
        "https://litterbox.catbox.moe/resources/internals/api.php",
        data={"reqtype": "fileupload", "time": hours},
        files={"fileToUpload": ("kcash_queue.html", html.encode("utf-8"), "text/html")},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=60,
    )
    r.raise_for_status()
    url = r.text.strip()
    if not url.startswith("http"):
        raise RuntimeError(url or "อัปโหลดไม่สำเร็จ")
    return url


def build_simple_table_pdf(path: str, title: str, headers: list, rows: list) -> None:
    """สร้าง PDF ตารางง่าย ๆ (ภาษาไทย) จาก headers + rows — ใช้ทั่วไป"""
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    import os as _os
    fname = "THSarabun"
    for fp in [r"C:\Windows\Fonts\tahoma.ttf", r"C:\Windows\Fonts\leelawui.ttf"]:
        if _os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont(fname, fp)); break
            except Exception:
                pass
    else:
        fname = "Helvetica"
    title_st = ParagraphStyle("t", fontName=fname, fontSize=14, spaceAfter=6)
    cell_st = ParagraphStyle("c", fontName=fname, fontSize=8)
    doc = SimpleDocTemplate(path, pagesize=landscape(A4),
                            leftMargin=10*mm, rightMargin=10*mm,
                            topMargin=10*mm, bottomMargin=10*mm)
    data = [[Paragraph(str(h), cell_st) for h in headers]]
    for r in rows:
        data.append([Paragraph(str(c), cell_st) for c in r])
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcfce7")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("FONTNAME", (0, 0), (-1, -1), fname),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
    ]))
    doc.build([Paragraph(title, title_st), Spacer(1, 4), t])


def _public_account(e: dict) -> str:
    """ลิงก์แชร์เปิดได้จากภายนอก — ไม่เติมเลขบัญชีจากหน้าบัญชีซัพพลายเออร์/ผู้ติดต่อ"""
    return str(e.get("contactBankAccount") or e.get("bankAccount") or e.get("bankAccountNumber") or "")


def build_bank_html_multiday(days: list, cfg: dict) -> str:
    """สร้างหน้า HTML (เหมือน PDF) สำหรับเปิดในเบราว์เซอร์ — คืน HTML string"""
    import html as _html

    thai = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]
    company = _html.escape(cfg.get("company_name", ""))
    headers = ["#", "วันครบกำหนด", "แบรนด์", "เลขที่เอกสาร", "ชื่อผู้รับ",
               "ชื่อโปรเจ็ค/รายละเอียด", "จำนวนเงิน", "สกุลเงิน", "ธนาคาร", "เลขบัญชี", "หมายเหตุ",
               "ลิงก์", "ลิงก์แก้ไขใบ"]
    _prefetch_accounts([e for d in days for e in d["items"]])

    def esc(x):
        return _html.escape(str(x or ""))

    parts = ["""<!DOCTYPE html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>คิวจ่ายเงิน — KCash</title>
<style>
*{box-sizing:border-box}
body{font-family:'Segoe UI','Tahoma','Noto Sans Thai',sans-serif;margin:0;padding:24px;
     background:#f1f5f9;color:#0f172a;}
.wrap{max-width:1400px;margin:0 auto;background:white;padding:24px 28px;border-radius:10px;
      box-shadow:0 1px 6px rgba(0,0,0,.08);}
h1{color:#15803d;font-size:22px;margin:0 0 4px;}
.sub{color:#64748b;font-size:13px;margin-bottom:18px;}
.daybar{background:#16a34a;color:white;font-weight:700;font-size:14px;
        padding:8px 14px;border-radius:6px 6px 0 0;margin-top:18px;}
table{width:100%;border-collapse:collapse;font-size:13px;}
th{background:#dcfce7;color:#15803d;font-weight:700;padding:7px 8px;border:1px solid #cbd5e1;}
td{padding:6px 8px;border:1px solid #e2e8f0;vertical-align:top;}
td.num,td.amt{text-align:right;white-space:nowrap;}
td.ctr{text-align:center;white-space:nowrap;}
tr:nth-child(even) td{background:#f8fafc;}
.daytotal td{background:#f1f5f9;font-weight:700;color:#15803d;}
.grand{margin-top:20px;text-align:right;font-size:16px;font-weight:800;color:#15803d;
       background:#dcfce7;padding:12px 16px;border-radius:8px;}
a.lk{color:#2563eb;text-decoration:none;font-weight:600;}
a.lk:hover{text-decoration:underline;}
.badge-s{display:inline-block;background:#dbeafe;color:#1d4ed8;font-size:10px;font-weight:700;
          padding:1px 6px;border-radius:8px;margin-top:2px;}
.badge-u{display:inline-block;background:#fee2e2;color:#dc2626;font-size:10px;font-weight:700;
          padding:1px 6px;border-radius:8px;margin-top:2px;}
@media print{body{background:white;padding:0}.wrap{box-shadow:none}}
</style></head><body><div class="wrap">"""]
    parts.append(f"<h1>คิวจ่ายเงิน (หลายวัน) — {company}</h1>")
    parts.append(f"<div class='sub'>วันที่ออกเอกสาร: {esc(fmt_date(today_str()))}</div>")

    grand = 0.0
    ncols = len(headers)
    for di, day in enumerate(days, 1):
        items = day["items"]
        if not items:
            continue
        day_total = sum(_baht(e) for e in items)
        grand += day_total
        d = day["date"]
        tier_info = _tier_summary(items)
        tier_part = f" &nbsp;({esc(tier_info)})" if tier_info else ""
        parts.append(
            f"<div class='daybar'>วันที่ {di} ({thai[d.weekday()]} {esc(fmt_date(d.isoformat()))}) "
            f"— {len(items)} รายการ &nbsp;รวม {esc(fmt_amount(day_total))} บาท{tier_part}</div>")
        parts.append("<table><thead><tr>"
                     + "".join(f"<th>{esc(h)}</th>" for h in headers)
                     + "</tr></thead><tbody>")
        normal, small, urgent = _group_by_tier(items)
        has_multi = sum(1 for g in (normal, small, urgent) if g) > 1
        seq = 0
        for group, label, bg_color in [
            (normal, "รายการปกติ" if has_multi else None, "#dcfce7"),
            (small, "รายการย่อย", "#dbeafe"),
            (urgent, "รายการด่วน", "#fee2e2"),
        ]:
            if not group:
                continue
            if label:
                grp_total = sum(_baht(e) for e in group)
                parts.append(
                    f"<tr><td colspan='{ncols}' style='background:{bg_color};"
                    f"font-weight:700;font-style:italic;padding:6px 14px;'>"
                    f"▸ {esc(label)} ({len(group)} รายการ รวม {esc(fmt_amount(grp_total))} บาท)"
                    f"</td></tr>")
            for e in group:
                seq += 1
                link = _exp_link(e)
                link_html = (f"<a class='lk' href='{esc(link)}' target='_blank'>เปิดดู</a>"
                             if link else "-")
                edit = _exp_edit_link(e)
                edit_html = (f"<a class='lk' style='color:#dc2626' href='{esc(edit)}' "
                             f"target='_blank'>แก้ไขใบ</a>" if edit else "-")
                badge = _tier_badge(e)
                badge_html = ""
                if badge:
                    cls = "badge-u" if "ด่วน" in badge else "badge-s"
                    badge_html = f"<br><span class='{cls}'>{esc(badge)}</span>"
                parts.append(
                    "<tr>"
                    f"<td class='ctr'>{seq}</td>"
                    f"<td class='ctr'>{esc(fmt_date(e.get('dueDate') or e.get('due_date') or ''))}{badge_html}</td>"
                    f"<td>{esc(_exp_brand(e))}</td>"
                    f"<td>{esc(_doc_serial(e))}</td>"
                    f"<td>{esc(_vendor_name(e))}</td>"
                    f"<td>{esc(_exp_project(e))}</td>"
                    f"<td class='amt'>{esc(fmt_amount(_amount(e)))}</td>"
                    f"<td>{_currency_html(e, esc)}</td>"
                    f"<td>{esc(_vendor_bank(e))}</td>"
                    f"<td>{esc(_public_account(e))}</td>"
                    f"<td>{esc(_exp_remark(e))}</td>"
                    f"<td class='ctr'>{link_html}</td>"
                    f"<td class='ctr'>{edit_html}</td>"
                    "</tr>")
        parts.append(
            f"<tr class='daytotal'><td colspan='6' style='text-align:right'>รวมวันที่ {di}</td>"
            f"<td class='amt'>{esc(fmt_amount(day_total))}</td><td colspan='6'></td></tr>")
        parts.append("</tbody></table>")

    n_items = sum(len(d["items"]) for d in days)
    n_days = len([d for d in days if d["items"]])
    parts.append(f"<div class='grand'>รวมทั้งหมด {n_items} รายการ ({n_days} วัน) &nbsp;•&nbsp; "
                 f"{esc(fmt_amount(grand))} บาท</div>")
    warn = doc_currency.warning([e for d in days for e in d["items"]], _amount)
    if warn:
        parts.append(f"<div style='margin-top:8px;color:#dc2626;font-weight:700;white-space:pre-line'>{esc(warn)}</div>")
    parts.append("</div></body></html>")
    return "".join(parts)


def build_log_pdf(rows: list, cols: list, title: str, path: str) -> None:
    """สร้าง PDF ของ Log (แก้ไขไม่ได้) ไว้ดูย้อนหลัง — แนวตั้ง ภาษาไทย
    rows: list of dict, cols: [(key, header), ...]
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (SimpleDocTemplate, Table, TableStyle,
                                    Paragraph, Spacer)
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    import os as _os

    fname = "THSarabun"
    for fp in [r"C:\Windows\Fonts\tahoma.ttf", r"C:\Windows\Fonts\leelawui.ttf"]:
        if _os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont(fname, fp)); break
            except Exception:
                pass
    else:
        fname = "Helvetica"

    styles = getSampleStyleSheet()
    title_st = ParagraphStyle("t", parent=styles["Title"], fontName=fname,
                              fontSize=15, textColor=colors.HexColor("#15803d"))
    sub_st = ParagraphStyle("s", parent=styles["Normal"], fontName=fname,
                            fontSize=9, textColor=colors.HexColor("#64748b"))
    cell_st = ParagraphStyle("c", parent=styles["Normal"], fontName=fname, fontSize=8)
    head_st = ParagraphStyle("h", parent=styles["Normal"], fontName=fname,
                             fontSize=8, textColor=colors.HexColor("#15803d"))

    doc = SimpleDocTemplate(path, pagesize=A4,
                            leftMargin=10 * mm, rightMargin=10 * mm,
                            topMargin=10 * mm, bottomMargin=10 * mm)
    elems = [Paragraph(title, title_st),
             Paragraph(f"พิมพ์เมื่อ {fmt_date(today_str())} • {len(rows)} รายการ", sub_st),
             Spacer(1, 6)]

    headers = [c[1] for c in cols]
    keys = [c[0] for c in cols]
    # กว้างคอลัมน์: คอลัมน์สุดท้าย (รายละเอียด) กว้างสุด
    n = len(cols)
    avail = 190
    base_w = 26
    last_w = avail - base_w * (n - 1)
    col_w = [base_w * mm] * (n - 1) + [max(40, last_w) * mm]

    data = [[Paragraph(h, head_st) for h in headers]]
    for r in rows:
        line = []
        for k in keys:
            v = r.get(k, "")
            if k == "time" and v:
                v = str(v).replace("T", " ")
            line.append(Paragraph(str(v), cell_st))
        data.append(line)

    t = Table(data, colWidths=col_w, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dcfce7")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
    ]))
    elems.append(t)
    doc.build(elems)


def _vendor_name(exp: dict) -> str:
    return (
        exp.get("contactName")
        or exp.get("vendorName")
        or exp.get("contactCode")
        or exp.get("supplierName")
        or ""
    )


def _vendor_account(exp: dict) -> str:
    """เลขบัญชีผู้รับ — จากหน้าบัญชีซัพพลายเออร์ / ผู้ติดต่อใน FlowAccount เท่านั้น (ดู payee_bank.py)"""
    try:
        import payee_bank
        return payee_bank.lookup(exp)
    except Exception:
        return ""


def _vendor_bank(exp: dict) -> str:
    """ธนาคารของบัญชีผู้รับ (ดู payee_bank.py)"""
    try:
        import payee_bank
        return payee_bank.lookup_bank(exp)
    except Exception:
        return ""


def _prefetch_accounts(expenses: list) -> None:
    try:
        import payee_bank
        payee_bank.prefetch(expenses)
    except Exception:
        pass
    try:
        doc_currency.prefetch(expenses)
    except Exception:
        pass


def _exp_project(exp: dict) -> str:
    """ชื่อโปรเจ็ค + รายละเอียด (สำหรับคอลัมน์ 'ชื่อโปรเจ็ค/รายละเอียด')"""
    proj = str(exp.get("projectName") or "").strip()
    detail = ""
    items = exp.get("items") or []
    if items:
        it = items[0]
        detail = str(it.get("description") or it.get("nameLocal")
                     or it.get("nameForeign") or "").strip()
    if not detail:
        detail = str(exp.get("_detail") or exp.get("detail") or "").strip()
    parts = [p for p in (proj, detail) if p]
    return " / ".join(parts)


def _currency_cell(e: dict) -> str:
    """สกุลเงิน + เรตในวงเล็บบรรทัดล่าง (Excel)"""
    rate = doc_currency.rate_text(e)
    return doc_currency.label(e) + (f"\n({rate})" if rate else "")


def _currency_pdf(e: dict) -> str:
    rate = doc_currency.rate_text(e)
    text = doc_currency.label(e).replace("⚠", "(!)")
    return text + (f"<br/><font size='6' color='#64748b'>({rate})</font>" if rate else "")


def _currency_html(e: dict, esc) -> str:
    rate = doc_currency.rate_text(e)
    small = f"<br><span style='font-size:11px;color:#64748b'>({esc(rate)})</span>" if rate else ""
    return esc(doc_currency.label(e)) + small


def _baht(exp: dict) -> float:
    """ยอดเป็นบาท — ใช้กับยอดรวมและวงเงินต่อวัน"""
    return doc_currency.baht(exp, _amount(exp))


def _amount(exp: dict) -> float:
    for key in ("grandTotal", "totalAmount", "total", "amount", "amountDue"):
        val = exp.get(key)
        if val is not None:
            try:
                return float(val)
            except (TypeError, ValueError):
                pass
    return 0.0


def _doc_serial(exp: dict) -> str:
    return (exp.get("documentSerial") or exp.get("documentNumber")
            or exp.get("referenceNumber") or str(exp.get("recordId") or exp.get("documentId") or ""))


# ───────────────────── Line message ─────────────────────

def build_line_message(paid_expenses: list, payment_date: str, cfg: dict) -> str:
    company = cfg.get("company_name", "บริษัท")
    lines = [
        f"✅ สรุปการจ่ายเงิน — {company}",
        f"📅 วันที่จ่าย: {fmt_date(payment_date)}",
        f"📦 จำนวนรายการ: {len(paid_expenses)} รายการ",
        "",
    ]

    total = 0.0
    for exp in paid_expenses:
        amt = _amount(exp)
        total += _baht(exp)
        vendor = _vendor_name(exp) or "(ไม่ระบุ)"
        doc_no = _doc_serial(exp)
        due = fmt_date(exp.get("dueDate") or exp.get("due_date") or "")
        lines.append(f"• {vendor}  |  {fmt_amount(amt)}{doc_currency.suffix(exp) or ' บาท'}  |  ครบ {due}  |  #{doc_no}")

    lines += [
        "",
        f"💰 รวมทั้งสิ้น: {fmt_amount(total)} บาท",
        "—" * 30,
    ]
    return "\n".join(lines)


# ───────────────────── Statement parser ─────────────────────

def parse_statement_csv(content: str) -> list[dict]:
    """
    รับ CSV statement จากธนาคาร (SCB / KTB / BBL / Kbank).
    ลอง detect column ให้อัตโนมัติ.
    Returns list of { date, description, debit, credit, balance }
    """
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)

    # หา header row
    header_idx = 0
    for i, row in enumerate(rows):
        joined = " ".join(row).lower()
        if any(k in joined for k in ["date", "วัน", "debit", "credit", "withdraw", "deposit", "รายการ"]):
            header_idx = i
            break

    headers = [h.strip().lower() for h in rows[header_idx]]

    col = {
        "date": _find_col(headers, ["date", "วันที่", "transaction date", "txn date"]),
        "desc": _find_col(headers, ["description", "รายการ", "detail", "particulars", "narrative"]),
        "debit": _find_col(headers, ["debit", "withdraw", "ถอน", "จ่าย", "payment"]),
        "credit": _find_col(headers, ["credit", "deposit", "ฝาก", "รับ", "receipt"]),
        "balance": _find_col(headers, ["balance", "ยอดคงเหลือ", "คงเหลือ"]),
        "amount": _find_col(headers, ["amount", "จำนวน", "ยอดเงิน"]),
    }

    result = []
    for row in rows[header_idx + 1:]:
        if len(row) < 2:
            continue
        get = lambda c: row[c].strip() if c is not None and c < len(row) else ""
        debit = _parse_number(get(col["debit"]) or get(col["amount"]))
        credit = _parse_number(get(col["credit"]))
        result.append({
            "date": get(col["date"]),
            "description": get(col["desc"]),
            "debit": debit,
            "credit": credit,
            "balance": _parse_number(get(col["balance"])),
            "raw": row,
        })

    return [r for r in result if r["description"] or r["debit"] or r["credit"]]


def _find_col(headers: list, candidates: list) -> int | None:
    for c in candidates:
        for i, h in enumerate(headers):
            if c in h:
                return i
    return None


def _parse_number(s: str) -> float:
    s = re.sub(r"[,\s฿$]", "", s or "")
    try:
        return float(s)
    except ValueError:
        return 0.0


# ───────────────────── Auto-match ─────────────────────

def match_statements(statements: list[dict], expenses: list[dict]) -> dict:
    """
    จับคู่ statement กับ expense โดยเปรียบเทียบ:
    1. ยอดเงินตรง (debit = totalAmount)
    2. ชื่อ vendor คล้ายกัน
    Returns: { expense_id: statement_row }
    """
    matched = {}
    used_stmt_indices = set()

    for exp in expenses:
        exp_id = str(exp.get("recordId") or exp.get("documentId") or exp.get("id") or "")
        exp_amount = _amount(exp)
        vendor = _vendor_name(exp).lower()

        best_score = 0.0
        best_idx = None

        for i, stmt in enumerate(statements):
            if i in used_stmt_indices:
                continue
            stmt_amount = stmt["debit"] or stmt["credit"]
            if stmt_amount == 0:
                continue

            # score: amount match (0-0.6) + name similarity (0-0.4)
            amount_score = 0.6 if abs(stmt_amount - exp_amount) < 1.0 else 0.0
            name_score = 0.0
            if vendor and stmt["description"]:
                name_score = 0.4 * SequenceMatcher(
                    None, vendor, stmt["description"].lower()
                ).ratio()

            score = amount_score + name_score
            if score > best_score and score >= 0.5:
                best_score = score
                best_idx = i

        if best_idx is not None:
            matched[exp_id] = statements[best_idx]
            used_stmt_indices.add(best_idx)

    return matched
