"""テキストの置き換え（mask）と戻し（unmask）。"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re

from .detect import MAC_RE, find_global_addresses
from .dictionary import Dictionary, SECRET_KINDS
from .ipmap import IPV4_RE, IPMapper, block16, classify, PRIVATE_POOLS

_LEN_RE = re.compile(r"\s*/\s*(\d{1,2})\b")
_MASK_RE = re.compile(r"\s+((?:\d{1,3}\.){3}\d{1,3})")
_IPV6_HINT = re.compile(r"(?i)\b(?:[0-9a-f]{1,4}:){2,7}[0-9a-f]{0,4}\b|::(?:[0-9a-f]{1,4})")
_FAKE_NAME_RE = re.compile(r"\b(CUSTOMER|SITE|SSID|HOST|USER|NAME)[-_ ]([A-Z][2-9])([A-Z]+)\b", re.I)
_FAKE_DOMAIN_RE = re.compile(r"\bcorp-([a-z][2-9])[a-z]+\.example\b", re.I)


# 周知の公開アドレス（警告しない）
WELL_KNOWN_PUBLIC = {"8.8.8.8", "8.8.4.4", "1.1.1.1", "1.0.0.1", "9.9.9.9", "149.112.112.112",
                     "208.67.222.222", "208.67.220.220"}


class PendingReviewError(Exception):
    pass


def _prefixlen_after(text: str, end: int):
    """アドレスの直後にある /len またはマスク（ワイルドカード含む）からプレフィックス長を得る。"""
    m = _LEN_RE.match(text, end)
    if m:
        n = int(m.group(1))
        return n if n <= 32 else None
    m = _MASK_RE.match(text, end)
    if m:
        try:
            v = int(ipaddress.IPv4Address(m.group(1)))
        except ValueError:
            return None
        for cand in (v, v ^ 0xFFFFFFFF):  # 通常のマスク / ワイルドカード
            bits = bin(cand)[2:].zfill(32)
            if "01" not in bits and cand != 0:
                return bits.count("1")
    return None


def _is_aggregate(addr, plen) -> bool:
    """/16 より短いプレフィックス（10.0.0.0/8 などの集約）は写さない。"""
    return plen is not None and plen < 16


def _term_regex(terms: list[str]) -> re.Pattern | None:
    if not terms:
        return None
    parts = []
    for t in sorted(set(terms), key=len, reverse=True):
        p = re.escape(t)
        if re.match(r"[A-Za-z0-9]", t):
            p = r"(?<![A-Za-z0-9])" + p
        if re.search(r"[A-Za-z0-9]$", t):
            p = p + r"(?![A-Za-z0-9])"
        parts.append(p)
    return re.compile("|".join(parts), re.IGNORECASE)


def _flex_fake_regex(fake: str) -> str:
    """AI が区切りや大文字小文字を変えても拾えるようにする（CUSTOMER-Q4A → customer q4a など）。"""
    return r"(?<![A-Za-z0-9])" + r"[-_ ]?".join(re.escape(p) for p in re.split(r"[-_ ]", fake)) + r"(?![A-Za-z0-9])"


def _mac_norm(s: str) -> str:
    return re.sub(r"[^0-9a-f]", "", s.lower())


def _mac_format(hex12: str, like: str) -> str:
    upper = any(c.isupper() for c in like)
    h = hex12.upper() if upper else hex12
    if "." in like:
        return ".".join(h[i:i + 4] for i in range(0, 12, 4))
    sep = "-" if "-" in like else ":"
    return sep.join(h[i:i + 2] for i in range(0, 12, 2))


class Masker:
    def __init__(self, d: Dictionary):
        self.d = d
        self.ip = IPMapper(d.data["networks"], d.seed)

    # ---------- mask ----------
    def new_report(self) -> dict:
        return {"project": self.d.project, "names": 0, "ips": 0, "macs": 0, "warnings": [], "unmapped": []}

    def prepare(self, texts) -> None:
        """文書全体のプライベートアドレスのブロックを、先にまとめて割り当てる。"""
        blocks = set()
        for text in texts:
            for m in IPV4_RE.finditer(text):
                a = ipaddress.IPv4Address(m.group(1))
                if classify(a) == "private" and not _is_aggregate(a, _prefixlen_after(text, m.end())):
                    blocks.add(block16(a))
        self.ip.ensure_private_blocks(blocks)

    def mask(self, text: str, allow_pending: bool = False, report: dict | None = None,
             save: bool = True) -> tuple[str, dict]:
        d = self.d
        if d.pending() and not allow_pending:
            raise PendingReviewError(f"{len(d.pending())} 件の候補が未レビューです")
        if report is None:
            report = self.new_report()

        if _FAKE_NAME_RE.search(text) or _FAKE_DOMAIN_RE.search(text):
            report["warnings"].append("置き換え済みらしい値が含まれています（二重の置き換えに注意）")
        if _IPV6_HINT.search(MAC_RE.sub(" ", text)):
            report["warnings"].append("IPv6 アドレスらしき値があります（未対応。手作業で確認してください）")

        d.assign_fakes()
        for e in d.approved():
            if e["kind"] == "prefix":
                self.ip.ensure_customer_prefix(e["real"])

        # 1) 名前・秘密
        table = {}
        for e in d.approved():
            if e["kind"] == "prefix":
                continue
            for t in [e["real"], *e.get("variants", [])]:
                table[t.casefold()] = e["fake"]
        rx = _term_regex(list({t for e in d.approved() if e["kind"] != "prefix"
                               for t in [e["real"], *e.get("variants", [])]}))
        if rx:
            def rep(m):
                report["names"] += 1
                return table[m.group(0).casefold()]
            text = rx.sub(rep, text)

        # 2) IPv4
        allow = set(d.data.get("allow", [])) | WELL_KNOWN_PUBLIC
        occ = []
        for m in IPV4_RE.finditer(text):
            a = ipaddress.IPv4Address(m.group(1))
            occ.append((m, a, _prefixlen_after(text, m.end())))
        blocks = {block16(a) for m, a, pl in occ
                  if classify(a) == "private" and not _is_aggregate(a, pl)}
        self.ip.ensure_private_blocks(blocks)
        unknown = set()
        out, pos = [], 0
        for m, a, pl in occ:
            new = None
            cls = classify(a)
            if _is_aggregate(a, pl):
                if cls == "private" and str(a) not in {str(p.network_address) for p in PRIVATE_POOLS}:
                    report["warnings"].append(f"短いプレフィックス {a}/{pl} はそのまま残しました")
            elif cls == "private":
                new = self.ip.mask_addr(a)
            elif cls == "global":
                new = self.ip.mask_addr(a)
                if new is None and str(a) not in allow:
                    unknown.add(str(a))
            if new is not None:
                report["ips"] += 1
                out.append(text[pos:m.start(1)])
                out.append(str(new))
                pos = m.end(1)
        out.append(text[pos:])
        text = "".join(out)
        for u in sorted(unknown):
            report["warnings"].append(f"辞書にないグローバルアドレス {u} をそのまま残しました（顧客のものなら辞書へ prefix として登録）")

        # 3) MAC
        macs = {x["real"]: x["fake"] for x in d.data["macs"]}
        used = set(macs.values())

        def mac_rep(m):
            real = _mac_norm(m.group(1))
            if real not in macs:
                for i in range(1000):
                    h = hmac.new(d.seed, f"mac|{real}|{i}".encode(), hashlib.sha256).hexdigest()[:6]
                    fake = real[:6] + h
                    if fake not in used and fake != real and fake not in macs:
                        break
                macs[real] = fake
                used.add(fake)
                d.data["macs"].append({"real": real, "fake": fake})
            report["macs"] += 1
            return _mac_format(macs[real], m.group(1))
        text = MAC_RE.sub(mac_rep, text)

        if save:
            d.save()
        report["warnings"][:] = list(dict.fromkeys(report["warnings"]))
        return text, report

    # ---------- unmask ----------
    def unmask(self, text: str, report: dict | None = None) -> tuple[str, dict]:
        d = self.d
        if report is None:
            report = self.new_report()
        tag = d.tag.casefold()
        for m in _FAKE_NAME_RE.finditer(text):
            if m.group(2).casefold() != tag:
                raise ValueError(f"別の案件の値らしい {m.group(0)} があります（この辞書のタグは {d.tag}）")
        for m in _FAKE_DOMAIN_RE.finditer(text):
            if m.group(1).casefold() != tag:
                raise ValueError(f"別の案件の値らしい {m.group(0)} があります（この辞書のタグは {d.tag}）")

        # 1) MAC
        rev_mac = {x["fake"]: x["real"] for x in d.data["macs"]}

        def mac_rep(m):
            f = _mac_norm(m.group(1))
            if f in rev_mac:
                report["macs"] += 1
                return _mac_format(rev_mac[f], m.group(1))
            report["unmapped"].append(f"MAC {m.group(1)}")
            return m.group(0)
        text = MAC_RE.sub(mac_rep, text)

        # 2) IPv4
        out, pos = [], 0
        for m in IPV4_RE.finditer(text):
            a = ipaddress.IPv4Address(m.group(1))
            pl = _prefixlen_after(text, m.end())
            if _is_aggregate(a, pl):
                continue
            r = self.ip.unmask_addr(a)
            if r is None:
                if classify(a) == "private" or (classify(a) == "special" and any(
                        a in ipaddress.ip_network(p) for p in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "198.18.0.0/15"))):
                    report["unmapped"].append(f"IP {a}")
                continue
            report["ips"] += 1
            out.append(text[pos:m.start(1)])
            out.append(str(r))
            pos = m.end(1)
        out.append(text[pos:])
        text = "".join(out)

        # 3) 名前・秘密（秘密は完全一致、名前は区切りと大文字小文字の揺れを許す）
        pats, rev = [], {}
        for i, e in enumerate(x for x in d.approved() if x.get("fake") and x["kind"] != "prefix"):
            g = f"g{i}"
            p = re.escape(e["fake"]) if e["kind"] in SECRET_KINDS or e["kind"] == "domain" else _flex_fake_regex(e["fake"])
            pats.append(f"(?P<{g}>{p})")
            rev[g] = e
        if pats:
            # 長い fake を先に
            order = sorted(zip(pats, rev.keys()), key=lambda t: -len(rev[t[1]]["fake"]))
            rx = re.compile("|".join(p for p, _ in order), re.IGNORECASE)

            def rep(m):
                e = rev[m.lastgroup]
                if e["kind"] in SECRET_KINDS and m.group(0) != e["fake"]:
                    return m.group(0)
                report["names"] += 1
                return e["real"]
            text = rx.sub(rep, text)

        for m in _FAKE_NAME_RE.finditer(text):
            report["unmapped"].append(f"名前 {m.group(0)}")
        return text, report
