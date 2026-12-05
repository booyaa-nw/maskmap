"""出口の関門（EVO-X3）用のハッシュの一覧。

本物の値は含めず、鍵付きハッシュ（HMAC-SHA256）だけを書き出す。
限界：鍵も一緒に EVO-X3 に置くので、候補の少ない値は総当たりで逆算されうる（docs/design-confidential-research.md）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import unicodedata
from pathlib import Path

MIN_LEN = 3
_STRIP = re.compile(r"[\s\-_.・･/]+")


def normalize(s: str) -> str:
    return _STRIP.sub("", unicodedata.normalize("NFKC", s).casefold())


def load_or_create_key(path: Path) -> bytes:
    path = Path(path)
    if path.exists():
        return bytes.fromhex(path.read_text().strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    path.write_text(key.hex() + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def export(dicts, key: bytes) -> tuple[dict, list[str]]:
    hashes, skipped = set(), []
    lens = []
    for d in dicts:
        for e in d.approved():
            if e["kind"] == "prefix":
                continue
            for t in [e["real"], *e.get("variants", [])]:
                n = normalize(t)
                if len(n) < MIN_LEN:
                    skipped.append(t)
                    continue
                hashes.add(hmac.new(key, n.encode(), hashlib.sha256).hexdigest())
                lens.append(len(n))
    data = {
        "format": 1,
        "alg": "hmac-sha256",
        "normalize": "nfkc-casefold-strip-separators",
        "key": key.hex(),
        "min_len": min(lens) if lens else MIN_LEN,
        "max_len": max(lens) if lens else MIN_LEN,
        "hashes": sorted(hashes),
    }
    return data, skipped


def scan(text: str, hl: dict) -> bool:
    """text のどこかに一覧の値が含まれていれば True（関門側で使う）。"""
    key = bytes.fromhex(hl["key"])
    hs = set(hl["hashes"])
    n = normalize(text)
    lo, hi = hl["min_len"], hl["max_len"]
    for i in range(len(n)):
        for L in range(lo, min(hi, len(n) - i) + 1):
            if hmac.new(key, n[i:i + L].encode(), hashlib.sha256).hexdigest() in hs:
                return True
    return False


def write(data: dict, path: Path):
    path = Path(path)
    path.write_text(json.dumps(data, indent=1) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
