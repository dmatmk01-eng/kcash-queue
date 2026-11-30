"""
Activity Log — เก็บประวัติว่าใครทำอะไรเมื่อไหร่ (สำหรับ requirement ข้อ 2, 8)
เก็บข้าง config (พกพา): kcash_activity_log.json และ kcash_queue_log.json
+ sync ขึ้น Google Sheets (cloud_log) อัตโนมัติ

โครงสร้าง 1 รายการ:
{
    "time":   "2026-06-17T15:30:45",
    "user":   "It Support M",
    "action": "จัดคิว",
    "detail": "จัดคิว 3 วัน 90 รายการ",
    "company":"Hollywood88"
}
"""
import os
import json
import getpass
from datetime import datetime
from config import CONFIG_FILE, load_config

_MAX = 5000   # เก็บไม่เกินกี่รายการ (กันไฟล์โต)


_cloud_cfg_cache = None

def _cloud_cfg() -> dict:
    global _cloud_cfg_cache
    if _cloud_cfg_cache is None:
        try:
            c = load_config()
            _cloud_cfg_cache = {
                "supabase_url": c.get("supabase_url", ""),
                "supabase_key": c.get("supabase_key", ""),
            }
        except Exception:
            _cloud_cfg_cache = {}
    return _cloud_cfg_cache


def reload_cloud_cfg():
    global _cloud_cfg_cache
    _cloud_cfg_cache = None


def _path(name: str) -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), name)


_session_user = None   # ชื่อเล่นของผู้ใช้ที่ login อยู่ (ตั้งหลัง login)


def set_session_user(nickname: str) -> None:
    global _session_user
    _session_user = nickname or None


def current_user() -> str:
    if _session_user:
        return _session_user
    try:
        return getpass.getuser() or "user"
    except Exception:
        return "user"


def _load(fname: str) -> list:
    p = _path(fname)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return []


def _save(fname: str, rows: list) -> None:
    p = _path(fname)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rows[-_MAX:], f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ── Activity Log (ใครทำอะไรเมื่อไหร่) ──
def log(action: str, detail: str = "", company: str = "") -> None:
    user = current_user()
    rows = _load("kcash_activity_log.json")
    rows.append({
        "time":    datetime.now().isoformat(timespec="seconds"),
        "user":    user,
        "action":  action,
        "detail":  detail,
        "company": company,
    })
    _save("kcash_activity_log.json", rows)
    cc = _cloud_cfg()
    if cc.get("supabase_url"):
        try:
            import cloud_log
            cloud_log.append_activity_async(cc, user, action, detail, company)
        except Exception:
            pass


def load_activity() -> list:
    return list(reversed(_load("kcash_activity_log.json")))   # ใหม่สุดก่อน


# ── Queue Log (ประวัติการจัดคิว — ข้อ 5/8) ──
def log_queue(detail: str, items: list = None, company: str = "") -> None:
    user = current_user()
    rows = _load("kcash_queue_log.json")
    now = datetime.now().isoformat(timespec="seconds")
    rows.append({
        "time":    now,
        "user":    user,
        "detail":  detail,
        "company": company,
        "count":   len(items) if items else 0,
        "items":   items or [],   # [{doc, vendor, amount, day}]
    })
    _save("kcash_queue_log.json", rows)
    cc = _cloud_cfg()
    if cc.get("supabase_url"):
        try:
            import cloud_log
            cloud_log.append_queue_async(cc, user, detail, items, company,
                                         ts=now.replace("T", " "))
        except Exception:
            pass


def load_queue_log() -> list:
    return list(reversed(_load("kcash_queue_log.json")))


def update_queue_log(time_iso: str, detail: str, items: list = None) -> bool:
    """แก้ไขประวัติการจัดคิว 'อันเดิม' (ตาม time_iso) — ไม่สร้างอันใหม่
    ใช้ตอนดับเบิลคลิกเข้าไปแก้ไขประวัติแล้วบันทึก. คืน True ถ้าเจอ+อัปเดต"""
    rows = _load("kcash_queue_log.json")
    for r in rows:
        if r.get("time") == time_iso:
            r["detail"] = detail
            r["count"] = len(items) if items else 0
            r["items"] = items or []
            r["edited_at"] = datetime.now().isoformat(timespec="seconds")
            _save("kcash_queue_log.json", rows)
            return True
    return False


def delete_queue_log(time_iso: str) -> None:
    """ลบรายการประวัติการจัดคิวที่ตรงกับเวลา (ข้อ 9)"""
    rows = [r for r in _load("kcash_queue_log.json") if r.get("time") != time_iso]
    _save("kcash_queue_log.json", rows)


def clear_queue_log() -> None:
    _save("kcash_queue_log.json", [])


# ── Doc → History index (ข้อ "เคยจัดคิวไปแล้วกี่ครั้ง") ──
def get_doc_history_index(limit: int = 3000) -> dict:
    """รวบรวมประวัติการจัดคิวทั้งหมด (cloud ก่อน ถ้ามี ไม่งั้น local)
    คืน dict: {doc_no: [{"time":, "date":, "amount":, "vendor":}, ...]} เรียงใหม่→เก่า"""
    from collections import defaultdict
    idx = defaultdict(list)

    def _add(rows):
        for r in rows:
            items = r.get("items")
            if isinstance(items, str):
                try:
                    items = json.loads(items)
                except Exception:
                    items = []
            items = items or []
            t = r.get("time") or r.get("timestamp") or ""
            for it in items:
                doc = str(it.get("doc") or "").strip()
                if not doc:
                    continue
                idx[doc].append({
                    "time": t,
                    "date": str(it.get("date") or "")[:10],
                    "amount": it.get("amount"),
                    "vendor": it.get("vendor", ""),
                })

    cc = _cloud_cfg()
    used_cloud = False
    if cc.get("supabase_url") and cc.get("supabase_key"):
        try:
            import cloud_log
            cloud_rows = cloud_log.fetch_queue_logs(cc, limit=limit)
            if cloud_rows:
                _add(cloud_rows)
                used_cloud = True
        except Exception:
            pass
    if not used_cloud:
        _add(_load("kcash_queue_log.json"))

    for doc in idx:
        idx[doc].sort(key=lambda x: x.get("time", ""), reverse=True)
    return dict(idx)


def search(rows: list, query: str) -> list:
    """ค้นหาจาก วันที่ / ผู้ใช้ / action / รายละเอียด"""
    q = (query or "").strip().lower()
    if not q:
        return rows
    out = []
    for r in rows:
        blob = " ".join(str(r.get(k, "")) for k in
                        ("time", "user", "action", "detail", "company")).lower()
        if q in blob:
            out.append(r)
    return out


def export_csv(rows: list, path: str, cols: list) -> None:
    import csv
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([c[1] for c in cols])
        for r in rows:
            w.writerow([r.get(c[0], "") for c in cols])
