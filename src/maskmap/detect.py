"""ルールによる候補の検出（LLM を使わない）。

ここで見つけるのは「辞書に載せる候補」だけ。IP と MAC は置き換え時に自動で扱う。
文章の中の顧客名・拠点名はルールでは見つけにくいので、Copilot の抽出結果と合わせてレビューする。
"""
from __future__ import annotations

import ipaddress
import re

from .ipmap import IPV4_RE, classify

# 設定ファイルのキーワード → kind
_CONFIG_RULES = [
    # hostname / sysname
    (re.compile(r"(?im)^\s*(?:hostname|sysname|set\s+hostname)\s+\"?([^\s\"]+)"), "hostname"),
    # SSID
    (re.compile(r"(?im)\b(?:ssid|wlan\s+\S+\s+\d+)\s+(?:name\s+)?\"?([^\s\"]+)"), "ssid"),
    # ドメイン名
    (re.compile(r"(?im)\b(?:ip\s+)?domain[- ]name\s+\"?([^\s\"]+)"), "domain"),
    (re.compile(r"(?im)\bdns[- ]domain\s+\"?([^\s\"]+)"), "domain"),
    # ユーザー名
    (re.compile(r"(?im)^\s*(?:username|user|login\s+user|admin(?:istrator)?\s+name)\s+\"?([^\s\"]+)"), "username"),
    # SNMP community
    (re.compile(r"(?im)\bsnmp(?:-server)?\s+community\s+\"?([^\s\"]+)"), "community"),
    # 秘密（password / secret / key / psk / passphrase）。type 番号（0, 5, 7, 8, 9 など）は読み飛ばす
    (re.compile(
        r"(?im)\b(?:password|passwd|secret|pre-shared-key|psk|passphrase|wpa-psk|wpa2-psk|key-string|auth-key|"
        r"(?<!public-)(?<!private-)key)\b"
        r"(?:\s+(?:ascii|hex|text|cipher|encrypted|plain|simple|set-key|key|raw|\d{1,2})\b){0,3}\s+\"?([^\s\"]+)"
    ), "secret"),
]

_MAC_RE = re.compile(
    r"(?i)(?<![0-9a-f:.-])((?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})(?![0-9a-f:.-])"
)
_FQDN_RE = re.compile(r"(?i)\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,24}))\b")
_SERIAL_RE = re.compile(r"(?im)\b(?:serial(?:\s+number)?|s/n|sn)\b\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{5,})")

_FILE_EXT = {"txt", "json", "cfg", "conf", "log", "py", "xlsx", "xls", "docx", "doc", "pptx", "pdf",
             "yml", "yaml", "md", "html", "htm", "exe", "bin", "zip", "csv", "xml", "ini", "sh", "ps1"}

# 秘密として拾わない値
_SECRET_IGNORE = {"0", "5", "7", "8", "9", "none", "enable", "disable", "required", "chain", "config",
                  "string", "ascii", "hex", "encryption", "rsa", "type", "unique"}


def detect_candidates(text: str) -> list[tuple[str, str, str]]:
    """(kind, value, source) の一覧を返す。重複は除く。"""
    found: list[tuple[str, str, str]] = []
    seen = set()

    def add(kind, value, source):
        value = value.strip().strip("\"'")
        if not value or value.casefold() in seen:
            return
        seen.add(value.casefold())
        found.append((kind, value, source))

    for rx, kind in _CONFIG_RULES:
        for m in rx.finditer(text):
            v = m.group(1)
            if kind == "secret" and (v.lower() in _SECRET_IGNORE or len(v) < 3):
                continue
            if IPV4_RE.fullmatch(v):
                continue
            add(kind, v, f"rule:{kind}")
    for m in _SERIAL_RE.finditer(text):
        add("serial", m.group(1), "rule:serial")
    for m in _FQDN_RE.finditer(text):
        v = m.group(1)
        if IPV4_RE.fullmatch(v) or re.fullmatch(r"[\d.]+", v):
            continue
        if v.rsplit(".", 1)[-1].lower() in _FILE_EXT:
            continue
        add("domain", v, "rule:fqdn")
    return found


def find_global_addresses(text: str) -> list[str]:
    """辞書に載っていないと警告の対象になるグローバルアドレス。"""
    out = []
    for m in IPV4_RE.finditer(text):
        a = ipaddress.IPv4Address(m.group(1))
        if classify(a) == "global" and str(a) not in out:
            out.append(str(a))
    return out


MAC_RE = _MAC_RE
