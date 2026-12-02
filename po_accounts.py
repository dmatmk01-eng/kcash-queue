"""
หมวดบัญชีของ EXP ใน PO Match — รายการบัญชี + ตัวแนะนำ + ความจำ

- account_catalog()  รวมบัญชีจากผังหมวดค่าใช้จ่ายของ FlowAccount + บัญชีที่เคยใช้ใน EXP จริง
- suggest()          เสนอบัญชีของแถวหนึ่ง  ลำดับ: รหัสใน PO → ที่เคยเลือกไว้ (ความจำ) → EXP เดิมของผู้ขาย+รายการเดียวกัน
                     → ผู้ขายใช้บัญชีเดียวเกือบตลอด → (เดาจากชื่อรายการ: แค่แนะนำ ไม่ใส่ให้เอง)
- ความจำ (kcash_account_rules.json) ซิงก์ผ่านตาราง kcash_sync (ns=po_account) ให้ทุกเครื่องเห็นตรงกัน
"""
import collections
import json
import math
import os
import re
import threading
from datetime import datetime, timezone

from config import CONFIG_FILE

NS = "po_account"
RULES_FILE = "kcash_account_rules.json"
SENTINEL_PO = "PO"            # ใช้ตามรหัสบัญชีของแต่ละรายการใน PO
ACCT_KEYS = ("systemCode", "categoryId", "nameLocal", "nameForeign",
             "creditId", "creditCategory", "creditCode", "creditNameLocal", "creditNameForeign",
             "debitId", "debitCategory", "debitCode", "debitNameLocal", "debitNameForeign")

_lock = threading.Lock()


# ── ชื่อรายการ → คีย์ ───────────────────────────────────────

def norm(text: str) -> str:
    t = (text or "").split("\n")[0].lower()
    t = re.sub(r"[\d.,()\[\]/\\\-_:;+*#@!?\"']+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _strip_code(name: str) -> str:
    return re.sub(r"^\s*[\dA-Za-z.]+\s*/\s*", "", name or "").strip()


# ── รายการบัญชี ───────────────────────────────────────────

def account_catalog(categories: list, expenses: list) -> dict:
    """{debitCode: {code, name, biz, tpl}}  tpl = ข้อมูลบัญชีที่ใส่ในบรรทัดของ EXP"""
    cat = {}
    for c in categories or []:
        code = str(c.get("debitCode") or "")
        if not code or not c.get("creditId"):
            continue
        ent = cat.get(code)
        biz = (c.get("nameLocal") or "").strip()
        if ent:
            if biz and not ent["biz"]:
                ent["biz"] = biz
            continue
        tpl = {k: c.get(k) or "" for k in ACCT_KEYS}
        tpl["categoryId"] = _int(c.get("categoryId"))        # ผังนักบัญชีล้วนไม่มี (เก็บเป็น 0 เหมือน EXP จากหน้าเว็บ)
        cat[code] = {"code": code, "name": _strip_code(c.get("debitNameLocal") or "") or code,
                     "biz": biz, "tpl": tpl}
    for e in expenses or []:                      # ใหม่→เก่า: บัญชีที่ผังไม่มี แต่เคยใช้จริง
        for it in e.get("items") or []:
            code = str(it.get("debitCode") or "")
            if not code or code in cat or not it.get("creditId"):
                continue
            tpl = {k: it.get(k) or "" for k in ACCT_KEYS}
            cat[code] = {"code": code, "name": _strip_code(it.get("debitNameLocal") or "") or code,
                         "biz": "", "tpl": tpl, "from_history": True}
    return dict(sorted(cat.items(), key=lambda kv: kv[0]))


def label(ent: dict, view: str = "acct") -> str:
    if view == "biz" and ent.get("biz"):
        return ent["biz"]
    return f"{ent['code']}  {ent['name']}"


# ── ความจำ (ที่เลือกไว้) ───────────────────────────────────

def _path() -> str:
    return os.path.join(os.path.dirname(CONFIG_FILE), RULES_FILE)


def _load() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict) -> None:
    try:
        tmp = _path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, _path())
    except Exception:
        pass


def _keys(vendor: str, item: str):
    n = norm(item)
    if not n:
        return None, None
    return f"v|{norm(vendor)}|{n}", f"i|{n}"


def lookup(vendor: str, item: str):
    """รหัสบัญชีที่เคยเลือกไว้ — ผู้ขาย+รายการ ก่อน แล้วค่อยรายการอย่างเดียว"""
    kv, ki = _keys(vendor, item)
    if not kv:
        return None, ""
    rules = _load()
    for k, src in ((kv, "vendor"), (ki, "item")):
        r = rules.get(k)
        if r and not r.get("deleted") and r.get("code"):
            return str(r["code"]), src
    return None, ""


def remember(vendor: str, items: list, code: str) -> None:
    """จำว่ารายการเหล่านี้ใช้บัญชีนี้ (เรียกหลังสร้าง EXP สำเร็จจากบัญชีที่ผู้ใช้เลือกเอง)"""
    if not code or code == SENTINEL_PO:
        return
    rows = []
    with _lock:
        d = _load()
        for it in items:
            kv, ki = _keys(vendor, it)
            if not kv:
                continue
            for k in (kv, ki):
                d[k] = {"code": str(code), "at": datetime.now(timezone.utc).isoformat()}
                rows.append((k, d[k]))
        _save(d)
    if rows:
        threading.Thread(target=_push, args=(rows,), daemon=True).start()


def _push(rows) -> None:
    try:
        import cloud_sync
        if not cloud_sync.is_configured():
            return
        cloud_sync._post_rows([cloud_sync._row(NS, k, v, False) for k, v in rows])
    except Exception:
        pass


