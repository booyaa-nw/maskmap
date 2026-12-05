"""IPv4 の構造を保った置き換え。

- プライベートアドレスは /16 単位のブロックで写す（下位 16 ビットはそのまま）。
  サブネットの関係、ホスト部の位置（.1 や .254）が保たれ、AI がそのまま計算できる。
- 偽のブロックは、本物が使っているブロックと重ならないものを選ぶ（同じ種類の範囲を優先）。
- 顧客のグローバルプレフィックス（辞書で承認したもの）は、同じ長さの偽のプレフィックスへ写す。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re

IPV4_RE = re.compile(
    r"(?<![\d.])((?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3})(?![\d]|\.\d)"
)

PRIVATE_POOLS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
]
# 顧客グローバルの偽の行き先（文書用の範囲 → ベンチマーク用の範囲）
GLOBAL_FAKE_POOLS = [
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
]


def classify(addr: ipaddress.IPv4Address) -> str:
    """'private' / 'global' / 'special'（マスク、ループバック、マルチキャストなど）。"""
    if any(addr in p for p in PRIVATE_POOLS):
        return "private"
    if (
        addr.is_loopback or addr.is_link_local or addr.is_multicast
        or addr.is_reserved or addr.is_unspecified
        or addr in ipaddress.ip_network("0.0.0.0/8")
        or addr in ipaddress.ip_network("100.64.0.0/10")
        or any(addr in p for p in GLOBAL_FAKE_POOLS)
    ):
        return "special"
    return "global"


def block16(addr: ipaddress.IPv4Address) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(f"{addr}/16", strict=False)


def _pool_of(net: ipaddress.IPv4Network):
    for p in PRIVATE_POOLS:
        if net.subnet_of(p):
            return p
    return None


def _candidate_blocks(pool, seed: bytes, key: str):
    blocks = list(pool.subnets(new_prefix=16))
    # 決定的に並べ替える（案件ごとの seed で順序が変わる）
    return sorted(blocks, key=lambda b: hmac.new(seed, f"{key}|{b}".encode(), hashlib.sha256).digest())


class IPMapper:
    """networks: [{"real": "10.1.0.0/16", "fake": "10.77.0.0/16", "scope": "private"|"customer"}]"""

    def __init__(self, networks: list[dict], seed: bytes):
        self.seed = seed
        self.networks = networks
        self._load()

    def _load(self):
        self.r2f = []
        self.f2r = []
        for n in self.networks:
            r = ipaddress.ip_network(n["real"])
            f = ipaddress.ip_network(n["fake"])
            self.r2f.append((r, f))
            self.f2r.append((f, r))
        # 長いプレフィックスを優先
        self.r2f.sort(key=lambda t: -t[0].prefixlen)
        self.f2r.sort(key=lambda t: -t[0].prefixlen)

    @staticmethod
    def _translate(addr, src, dst):
        offset = int(addr) - int(src.network_address)
        return ipaddress.IPv4Address(int(dst.network_address) + offset)

    def real_blocks(self, extra: set[ipaddress.IPv4Network]) -> set:
        used = {r for r, _ in self.r2f if r.prefixlen == 16} | extra
        return used

    def ensure_private_blocks(self, blocks: set[ipaddress.IPv4Network]) -> list[dict]:
        """本物のブロックに偽のブロックを割り当てる（既存の対応は変えない）。追加した分を返す。"""
        added = []
        known = {r for r, _ in self.r2f}
        used_fake = {f for _, f in self.r2f}
        all_real = known | blocks
        for b in sorted(blocks - known):
            pool = _pool_of(b)
            order = [pool] + [p for p in PRIVATE_POOLS if p != pool]
            chosen = None
            for p in order:
                for c in _candidate_blocks(p, self.seed, str(b)):
                    if c in used_fake or any(c.overlaps(r) for r in all_real):
                        continue
                    chosen = c
                    break
                if chosen:
                    break
            if chosen is None:
                raise RuntimeError(f"no free fake block for {b}")
            used_fake.add(chosen)
            entry = {"real": str(b), "fake": str(chosen), "scope": "private"}
            self.networks.append(entry)
            added.append(entry)
        self._load()
        return added

    def ensure_customer_prefix(self, real: str) -> dict | None:
        r = ipaddress.ip_network(real, strict=False)
        if any(rr == r for rr, _ in self.r2f):
            return None
        used = [f for _, f in self.r2f]
        for pool in GLOBAL_FAKE_POOLS:
            if r.prefixlen < pool.prefixlen:
                continue
            for c in _candidate_blocks_any(pool, r.prefixlen, self.seed, str(r)):
                if any(c.overlaps(u) for u in used):
                    continue
                entry = {"real": str(r), "fake": str(c), "scope": "customer"}
                self.networks.append(entry)
                self._load()
                return entry
        raise RuntimeError(f"no free fake prefix for {r}")

    def mask_addr(self, addr: ipaddress.IPv4Address):
        for r, f in self.r2f:
            if addr in r:
                return self._translate(addr, r, f)
        return None

    def unmask_addr(self, addr: ipaddress.IPv4Address):
        for f, r in self.f2r:
            if addr in f:
                return self._translate(addr, f, r)
        return None

    def is_real(self, addr) -> bool:
        return any(addr in r for r, _ in self.r2f)


def _candidate_blocks_any(pool, prefixlen, seed, key):
    blocks = list(pool.subnets(new_prefix=prefixlen))
    return sorted(blocks, key=lambda b: hmac.new(seed, f"{key}|{b}".encode(), hashlib.sha256).digest())
