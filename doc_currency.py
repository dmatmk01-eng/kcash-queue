"""
สกุลเงินของเอกสารในไฟล์ Export

ข้อมูลเอกสารจาก FlowAccount Open API ไม่ส่งช่องสกุลเงินมา แต่ PDF ของเอกสาร (คำสั่ง
POST /{ประเภท}/{id}/export-pdf/base64 ของ Open API เอง) พิมพ์ไว้ เช่น
'จำนวนเงินรวมทั้งสิ้น 120.00 CNY' และ 'อัตราแลกเปลี่ยน 1 CNY = 5.1504 บาท' → อ่านจากตรงนั้น

อ่านแล้วจำไว้ในไฟล์ (ยอดเอกสารเปลี่ยน = อ่านใหม่) รอบต่อไปจึงเร็ว
อ่านไม่สำเร็จ → '⚠ ตรวจสกุลเงิน' (ไม่เดา)
"""
import base64
import io
import json
import os
import re
import threading
import time
from datetime import date

import fx_rates

THB = "บาท"
CNY = "หยวน (CNY)"
USD = "ดอลลาร์ (USD)"
CHECK = "⚠ ตรวจสกุลเงิน"
NAMES = {"THB": THB, "CNY": CNY, "USD": USD}

CACHE_FILE = "kcash_currency_cache.json"
TIMEOUT = 40
MIN_GAP = 0.6                 # FlowAccount ตอบ 429 ถ้าขอถี่ — เว้นระยะระหว่างคำขอ (วินาที)
RETRY_WAITS = (5, 15, 30)     # โดน 429 แล้วรอเท่านี้ก่อนลองใหม่

_lock = threading.Lock()
_pace = threading.Lock()      # ตัวอ่านเบื้องหลังกับ Export ใช้จังหวะคำขอร่วมกัน
_cache = None
_failed: set = set()
_queued: dict = {}            # (แบรนด์, เลขเอกสาร) → เรตที่ล็อกไว้ตอนจัดคิว
_last_call = 0.0
_auth: dict = {}              # (client_id, secret) → (headers, เวลาที่ขอ)
AUTH_TTL = 1800               # flowaccount จำ token ได้ทีละบริษัท — จำเองแยกบริษัท ไม่ขอซ้ำทุกชุด

# ใช้เฉพาะตอนอ่านจาก PDF ไม่ได้
_FOREIGN_NAME = re.compile(
    r"จีน$|^จีน\b|china|qingdao|dongguan|foshan|shenzhen|guangzhou|jinan|shandong|zhejiang|shanghai|[一-鿿]", re.I)
_MARKS = (
    (CNY, re.compile(r"หยวน|(?<![a-z])(?:rmb|cny|yuan)(?![a-z])|[¥￥元]", re.I)),
    (USD, re.compile(r"ดอลล|(?<![a-z])usd(?![a-z])|us\$", re.I)),
)


def is_foreign(exp: dict) -> bool:
    name = (exp.get("contactName") or exp.get("vendorName") or "").strip()
    return bool(_FOREIGN_NAME.search(name) or re.search(r"china", str(exp.get("contactAddress") or ""), re.I))


def _from_words(exp: dict) -> str:
    if not is_foreign(exp):
        return THB
    parts = [exp.get(k) for k in ("_custom_remark", "remarks", "internalNotes", "projectName", "note")]
    for item in exp.get("items") or []:
        parts += [item.get("description"), item.get("nameLocal"), item.get("nameForeign")]
    text = " | ".join(str(p) for p in parts if p)
    found = [name for name, pattern in _MARKS if pattern.search(text)]
    return found[0] if len(found) == 1 else CHECK


def needs_read(exp: dict) -> bool:
    """ต้องเปิด PDF ดูสกุลเงินไหม — ผู้ขายชื่อภาษาไทยถือเป็นบาท (อ่านทุกใบช้าเกินไป: ใบละ ~1 วินาที)"""
    name = re.sub(r"\([^)]*\)", "", exp.get("contactName") or exp.get("vendorName") or "")
    return is_foreign(exp) or not re.search(r"[ก-๙]", name)


# ── เรตที่ล็อกตอนจัดคิว ──
def set_locks(locks: dict) -> None:
    global _queued
    _queued = dict(locks)


def locked(exp: dict):
    """{'cur','rate','date','queued'} ของใบที่จัดคิวไปแล้ว หรือ None
    exp['_fx'] (เปิดจากประวัติ) มาก่อนเรตล่าสุดของใบนั้นในประวัติ"""
    fx = exp.get("_fx") or _queued.get((exp.get("_brand_name") or "", exp.get("documentSerial") or ""))
    return fx if fx and fx.get("cur") else None


