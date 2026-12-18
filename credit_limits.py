"""
วงเงินเครดิตซัพพลายเออร์ — เทียบยอดค้างจ่ายใน FlowAccount กับวงเงินของแต่ละซัพ

- วงเงิน / เครดิต Term / หมายเหตุ  : เก็บในรายการ "ร้านค้าเครดิต" (expense_tiers) ซิงก์ cloud อยู่แล้ว
- เกณฑ์เตือน (%) รายซัพ            : เก็บใน kcash_credit_threshold.json ซิงก์ผ่าน kcash_sync (ns = credit_threshold)
- ยอดค้างจ่าย                      : รวมจากใบที่ยังไม่จ่ายใน FlowAccount ของซัพรายนั้น (ไม่ต้องกรอกเอง)
- นำเข้าวงเงินจาก Google Sheet     : ตารางต้องแชร์ลิงก์ไว้ (ใครมีลิงก์ดูได้)

สถานะ: none = ไม่มีวงเงิน | ok = ปกติ | warn = ใช้ถึงเกณฑ์เตือน | over = เกินวงเงิน
"""
import csv
import io
import difflib
import json
import os
import re
import threading
import time
from datetime import datetime
from functools import lru_cache

import expense_tiers
from config import CONFIG_FILE

DEFAULT_THRESHOLD = 80.0
THRESHOLD_NS = "credit_threshold"
SHEET_NS = "credit_sheet"
SYNC_MIN_GAP = 300             # ดึงชีตอัตโนมัติไม่ถี่กว่านี้ (วินาที)
SHRINK_LIMIT = 0.5             # ชีตเหลือน้อยกว่าครึ่งของครั้งก่อน = ผิดปกติ ไม่ทับของเดิม
_sync_lock = threading.Lock()
_last_sync = 0.0
_NOISE = re.compile(r"บริษัท|ห้างหุ้นส่วนจำกัด|ห้างหุ้นส่วน|จำกัด|จ่ากัด|\(มหาชน\)|หจก\.?|บจก\.?|[\s.\-,]")


@lru_cache(maxsize=4096)
def norm(name: str) -> str:
    """ชื่อแบบตัดคำนำหน้า/ท้ายบริษัท วงเล็บ และช่องว่าง เพื่อเทียบชื่อที่สะกดต่างกันเล็กน้อย"""
    s = re.sub(r"\([^)]*\)|（[^）]*）", "", name or "")
    return _NOISE.sub("", s).lower()


@lru_cache(maxsize=65536)
def _close(na: str, nb: str) -> bool:
    """ชื่อยาวพอและเหมือนกันเกือบทั้งหมด (พิมพ์ผิด 1-2 ตัว เช่น ดี./ตี.)"""
    if len(na) < 8 or len(nb) < 8 or abs(len(na) - len(nb)) > 2:
        return False
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.9


def same_vendor(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if len(na) >= 3 and len(nb) >= 3 and (na in nb or nb in na):
        return True
    return _close(na, nb)


def find(contact_name: str, vendors: list):
    """ร้านค้าเครดิตที่ตรงกับชื่อผู้ติดต่อ (ชื่อยาวสุดชนะ) — ไม่เจอ = None"""
    best, best_len = None, 0
    for v in vendors:
        if same_vendor(v.get("name", ""), contact_name) and len(norm(v.get("name", ""))) > best_len:
            best, best_len = v, len(norm(v.get("name", "")))
    return best


def is_installment(v: dict) -> bool:
    """ค่างวดรายเดือน (ลีสซิ่ง/สินเชื่อ) — หมายเหตุเขียน 'วันครบกำหนดชำระ ทุกวันที่ …' ไม่ใช่วงเงินเครดิต"""
    return "ครบกำหนดชำระ" in (v.get("note") or "")


def parse_amount(text):
    try:
        return float(re.sub(r"[^\d.]", "", str(text or "")) or 0) or None
    except ValueError:
        return None


# ── เกณฑ์เตือนรายซัพ ──
def _tpath() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), "kcash_credit_threshold.json")


