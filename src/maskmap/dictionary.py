"""案件ごとの辞書（対応表）。JSON で保存する。

この辞書には本物の値が入る。会社の境界（業務 PC・SharePoint の案件フォルダ）の外に出さないこと。

形式:
{
  "format": 1,
  "project": "案件の識別子",
  "seed": "hex（偽の値を決定的に作るため）",
  "entries": [
    {"kind": "customer", "real": "...", "variants": ["..."], "fake": "CUSTOMER-A",
     "status": "candidate" | "approved" | "rejected" | "public", "source": "rule:hostname"}
  ],
  "networks": [{"real": "10.1.0.0/16", "fake": "10.77.0.0/16", "scope": "private"|"customer"}],
  "macs": [{"real": "00:11:22:33:44:55", "fake": "00:11:22:9a:bc:de"}],
  "allow": ["8.8.8.8"]          # 公開の値（警告しない）
}
一度決まった fake は変えない（追加だけ）。
"""
from __future__ import annotations

import json
import os
import secrets
import re
import string
import hmac
import hashlib
from pathlib import Path

KINDS = {
    # kind: 偽の名前の接頭辞（None は秘密として同じ長さ・文字種の値を作る）
    "customer": "CUSTOMER",
    "site": "SITE",
    "ssid": "SSID",
    "domain": None,        # 特別扱い：corp-a.example
    "hostname": "HOST",
    "username": "USER",
    "serial": None,
    "secret": None,
    "community": None,
    "other": "NAME",
    "prefix": None,        # 顧客のグローバルプレフィックス（networks で写す。文字列置換はしない）
}
SECRET_KINDS = {"serial", "secret", "community"}


def _label(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class Dictionary:
    def __init__(self, path: Path, data: dict):
        self.path = Path(path)
        self.data = data
        self.data.setdefault("entries", [])
        self.data.setdefault("networks", [])
        self.data.setdefault("macs", [])
        self.data.setdefault("allow", [])

    # --- 入出力 ---
    @classmethod
    def create(cls, path, project: str) -> "Dictionary":
        path = Path(path)
        if path.exists():
            raise FileExistsError(path)
        d = cls(path, {"format": 1, "project": project, "seed": secrets.token_hex(32)})
        d.save()
        return d

    @classmethod
    def load(cls, path) -> "Dictionary":
        with open(path, encoding="utf-8") as f:
            return cls(Path(path), json.load(f))

    def save(self):
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    # --- 属性 ---
    @property
    def project(self) -> str:
        return self.data["project"]

    @property
    def seed(self) -> bytes:
        return bytes.fromhex(self.data["seed"])

    @property
    def entries(self) -> list[dict]:
        return self.data["entries"]

    @property
    def tag(self) -> str:
        """案件ごとの 2 文字のタグ（偽の名前に入れ、別案件の対応表で戻す事故を検出する）。"""
        h = hashlib.sha256(b"maskmap-tag|" + self.seed).digest()
        letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
        return letters[h[0] % len(letters)] + "23456789"[h[1] % 8]

    def approved(self) -> list[dict]:
        return [e for e in self.entries if e.get("status") == "approved"]

    def pending(self) -> list[dict]:
        return [e for e in self.entries if e.get("status") == "candidate"]

    def find(self, real: str):
        key = real.casefold()
        for e in self.entries:
            if e["real"].casefold() == key or key in (v.casefold() for v in e.get("variants", [])):
                return e
        return None

    # --- 追加 ---
    def add_candidate(self, kind: str, real: str, source: str) -> bool:
        if kind not in KINDS:
            kind = "other"
        if not real or self.find(real):
            return False
        self.entries.append({"kind": kind, "real": real, "variants": [], "fake": None,
                             "status": "candidate", "source": source})
        return True

    def assign_fakes(self):
        """承認済みで fake が未定の項目に fake を割り当てる（既存は変えない）。"""
        used = {e["fake"] for e in self.entries if e.get("fake")}
        for e in self.entries:
            if e.get("status") != "approved" or e.get("fake") or e["kind"] == "prefix":
                continue
            e["fake"] = self._make_fake(e, used)
            used.add(e["fake"])

    def _make_fake(self, e: dict, used: set) -> str:
        kind = e["kind"]
        if kind in SECRET_KINDS:
            for i in range(1000):
                f = _same_shape(e["real"], self.seed, f"{e['real']}|{i}")
                if f not in used and f != e["real"]:
                    return f
            raise RuntimeError("cannot make fake")
        tag = self.tag
        if kind == "domain":
            n = 0
            while True:
                f = f"corp-{tag.lower()}{_label(n).lower()}.example"
                if f not in used:
                    return f
                n += 1
        prefix = KINDS.get(kind) or "NAME"
        n = 0
        while True:
            f = f"{prefix}-{tag}{_label(n)}"
            if f not in used:
                return f
            n += 1


def _same_shape(real: str, seed: bytes, key: str) -> str:
    """同じ長さ・同じ文字種（大文字/小文字/数字/記号）の決定的な値。"""
    stream = b""
    counter = 0
    while len(stream) < len(real) * 2:
        stream += hmac.new(seed, f"{key}|{counter}".encode(), hashlib.sha256).digest()
        counter += 1
    # $9$ や $1$ などのハッシュ方式の印は残す（形式の意味を保つため）
    m = re.match(r"^\$\w{1,2}\$", real)
    head = m.group(0) if m else ""
    out = [head]
    is_hex = bool(re.fullmatch(r"[0-9A-Fa-f]{8,}", real))
    for i, ch in enumerate(real[len(head):], start=len(head)):
        b = stream[i]
        if is_hex:
            hx = "0123456789ABCDEF" if ch.isupper() or ch.isdigit() and real.upper() == real else "0123456789abcdef"
            out.append(hx[b % 16])
        elif ch.isupper() and ch.isascii():
            out.append(string.ascii_uppercase[b % 26])
        elif ch.islower() and ch.isascii():
            out.append(string.ascii_lowercase[b % 26])
        elif ch.isdigit():
            out.append(string.digits[b % 10])
        elif ch.isascii() and not ch.isspace():
            pool = "!#%+-=@_"
            out.append(pool[b % len(pool)] if ch in pool else ch)
        else:
            out.append(ch)
    return "".join(out)
