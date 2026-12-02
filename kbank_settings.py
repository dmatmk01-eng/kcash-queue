"""
บริษัทผู้จ่ายเงินของ KBank — ชื่อบริษัทที่ลงทะเบียนกับ KBank (ช่อง Company Name) + เลขบัญชีหักเงิน (Debit Account)
เพิ่ม/ลบ/เลือกใช้ได้ในหน้า 'บัญชีซัพพลายเออร์' → ปุ่ม ⚙️ บริษัท / บัญชีหักเงิน  ตอน Export KBank ใช้ตัวที่เลือกเป็นค่าเริ่มต้น
(ค่าเริ่มต้นของลูกค้าคือ Hollywood)

เก็บในไฟล์ข้างโปรแกรม (kcash_kbank_settings.json) และซิงก์ทุกเครื่องผ่านตาราง kcash_sync (ns=kbank_company)
คีย์ = ชื่อเรียกในโปรแกรม (เช่น Hollywood88) ; คีย์พิเศษ "_default" = ตัวที่เลือกใช้
ข้อมูลนี้เป็นข้อมูลลูกค้า ไม่ขึ้น GitHub/ไฟล์อัปเดต
ซิงก์: บันทึกในเครื่องก่อน → ส่งขึ้น cloud เบื้องหลัง → ค้างไว้ถ้าออฟไลน์ ; ลบ = tombstone
"""
import json
import os
import re
import threading

from config import CONFIG_FILE

NS = "kbank_company"
FILE = "kcash_kbank_settings.json"
PENDING = "kcash_kbank_settings_pending.json"
DEFAULT_KEY = "_default"
_lock = threading.Lock()


def _p(name: str) -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), name)


def _load(name: str) -> dict:
    try:
        with open(_p(name), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(name: str, d: dict) -> None:
    try:
        if d:
            tmp = _p(name) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, _p(name))
        elif os.path.exists(_p(name)):
            os.remove(_p(name))
    except Exception:
        pass


def account_digits(a: str) -> str:
    return re.sub(r"\D", "", a or "")


def _profiles(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != DEFAULT_KEY and isinstance(v, dict)}


def profiles() -> dict:
    """{ชื่อเรียก: {name, account}}"""
    return _profiles(_load(FILE))


def get(label: str) -> dict:
    r = profiles().get(label) or {}
    return {"name": r.get("name", ""), "account": r.get("account", "")}


def is_complete(label: str) -> bool:
    r = get(label)
    return bool((r["name"] or "").strip()) and len(account_digits(r["account"])) == 10


def get_default() -> str:
    """ชื่อเรียกของบริษัทที่เลือกใช้ (ถ้าไม่ได้เลือก/ถูกลบ → ตัวแรกที่ข้อมูลครบ)"""
    d = _load(FILE)
    lb = (d.get(DEFAULT_KEY) or {}).get("label", "") if isinstance(d.get(DEFAULT_KEY), dict) else ""
    prof = _profiles(d)
    if lb in prof:
        return lb
    for k in prof:
        if is_complete(k):
            return k
    return ""


def _mark(d_pending: dict, key: str, act) -> None:
    d_pending[key] = act


def set_company(label: str, name: str, account: str) -> None:
    rec = {"name": (name or "").strip(), "account": account_digits(account)}
    with _lock:
        d = _load(FILE)
        d[label] = rec
        _save(FILE, d)
        pend = _load(PENDING)
        pend[label] = "up"
        _save(PENDING, pend)
    threading.Thread(target=flush, daemon=True).start()


def delete_company(label: str) -> None:
    with _lock:
        d = _load(FILE)
        d.pop(label, None)
        _save(FILE, d)
        pend = _load(PENDING)
        pend[label] = "del"
        _save(PENDING, pend)
    threading.Thread(target=flush, daemon=True).start()


def set_default(label: str) -> None:
    with _lock:
        d = _load(FILE)
        d[DEFAULT_KEY] = {"label": label}
        _save(FILE, d)
        pend = _load(PENDING)
        pend[DEFAULT_KEY] = "up"
        _save(PENDING, pend)
    threading.Thread(target=flush, daemon=True).start()


def flush() -> bool:
    try:
        import cloud_sync
        if not cloud_sync.is_configured():
            return False
        with _lock:
            pend = _load(PENDING)
            cur = _load(FILE)
        if not pend:
            return True
        rows = []
        for k, act in pend.items():
            if act == "del" or k not in cur:
                rows.append(cloud_sync._row(NS, k, None, True))
            else:
                rows.append(cloud_sync._row(NS, k, cur[k], False))
        if not cloud_sync._post_rows(rows):
            return False
        with _lock:
            now = _load(PENDING)
            for k, act in pend.items():
                if now.get(k) == act:
                    now.pop(k, None)
            _save(PENDING, now)
        return True
    except Exception:
        return False


def refresh() -> bool:
    """ดึงจาก cloud + ส่งของค้าง/ของที่มีแต่ในเครื่องขึ้น cloud"""
    try:
        import requests
        import cloud_sync
        url, key = cloud_sync._cfg()
        if not url:
            return False
        flush()
        r = requests.get(f"{url}/rest/v1/{cloud_sync.TABLE}",
                         headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=20,
                         params={"select": "k,v,deleted", "ns": f"eq.{NS}", "limit": "1000"})
        if r.status_code != 200:
            return False
        cloud = {x["k"]: x for x in r.json()}
        with _lock:
            pend, cur = _load(PENDING), _load(FILE)
            merged = {}
            for k, x in cloud.items():
                if k not in pend and not x.get("deleted") and isinstance(x.get("v"), dict):
                    merged[k] = x["v"]
            for k, v in cur.items():
                if pend.get(k) not in (None, "del"):
                    merged[k] = v
                elif k not in cloud and k not in pend:          # ยังไม่เคยขึ้น cloud (ข้อมูลเดิมในเครื่อง)
                    merged[k] = v
                    pend[k] = "up"
            _save(FILE, merged)
            _save(PENDING, pend)
        flush()
        return True
    except Exception:
        return False