# ── อ่านจาก PDF ──
def _total(exp: dict) -> float:
    try:
        return round(float(exp.get("grandTotal") or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def parse(text: str, total: float):
    """(รหัสสกุลเงิน, เรตเป็นบาท) จากข้อความใน PDF — ดูหน่วยที่พิมพ์ติดกับยอดรวมของเอกสาร; ไม่พบ = None"""
    units = set(re.findall(r"(?<![\d,.])" + re.escape(f"{total:,.2f}") + r"\s*(บาท|[A-Z]{3})(?![A-Za-z])", text))
    codes = units - {"บาท", "THB"}
    rates = {c: float(r.replace(",", "")) for c, r in re.findall(r"(?<!\d)1\s*([A-Z]{3})\s*=\s*([\d,]*\.?\d+)", text)}
    for code in codes:
        if code in rates or code in NAMES:
            return code, rates.get(code)
    if units & {"บาท", "THB"}:
        return "THB", None
    return None


def _doc(exp: dict):
    """(ประเภทใน API, id, (client_id, secret)) — None = ไม่ใช่เอกสารใน FlowAccount (เช่น รายการเพิ่มเอง)"""
    import payee_bank
    doc_id = str(exp.get("recordId") or exp.get("documentId") or "")
    if not doc_id.isdigit() or exp.get("_doctype") == "gr":
        return None
    creds = payee_bank._creds(exp)
    if not creds[0] or not creds[1]:
        return None
    serial = str(exp.get("documentSerial") or "")
    return ("purchases-orders" if serial.startswith("PO") else "expenses"), doc_id, creds


def _path() -> str:
    from config import CONFIG_FILE
    return os.path.join(os.path.dirname(CONFIG_FILE), CACHE_FILE)


def _load() -> dict:
    global _cache
    if _cache is None:
        try:
            with open(_path(), "r", encoding="utf-8-sig") as f:
                _cache = json.load(f)
            if not isinstance(_cache, dict):
                _cache = {}
        except Exception:
            _cache = {}
    return _cache


def _save() -> None:
    try:
        _load()
        with _lock:
            tmp = _path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_cache, f, ensure_ascii=False)
            os.replace(tmp, _path())
    except Exception:
        pass


def _hit(key: str, total: float):
    with _lock:
        x = _load().get(key)
    return x if x and x.get("total") == total else None


def _fetch(seg: str, doc_id: str, headers: dict, total: float):
    import pdfplumber
    import flowaccount as fa
    global _last_call
    for wait in RETRY_WAITS + (None,):
        with _pace:
            time.sleep(max(0.0, _last_call + MIN_GAP - time.monotonic()))
            _last_call = time.monotonic()
        r = fa._session.post(f"{fa.BASE_URL}/{seg}/{doc_id}/export-pdf/base64?culture=th",
                             headers=headers, json={}, timeout=TIMEOUT)
        if r.status_code != 429 or wait is None:
            break
        time.sleep(wait)
    if r.status_code != 200:
        raise RuntimeError(f"FlowAccount {r.status_code}")
    data = r.json().get("data")
    b64 = data if isinstance(data, str) else next(
        (v for v in (data or {}).values() if isinstance(v, str) and len(v) > 500), "")
    with pdfplumber.open(io.BytesIO(base64.b64decode(b64.split(",")[-1]))) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    return parse(text, total)


def prefetch(items: list, everything: bool = False) -> int:
    """อ่านสกุลเงินของเอกสารที่ยังไม่เคยอ่าน → คืนจำนวนที่อ่านไม่สำเร็จ"""
    import flowaccount as fa
    groups: dict = {}
    keys = set()
    for e in items:
        d = None if locked(e) or not (everything or needs_read(e)) else _doc(e)
        if not d:
            continue
        seg, doc_id, creds = d
        key = f"{creds[0]}:{doc_id}"
        keys.add(key)
        if _hit(key, _total(e)):
            _failed.discard(key)
            continue
        groups.setdefault(creds, {})[key] = (seg, doc_id, _total(e))
    for creds, todo in groups.items():              # ทีละบริษัท (token cache ใช้ร่วมกันตัวเดียว)
        try:
            headers, at = _auth.get(creds, (None, 0.0))
            if not headers or time.time() - at > AUTH_TTL:
                headers = fa._headers_json(*creds)
                _auth[creds] = (headers, time.time())
        except Exception:
            _failed.update(todo)
            continue
        errors = 0
        for n, (key, (seg, doc_id, total)) in enumerate(todo.items(), 1):
            if _hit(key, total):                    # อีกเธรดอ่านไปแล้ว
                _failed.discard(key)
                continue
            found = None
            if errors < 3:                          # เน็ต/ระบบล่มติดกัน — ไม่รอจนครบทุกใบ
                try:
                    found = _fetch(seg, doc_id, headers, total)
                    errors = 0
                except Exception:
                    errors += 1
                    _auth.pop(creds, None)
            if not found:
                _failed.add(key)
                continue
            with _lock:
                _load()[key] = {"cur": found[0], "rate": found[1], "total": total}
            _failed.discard(key)
            if n % 20 == 0:                         # ปิดโปรแกรมกลางทาง ที่อ่านแล้วไม่หาย
                _save()

    if groups:
        _save()
    with _lock:
        codes = {(_load().get(k) or {}).get("cur") for k in keys}
    fx_rates.refresh(codes)
    return len(keys & _failed)


def info(exp: dict):
    """(ข้อความสกุลเงิน, เรตเป็นบาทหรือ None)"""
    fx = locked(exp)
    if fx:
        return NAMES.get(fx["cur"], fx["cur"]), fx.get("rate")
    d = _doc(exp)
    if not d:
        return _from_words(exp), None
    key = f"{d[2][0]}:{d[1]}"
    x = _hit(key, _total(exp))                       # ไม่ยิงเน็ตที่นี่ (เรียกจากหน้าจอ) — อ่านด้วย prefetch
    if x:
        return NAMES.get(x["cur"], x["cur"]), x.get("rate")
    if not needs_read(exp):
        return THB, None
    words = _from_words(exp)
    return (words if words != THB else CHECK), None


def label(exp: dict) -> str:
    return info(exp)[0]


# ── ใช้บนหน้าจอ: ดูเฉพาะที่อ่านไว้แล้ว ไม่ยิงเน็ต ──
def cached(exp: dict):
    """(รหัสสกุลเงินหรือ None ถ้ายังไม่ได้อ่าน, เรตเป็นบาท)"""
    fx = locked(exp)
    if fx:
        return fx["cur"], fx.get("rate")
    d = _doc(exp)
    if not d:
        return None, None
    x = _hit(f"{d[2][0]}:{d[1]}", _total(exp))
    return (x["cur"], x.get("rate")) if x else (None, None)


def unread(exp: dict, everything: bool = False) -> bool:
    d = None if locked(exp) or not (everything or needs_read(exp)) else _doc(exp)
    return bool(d) and _hit(f"{d[2][0]}:{d[1]}", _total(exp)) is None


def _is_paid(exp: dict) -> bool:
    status = str(exp.get("statusString") or exp.get("paymentStatus") or exp.get("status") or "").lower()
    pay = exp.get("payments")                       # ใบที่ยังไม่จ่ายก็มีก้อนนี้ได้ (ไม่มีวันที่จ่าย)
    if isinstance(pay, list):
        pay = pay[0] if pay else None
    return ("paid" in status and "unpaid" not in status) or bool(isinstance(pay, dict) and pay.get("paymentDate"))


def rate_of(exp: dict, code: str, doc_rate):
    """เรตที่ใช้แปลง: ยังไม่จ่าย = เรตตลาดล่าสุด (ไม่มี → เรตในใบ), จ่ายแล้ว = เรตในใบ"""
    fx = locked(exp)
    if fx and fx["cur"] == code and fx.get("rate"):
        return fx["rate"]
    market, _date = fx_rates.get(code)
    if _is_paid(exp):
        return doc_rate or market
    return market or doc_rate


def baht(exp: dict, amount: float) -> float:
    """ยอดเป็นบาท — ไม่รู้สกุลเงินหรือไม่มีเรต = ตัวเลขเดิม"""
    code, doc_rate = cached(exp)
    if not code or code == "THB":
        return amount
    rate = rate_of(exp, code, doc_rate)
    return round(amount * rate, 2) if rate else amount


def _day(iso: str) -> str:
    return "/".join(reversed(str(iso or "")[:10].split("-")))


def rate_text(exp: dict) -> str:
    """เรตที่ใช้กับใบนี้ เช่น '1 CNY = 5.0761 บาท · เรตวันนี้ (ตลาด 09/12/2026)' — บาท/ไม่รู้ = ''"""
    code, doc_rate = cached(exp)
    if not code or code == "THB":
        return ""
    rate = rate_of(exp, code, doc_rate)
    if not rate:
        return ""
    fx = locked(exp)
    market, day = fx_rates.get(code)
    if fx and fx.get("rate"):
        source = f"เรตวันจัดคิว {_day(fx.get('queued'))}"
    elif rate == market:
        source = f"เรตวันนี้ (ตลาด {_day(day)})"
    else:
        source = "เรตในใบ"
    return f"1 {code} = {rate:,.4f} บาท · {source}"


def parts(items: list, amount_of):
    """(ยอดบาทล้วน, [(สกุล, ยอดสกุลนั้น, ยอดบาท, [ข้อความเรต])])"""
    thb, foreign = 0.0, {}
    for e in items:
        code, _rate = cached(e)
        amount = amount_of(e)
        if not code or code == "THB":
            thb += amount
            continue
        own, converted, rates = foreign.get(code, (0.0, 0.0, []))
        text = rate_text(e)
        if text and text not in rates:
            rates = rates + [text]
        foreign[code] = (own + amount, converted + baht(e, amount), rates)
    return thb, [(code, *values) for code, values in sorted(foreign.items())]


def split(items: list, amount_of) -> str:
    """ยอดแยกตามสกุลเงิน บรรทัดละสกุล มีเรตในวงเล็บข้างใต้ — '' = มีแต่บาท"""
    thb, foreign = parts(items, amount_of)
    if not foreign:
        return ""
    lines = [f"บาท {thb:,.2f}"] if thb else []
    for code, own, converted, rates in foreign:
        lines.append(f"{code} {own:,.2f} ≈ {converted:,.2f} บาท")
        lines += [f"    ({text})" for text in rates]
    return "\n".join(lines)


def split_html(items: list, amount_of, vertical: bool = False) -> str:
    """แบบแสดงบนหน้าจอ: เรตตัวเล็กในวงเล็บอยู่ใต้ยอด — '' = มีแต่บาท
    vertical=False สกุลเรียงแนวนอน / True เรียงลงมาทีละสกุล (ใช้ในแผงด้านขวา)"""
    thb, foreign = parts(items, amount_of)
    if not foreign:
        return ""
    pad = "padding-bottom:8px" if vertical else "padding-right:18px"
    cells = [f"<td style='{pad}'>บาท {thb:,.2f}</td>"] if thb else []
    for code, own, converted, rates in foreign:
        small = "".join(f"<br><span style='font-size:10px;color:#64748b'>({t})</span>" for t in rates)
        cells.append(f"<td style='{pad}'><b>{code}</b> {own:,.2f} ≈ {converted:,.2f} บาท{small}</td>")
    body = "".join(f"<tr>{c}</tr>" for c in cells) if vertical else f"<tr>{''.join(cells)}</tr>"
    return f"<table cellspacing='0'>{body}</table>"


def foreign_count(items: list, amount_of) -> int:
    """จำนวนสกุลเงินที่ไม่ใช่บาทในรายการ (ไว้ขึ้นเลขบนปุ่ม)"""
    return len(parts(items, amount_of)[1])


def snapshot(exp: dict, fresh: bool = False) -> dict:
    """ข้อมูลสกุลเงินที่เก็บลงประวัติคิว — fresh=True ใช้เรต ณ ตอนนี้ ไม่สนที่เคยล็อกไว้"""
    if fresh:
        exp = {k: v for k, v in exp.items() if k != "_fx"}
        key = (exp.get("_brand_name") or "", exp.get("documentSerial") or "")
        old = _queued.pop(key, None)
        try:
            return snapshot(exp) or (old or {})
        finally:
            if old:
                _queued[key] = old
    fx = locked(exp)
    if fx:
        return dict(fx)
    code, doc_rate = cached(exp)
    if not code:
        return {}
    if code == "THB":
        return {"cur": "THB"}
    return {"cur": code, "rate": rate_of(exp, code, doc_rate), "date": fx_rates.get(code)[1],
            "queued": date.today().isoformat()}


def suffix(exp: dict) -> str:
    """ต่อท้ายตัวเลขบนหน้าจอ: '' = บาท, ' CNY', ' (?)' = ผู้ขายต่างประเทศที่ยังไม่รู้สกุลเงิน"""
    code, _rate = cached(exp)
    if code:
        return "" if code == "THB" else f" {code}"
    return " (?)" if is_foreign(exp) else ""


def warning(items: list, amount_of) -> str:
    """ข้อความท้ายไฟล์ Export เมื่อมีรายการที่ไม่ใช่บาท ('' = ไม่มี) — หลายบรรทัด"""
    prefetch(items)
    lines = []
    breakdown = split(items, amount_of)
    if breakdown:
        total = sum(baht(e, amount_of(e)) for e in items)
        lines += ["แยกตามสกุลเงิน", breakdown, f"รวมเป็นเงินบาท {total:,.2f}",
                  "ยอดบาทเป็นค่าประมาณ เรตธนาคารตอนโอนจริงจะต่างเล็กน้อย"]
    unknown = [e for e in items if label(e) == CHECK]
    if unknown:
        lines.append(f"⚠ {len(unknown)} รายการยังไม่รู้สกุลเงิน นับตัวเลขเป็นบาท — ตรวจก่อนโอน")
    return "\n".join(lines)
