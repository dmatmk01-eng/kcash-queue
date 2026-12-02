"""
PO Match — อ่านใบวางบิล/ใบกำกับของซัพพลายเออร์ → จับคู่ใบสั่งซื้อ (PO) → เตรียมข้อมูลสร้าง EXP

ไฟล์นี้เป็นส่วนคำนวณล้วน ๆ (ไม่มีหน้าจอ ไม่เรียกอินเทอร์เน็ต)
1) อ่านเอกสาร : parse_billing / parse_invoice จากบรรทัด OCR
2) จับคู่     : เลข PO บนใบกำกับ (ทนอ่านเพี้ยน 1-2 ตัว) → ไม่มีใบกำกับค่อยดูยอดเทียบ PO ของผู้ขายรายนั้น
3) รองรับส่งของหลายรอบ : 1 PO ออก EXP ได้หลายใบ — ดูยอดที่ออกไปแล้ว/คงเหลือ และเลือกจำนวนที่ส่งรอบนี้
4) สร้างข้อมูล EXP : คัดลอกผู้ขาย/รายการจาก PO + รหัสบัญชีจาก EXP เดิม

หลักปลอดภัย: ไม่แน่ใจ = ไม่ติ๊กให้ ต้องให้ผู้ใช้ยืนยันเอง
"""
import os
import re
import io
from datetime import date, timedelta
from itertools import combinations

from bank_slip import _name_score

AMOUNT_TOL = 1.0          # ยอมให้ต่างเพราะปัดเศษ (บาท)
NO_INVOICE_DAYS = 180     # ไม่มีใบกำกับ: เดา PO จากยอดเฉพาะที่ออกไม่เกินกี่วันก่อนบิล

# สถานะแถว
READY = "ready"           # พร้อมสร้าง
CONFIRM = "confirm"       # น่าจะใช่ ให้ผู้ใช้ตรวจก่อน
ITEMS = "items"           # รู้ PO แล้ว แต่ต้องเลือกรายการ/จำนวนที่ส่งรอบนี้
PICK = "pick"             # ยังไม่รู้ว่าเป็น PO ไหน
EXISTS = "exists"         # มี EXP ของยอดนี้แล้ว
OVER = "over"             # ยอดเกินยอดคงเหลือของ PO
BLOCK = "block"           # สร้างอัตโนมัติไม่ได้ (เหตุผลใน note)


# ═════════════ อ่านไฟล์ ═════════════

def load_pages(paths: list) -> list:
    """รูป/PDF → [{name, image(PIL RGB)}]  (PDF แตกเป็นหน้า)"""
    from PIL import Image, ImageOps
    pages = []
    for path in paths:
        name = os.path.basename(path)
        if path.lower().endswith(".pdf"):
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(path)
            try:
                for i in range(len(pdf)):
                    im = pdf[i].render(scale=2.5).to_pil().convert("RGB")
                    label = name if len(pdf) == 1 else f"{os.path.splitext(name)[0]}_หน้า{i+1}.pdf"
                    pages.append({"name": label, "image": im})
            finally:
                pdf.close()
        else:
            im = Image.open(path)
            im = ImageOps.exif_transpose(im).convert("RGB")
            pages.append({"name": name, "image": im})
    return pages


def page_jpeg(image, max_side: int = 2200) -> bytes:
    """รูปสำหรับแนบเข้า FlowAccount (ย่อไม่ให้ใหญ่เกิน)"""
    im = image
    if max(im.size) > max_side:
        k = max_side / max(im.size)
        im = im.resize((int(im.width * k), int(im.height * k)))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def ocr_lines(image) -> list:
    """OCR ภาษาไทย → [{t, s, x0, y0, x1, y1}] — RuntimeError ถ้าใช้ OCR ไม่ได้"""
    import numpy as np
    import slip_ocr
    engine = slip_ocr._get_thai_engine()
    if engine is None:
        raise RuntimeError("ใช้ OCR ภาษาไทยไม่ได้: " + str(slip_ocr._TH_ENGINE_ERR or ""))
    return slip_ocr._run_lines(engine, np.array(image))


# ═════════════ แปลงข้อความ ═════════════

_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?!\d)")
_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4}|\d{2})(?!\d)")
_DIGITISH = {"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1",
             "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2"}


def _amounts(text: str) -> list:
    return [float((a + "." + b).replace(",", "")) for a, b in _AMOUNT.findall(text or "")]


