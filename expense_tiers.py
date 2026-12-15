"""
Expense Tiers — ระบบแยกประเภทรายการจ่ายเงิน (เริ่ม ส.ค. 2569)

3 ระดับ:
  "normal"  — ยอด >10,000 สะสมรวม 150,000/วัน จ่ายตามรอบปกติ
  "small"   — ยอด ≤10,000 แยกออก จ่ายใน 7 วันทำการ
  "urgent"  — ยอด ≤20,000 manual เลือก จ่ายใน 2 วันทำการ (วงเงิน 20,000/วัน)

เก็บข้าง config: kcash_expense_tiers.json
{
  "EXP037864": "urgent",
  ...
}
รายการที่ไม่มีใน file → classify อัตโนมัติจาก amount

Cloud sync: ซิงค์ข้อมูล tier ขึ้น Supabase table "expense_tiers"
เพื่อให้ทุกเครื่องเห็นรายการด่วนเหมือนกัน
"""
import os
import json
import threading
from config import CONFIG_FILE

TIER_NORMAL = "normal"
TIER_SMALL = "small"
TIER_URGENT = "urgent"

SMALL_THRESHOLD = 10_000
URGENT_THRESHOLD = 20_000
URGENT_DAILY_LIMIT = 20_000
SMALL_PAY_DAYS = 7
URGENT_PAY_DAYS = 2

_cloud_cfg = {}


# ── Credit Vendors (ร้านค้าเครดิต — ไม่นับเป็นรายการย่อย) ─────
def _credit_path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), "kcash_credit_vendors.json")


def load_credit_vendors() -> list:
    p = _credit_path()
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return []


def save_credit_vendors(vendors: list) -> None:
    p = _credit_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(vendors, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


_credit_cache: list | None = None


def _credit_cache_clear():
    global _credit_cache
    _credit_cache = None


def is_credit_vendor(vendor_name: str) -> bool:
    global _credit_cache
    if not vendor_name:
        return False
    if _credit_cache is None:
        _credit_cache = load_credit_vendors()
    name = vendor_name.strip()
    for v in _credit_cache:
        cv = (v.get("name") or "").strip()
        if cv and cv in name:
            return True
    try:                                    # สะกดต่างกันเล็กน้อย (บริษัท/จำกัด/วงเล็บ)
        import credit_limits
        return credit_limits.find(name, _credit_cache) is not None
    except Exception:
        return False


# ── Credit Vendors Cloud Sync ──────────────────────────────────
def sync_credit_vendors_from_cloud() -> bool:
    if not _cloud_ok():
        return False
    try:
        import requests
        r = requests.get(
            f"{_cloud_url()}/rest/v1/credit_vendors",
            headers=_cloud_headers_read(),
            params={"select": "name,product,term,credit_limit,note", "order": "id"},
            timeout=15,
        )
        if r.status_code != 200:
            return False
        cloud = r.json()
        if cloud:
            vendors = []
            for row in cloud:
                vendors.append({
                    "name": row.get("name", ""),
                    "product": row.get("product", ""),
                    "term": row.get("term", ""),
                    "limit": row.get("credit_limit", ""),
                    "note": row.get("note", ""),
                })
            save_credit_vendors(vendors)
            _credit_cache_clear()
        else:
            local = load_credit_vendors()
            if local:
                _push_credit_vendors_to_cloud(local)
        return True
    except Exception:
        return False


def _push_credit_vendors_to_cloud(vendors: list) -> bool:
    if not _cloud_ok() or not vendors:
        return False
    try:
        import requests
        requests.delete(
            f"{_cloud_url()}/rest/v1/credit_vendors",
            headers=_cloud_headers_write(),
            params={"id": "gt.0"},
            timeout=10,
        )
        rows = []
        for v in vendors:
            rows.append({
                "name": v.get("name", ""),
                "product": v.get("product", ""),
                "term": v.get("term", ""),
                "credit_limit": v.get("limit", ""),
                "note": v.get("note", ""),
            })
        r = requests.post(
            f"{_cloud_url()}/rest/v1/credit_vendors",
            headers=_cloud_headers_write(),
            json=rows,
            timeout=15,
        )
        return r.status_code in (200, 201)
    except Exception:
        return False


def save_credit_vendors_with_cloud(vendors: list) -> bool:
    save_credit_vendors(vendors)
    _credit_cache_clear()
    if _cloud_ok():
        return _push_credit_vendors_to_cloud(vendors)
    return True


def save_credit_vendors_with_cloud_async(vendors: list, callback=None) -> None:
    save_credit_vendors(vendors)
    _credit_cache_clear()
    if not _cloud_ok():
        if callback:
            callback(True)
        return
    def _run():
        ok = _push_credit_vendors_to_cloud(vendors)
        if callback:
            callback(ok)
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def _path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), "kcash_expense_tiers.json")


