"""
เลขบัญชีผู้รับเงินสำหรับไฟล์ Export คิว (Excel / PDF / CSV)

ดึงจากข้อมูลธนาคารจริงเท่านั้น เรียงตามนี้
  1) หน้า 'บัญชีซัพพลายเออร์' ในโปรแกรม (ชื่อต้องตรงกัน)
  2) หน้าผู้ติดต่อใน FlowAccount ของเอกสารนั้น (ช่อง 'ข้อมูลธนาคาร')
     ถ้าผู้ติดต่อรายนั้นไม่ได้กรอก แต่มีรายชื่อเดียวกันอีกรายที่กรอกไว้เลขเดียว → ใช้เลขนั้น
  ไม่เจอ = เว้นว่าง  (ห้ามเดาจากตัวเลขในหมายเหตุ — เป็นเลขบิล/เลขอ้างอิง โอนผิดบัญชีได้)
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import supplier_accounts as sa

TTL = 300           # วินาที — แก้เลขบัญชีใน FlowAccount แล้ว Export ใหม่ภายในไม่กี่นาทีจะได้เลขใหม่
TIMEOUT = 10

_cache: dict = {}   # (client_id, contactId, ชื่อ) -> (เวลา, เลขบัญชี)
_lock = threading.Lock()
_failed: set = set()


def _name(exp: dict) -> str:
    return (exp.get("contactName") or exp.get("vendorName") or exp.get("supplierName") or "").strip()


def _creds(exp: dict):
    cid, sec = exp.get("_co_id"), exp.get("_co_secret")
    if cid and sec:
        return cid, sec
    brand = exp.get("_brand_name") or ""
    try:
        from config import load_config
        for c in load_config().get("companies") or []:
            if brand and c.get("label") == brand:
                return c.get("client_id"), c.get("client_secret")
    except Exception:
        pass
    return None, None


def _key(exp: dict):
    return (_creds(exp)[0] or "", str(exp.get("contactId") or ""), sa.canon(_name(exp)))


def _from_file(name: str):
    """(สถานะ, เลขบัญชี) จากหน้าบัญชีซัพพลายเออร์"""
    if not name:
        return "none", ""
    try:
        x = sa.resolve([name]).get(name) or {}
    except Exception:
        return "none", ""
    st = x.get("status", "none")
    if st in ("ok", "bank"):                       # 'bank' = มีเลขแต่ธนาคารยังไม่รองรับใน KBank
        return st, sa.account_digits((x.get("rec") or {}).get("account"))
    return st, ""


def _contacts(headers: dict, path: str, params=None) -> list:
    import flowaccount as fa
    r = fa._session.get(f"{fa.BASE_URL}/{path}", headers=headers, params=params, timeout=TIMEOUT)
    if r.status_code == 404:
        return []
    if r.status_code != 200:
        raise RuntimeError(f"FlowAccount {r.status_code}")
    d = r.json().get("data") or {}
    return (d.get("list") or []) if isinstance(d, dict) else list(d)


def _fetch(exp: dict, headers: dict) -> str:
    """เลขบัญชีจากผู้ติดต่อใน FlowAccount ('' = ไม่ได้กรอกไว้)"""
    name, cid = _name(exp), exp.get("contactId")
    if cid:
        for c in _contacts(headers, f"contacts/{cid}"):
            acc = sa.account_digits(c.get("contactBankAccountNumber"))
            if acc:
                return acc
    want = sa.canon(name)
    if not want:
        return ""
    found = _contacts(headers, "contacts", {"searchString": name, "currentPage": 1, "pageSize": 50})
    accs = {sa.account_digits(c.get("contactBankAccountNumber")) for c in found
            if sa.canon(c.get("contactName") or "") == want}
    accs.discard("")
    return accs.pop() if len(accs) == 1 else ""


def _cached(key):
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    return None


def prefetch(expenses: list) -> int:
    """ดึงจาก FlowAccount ล่วงหน้าเฉพาะรายที่ไม่มีในหน้าบัญชีซัพพลายเออร์ → คืนจำนวนรายที่ดึงไม่สำเร็จ"""
    import flowaccount as fa
    groups: dict = {}
    for e in expenses:
        if _from_file(_name(e))[1]:
            continue
        k = _key(e)
        if _cached(k) is not None:
            _failed.discard(k)
            continue
        creds = _creds(e)
        if not creds[0] or not creds[1]:
            continue
        groups.setdefault(creds, {})[k] = e
    for creds, todo in groups.items():              # ทีละบริษัท (token cache ใช้ร่วมกันตัวเดียว)
        try:
            headers = fa._headers(*creds)
        except Exception:
            _failed.update(todo)
            continue
        errors = []

        def one(item):
            k, e = item
            if len(errors) >= 3:                    # เน็ต/ระบบล่ม — ไม่รอจนครบทุกราย
                _failed.add(k)
                return
            try:
                acc = _fetch(e, headers)
            except Exception:
                errors.append(1)
                _failed.add(k)
                return
            with _lock:
                _cache[k] = (time.time(), acc)
            _failed.discard(k)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(one, todo.items()))
    return len({_key(e) for e in expenses} & _failed)


def lookup(exp: dict) -> str:
    """เลขบัญชีผู้รับของเอกสารนี้ ('' = ไม่มีข้อมูล)"""
    direct = exp.get("contactBankAccount") or exp.get("bankAccount") or exp.get("bankAccountNumber") or ""
    if direct:
        return str(direct)
    acc = _from_file(_name(exp))[1]
    if acc:
        return acc
    k = _key(exp)
    hit = _cached(k)
    if hit is None and k not in _failed:
        prefetch([exp])
        hit = _cached(k)
    return hit or ""


def failed_count(expenses: list) -> int:
    return len({_key(e) for e in expenses} & _failed)