def refresh() -> bool:
    """ดึงความจำจาก cloud มารวม (ของใหม่กว่าชนะ) — เงียบถ้าออฟไลน์"""
    try:
        import requests
        import cloud_sync
        url, key = cloud_sync._cfg()
        if not url:
            return False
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
        with _lock:
            d = _load()
            for row in out:
                v = row.get("v")
                if row.get("deleted") or not isinstance(v, dict) or not v.get("code"):
                    continue
                cur = d.get(row["k"])
                if not cur or str(v.get("at") or "") >= str(cur.get("at") or ""):
                    d[row["k"]] = v
            _save(d)
        return True
    except Exception:
        return False


def get_view() -> str:
    return "biz" if _load().get("_view") == "biz" else "acct"


def set_view(view: str) -> None:
    with _lock:
        d = _load()
        d["_view"] = "biz" if view == "biz" else "acct"
        _save(d)


# ── ตัวเดาจากชื่อรายการ (แนะนำเท่านั้น) ─────────────────────

def _feats(vendor: str, name: str):
    s = f" {norm(name)} "
    f = []
    for k in (2, 3, 4):
        f += [s[i:i + k] for i in range(len(s) - k + 1)]
    f += ["V:" + norm(vendor)] * 3
    return f


class Guesser:
    """Naive Bayes จากรายการใน EXP เดิม — ทดสอบย้อนหลังถูกราว 3 ใน 4"""

    def __init__(self, expenses: list):
        self.cc = collections.Counter()
        self.fc = collections.defaultdict(collections.Counter)
        self.tot = collections.Counter()
        vocab = set()
        for e in expenses or []:
            v = e.get("contactName") or ""
            for it in e.get("items") or []:
                code, name = str(it.get("debitCode") or ""), it.get("description") or ""
                if not code or not norm(name):
                    continue
                self.cc[code] += 1
                for f in _feats(v, name):
                    self.fc[code][f] += 1
                    self.tot[code] += 1
                    vocab.add(f)
        self.n, self.v = sum(self.cc.values()), len(vocab)

    def guess(self, vendor: str, name: str):
        """(รหัส, ความมั่นใจ 0-1) หรือ (None, 0)"""
        if self.n < 30 or not norm(name):
            return None, 0.0
        fs = _feats(vendor, name)
        sc = {}
        for c in self.cc:
            lp = math.log(self.cc[c] / self.n)
            fc, t = self.fc[c], self.tot[c] + self.v
            for f in fs:
                lp += math.log((fc.get(f, 0) + 0.1) / (t + 0.1 * self.v)) * 0.15
            sc[c] = lp
        m = max(sc.values())
        ex = {c: math.exp(s - m) for c, s in sc.items()}
        z = sum(ex.values())
        best = max(ex, key=ex.get)
        return best, ex[best] / z


# ── ตัวเสนอบัญชีของแถว ───────────────────────────────────

def _po_codes(po: dict) -> list:
    return [str(i.get("buyChartOfAccountCode") or "") for i in (po.get("items") or [])]


def suggest(po: dict, catalog: dict, expenses: list, guesser: Guesser = None) -> dict:
    """{code, source, fill, note}  fill=True → ใส่ให้เลย / False → แค่แนะนำ (ผู้ใช้เลือกเอง)
    source: po | rule | history | vendor | guess | none"""
    items = po.get("items") or []
    vendor = po.get("contactName") or ""
    names = [(i.get("name") or i.get("description") or "").strip() for i in items]

    codes = _po_codes(po)
    if codes and all(codes):
        if all(c in catalog for c in codes):
            uniq = set(codes)
            if len(uniq) == 1:
                c = codes[0]
                return {"code": c, "source": "po", "fill": True, "note": "ตามรหัสบัญชีใน PO"}
            return {"code": SENTINEL_PO, "source": "po", "fill": True, "note": "ตามรหัสบัญชีของแต่ละรายการใน PO"}

    got = {lookup(vendor, n)[0] for n in names if n}
    if len(got) == 1 and None not in got:
        c = got.pop()
        if c in catalog:
            return {"code": c, "source": "rule", "fill": True, "note": "ตามที่เคยเลือกไว้"}

    same = collections.Counter()
    vend = collections.Counter()
    nn = {norm(n) for n in names if norm(n)}
    for e in expenses or []:
        if (e.get("contactName") or "") != vendor:
            continue
        for it in e.get("items") or []:
            code = str(it.get("debitCode") or "")
            if not code:
                continue
            vend[code] += 1
            if norm(it.get("description") or "") in nn:
                same[code] += 1
    if same:
        c, k = same.most_common(1)[0]
        if k / sum(same.values()) >= 0.9 and c in catalog:
            return {"code": c, "source": "history", "fill": True, "note": "ตาม EXP เดิมของผู้ขายนี้ (รายการเดียวกัน)"}
    if vend:
        c, k = vend.most_common(1)[0]
        tot = sum(vend.values())
        if tot >= 5 and k / tot >= 0.9 and c in catalog:
            return {"code": c, "source": "vendor", "fill": True, "note": "ผู้ขายนี้ใช้บัญชีนี้เกือบทุกครั้ง"}
    if guesser and names:
        c, p = guesser.guess(vendor, names[0])
        if c and c in catalog:
            return {"code": c, "source": "guess", "fill": False, "note": f"เดาจากชื่อรายการ ({p:.0%}) — ตรวจก่อนเลือก"}
    return {"code": "", "source": "none", "fill": False, "note": "เลือกหมวดบัญชีเอง"}
