"""
Queue History — ประวัติการจัดคิวที่ทุกเครื่องเห็นตรงกัน

ที่มาข้อมูล
- cloud ตาราง queue_logs  : ทุกครั้งที่กดบันทึกคิว (เพิ่มอย่างเดียว ไม่แก้/ไม่ลบ = เป็น log ตรวจสอบ)
- ไฟล์ในเครื่อง           : kcash_queue_log.json (ประวัติของเครื่องนี้)
- การแก้/ลบประวัติ        : เก็บเป็น 'รายการเปลี่ยนแปลง' ในตาราง kcash_sync (ns=history)
                            ทุกเครื่องนำไปซ้อนทับตอนแสดง
สิทธิ์: แก้/ลบได้เฉพาะประวัติที่บันทึกจากเครื่องตัวเอง

ออฟไลน์ได้: เก็บสำเนาจาก cloud ไว้ใน kcash_history_cache.json และส่งของค้างใหม่เมื่อต่อเน็ตได้
"""
import os
import json
import threading
from datetime import datetime

import requests

import activity_log
import cloud_log
import cloud_sync
from config import CONFIG_FILE, load_config

NS = "history"
_PAGE = 200
_MATCH_SECONDS = 3        # เวลาในเครื่องกับบน cloud ของรายการเดียวกัน ต่างกันได้ไม่เกินนี้

_lock = threading.RLock()
_refresh_lock = threading.Lock()      # กันรีเฟรช/ส่งของค้างซ้อนกัน


# ── ไฟล์ ───────────────────────────────────────────────────────

def _path(name: str) -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), name)


def _read(name: str, default):
    try:
        with open(_path(name), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except Exception:
        return default


def _write(name: str, data) -> None:
    try:
        tmp = _path(name) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, _path(name))
    except Exception:
        pass


CACHE_FILE = "kcash_history_cache.json"        # สำเนาแถวจาก cloud
CHANGES_FILE = "kcash_history_changes.json"    # การแก้/ลบ  {key: {v, deleted, sent}}
PENDING_FILE = "kcash_history_pending.json"    # บันทึกคิวที่ยังส่งขึ้น cloud ไม่ได้


def _cfg():
    try:
        c = load_config()
        url = (c.get("supabase_url") or "").rstrip("/")
        key = c.get("supabase_key") or ""
        return (url, key) if url and key else (None, None)
    except Exception:
        return None, None


# ── ตัวช่วยแปลงข้อมูล ──────────────────────────────────────────

def _norm_time(t) -> str:
    return str(t or "").replace("T", " ")[:19]


def _machine_base(m) -> str:
    return str(m or "").replace(" (migrated)", "").strip()


def this_machine() -> str:
    return cloud_log._machine


def _items(v) -> list:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            return []
    return v if isinstance(v, list) else []


def _sig(items: list):
    return tuple((i.get("doc"), i.get("day"), round(float(i.get("amount") or 0), 2)) for i in items)


def _key(t, user, machine) -> str:
    return f"{_norm_time(t)}|{user or ''}|{_machine_base(machine)}"


def _close(a: str, b: str) -> bool:
    try:
        d = datetime.fromisoformat(a) - datetime.fromisoformat(b)
        return abs(d.total_seconds()) <= _MATCH_SECONDS
    except Exception:
        return a == b


# ── ส่งของค้าง ─────────────────────────────────────────────────

def add_pending(row: dict) -> None:
    """บันทึกคิวส่งขึ้น cloud ไม่สำเร็จ → จดไว้ส่งใหม่"""
    with _lock:
        rows = _read(PENDING_FILE, [])
        rows.append(row)
        _write(PENDING_FILE, rows[-500:])


def remove_pending(row: dict) -> None:
    with _lock:
        _write(PENDING_FILE, [x for x in _read(PENDING_FILE, []) if x != row])