def _to_date(d, m, y) -> str:
    d, m, y = int(d), int(m), int(y)
    if y < 100:
        y += 2500                       # 69 → 2569
    if y >= 2400:
        y -= 543
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return ""


def _dates(text: str) -> list:
    return [x for x in (_to_date(*g) for g in _DATE.findall(text or "")) if x]


def _norm_billno(s: str) -> str:
    s = re.sub(r"\s+", "", s or "")
    m = re.match(r"^[1Il|]?V(\d{6,})$", s)       # OCR มักทำ 'I' หาย/อ่านเป็น 1
    return "IV" + m.group(1) if m else s


def _rows_by_y(lines: list) -> list:
    """จัดบรรทัด OCR ที่อยู่ระดับเดียวกันเป็นแถว"""
    if not lines:
        return []
    heights = sorted(d["y1"] - d["y0"] for d in lines)
    tol = max(6.0, heights[len(heights) // 2] * 0.6)
    rows = []
    for d in sorted(lines, key=lambda d: (d["y0"] + d["y1"]) / 2):
        yc = (d["y0"] + d["y1"]) / 2
        if rows and abs(yc - rows[-1]["y"]) <= tol:
            rows[-1]["cells"].append(d)
            rows[-1]["y"] = (rows[-1]["y"] + yc) / 2
        else:
            rows.append({"y": yc, "cells": [d]})
    for r in rows:
        r["cells"].sort(key=lambda d: d["x0"])
    return rows


def _supplier(lines: list, own_names: list) -> str:
    for d in sorted(lines, key=lambda d: d["y0"]):
        t = d["t"]
        if ("บริษัท" in t or "ห้างหุ้นส่วน" in t or "บจก" in t or "หจก" in t):
            if "ชื่อลูกค้า" in t or any(_name_score(t, n) >= 0.75 for n in own_names if n):
                continue
            return re.sub(r"\s*\((สำนักงานใหญ่|สาขา[^)]*)\)\s*", "", t).strip()
    return ""


def parse_billing(lines: list, size=None, own_names: list = None) -> dict:
    """ใบวางบิล → {supplier, bill_no, bill_date, receive_date, rows, total}"""
    width = (size or (max((d["x1"] for d in lines), default=1), 0))[0] or 1
    rows, others, last_y = [], [], 0
    for r in _rows_by_y(lines):
        text = " ".join(c["t"] for c in r["cells"])
        ds, amts = _dates(text), _amounts(text)
        # บางทีทับ '/' ถูกอ่านเป็นเลข (15710/2569) — มีวันครบกำหนดอีกช่องก็ถือว่าเป็นแถวรายการ
        if ds and amts:
            billno = ""
            for c in r["cells"]:
                t = c["t"].replace(" ", "")
                if c["x0"] < width * 0.45 and sum(ch.isdigit() for ch in t) >= 5 and not _DATE.search(t) \
                        and not re.search(r"\d{4,}/", t) and not _AMOUNT.search(t):
                    billno = _norm_billno(t)
                    break
            rows.append({"inv_no": billno, "date": ds[0] if len(ds) > 1 else "",
                         "due": ds[-1], "amount": amts[-1]})
            last_y = r["y"]
        else:
            others.append((r["y"], text, amts))

    total = 0.0
    s = round(sum(x["amount"] for x in rows), 2)
    for y, _t, amts in others:
        if y > last_y:
            for a in amts:
                if abs(a - s) <= 0.01:
                    total = a
                elif not total and a > total:
                    total = a

    head = " ".join(d["t"] for d in sorted(lines, key=lambda d: d["y0"])[:20])
    m = re.search(r"[A-Z]{1,4}\s?\d{4}\s?-\s?\d{3,6}", head)
    bill_no = m.group(0).replace(" ", "") if m else ""
    first_y = None
    head_dates = []
    for d in sorted(lines, key=lambda d: d["y0"]):
        ds = _dates(d["t"])
        if ds:
            head_dates = ds
            first_y = d["y0"]
            break
    bill_date = head_dates[0] if head_dates and (not rows or first_y < last_y) else ""

    return {"supplier": _supplier(lines, own_names or []), "bill_no": bill_no, "bill_date": bill_date,
            "receive_date": _receive_date(lines, width, last_y), "rows": rows, "total": total}


def _receive_date(lines: list, width: float, below_y: float) -> str:
    """วันที่ 'ผู้รับวางบิล' (ช่องกลางด้านล่าง มักเขียนด้วยมือ) — อ่านได้ก็เติมให้ ไม่แน่ใจคืน ''"""
    for d in sorted(lines, key=lambda d: d["y0"]):
        if d["y0"] <= below_y or not (width * 0.28 <= d["x0"] <= width * 0.62):
            continue
        t = d["t"]
        if "วัน" not in t and "ว" != t[:1]:
            continue
        ds = _dates(t)
        if ds:
            return ds[0]
        digits = re.sub(r"\D", "", t)
        if len(digits) == 6:                      # 11 11 69
            v = _to_date(digits[:2], digits[2:4], digits[4:])
            if v:
                return v
    return ""


_PO_RAW = re.compile(r"P\s*[O0Q]\s*([0-9OoDQIl|SsBZz]{9,11})")


def parse_invoice(lines: list) -> dict:
    """ใบกำกับ/ใบส่งของ (แผ่นใน) → {inv_no, date, po_raw, total}"""
    ordered = sorted(lines, key=lambda d: d["y0"])
    text = " ".join(d["t"] for d in ordered)
    po_raw = ""
    for d in ordered:
        m = _PO_RAW.search(d["t"].replace("-", " "))
        if m:
            po_raw = "PO" + "".join(_DIGITISH.get(c, c) for c in m.group(1))
            break
    inv = re.search(r"(?<![A-Z])[1Il|]?V\s?\d{7,10}(?!\d)", text)
    ds = _dates(text)
    return {"inv_no": _norm_billno(inv.group(0)) if inv else "", "date": ds[0] if ds else "",
            "po_raw": po_raw, "total": _invoice_total(ordered)}


def _invoice_total(ordered: list) -> float:
    """ยอดรวมทั้งสิ้นบนใบกำกับ (ระวังหยิบ 'จำนวนชิ้น' เช่น 6,000.00 มาเป็นยอด)
    1) หายอดที่เท่ากับ ก่อนภาษี + ภาษี 7%   2) ไม่มีภาษี → ยอดล่างสุดทางขวาของหน้า"""
    found = [(a, d) for d in ordered for a in _amounts(d["t"])]
    if not found:
        return 0.0
    values = sorted({a for a, _ in found if a > 0}, reverse=True)
    for total in values:
        for vat in values:
            base = round(total - vat, 2)
            if 0 < vat < base and abs(base * 0.07 - vat) <= 0.02 and any(abs(x - base) <= 0.01 for x in values):
                return total
    right = max(d["x1"] for d in ordered) * 0.55
    low = [(d["y0"], a) for a, d in found if d["x0"] >= right and a > 0]
    return max(low)[1] if low else values[0]


def attach_invoices(rows: list, invoices: list) -> list:
    """จับใบกำกับเข้าแถวใบวางบิล: เลขที่บิลตรง → ยอดตรง (+วันที่) — คืนใบกำกับที่หาแถวไม่เจอ"""
    for r in rows:
        r["invoice"] = None
    left = list(invoices)
    for inv in list(left):
        hit = next((r for r in rows if r["invoice"] is None and inv["inv_no"]
                    and r["inv_no"] == inv["inv_no"]), None)
        if hit:
            hit["invoice"] = inv
            left.remove(inv)
    for inv in list(left):
        cands = [r for r in rows if r["invoice"] is None and abs(r["amount"] - inv["total"]) <= 0.01]
        if len(cands) > 1 and inv["date"]:
            same = [r for r in cands if r["date"] == inv["date"]]
            cands = same or cands
        if len(cands) == 1:
            cands[0]["invoice"] = inv
            left.remove(inv)
    return left


# ═════════════ ข้อมูล PO ═════════════

def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _true(v) -> bool:
    return str(v).lower() == "true"


def serial(doc: dict) -> str:
    return doc.get("documentSerial") or ""


def doc_id(doc: dict):
    return doc.get("recordId") or doc.get("documentId")


def is_void(doc: dict) -> bool:
    st = str(doc.get("statusString") or "").lower()
    return "void" in st or "cancel" in st or _true(doc.get("isDelete"))


def vendor_pos(pos: list, vendor: str) -> list:
    return [p for p in pos if not is_void(p) and (p.get("contactName") or "") == vendor]


def vendor_ranking(pos: list, supplier: str) -> list:
    """ชื่อผู้ขายจาก PO เรียงตามความคล้ายชื่อบนใบวางบิล → [(score, name)]"""
    names = {p.get("contactName") for p in pos if p.get("contactName") and not is_void(p)}
    return sorted(((_name_score(supplier, n), n) for n in names), reverse=True)


def expenses_of_po(po: dict, expenses: list) -> list:
    """EXP ที่ออกจาก PO นี้แล้ว (ลิงก์ในระบบ หรือเลขอ้างอิงตรง)"""
    s = serial(po)
    linked = {r.get("documentSerial") for r in (po.get("referencedToMe") or [])
              if str(r.get("documentType")) == "13"}
    out = []
    for e in expenses:
        if is_void(e) or e.get("_co_id") != po.get("_co_id"):
            continue
        refs = {r.get("referenceDocumentSerial") for r in (e.get("referencedByMe") or [])}
        ref_text = str(e.get("reference") or "").upper().replace(" ", "")
        if s in refs or serial(e) in linked or (s and s in ref_text):
            out.append(e)
    return out


def _distance(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def find_po_by_serial(raw: str, pos: list, max_dist: int = 2) -> list:
    """→ [(ระยะผิดเพี้ยน, po)] เรียงใกล้สุดก่อน"""
    if not raw:
        return []
    out = [(_distance(raw, serial(p)), p) for p in pos if not is_void(p) and serial(p)]
    out = [x for x in out if x[0] <= max_dist]
    return sorted(out, key=lambda x: x[0])


# ═════════════ คำนวณยอด / เลือกรายการ ═════════════

def unsupported_reason(po: dict) -> str:
    if _true(po.get("useInlineVat")) or _true(po.get("useInlineDiscount")):
        return "PO ใช้ภาษี/ส่วนลดรายบรรทัด"
    if _true(po.get("documentShowWithholdingTax")) or num(po.get("documentDeductionAmount")):
        return "PO มีหัก ณ ที่จ่าย/รายการหัก"
    if _true(po.get("isManualVat")):
        return "PO แก้ยอดภาษีเอง"
    if not po.get("items"):
        return "PO ไม่มีรายการสินค้า"
    return ""


def totals(po: dict, qtys: list) -> dict:
    """ยอดเอกสารเมื่อรับตามจำนวน qtys (ตำแหน่งตรงกับ po['items'])"""
    sub = 0.0
    vat_base = 0.0
    for it, q in zip(po.get("items") or [], qtys):
        ordered = num(it.get("quantity"))
        if q <= 0 or ordered <= 0:
            continue
        if abs(q - ordered) < 1e-9:
            line = num(it.get("total"))
        else:
            line = num(it.get("total")) * q / ordered
        line = round(line, 2)
        sub += line
        if num(it.get("vatRate") if it.get("vatRate") not in (None, "") else 7) > 0:
            vat_base += line
    sub = round(sub, 2)
    pct = num(po.get("discountPercentage"))
    disc = 0.0
    if pct:
        disc = round(sub * pct / 100, 2)
    elif num(po.get("discountAmount")) and num(po.get("subTotal")):
        disc = round(num(po.get("discountAmount")) * sub / num(po.get("subTotal")), 2)
    after = round(sub - disc, 2)
    vat, grand = 0.0, after
    if _true(po.get("isVat")):
        base = after * (vat_base / sub) if sub else 0.0
        if _true(po.get("isVatInclusive")):
            vat = round(base * 7 / 107, 2)
        else:
            vat = round(base * 0.07 + 1e-9, 2)
            grand = round(after + vat, 2)
    return {"subTotal": sub, "discountPercentage": pct, "discountAmount": disc,
            "totalAfterDiscount": after, "vatAmount": vat, "grandTotal": grand}


def suggest_qtys(po: dict, amount: float):
    """เดาจำนวนที่ส่งรอบนี้ให้ยอดตรง → (qtys, แน่ใจไหม) | (None, False)"""
    items = po.get("items") or []
    full = [num(i.get("quantity")) for i in items]
    ok = lambda q: abs(totals(po, q)["grandTotal"] - amount) <= AMOUNT_TOL
    if items and ok(full):
        return full, True
    # ก) ครบจำนวนบางบรรทัด
    n = len(items)
    if 1 < n <= 16:
        hits = []
        for k in range(1, n):
            for combo in combinations(range(n), k):
                q = [full[i] if i in combo else 0 for i in range(n)]
                if ok(q):
                    hits.append(q)
                    if len(hits) > 1:
                        break
            if len(hits) > 1:
                break
        if hits:
            return hits[0], len(hits) == 1
    # ข) บรรทัดเดียวส่งบางส่วน (จำนวนเป็นจำนวนเต็ม)
    partial = []
    for i in range(n):
        t = totals(po, [full[j] if j == i else 0 for j in range(n)])["grandTotal"]
        if t <= 0:
            continue
        q = round(full[i] * amount / t)
        if 0 < q < full[i]:
            cand = [q if j == i else 0 for j in range(n)]
            if abs(totals(po, cand)["grandTotal"] - amount) <= 0.05:
                partial.append(cand)
    if partial:
        return partial[0], False          # บางส่วน → ให้ผู้ใช้ตรวจเสมอ
    return None, False


# ═════════════ จับคู่ ═════════════

def match_row(row: dict, pos: list, expenses: list, claimed: dict = None, forced_po: dict = None) -> dict:
    """เติมผลจับคู่ลงใน row : po, qtys, existing, used, remain, status, note
    claimed = ยอดที่แถวก่อนหน้าในใบวางบิลเดียวกันใช้ไปแล้วต่อ PO"""
    claimed = claimed if claimed is not None else {}
    amt = row["amount"]
    inv = row.get("invoice")
    po, sure, note = forced_po, forced_po is not None, ""

    if po is None and inv and inv.get("po_raw"):
        found = find_po_by_serial(inv["po_raw"], pos)
        if found:
            best = found[0][0]
            top = [p for d, p in found if d == best]
            if best > 0:                      # อ่านเพี้ยน → เลือกตัวที่ยอดเข้ากันได้
                fit = [p for p in top if suggest_qtys(p, amt)[0]]
                top = fit or top
            if len(top) == 1:
                po = top[0]
                sure = best == 0 or suggest_qtys(po, amt)[1]
                if best:
                    note = f"เลข PO ในรูปอ่านได้ {inv['po_raw']} → ใกล้สุดคือ {serial(po)}"
    if po is None and not (inv and inv.get("po_raw")):
        # ไม่มีใบกำกับ → หา PO ของผู้ขายที่ยอดรวมตรง และออกก่อนวันบิล
        limit = row.get("date") or row.get("due") or date.today().isoformat()
        oldest = (date.fromisoformat(limit) - timedelta(days=NO_INVOICE_DAYS)).isoformat()
        same = [p for p in pos if not is_void(p) and abs(num(p.get("grandTotal")) - amt) <= AMOUNT_TOL
                and oldest <= str(p.get("publishedOn") or "")[:10] <= limit
                and num(p.get("grandTotal")) - claimed.get(serial(p), 0.0) >= amt - AMOUNT_TOL]
        fresh = [p for p in same if not expenses_of_po(p, expenses)]
        if len(fresh) == 1:
            po, sure, note = fresh[0], False, "จับจากยอดตรงกับ PO (ไม่มีใบกำกับยืนยัน)"
        elif not fresh and len(same) == 1:
            po, sure, note = same[0], False, "จับจากยอดตรงกับ PO"
        elif same:
            hint = []
            for p in same[:3]:
                nos = ", ".join(serial(e) for e in expenses_of_po(p, expenses))
                hint.append(serial(p) + (f" (มี {nos})" if nos else " (ยังไม่มี EXP)"))
            note = f"มี PO ยอดตรง {len(same)} ใบ: " + " / ".join(hint) + " — เลือกเอง"

    row.update({"po": po, "qtys": None, "existing": None, "used": 0.0, "remain": 0.0})
    if po is None:
        row.update({"status": PICK, "note": note or "ไม่พบ PO — กดเลือกเอง"})
        return row

    exps = expenses_of_po(po, expenses)
    used = round(sum(num(e.get("grandTotal")) for e in exps), 2)
    taken = claimed.get(serial(po), 0.0)
    row["used"] = used
    row["remain"] = round(num(po.get("grandTotal")) - used - taken, 2)

    row["known_exp"] = {str(doc_id(e)) for e in exps}      # ที่มีอยู่ตอนจับคู่ (ใช้กันสร้างซ้ำ)
    dup = [e for e in exps if abs(num(e.get("grandTotal")) - amt) <= 0.05]
    repeat = None             # มี EXP ยอดเท่ากันแล้ว แต่ PO ยังเหลือพอ = อาจเป็นการส่งอีกรอบ
    if dup:
        # EXP ยอดเดียวกันมีแล้ว — ถ้ายังมีแถวอื่นยอดเดียวกันอ้างใบเดิม ให้ใช้ใบถัดไป
        seen = claimed.setdefault("_exp", set())
        free = [e for e in dup if serial(e) not in seen]
        if free and row["remain"] >= amt - AMOUNT_TOL:
            seen.add(serial(free[0]))
            repeat = free[0]
        elif free:
            seen.add(serial(free[0]))
            row.update({"status": EXISTS, "existing": free[0],
                        "note": f"มี {serial(free[0])} ยอดนี้แล้ว — ไม่สร้างซ้ำ (ติ๊กเพื่อแนบเอกสารเข้าใบเดิม)"})
            return row
    bad = unsupported_reason(po)
    if bad:
        row.update({"status": BLOCK, "note": f"{bad} — สร้างใน FlowAccount เอง"})
        return row
    if amt > row["remain"] + AMOUNT_TOL:
        row.update({"status": OVER, "note": f"ยอดบิลเกินยอดคงเหลือของ PO ({row['remain']:,.2f})"})
        return row
    qtys, exact = suggest_qtys(po, amt)
    claimed[serial(po)] = taken + amt
    if qtys is None:
        row.update({"status": ITEMS, "note": note or "กด 'รายการ' เลือกจำนวนที่ส่งรอบนี้"})
        return row
    row["qtys"] = qtys
    partial = qtys != [num(i.get("quantity")) for i in po["items"]]
    if partial and not note:
        note = "ส่งบางส่วน — ตรวจจำนวนที่ส่งรอบนี้"
    if forced_po is not None:
        status = READY if exact else CONFIRM
    else:
        status = READY if (sure and exact) else CONFIRM
    if repeat is not None:
        status, row["existing"] = CONFIRM, repeat
        note = (f"มี {serial(repeat)} ยอดเท่ากันแล้ว แต่ PO ยังเหลือ — "
                "ติ๊กสร้างเฉพาะเมื่อเป็นการส่งของรอบใหม่")
    row.update({"status": status, "note": note})
    return row


def match_all(rows: list, pos: list, expenses: list) -> list:
    claimed = {}
    # ผู้ใช้เลือกเอง → มีเลข PO จากใบกำกับ → ที่เหลือ   (แถวที่สร้าง EXP แล้วไม่จับใหม่)
    order = lambda r: 0 if r.get("forced_po") else (1 if (r.get("invoice") or {}).get("po_raw") else 2)
    for r in sorted(rows, key=order):
        if r.get("created"):
            continue
        match_row(r, pos, expenses, claimed, r.get("forced_po"))
        manual = r.get("manual_qtys")
        if manual and r.get("po") and manual[0] == serial(r["po"]) and r["status"] in (ITEMS, CONFIRM, READY):
            r.update({"qtys": manual[1], "status": CONFIRM if r.get("existing") else READY})
            if not r.get("existing"):
                r["note"] = "เลือกจำนวนเอง"
    return rows


# ═════════════ สร้างข้อมูล EXP ═════════════

_ACCT_KEYS = ("systemCode", "categoryId", "nameLocal", "nameForeign",
              "creditId", "creditCategory", "creditCode", "creditNameLocal", "creditNameForeign",
              "debitId", "debitCategory", "debitCode", "debitNameLocal", "debitNameForeign")


def account_template(po_item: dict, po: dict, expenses: list, categories: list = None) -> dict:
    """หารหัสบัญชีของบรรทัด: EXP เดิมของผู้ขายนี้ → EXP อื่นของบริษัท → ผังหมวดค่าใช้จ่าย"""
    code = str(po_item.get("buyChartOfAccountCode") or "")
    if not code:
        return None
    mine = [e for e in expenses if e.get("_co_id") == po.get("_co_id")]
    mine.sort(key=lambda e: ((e.get("contactName") or "") != (po.get("contactName") or "")))
    for e in mine:                      # sort คงลำดับใหม่→เก่าภายในกลุ่ม
        for it in (e.get("items") or []):
            if str(it.get("debitCode") or "") == code and it.get("systemCode") and it.get("creditId"):
                return {k: it.get(k) for k in _ACCT_KEYS}
    for c in categories or []:
        if str(c.get("debitCode") or "") == code and c.get("creditId"):
            return {k: c.get(k) for k in _ACCT_KEYS}
    return None


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def build_expense(row: dict, expenses: list, doc_date: str, credit_days: int,
                  billing_no: str = "", categories: list = None,
                  account_code: str = None, catalog: dict = None) -> dict:
    """ข้อมูลส่งสร้าง EXP (POST /expenses) จากแถวที่จับคู่แล้ว — ValueError ถ้าข้อมูลไม่พอ"""
    po, qtys = row["po"], row["qtys"]
    if not po or not qtys:
        raise ValueError("ยังไม่ได้เลือก PO/รายการ")
    t = totals(po, qtys)
    diff = round(row["amount"] - t["grandTotal"], 2)
    if abs(diff) > AMOUNT_TOL:
        raise ValueError(f"ยอดรายการ {t['grandTotal']:,.2f} ไม่ตรงยอดวางบิล {row['amount']:,.2f}")
    if diff and t["vatAmount"]:          # ปัดเศษสตางค์ให้ตรงใบกำกับ โดยปรับที่ภาษี
        t["vatAmount"] = round(t["vatAmount"] + diff, 2)
        t["grandTotal"] = row["amount"]

    items = []
    for it, q in zip(po["items"], qtys):
        if q <= 0:
            continue
        if account_code and account_code != "PO":       # ผู้ใช้/ตัวแนะนำเลือกหมวดบัญชีให้ทุกรายการ
            ent = (catalog or {}).get(str(account_code))
            if not ent:
                raise ValueError(f"ไม่พบหมวดบัญชี {account_code}")
            acct = dict(ent["tpl"])
        else:
            acct = account_template(it, po, expenses, categories)
        if not acct:
            raise ValueError(f"หารหัสบัญชีของ '{it.get('name') or it.get('description', '')[:30]}' ไม่เจอ "
                             "(ยังไม่เคยมี EXP ใช้บัญชีนี้)")
        ordered = num(it.get("quantity"))
        full = abs(q - ordered) < 1e-9
        total = num(it.get("total")) if full else round(num(it.get("total")) * q / ordered, 2)
        line = {k: acct.get(k) or "" for k in _ACCT_KEYS}
        if not _int(line.get("categoryId")):          # API บังคับ categoryId — EXP จากหน้าเว็บเก็บเป็น 0
            for c in categories or []:
                if str(c.get("systemCode") or "") == str(line.get("systemCode") or "x") and _int(c.get("categoryId")):
                    line["categoryId"] = c.get("categoryId")
                    break
        for k in ("systemCode", "categoryId", "creditId", "creditCategory", "debitId", "debitCategory"):
            line[k] = _int(line[k])
        name, desc = (it.get("name") or "").strip(), it.get("description") or ""
        if name and not desc.startswith(name):      # รูปแบบเดียวกับตอนสร้างจาก PO ใน FlowAccount
            desc = (name + "\n" + desc) if desc else name
        line.update({
            "description": desc,
            "quantity": q, "unitName": it.get("unitName") or "",
            "pricePerUnit": num(it.get("pricePerUnit")), "total": total,
            "discountAmount": num(it.get("discountAmount")) if full else 0,
            "vatRate": _int(it.get("vatRate") if it.get("vatRate") not in (None, "") else 7),
        })
        items.append(line)
    if not items:
        raise ValueError("ไม่ได้เลือกรายการ")

    d = date.fromisoformat(doc_date)
    note = []
    if billing_no:
        note.append(f"ใบวางบิล {billing_no}")
    inv_no = row.get("inv_no") or (row.get("invoice") or {}).get("inv_no")
    if inv_no:
        note.append(f"ใบกำกับ {inv_no}")
    body = {k: po.get(k) or "" for k in (
        "contactCode", "contactName", "contactAddress", "contactTaxId", "contactBranch",
        "contactPerson", "contactEmail", "contactNumber", "contactZipCode",
        "salesName", "projectName", "remarks")}
    body.update({
        "contactGroup": _int(po.get("contactGroup")) or 3,
        "publishedOn": d.isoformat(),
        "creditType": 1 if credit_days > 0 else 3,
        "creditDays": int(credit_days),
        "dueDate": (d + timedelta(days=int(credit_days))).isoformat(),
        "reference": serial(po),
        "isVatInclusive": _true(po.get("isVatInclusive")),
        "isVat": _true(po.get("isVat")),
        "items": items,
        "internalNotes": " / ".join(note),
        "showSignatureOrStamp": True,
    })
    body.update(t)
    return body
