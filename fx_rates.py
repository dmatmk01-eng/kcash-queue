"""
เรตแลกเปลี่ยนล่าสุด (บาทต่อ 1 หน่วย) จาก frankfurter.app — เรตอ้างอิงธนาคารกลางยุโรป ออกทุกวันทำการ
ส่งออกไปแค่รหัสสกุลเงิน (เช่น CNY) ไม่มีข้อมูลบริษัท

เป็นเรตกลางของตลาด เรตที่ธนาคารตัดจริงตอนโอนจะต่างเล็กน้อย
ดึงไม่ได้ → ใช้เรตที่ดึงได้ครั้งก่อน, ไม่เคยดึงได้เลย → None (ผู้เรียกใช้เรตในใบแทน)
"""
import json
import os
import threading
import time

URL = "https://api.frankfurter.app/latest"
CACHE_FILE = "kcash_fx_rates.json"
TTL = 3600
TIMEOUT = 10

_lock = threading.Lock()
_cache = None
_tried: dict = {}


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


def get(code: str):
    """(เรต, วันที่ของเรต) ที่ดึงไว้แล้ว — ไม่ยิงเน็ต"""
    x = _load().get(code)
    return (x["rate"], x.get("date", "")) if x else (None, "")


def stale() -> list:
    """สกุลที่เคยใช้แล้วเรตเก่าเกิน TTL (และยังไม่ได้ลองดึงใน 1 นาทีนี้)"""
    now = time.time()
    return [c for c, x in list(_load().items())
            if now - x.get("at", 0) >= TTL and now - _tried.get(c, 0) >= 60]


def refresh(codes) -> None:
    """ดึงเรตของสกุลที่ยังไม่มีหรือเก่าเกิน TTL"""
    import requests
    for code in set(codes) - {"THB", None, ""}:
        x = _load().get(code)
        now = time.time()
        if (x and now - x.get("at", 0) < TTL) or now - _tried.get(code, 0) < 60:
            continue
        _tried[code] = now
        try:
            j = requests.get(URL, params={"from": code, "to": "THB"}, timeout=TIMEOUT).json()
            rate = float(j["rates"]["THB"])
        except Exception:
            continue
        with _lock:
            _load()[code] = {"rate": rate, "date": j.get("date", ""), "at": now}
            try:
                with open(_path(), "w", encoding="utf-8") as f:
                    json.dump(_cache, f)
            except Exception:
                pass
