"""
สกุลเงินของเอกสาร (บอกว่าเป็นเงินอะไร — ไม่แปลงค่า ไม่ใช้เรต)

ข้อมูลเอกสารจาก FlowAccount Open API ไม่ส่งช่องสกุลเงินมา แต่ PDF ของเอกสาร (คำสั่ง
POST /{ประเภท}/{id}/export-pdf/base64 ของ Open API เอง) พิมพ์ไว้ เช่น
'จำนวนเงินรวมทั้งสิ้น 120.00 CNY' → อ่านจากตรงนั้น

อ่านใบละ ~1 วินาที จึงอ่านเฉพาะผู้ขายที่ชื่อดูเป็นต่างประเทศ แล้วจำไว้ในไฟล์ (ยอดเอกสารเปลี่ยน = อ่านใหม่)
"""
import base64
import io
import json
import os
import re
import threading
import time

THB = "บาท"
CNY = "หยวน (CNY)"
USD = "ดอลลาร์ (USD)"
CHECK = "⚠ ตรวจสกุลเงิน"
NAMES = {"THB": THB, "CNY": CNY, "USD": USD}

CACHE_FILE = "kcash_currency_cache.json"
TIMEOUT = 40
MIN_GAP = 0.6                 # FlowAccount ตอบ 429 ถ้าขอถี่ — เว้นระยะระหว่างคำขอ (วินาที)
RETRY_WAITS = (5, 15, 30)     # โดน 429 แล้วรอเท่านี้ก่อนลองใหม่
AUTH_TTL = 1800               # flowaccount จำ token ได้ทีละบริษัท — จำเองแยกบริษัท ไม่ขอซ้ำทุกชุด

_lock = threading.Lock()
_pace = threading.Lock()      # ตัวอ่านเบื้องหลังกับ Export ใช้จังหวะคำขอร่วมกัน
_cache = None
_failed: set = set()
_last_call = 0.0
_auth: dict = {}              # (client_id, secret) → (headers, เวลาที่ขอ)

_FOREIGN_NAME = re.compile(
    r"จีน$|^จีน\b|china|qingdao|dongguan|foshan|shenzhen|guangzhou|jinan|shandong|zhejiang|shanghai|[一-鿿]", re.I)
# ใช้เฉพาะตอนอ่านจาก PDF ไม่ได้
_MARKS = (
    (CNY, re.compile(r"หยวน|(?<![a-z])(?:rmb|cny|yuan)(?![a-z])|[¥￥元]", re.I)),
    (USD, re.compile(r"ดอลล|(?<![a-z])usd(?![a-z])|us\$", re.I)),
)


def is_foreign(exp: dict) -> bool:
    name = (exp.get("contactName") or exp.get("vendorName") or "").strip()
    return bool(_FOREIGN_NAME.search(name) or re.search(r"china", str(exp.get("contactAddress") or ""), re.I))


def needs_read(exp: dict) -> bool:
    """ต้องเปิด PDF ดูสกุลเงินไหม — ผู้ขายชื่อภาษาไทยถือเป็นบาท"""
    name = re.sub(r"\([^)]*\)", "", exp.get("contactName") or exp.get("vendorName") or "")
    return is_foreign(exp) or not re.search(r"[ก-๙]", name)


def _from_words(exp: dict) -> str:
    parts = [exp.get(k) for k in ("_custom_remark", "remarks", "internalNotes", "projectName", "note")]
    for item in exp.get("items") or []:
        parts += [item.get("description"), item.get("nameLocal"), item.get("nameForeign")]
    text = " | ".join(str(p) for p in parts if p)
    found = [name for name, pattern in _MARKS if pattern.search(text)]
    return found[0] if len(found) == 1 else CHECK


