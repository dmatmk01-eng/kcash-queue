"""
บัญชีธนาคารซัพพลายเออร์ — นำเข้าจากไฟล์ Excel 'เลขที่บัญชีซัพพลายเออร์' แล้วใช้เติมชื่อผู้รับเงิน/ธนาคาร/เลขบัญชี
ตอน Export KBank

ข้อมูลนี้เป็นข้อมูลลูกค้า เก็บในไฟล์ข้างโปรแกรม (kcash_supplier_accounts.json) เหมือน kcash_config.json
→ ไม่ถูกแพ็กลงไฟล์อัปเดต/ไม่ขึ้น GitHub

ซิงก์ข้ามเครื่อง/ผู้ใช้ผ่านตาราง kcash_sync (ns=supplier_acct) — 1 ซัพพลายเออร์ = 1 แถว คีย์ = ชื่อ|เลขบัญชี
- บันทึกในเครื่องก่อนเสมอ แล้วส่งขึ้น cloud เบื้องหลัง ส่งไม่สำเร็จ → จดค้างไว้ ลองใหม่รอบถัดไป
- refresh() ดึงจาก cloud มารวม: ของที่ยังค้างส่งในเครื่องนี้ชนะ, ที่ถูกลบใน cloud ถูกลบด้วย,
  ของที่มีแต่ในเครื่อง (ยังไม่เคยขึ้น cloud) จะถูกส่งขึ้นให้

หลักการจับคู่ (ปลอดภัยไว้ก่อน เพราะผิดคนคือโอนเงินผิดคน):
- เทียบชื่อใน 'คิว' กับคอลัมน์ 'ชื่อบริษัท' ในไฟล์ หลังตัดช่องว่าง/เครื่องหมาย/คำนำหน้า-ท้ายนิติบุคคล
  (บริษัท, บจก., หจก., จำกัด, (มหาชน), สำนักงานใหญ่) ต้อง 'ตรงกันทั้งชื่อ' จึงเติมให้
- ช่องที่มีหลายชื่อ (ขึ้นบรรทัดใหม่) ถือเป็นหลายชื่อของบัญชีเดียวกัน
- ชื่อเดียวกันแต่คนละบัญชีในไฟล์ = กำกวม ไม่เติม
- ชื่อบุคคล: ถ้าชื่อเต็มไม่ตรง ลองเทียบเฉพาะ 'ชื่อ + นามสกุล' (ไม่สนคำนำหน้า นาย/นางสาว/น.ส. และชื่อเล่นในวงเล็บ)
  กับทั้งคอลัมน์ 'ชื่อบริษัท' และ 'ชื่อผู้รับเงิน' — ต้องตรงทั้งชื่อและนามสกุล และได้บัญชีเดียว
- ชื่อที่แค่ 'คล้าย' ไม่เติม แต่รายงานให้ตรวจ
"""
import json
import os
import re
import threading
from datetime import datetime

from config import CONFIG_FILE

FILE = "kcash_supplier_accounts.json"
_lock = threading.Lock()

# ธนาคารในไฟล์ → ข้อความในช่อง 'เลือกธนาคาร' ของเทมเพลต KBank
BANKS = {
    "kbank": "004 ธนาคารกสิกรไทย [KBANK]", "กสิกร": "004 ธนาคารกสิกรไทย [KBANK]",
    "bbl": "002 ธนาคารกรุงเทพ [BBL]", "bkk": "002 ธนาคารกรุงเทพ [BBL]", "กรุงเทพ": "002 ธนาคารกรุงเทพ [BBL]",
    "ktb": "006 ธนาคารกรุงไทย [KTB]", "กรุงไทย": "006 ธนาคารกรุงไทย [KTB]",
    "ttb": "011 ธนาคารทหารไทยธนชาต [TTB]", "tmb": "011 ธนาคารทหารไทยธนชาต [TTB]",
    "scb": "014 ธนาคารไทยพาณิชย์ [SCB]", "ไทยพาณิชย์": "014 ธนาคารไทยพาณิชย์ [SCB]",
    "uob": "024 ธนาคารยูโอบี [UOBT]",
    "bay": "025 ธนาคารกรุงศรีอยุธยา [BAY]", "กรุงศรี": "025 ธนาคารกรุงศรีอยุธยา [BAY]",
    "gsb": "030 ธนาคารออมสิน [GSB]", "ออมสิน": "030 ธนาคารออมสิน [GSB]",
    "ghb": "033 ธนาคารอาคารสงเคราะห์ [GHB]",
    "baac": "034 ธนาคารเพื่อการเกษตรและสหกรณ์การเกษตร [BAAC]",
    "kk": "069 ธนาคารเกียรตินาคิน [KK]", "tisco": "067 ธนาคารทิสโก้ [TISCO]",
    "cimb": "022 ธนาคารซีไอเอ็มบี ไทย [CIMBT]", "lh": "073 ธนาคารแลนด์ แอนด์ เฮ้าส์ [LHBANK]",
}