def load() -> dict:
    try:
        with open(_tpath(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict) -> None:
    try:
        with open(_tpath(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def set_threshold(name: str, pct) -> None:
    """pct=None/ว่าง = กลับไปใช้ค่ามาตรฐาน"""
    d = load()
    if pct in (None, ""):
        if name in d:
            d.pop(name)
            _save(d)
            _push(name, None, True)
        return
    pct = float(pct)
    if d.get(name) != pct:
        d[name] = pct
        _save(d)
        _push(name, pct, False)


def _push(name, value, deleted):
    try:
        import cloud_sync
        cloud_sync.push_async(THRESHOLD_NS, name, value, deleted)
    except Exception:
        pass


# ── ลิงก์ชีต (ซิงก์ทุกเครื่อง) + สถานะการดึง (เฉพาะเครื่อง) ──
def _sheet_path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), "kcash_credit_sheet.json")


def _state_path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), "kcash_credit_sheet_state.json")


def _read(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(path: str, d: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass


def load_sheet() -> dict:
    return _read(_sheet_path())


def _save_sheet(d: dict) -> None:
    _write(_sheet_path(), d)


def sheet_url() -> str:
    return str(load_sheet().get("url") or "")


def set_sheet_url(url: str) -> None:
    """ตั้งลิงก์ชีต = เปิดดึงอัตโนมัติ (ทุกเครื่อง) / ว่าง = ปิด"""
    url = (url or "").strip()
    _save_sheet({"url": url} if url else {})
    try:
        import cloud_sync
        cloud_sync.push_async(SHEET_NS, "url", url or None, deleted=not url)
    except Exception:
        pass


def sheet_status() -> str:
    if not sheet_url():
        return "ดึงวงเงินจากชีตอัตโนมัติ: ปิดอยู่ (กด 📥 แล้ววางลิงก์เพื่อเปิด)"
    last = _read(_state_path()).get("last", "")
    return "ดึงวงเงินจากชีตอัตโนมัติ: เปิด — ทุกครั้งที่รีเฟรช" + (f" (ล่าสุด {last})" if last else "")


def sync_from_sheet(force: bool = False) -> dict:
    """ดึงวงเงินจากชีตแล้วรวมเข้ารายการร้านค้าเครดิต (ไม่ลบร้านที่ไม่อยู่ในชีต)
    คืน {"ran", "changed", "added", "updated", "error"} — อ่านชีตไม่ได้/ผิดปกติ = ไม่แตะของเดิม"""
    global _last_sync
    out = {"ran": False, "changed": False, "added": 0, "updated": 0, "error": ""}
    url = sheet_url()
    if not url or (not force and time.time() - _last_sync < SYNC_MIN_GAP):
        return out
    if not _sync_lock.acquire(blocking=False):
        return out
    try:
        out["ran"] = True
        _last_sync = time.time()
        try:
            rows = parse_sheet(fetch_sheet(url))
        except Exception as exc:
            out["error"] = str(exc)
            return out
        state = _read(_state_path())
        prev = int(state.get("rows") or 0)
        if not rows or (prev and len(rows) < prev * SHRINK_LIMIT):
            out["error"] = f"ชีตผิดปกติ (เหลือ {len(rows)} ร้าน จากเดิม {prev}) — ไม่อัปเดต"
            return out
        existing = expense_tiers.load_credit_vendors()
        merged, added, _upd, _skip = merge(rows, existing)
        out["added"] = added
        out["updated"] = sum(1 for e, m in zip(existing, merged) if e != m)
        out["changed"] = merged != existing
        if out["changed"]:
            expense_tiers.save_credit_vendors_with_cloud(merged)
        _write(_state_path(), {"rows": len(rows), "last": datetime.now().strftime("%d/%m %H:%M")})
        return out
    finally:
        _sync_lock.release()


LATEST: list = []              # แถวล่าสุดจากหน้าคิว (หน้าจออื่นใช้เตือนโดยไม่ต้องคำนวณใหม่)


def set_latest(rows: list) -> None:
    global LATEST
    LATEST = rows or []


def risky(names) -> list:
    """ซัพที่ 🟠/🔴 และตรงกับชื่อผู้ขายในรายการ names — เรียงใช้วงเงินมากสุดก่อน"""
    names = [n for n in names if n]
    out = [r for r in LATEST if r["status"] in ("warn", "over")
           and any(same_vendor(r["name"], n) for n in names)]
    return sorted(out, key=lambda r: -(r["pct"] or 0))


# ── ยอดใช้ไป / สถานะ ──
def usage(expenses: list, amount_of, skip) -> list:
    """ต่อร้านค้าเครดิต 1 แถว: name, limit, used, remaining, pct, threshold, status, docs
    skip(e) = True → ไม่นับ (จ่ายแล้ว/ไม่อนุมัติ/ไม่ใช่ใบค้างจ่าย)"""
    vendors = expense_tiers.load_credit_vendors()
    th = load()
    rows = [{"name": v.get("name", ""), "vendor": v, "limit": parse_amount(v.get("limit")),
             "installment": is_installment(v), "used": 0.0, "docs": []} for v in vendors if v.get("name")]
    credit = [r["vendor"] for r in rows if not r["installment"]]
    for e in expenses:
        if skip(e):
            continue
        hit = find(e.get("contactName") or e.get("vendorName") or "", credit)
        if hit is None:
            continue
        row = next(r for r in rows if r["vendor"] is hit)
        row["used"] += amount_of(e)
        row["docs"].append(e)
    for r in rows:
        r["threshold"] = th.get(r["name"], DEFAULT_THRESHOLD)
        lim = r["limit"]
        r["remaining"] = (lim - r["used"]) if lim else None
        r["pct"] = (r["used"] / lim * 100) if lim else None
        if r["installment"]:
            r["status"] = "inst"
            r["limit"] = r["remaining"] = r["pct"] = None
        elif not lim:
            r["status"] = "none"
        elif r["used"] >= lim:
            r["status"] = "over"
        elif r["pct"] >= r["threshold"]:
            r["status"] = "warn"
        else:
            r["status"] = "ok"
    return rows


def row_for(contact_name: str, rows: list):
    mine = [r for r in rows if same_vendor(r["name"], contact_name)]
    return next((r for r in mine if r["status"] not in ("none", "inst")), None) or (mine[0] if mine else None)


MEANING = {
    "ok": "🟢 ปกติ — ค้างจ่ายยังไม่ถึงเกณฑ์เตือน",
    "warn": "🟠 ใกล้เต็ม — ค้างจ่ายถึงเกณฑ์เตือนแล้ว เหลือวงเงินสั่งของเพิ่มได้น้อย",
    "over": "🔴 เกินวงเงิน — ค้างจ่ายเกินวงเงินเครดิตแล้ว ซัพอาจไม่รับออเดอร์เพิ่ม ควรจ่ายใบค้างก่อน",
}

LEGEND_HTML = (
    "<b>วิธีอ่าน:</b> วงเงิน = เครดิตสูงสุดที่ซัพให้เรา • ค้างจ่าย = ยอดที่เรายังไม่จ่ายซัพรายนั้น • "
    "เหลือ = วงเงิน − ค้างจ่าย (คือสั่งของเพิ่มได้อีกเท่านี้)<br>"
    "🟢 <b>ปกติ</b> ยังไม่ถึงเกณฑ์ &nbsp;|&nbsp; "
    "🟠 <b>ใกล้เต็ม</b> ค้างจ่ายถึง 'เตือนที่ %' ของวงเงิน (ไม่ได้ตั้ง = 80%) สั่งของเพิ่มได้น้อย &nbsp;|&nbsp; "
    "🔴 <b>เกินวงเงิน</b> ซัพอาจไม่รับออเดอร์เพิ่ม ต้องจ่ายใบค้างก่อน<br>"
    "ซัพที่ 🟠/🔴 ถ้าฝ่ายผลิตรอของด่วน ให้คลิกแถวซัพ แล้วกด 'เลือกใบของซัพที่เลือก ดันขึ้นบน' เพื่อจ่ายก่อน"
)

HEADER_TIPS = {
    3: "เครดิตสูงสุดที่ซัพให้เรา (มาจากชีต)",
    5: "เกณฑ์เตือนของซัพรายนี้: ค้างจ่ายถึง % นี้ของวงเงิน → ขึ้น ใกล้เต็ม (ว่าง = 80)",
    6: "ยอดที่ยังไม่จ่ายของซัพรายนี้ รวมจากใบใน FlowAccount (ไม่รวมไม่อนุมัติ/จ่ายแล้วรออัปเดต)",
    7: "วงเงิน − ค้างจ่าย = สั่งของเพิ่มได้อีกเท่านี้ (ติดลบ = เกินวงเงิน)",
    8: "ค้างจ่าย ÷ วงเงิน",
    9: "🟢 ปกติ / 🟠 ใกล้เต็ม (ถึงเกณฑ์เตือน) / 🔴 เกินวงเงิน",
}


def tip(r: dict) -> str:
    if r["status"] == "inst":
        return "ค่างวดรายเดือน (ไม่ใช่วงเงินเครดิต)"
    if r["status"] == "none":
        return "เครดิต: ยังไม่ได้กำหนดวงเงิน"
    return (f"{MEANING[r['status']]}\n"
            f"ค้างจ่าย {r['used']:,.2f} จากวงเงิน {r['limit']:,.2f} ({r['pct']:.0f}%) "
            f"เหลือ {r['remaining']:,.2f} • เตือนที่ {r['threshold']:g}%")


# ── นำเข้าจาก Google Sheet ──
def sheet_csv_url(url: str) -> str:
    m = re.search(r"/spreadsheets/d/([\w-]+)", url or "")
    if not m:
        raise ValueError("ลิงก์ไม่ใช่ Google Sheet")
    g = re.search(r"[#&?]gid=(\d+)", url)
    return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv" + (f"&gid={g.group(1)}" if g else "")


def fetch_sheet(url: str) -> str:
    import requests
    r = requests.get(sheet_csv_url(url), timeout=30)
    if r.status_code != 200 or "text/csv" not in r.headers.get("content-type", ""):
        raise RuntimeError("เปิดตารางไม่ได้ — ต้องตั้งแชร์เป็น 'ใครมีลิงก์ก็ดูได้'")
    return r.content.decode("utf-8-sig")


def parse_sheet(text: str) -> list:
    rows = list(csv.reader(io.StringIO(text)))
    head = next((i for i, r in enumerate(rows) if any(c.strip() == "Supplier Name" for c in r)), None)
    if head is None:
        raise ValueError("ไม่พบหัวตาราง 'Supplier Name'")
    col = {c.strip(): i for i, c in enumerate(rows[head])}
    need = ("Supplier Name", "Product and Service", "Credit Price", "Credit Term", "Noted")
    miss = [n for n in need if n not in col]
    if miss:
        raise ValueError("ตารางขาดคอลัมน์: " + ", ".join(miss))
    out = []
    for r in rows[head + 1:]:
        get = lambda k: (r[col[k]].strip() if col[k] < len(r) else "")
        if get("Supplier Name"):
            out.append({"name": get("Supplier Name"), "product": get("Product and Service"),
                        "term": get("Credit Term"), "limit": get("Credit Price"), "note": get("Noted")})
    return out


def _skeleton(n: str) -> str:
    """ตัดสระ/วรรณยุกต์ เหลือแต่พยัญชนะ — จับคำที่พิมพ์สระผิด"""
    return re.sub("[ะัาำิีึืฺุูเแโใไๅ็่้๊๋์ํ]", "", n)


def _typo(name: str, vendors: list):
    """ชื่อที่สะกดผิดเล็กน้อย (เช่น กัดดีคุณ/กิตติคุณ) ถือเป็นร้านเดียวกัน — ใช้ตอนนำเข้าเท่านั้น"""
    n = norm(name)
    sk = _skeleton(n)
    best, best_v = 0.0, None
    for v in vendors:
        if is_installment(v):
            continue
        o = norm(v.get("name", ""))
        r = max(difflib.SequenceMatcher(None, n, o).ratio(),
                difflib.SequenceMatcher(None, sk, _skeleton(o)).ratio() if len(sk) >= 6 else 0)
        if r > best:
            best, best_v = r, v
    return best_v if best >= 0.8 else None


def merge(sheet_rows: list, existing: list):
    """รวมเข้ารายการร้านค้าเครดิต — ร้านที่ 'ชำระ 100%' (ไม่มีเครดิต) ไม่นำเข้า
    คืน (รายการใหม่, เพิ่ม, อัปเดต, ข้าม)"""
    vendors = [dict(v) for v in existing]
    added = updated = skipped = 0
    for s in sheet_rows:
        hit = find(s["name"], vendors) or _typo(s["name"], vendors)
        if hit is None and "เครดิต" not in s["term"]:
            skipped += 1
            continue
        if hit is None:
            vendors.append(dict(s))
            added += 1
            continue
        hit["name"] = s["name"]
        for k in ("product", "term", "note"):
            hit[k] = s[k] or hit.get(k, "")
        if s["limit"]:
            hit["limit"] = s["limit"]
        updated += 1
    return vendors, added, updated, skipped