# ── อ่านจาก PDF ──
def _total(exp: dict) -> float:
    try:
        return round(float(exp.get("grandTotal") or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def parse(text: str, total: float):
    """รหัสสกุลเงินจากข้อความใน PDF — ดูหน่วยที่พิมพ์ติดกับยอดรวมของเอกสาร; ไม่พบ = None"""
    units = set(re.findall(r"(?<![\d,.])" + re.escape(f"{total:,.2f}") + r"\s*(บาท|[A-Z]{3})(?![A-Za-z])", text))
    rated = set(re.findall(r"(?<!\d)1\s*([A-Z]{3})\s*=", text))
    for code in units - {"บาท", "THB"}:
        if code in rated or code in NAMES:
            return code
    return "THB" if units & {"บาท", "THB"} else None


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
    """อ่านสกุลเงินของเอกสารที่ยังไม่เคยอ่าน → คืนจำนวนที่อ่านไม่สำเร็จ
    everything=True อ่านทุกใบ (ใช้ตอน Export KBank ซึ่งเป็นการจ่ายเงินจริง)"""
    import flowaccount as fa
    groups: dict = {}
    keys = set()
    for e in items:
        d = _doc(e) if not e.get("_cur") and (everything or needs_read(e)) else None
        if not d:
            continue
        seg, doc_id, creds = d
        key = f"{creds[0]}:{doc_id}"
        keys.add(key)
        if _hit(key, _total(e)):
            _failed.discard(key)
            continue
        groups.setdefault(creds, {})[key] = (seg, doc_id, _total(e))
    for creds, todo in groups.items():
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
            code = None
            if errors < 3:                          # เน็ต/ระบบล่มติดกัน — ไม่รอจนครบทุกใบ
                try:
                    code = _fetch(seg, doc_id, headers, total)
                    errors = 0
                except Exception:
                    errors += 1
                    _auth.pop(creds, None)
            if not code:
                _failed.add(key)
                continue
            with _lock:
                _load()[key] = {"cur": code, "total": total}
            _failed.discard(key)
            if n % 20 == 0:                         # ปิดโปรแกรมกลางทาง ที่อ่านแล้วไม่หาย
                _save()
    if groups:
        _save()
    return len(keys & _failed)


# ── ใช้แสดงผล: ดูเฉพาะที่อ่านไว้แล้ว ไม่ยิงเน็ต ──
def cached(exp: dict):
    """รหัสสกุลเงิน ('THB'/'CNY'/...) หรือ None ถ้ายังไม่ได้อ่าน
    exp['_cur'] = สกุลที่เก็บไว้ในประวัติคิว"""
    if exp.get("_cur"):
        return exp["_cur"]
    d = _doc(exp)
    x = _hit(f"{d[2][0]}:{d[1]}", _total(exp)) if d else None
    return x["cur"] if x else None


def unread(exp: dict, everything: bool = False) -> bool:
    if exp.get("_cur") or not (everything or needs_read(exp)):
        return False
    d = _doc(exp)
    return bool(d) and _hit(f"{d[2][0]}:{d[1]}", _total(exp)) is None


def label(exp: dict) -> str:
    code = cached(exp)
    if code:
        return NAMES.get(code, code)
    if is_foreign(exp):
        return _from_words(exp)
    d = _doc(exp)
    failed = bool(d) and f"{d[2][0]}:{d[1]}" in _failed
    return CHECK if failed else THB


def is_baht(exp: dict) -> bool:
    return label(exp) == THB


def suffix(exp: dict) -> str:
    """ต่อท้ายตัวเลขบนหน้าจอ: '' = บาท, ' CNY', ' (?)' = ต่างประเทศที่ยังไม่รู้สกุลเงิน"""
    name = label(exp)
    if name == THB:
        return ""
    if name == CHECK:
        return " (?)"
    return " " + next((code for code, text in NAMES.items() if text == name), name)


def split(items: list, amount_of) -> str:
    """ยอดแยกตามสกุลเงิน เช่น 'บาท 100.00 | CNY 20.00' — '' = มีแต่บาท"""
    totals: dict = {}
    for e in items:
        key = suffix(e).strip()
        totals[key] = totals.get(key, 0.0) + amount_of(e)
    if not set(totals) - {""}:
        return ""
    order = sorted(totals, key=lambda k: (k != "", k))
    names = {"": "บาท", "(?)": "ยังไม่รู้สกุลเงิน"}
    return " | ".join(f"{names.get(k, k)} {totals[k]:,.2f}" for k in order)


def warning(items: list, amount_of) -> str:
    """บรรทัดท้ายไฟล์ Export เมื่อมีรายการที่ไม่ใช่บาท ('' = ไม่มี)"""
    prefetch(items)
    breakdown = split(items, amount_of)
    return f"แยกตามสกุลเงิน: {breakdown} (ยอดรวมเงินบาทไม่รวมเงินต่างประเทศ)" if breakdown else ""