_PREFIX = ("ห้างหุ้นส่วนจำกัด", "บริษัท", "บจก", "หจก", "ห้างหุ้นส่วน")
_SUFFIX = ("(มหาชน)", "จำกัด", "(สำนักงานใหญ่)", "สำนักงานใหญ่")


def canon(name: str) -> str:
    t = (name or "").lower()
    t = t.replace("​", "")
    for w in _SUFFIX + _PREFIX:
        t = t.replace(w, "")
    t = re.sub(r"[\s.,()\[\]\-_/]+", "", t)
    return t


_COMPANY_MARKS = ("บริษัท", "บจก", "บมจ", "หจก", "ห้าง", "จำกัด", "ร้าน", "co.", "ltd")
_TITLE = re.compile(r"^(?:นางสาว|น\.\s*ส\.|นาย|นาง|คุณ|(?:mrs|mr|miss|ms)(?:\.|\s))\s*")


def person_key(name: str) -> str:
    """คีย์ 'ชื่อ+นามสกุล' ของบุคคลธรรมดา ('' = ไม่ใช่ชื่อบุคคล หรือมีไม่ครบชื่อและนามสกุล)"""
    t = (name or "").replace("\u200b", "").strip().lower()
    if any(w in t for w in _COMPANY_MARKS):
        return ""
    if re.search(r"\(\s*(?:นาย|นาง|น\.\s*ส\.)", t):       # ในวงเล็บเป็นชื่อคนอื่น (เจ้าของบัญชี) ไม่ใช่ชื่อเล่น
        return ""
    t = re.sub(r"\([^()]*\)?", " ", t).strip()          # ชื่อเล่น/หมายเหตุในวงเล็บ
    t = _TITLE.sub("", t)
    words = [w for w in re.split(r"[\s.,\-_/]+", t) if w]
    if len(words) < 2 or any(len(w) < 2 for w in words):
        return ""
    return "".join(words)


def _path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), FILE)


def _read() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def has_data() -> bool:
    return bool(_read().get("rows"))


def info() -> dict:
    d = _read()
    return {"count": len(d.get("rows") or []), "at": d.get("imported_at", ""), "source": d.get("source", "")}


def read_xlsx(path: str) -> list:
    """อ่านแถวบัญชีจากไฟล์ Excel (ยังไม่บันทึก)"""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    head, col = None, {}
    rows = []
    for r in ws.iter_rows(values_only=True):
        cells = [("" if v is None else str(v).strip()) for v in r]
        if head is None:
            if any("ชื่อบริษัท" in c for c in cells):
                head = cells
                for i, c in enumerate(cells):
                    for key, label in (("company", "ชื่อบริษัท"), ("payee", "ชื่อผู้รับเงิน"), ("bank", "ธนาคาร"),
                                       ("account", "เลขที่บัญชี"), ("branch", "สาขา")):
                        if label in c and key not in col:
                            col[key] = i
            continue
        g = lambda k: cells[col[k]] if k in col and col[k] < len(cells) else ""      # noqa: E731
        if not g("company"):
            continue
        rows.append({"company": g("company"), "payee": g("payee"), "bank": g("bank"),
                     "account": g("account"), "branch": g("branch")})
    if head is None or "company" not in col or "account" not in col:
        raise ValueError("ไม่พบหัวตาราง 'ชื่อบริษัท' / 'เลขที่บัญชี' ในไฟล์นี้")
    return rows


def load_rows() -> list:
    return list(_read().get("rows") or [])


NS = "supplier_acct"
PENDING_FILE = "kcash_supplier_pending.json"
_FIELDS = ("company", "payee", "bank", "account", "branch")


def row_key(r: dict) -> str:
    return f"{canon(r.get('company') or '')}|{account_digits(r.get('account') or '')}"


def _pending_path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), PENDING_FILE)