def _load() -> dict:
    p = _path()
    if not os.path.exists(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def _save(d: dict) -> None:
    p = _path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def get_tier(doc_id: str, amount: float = 0, vendor_name: str = "") -> str:
    d = _load()
    stored = d.get(str(doc_id))
    if stored in (TIER_NORMAL, TIER_SMALL, TIER_URGENT):
        return stored
    return auto_classify(amount, vendor_name)


def auto_classify(amount: float, vendor_name: str = "") -> str:
    if amount <= SMALL_THRESHOLD:
        if is_credit_vendor(vendor_name):
            return TIER_NORMAL
        return TIER_SMALL
    return TIER_NORMAL


def set_tier(doc_id: str, tier: str) -> None:
    if tier not in (TIER_NORMAL, TIER_SMALL, TIER_URGENT):
        return
    d = _load()
    d[str(doc_id)] = tier
    _save(d)
    _upsert_cloud_async(str(doc_id), tier)


def set_urgent(doc_id: str) -> None:
    set_tier(doc_id, TIER_URGENT)


def clear_urgent(doc_id: str) -> None:
    d = _load()
    doc_id = str(doc_id)
    if doc_id in d:
        del d[doc_id]
        _save(d)
    _delete_cloud_async(doc_id)


def clear_tier(doc_id: str) -> None:
    clear_urgent(doc_id)


def list_urgent() -> list:
    return [k for k, v in _load().items() if v == TIER_URGENT]


def classify_expenses(expenses: list, amount_fn=None, vendor_fn=None) -> dict:
    """แยก expenses ออกเป็น 3 กอง
    Returns: {"normal": [...], "small": [...], "urgent": [...]}
    """
    if amount_fn is None:
        amount_fn = lambda e: abs(float(e.get("totalBeforeTax") or e.get("total") or 0))
    if vendor_fn is None:
        vendor_fn = lambda e: (e.get("contactName") or e.get("vendorName") or "")

    result = {TIER_NORMAL: [], TIER_SMALL: [], TIER_URGENT: []}
    for exp in expenses:
        eid = str(exp.get("recordId") or exp.get("documentId") or exp.get("id") or "")
        amt = amount_fn(exp)
        vname = vendor_fn(exp)
        tier = get_tier(eid, amt, vname)
        result[tier].append(exp)
    return result


# ── Cloud Sync (Supabase) ───────────────────────────────────────

def init_cloud(cfg: dict) -> None:
    global _cloud_cfg
    _cloud_cfg = dict(cfg) if cfg else {}


def _cloud_ok() -> bool:
    return bool(_cloud_cfg.get("supabase_url") and _cloud_cfg.get("supabase_key"))


def _cloud_headers_write() -> dict:
    key = _cloud_cfg.get("supabase_key", "")
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }


def _cloud_headers_read() -> dict:
    key = _cloud_cfg.get("supabase_key", "")
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }


def _cloud_url() -> str:
    return _cloud_cfg.get("supabase_url", "").rstrip("/")


def _upsert_cloud(doc_id: str, tier: str) -> bool:
    if not _cloud_ok():
        return False
    try:
        import requests
        r = requests.post(
            f"{_cloud_url()}/rest/v1/expense_tiers",
            headers=_cloud_headers_write(),
            json={"doc_id": doc_id, "tier": tier},
            timeout=10,
        )
        return r.status_code in (200, 201)
    except Exception:
        return False


def _upsert_cloud_async(doc_id: str, tier: str) -> None:
    if not _cloud_ok():
        return
    t = threading.Thread(target=_upsert_cloud, args=(doc_id, tier), daemon=True)
    t.start()


def _delete_cloud(doc_id: str) -> bool:
    if not _cloud_ok():
        return False
    try:
        import requests
        r = requests.delete(
            f"{_cloud_url()}/rest/v1/expense_tiers",
            headers=_cloud_headers_write(),
            params={"doc_id": f"eq.{doc_id}"},
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception:
        return False


def _delete_cloud_async(doc_id: str) -> None:
    if not _cloud_ok():
        return
    t = threading.Thread(target=_delete_cloud, args=(doc_id,), daemon=True)
    t.start()


def sync_from_cloud() -> bool:
    """ดึงข้อมูล tier จาก cloud มา merge กับ local (cloud wins)"""
    if not _cloud_ok():
        return False
    try:
        import requests
        r = requests.get(
            f"{_cloud_url()}/rest/v1/expense_tiers",
            headers=_cloud_headers_read(),
            params={"select": "doc_id,tier"},
            timeout=15,
        )
        if r.status_code != 200:
            return False
        cloud_data = {row["doc_id"]: row["tier"] for row in r.json()}
        if not cloud_data:
            local = _load()
            if local:
                _push_all_to_cloud(local)
            return True
        local = _load()
        local.update(cloud_data)
        remove = [k for k, v in local.items() if k not in cloud_data and v == TIER_URGENT]
        for k in remove:
            del local[k]
        _save(local)
        return True
    except Exception:
        return False


def sync_from_cloud_async(callback=None) -> None:
    if not _cloud_ok():
        return
    def _run():
        ok = sync_from_cloud()
        if callback:
            callback(ok)
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def _push_all_to_cloud(data: dict) -> bool:
    """อัพโหลด local tiers ทั้งหมดขึ้น cloud (ครั้งแรก)"""
    if not _cloud_ok() or not data:
        return False
    try:
        import requests
        rows = [{"doc_id": k, "tier": v} for k, v in data.items()]
        r = requests.post(
            f"{_cloud_url()}/rest/v1/expense_tiers",
            headers=_cloud_headers_write(),
            json=rows,
            timeout=30,
        )
        return r.status_code in (200, 201)
    except Exception:
        return False