def _flush_pending(url, key) -> None:
    with _lock:
        rows = _read(PENDING_FILE, [])
    if not rows:
        return
    sent = []
    head = {"apikey": key, "Authorization": f"Bearer {key}"}
    for row in rows:
        try:
            r = requests.get(f"{url}/rest/v1/queue_logs", headers=head, timeout=15, params={
                "select": "id", "limit": "1", "timestamp": f"eq.{row['timestamp']}",
                "username": f"eq.{row.get('username', '')}", "machine": f"eq.{row.get('machine', '')}"})
            if r.status_code != 200:
                break
            if not r.json():        # ยังไม่มีบน cloud จริง ๆ ค่อยส่ง (กันซ้ำกรณีส่งถึงแต่ไม่ได้รับคำตอบ)
                p = requests.post(f"{url}/rest/v1/queue_logs", json=row, timeout=20,
                                  headers=dict(head, **{"Content-Type": "application/json",
                                                        "Prefer": "return=minimal"}))
                if p.status_code not in (200, 201):
                    break
            sent.append(row)
        except Exception:
            break
    if sent:
        with _lock:
            left = [x for x in _read(PENDING_FILE, []) if x not in sent]
            _write(PENDING_FILE, left)


def _flush_changes() -> None:
    with _lock:
        changes = _read(CHANGES_FILE, {})
    todo = {k: c for k, c in changes.items() if not c.get("sent")}
    if not todo:
        return
    rows = [cloud_sync._row(NS, k, c.get("v"), c.get("deleted", False)) for k, c in todo.items()]
    if cloud_sync._post_rows(rows):
        with _lock:
            now = _read(CHANGES_FILE, {})
            for k, c in todo.items():
                if k in now and now[k].get("at") == c.get("at"):
                    now[k]["sent"] = True
            _write(CHANGES_FILE, now)


# ── ดึงจาก cloud ───────────────────────────────────────────────

def _pull_rows(url, key) -> bool:
    """ดึงเฉพาะแถวใหม่ (id มากกว่าที่มีในสำเนา)"""
    head = {"apikey": key, "Authorization": f"Bearer {key}"}
    with _lock:
        cache = _read(CACHE_FILE, [])
    last = max((int(r.get("id") or 0) for r in cache), default=0)
    new = []
    ok = True
    while True:
        try:
            r = requests.get(f"{url}/rest/v1/queue_logs", headers=head, timeout=40, params={
                "select": "id,timestamp,username,detail,company,item_count,items,machine",
                "id": f"gt.{last}", "order": "id.asc", "limit": str(_PAGE)})
            if r.status_code != 200:
                ok = False
                break
            page = r.json()
        except Exception:
            ok = False
            break
        if not page:
            break
        new.extend(page)
        last = int(page[-1]["id"])
        if len(page) < _PAGE:
            break
    if new:
        with _lock:
            cache = _read(CACHE_FILE, [])
            have = {r.get("id") for r in cache}
            cache.extend(r for r in new if r.get("id") not in have)
            _write(CACHE_FILE, cache)
    return ok


def _pull_changes(url, key) -> bool:
    head = {"apikey": key, "Authorization": f"Bearer {key}"}
    out, offset = [], 0
    try:
        while True:
            r = requests.get(f"{url}/rest/v1/{cloud_sync.TABLE}", headers=head, timeout=20, params={
                "select": "k,v,deleted,updated_at", "ns": f"eq.{NS}", "order": "k",
                "limit": "1000", "offset": str(offset)})
            if r.status_code != 200:
                return False
            page = r.json()
            out.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
    except Exception:
        return False
    with _lock:
        changes = _read(CHANGES_FILE, {})
        for row in out:
            cur = changes.get(row["k"])
            if cur and not cur.get("sent"):
                continue                      # ของเครื่องนี้ยังไม่ได้ส่ง → ของเครื่องนี้ชนะ
            changes[row["k"]] = {"v": row.get("v"), "deleted": bool(row.get("deleted")),
                                 "at": row.get("updated_at"), "sent": True}
        _write(CHANGES_FILE, changes)
    return True


def refresh() -> bool:
    """ส่งของค้าง + ดึงของใหม่ (เรียกจากเบื้องหลัง) — คืน False ถ้าต่อ cloud ไม่ได้"""
    url, key = _cfg()
    if not url:
        return False
    with _refresh_lock:
        _flush_pending(url, key)
        _flush_changes()
        a = _pull_rows(url, key)
        b = _pull_changes(url, key)
    return a and b


# ── รวมเป็นรายการที่ใช้แสดง ────────────────────────────────────