def _read_pending() -> dict:
    try:
        with open(_pending_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_pending(d: dict) -> None:
    try:
        if d:
            with open(_pending_path(), "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
        elif os.path.exists(_pending_path()):
            os.remove(_pending_path())
    except Exception:
        pass


def pending_count() -> int:
    return len(_read_pending())


def _write_rows(rows: list, source: str = "") -> None:
    old = _read()
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"imported_at": datetime.now().isoformat(timespec="seconds"),
                   "source": source or old.get("source", ""), "rows": rows}, f, ensure_ascii=False)
    os.replace(tmp, _path())


def save_rows(rows: list, source: str = "") -> None:
    """บันทึกในเครื่อง + ส่งส่วนที่เปลี่ยน (เพิ่ม/แก้/ลบ) ขึ้น cloud เบื้องหลัง"""
    with _lock:
        old = {row_key(r): r for r in (_read().get("rows") or []) if row_key(r) != "|"}
        new = {}
        for r in rows:
            k = row_key(r)
            if k != "|":
                new[k] = {f: (r.get(f) or "").strip() if isinstance(r.get(f), str) else (r.get(f) or "") for f in _FIELDS}
        pend = _read_pending()
        for k, r in new.items():
            if old.get(k) is None or any((old[k].get(f) or "") != r[f] for f in _FIELDS):
                pend[k] = "up"
        for k in old:
            if k not in new:
                pend[k] = "del"
        _write_rows(list(new.values()), source)
        _write_pending(pend)
    threading.Thread(target=flush, daemon=True).start()


def flush() -> bool:
    """ส่งรายการค้างขึ้น cloud — เงียบถ้าออฟไลน์/ไม่ได้ตั้งค่า"""
    try:
        import cloud_sync
        if not cloud_sync.is_configured():
            return False
        with _lock:
            pend = dict(_read_pending())
            cur = {row_key(r): r for r in (_read().get("rows") or [])}
        if not pend:
            return True
        rows = []
        for k, act in pend.items():
            if act == "del" or k not in cur:
                rows.append(cloud_sync._row(NS, k, None, True))
            else:
                rows.append(cloud_sync._row(NS, k, cur[k], False))
        for i in range(0, len(rows), 100):
            if not cloud_sync._post_rows(rows[i:i + 100]):
                return False
        with _lock:
            now = _read_pending()
            for k, act in pend.items():
                if now.get(k) == act:
                    now.pop(k, None)
            _write_pending(now)
        return True
    except Exception:
        return False


def refresh() -> bool:
    """ดึงบัญชีจาก cloud มารวมกับในเครื่อง + ส่งของค้าง/ของที่มีแต่ในเครื่องขึ้น cloud"""
    try:
        import requests
        import cloud_sync
        url, key = cloud_sync._cfg()
        if not url:
            return False
        flush()
        head = {"apikey": key, "Authorization": f"Bearer {key}"}
        out, offset = [], 0
        while True:
            r = requests.get(f"{url}/rest/v1/{cloud_sync.TABLE}", headers=head, timeout=20, params={
                "select": "k,v,deleted", "ns": f"eq.{NS}", "order": "k", "limit": "1000", "offset": str(offset)})
            if r.status_code != 200:
                return False
            page = r.json()
            out.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
        cloud = {x["k"]: x for x in out}
        with _lock:
            pend = _read_pending()
            local = {row_key(r): r for r in (_read().get("rows") or []) if row_key(r) != "|"}
            merged, upload = {}, False
            for k, x in cloud.items():
                if k in pend:
                    continue
                if not x.get("deleted") and isinstance(x.get("v"), dict):
                    merged[k] = {f: x["v"].get(f, "") or "" for f in _FIELDS}
            for k, r in local.items():
                if k in pend and pend[k] == "up":
                    merged[k] = r
                elif k not in cloud and k not in pend:        # ยังไม่เคยขึ้น cloud (ข้อมูลเดิมในเครื่อง)
                    merged[k] = r
                    pend[k] = "up"
                    upload = True
            _write_rows(list(merged.values()))
            _write_pending(pend)
        if upload or pend:
            flush()
        return True
    except Exception:
        return False