def load() -> list:
    """ประวัติทั้งหมด (ในเครื่อง + สำเนาจาก cloud + การแก้/ลบ) เรียงใหม่→เก่า ไม่ต้องต่อเน็ต"""
    with _lock:
        cache = _read(CACHE_FILE, [])
        changes = _read(CHANGES_FILE, {})
    me = this_machine()
    recs, by_user = [], {}

    for r in sorted(cache, key=lambda x: _norm_time(x.get("timestamp"))):
        t = _norm_time(r.get("timestamp"))
        user = r.get("username") or ""
        machine = _machine_base(r.get("machine"))
        items = _items(r.get("items"))
        sig = _sig(items)
        same = by_user.setdefault(user, [])
        older = next((x for x in same[-20:] if x["machine"] == machine and x["_t"] == t), None)
        if older is not None:                 # เวลาเดียวกันเป๊ะ = รายการเดียวกัน (ฉบับแก้ที่อัปทีหลังชนะ)
            older.update({"detail": r.get("detail") or "", "items": items,
                          "count": r.get("item_count") or len(items), "_sig": sig})
            continue
        if any(x["machine"] == machine and x["_sig"] == sig and _close(x["_t"], t) for x in same[-20:]):
            continue                          # แถวซ้ำจากการอัปโหลดย้อนหลัง (migrated)
        rec = {"time": t.replace(" ", "T"), "user": user, "detail": r.get("detail") or "",
               "count": r.get("item_count") or len(items), "items": items, "machine": machine,
               "mine": machine.lower() == me.lower(), "local_time": None,
               "key": _key(t, user, machine), "_t": t, "_sig": sig}
        recs.append(rec)
        same.append(rec)

    taken = set()
    for r in activity_log.load_queue_log():
        t = _norm_time(r.get("time"))
        user = r.get("user") or ""
        items = r.get("items") or []
        sig = _sig(items)
        near = [x for x in by_user.get(user, []) if id(x) not in taken and _close(x["_t"], t)
                and (x["machine"].lower() == me.lower() or not x["machine"])]
        hit = next((x for x in near if x["_sig"] == sig), None)
        if hit is None and r.get("edited_at") and near:
            hit = near[0]
        if hit is None:                       # มีแต่ในเครื่อง (ยังไม่ขึ้น cloud)
            hit = {"user": user, "machine": me, "key": _key(t, user, me), "_t": t, "_sig": sig}
            recs.append(hit)
        taken.add(id(hit))
        hit.update({"time": r.get("time", ""), "detail": r.get("detail", ""),
                    "count": r.get("count", len(items)), "items": items,
                    "mine": True, "local_time": r.get("time", "")})

    out = []
    for rec in recs:
        c = changes.get(rec["key"])
        if c:
            if c.get("deleted"):
                continue
            v = c.get("v") or {}
            rec.update({"detail": v.get("detail", rec["detail"]), "items": v.get("items", rec["items"]),
                        "count": v.get("count", rec["count"])})
        rec.pop("_t", None)
        rec.pop("_sig", None)
        out.append(rec)
    out.sort(key=lambda x: _norm_time(x.get("time")), reverse=True)
    return out


# ── แก้ / ลบ (เฉพาะของเครื่องตัวเอง) ──────────────────────────

def _put_change(k: str, v, deleted: bool) -> None:
    with _lock:
        changes = _read(CHANGES_FILE, {})
        changes[k] = {"v": v, "deleted": deleted, "sent": False,
                      "at": datetime.now().isoformat()}
        _write(CHANGES_FILE, changes)
    threading.Thread(target=_flush_changes, daemon=True).start()


def update(rec: dict, detail: str, items: list) -> bool:
    """แก้ประวัติเดิม — คืน False ถ้าไม่ใช่ของเครื่องนี้"""
    if not rec.get("mine"):
        return False
    if rec.get("local_time"):
        activity_log.update_queue_log(rec["local_time"], detail, items=items)
    _put_change(rec["key"], {"detail": detail, "items": items, "count": len(items),
                             "edited_by": activity_log.current_user()}, False)
    rec.update({"detail": detail, "items": items, "count": len(items)})
    return True


def delete(rec: dict) -> bool:
    """ลบประวัติ (ซ่อนจากทุกเครื่อง; log ตรวจสอบบน cloud ยังอยู่) — คืน False ถ้าไม่ใช่ของเครื่องนี้"""
    if not rec.get("mine"):
        return False
    if rec.get("local_time"):
        activity_log.delete_queue_log(rec["local_time"])
    _put_change(rec["key"], None, True)
    return True