def merge_rows(current: list, new: list):
    """รวมแถวใหม่เข้าข้อมูลเดิม: ชื่อเดียวกัน (ตามกติกาจับคู่) = อัปเดตทับ, ชื่อใหม่ = เพิ่ม — ไม่ลบของเดิม
    คืน (รายการใหม่, เพิ่ม, อัปเดต)"""
    out = [dict(r) for r in current]
    idx = {}
    for i, r in enumerate(out):
        for line in re.split(r"[\r\n]+", r.get("company") or ""):
            k = canon(line)
            if k:
                idx.setdefault(k, i)
    added = updated = 0
    for r in new:
        k = canon(re.split(r"[\r\n]+", r.get("company") or "")[0])
        if not k:
            continue
        if k in idx:
            out[idx[k]].update({x: r.get(x, "") for x in ("company", "payee", "bank", "account", "branch")})
            updated += 1
        else:
            out.append(dict(r))
            idx[k] = len(out) - 1
            added += 1
    return out, added, updated


def import_xlsx(path: str) -> int:
    """นำเข้า/แทนที่ข้อมูลทั้งหมดจากไฟล์ Excel — คืนจำนวนแถว"""
    rows = read_xlsx(path)
    save_rows(rows, os.path.basename(path))
    return len(rows)


def _index(rows: list) -> dict:
    idx = {}
    for r in rows:
        for line in re.split(r"[\r\n]+", r.get("company") or ""):
            k = canon(line)
            if k:
                idx.setdefault(k, []).append(r)
    return idx


def _person_index(rows: list) -> dict:
    idx = {}
    for r in rows:
        names = re.split(r"[\r\n]+", r.get("company") or "") + re.split(r"[\r\n]+", r.get("payee") or "")
        for k in {person_key(n) for n in names} - {""}:
            idx.setdefault(k, []).append(r)
    return idx


def bank_code(bank: str):
    return BANKS.get((bank or "").strip().lower())


def account_digits(acc: str) -> str:
    return re.sub(r"\D", "", acc or "")


def resolve(names: list) -> dict:
    """{ชื่อในคิว: {status, rec}}  status: ok | none | ambiguous | similar | no_account | bank
    ok = เติมได้ครบ"""
    d = _read()
    rows = d.get("rows") or []
    idx = _index(rows)
    people = _person_index(rows)
    out = {}
    for n in names:
        k = canon(n)
        recs = idx.get(k) or people.get(person_key(n)) or []
        if not recs:
            sim = [r for kk, rs in idx.items() if k and len(k) >= 4 and (k in kk or kk in k) for r in rs]
            out[n] = {"status": "similar" if sim else "none", "rec": sim[0] if sim else None}
            continue
        accs = {account_digits(r.get("account")) for r in recs}
        if len(accs) > 1:
            out[n] = {"status": "ambiguous", "rec": recs[0]}
            continue
        r = recs[0]
        if not account_digits(r.get("account")):
            out[n] = {"status": "no_account", "rec": r}
        elif not bank_code(r.get("bank")):
            out[n] = {"status": "bank", "rec": r}
        else:
            out[n] = {"status": "ok", "rec": r}
    return out


def apply(rows: list) -> dict:
    """เติมแถวของ Export KBank (rows จาก kbank_template.rows_from_expenses) — คืนรายงานที่ไม่ครบ"""
    res = resolve([r["name"] for r in rows])
    report = {"ok": 0, "problems": []}
    for r in rows:
        x = res.get(r["name"]) or {"status": "none", "rec": None}
        rec = x["rec"]
        if x["status"] == "ok":
            r["queue_name"] = r["name"]
            r["name"] = (rec.get("payee") or "").strip() or re.split(r"[\r\n]+", rec["company"])[0].strip()
            r["bank_code"] = bank_code(rec["bank"])
            r["account"] = account_digits(rec["account"])
            br = re.sub(r"\D", "", rec.get("branch") or "")
            if 3 <= len(br) <= 4:
                r["branch"] = br
            report["ok"] += 1
        else:
            why = {"none": "ไม่พบในไฟล์บัญชี", "similar": f"ชื่อคล้ายกับ '{(rec or {}).get('company', '')}' แต่ไม่ตรง — ตรวจ/แก้ชื่อในไฟล์",
                   "ambiguous": "ชื่อเดียวกันแต่มีหลายบัญชีในไฟล์", "no_account": "ในไฟล์ไม่มีเลขบัญชี",
                   "bank": f"ธนาคาร '{(rec or {}).get('bank', '')}' ยังไม่รองรับ (เช่น พร้อมเพย์)"}[x["status"]]
            report["problems"].append((r["name"], why))
    return report
