"""作り物のデータだけを使ったテスト。実在の顧客データをここに置かないこと。"""
import ipaddress
import re
import tempfile
import unittest
from pathlib import Path

from maskmap import hashlist
from maskmap.detect import detect_candidates
from maskmap.dictionary import Dictionary
from maskmap.transform import Masker, PendingReviewError

CONFIG = """\
hostname kkshoji-tky-core01
ip domain-name kakuu-shoji.co.jp
username netadmin privilege 15 secret 9 $9$AbCdEfGh$ZyXwVuTsRqPoNmLkJiHg
snmp-server community Kk$ecret99 RO
radius server RAD1
 key 7 0822455D0A16
interface Vlan10
 description 架空商事 東京本社 ユーザー
 ip address 10.20.10.1 255.255.255.0
interface Vlan20
 ip address 10.20.20.1 255.255.255.0
interface GigabitEthernet1/0/48
 ip address 61.200.10.2 255.255.255.248
ip route 0.0.0.0 0.0.0.0 61.200.10.1
ip route 10.0.0.0 255.0.0.0 10.20.10.254
ip name-server 8.8.8.8
access-list 10 permit 192.168.5.0 0.0.0.255
wlan KKS-CORP 1 KKS-CORP
 security wpa psk set-key ascii 0 KakuuPass2026!
mac-address 00:1b:54:12:34:56
 version 17.9.4
"""


def make_dict(tmp):
    d = Dictionary.create(Path(tmp) / "p.json", "TEST-001")
    for kind, value, src in detect_candidates(CONFIG):
        d.add_candidate(kind, value, src)
    return d


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = make_dict(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def approve_all(self):
        for e in self.d.pending():
            e["status"] = "approved"
        self.d.entries.append({"kind": "customer", "real": "架空商事", "variants": ["kkshoji", "KKS"],
                               "fake": None, "status": "approved", "source": "manual"})
        self.d.entries.append({"kind": "site", "real": "東京本社", "variants": ["tky"],
                               "fake": None, "status": "approved", "source": "manual"})
        self.d.entries.append({"kind": "prefix", "real": "61.200.10.0/29", "variants": [],
                               "fake": None, "status": "approved", "source": "manual"})

    def test_detect_finds_config_values(self):
        reals = {e["real"] for e in self.d.entries}
        for v in ["kkshoji-tky-core01", "kakuu-shoji.co.jp", "netadmin", "Kk$ecret99",
                  "0822455D0A16", "KakuuPass2026!", "KKS-CORP"]:
            self.assertIn(v, reals)

    def test_pending_blocks_mask(self):
        with self.assertRaises(PendingReviewError):
            Masker(self.d).mask(CONFIG)

    def test_roundtrip_and_no_leak(self):
        self.approve_all()
        masked, r = Masker(self.d).mask(CONFIG)
        # 秘密・名前が残っていない
        for v in ["架空商事", "東京本社", "kkshoji", "kakuu-shoji", "Kk$ecret99", "0822455D0A16",
                  "KakuuPass2026!", "netadmin", "61.200.10", "10.20.", "192.168.5.", "12:34:56"]:
            self.assertNotIn(v, masked, v)
        # 公開の値・汎用の値は残る
        for v in ["8.8.8.8", "0.0.0.0", "255.255.255.0", "10.0.0.0 255.0.0.0", "0.0.0.255", "17.9.4",
                  "GigabitEthernet1/0/48", "Vlan10", "00:1b:54"]:
            self.assertIn(v, masked, v)
        # 構造が保たれている（同じ /16 内の関係）
        ips = [ipaddress.IPv4Address(x) for x in re.findall(r"ip address (\S+) 255\.255\.255\.0", masked)]
        self.assertEqual(int(ips[1]) - int(ips[0]), 10 * 256)
        restored, r2 = Masker(Dictionary.load(self.d.path)).unmask(masked)
        self.assertEqual(restored, CONFIG)
        self.assertEqual(r2["unmapped"], [])

    def test_ai_generated_values(self):
        self.approve_all()
        masked, _ = Masker(self.d).mask(CONFIG)
        m = re.search(r"interface Vlan20\n ip address (\S+)", masked)
        fake20 = ipaddress.IPv4Address(m.group(1))
        new = ipaddress.IPv4Address(int(fake20) + 256 * 10)  # AI が「Vlan30 は .30.1」と計算
        host = re.search(r"hostname (\S+)", masked).group(1)
        cust = [e for e in self.d.entries if e["real"] == "架空商事"][0]["fake"]
        ai = f"Vlan30: {new}/24\n{cust.lower().replace('-', ' ')} の {host} に追加\n未知: 10.99.99.99 / 172.31.0.1\n"
        out, r = Masker(Dictionary.load(self.d.path)).unmask(ai)
        self.assertIn("10.20.30.1/24", out)
        self.assertIn("架空商事", out)
        self.assertIn("kkshoji-tky-core01", out)
        self.assertTrue(any("10.99.99.99" in u or "172.31.0.1" in u for u in r["unmapped"]) or "10.99.99.99" in out)

    def test_wrong_project_detected(self):
        self.approve_all()
        masked, _ = Masker(self.d).mask(CONFIG)
        other = Dictionary.create(Path(self.tmp.name) / "q.json", "TEST-002")
        if other.tag == self.d.tag:
            self.skipTest("tag collision")
        with self.assertRaises(ValueError):
            Masker(other).unmask(masked)

    def test_fakes_stable_across_runs(self):
        self.approve_all()
        m1, _ = Masker(self.d).mask(CONFIG)
        m2, _ = Masker(Dictionary.load(self.d.path)).mask(CONFIG)
        self.assertEqual(m1, m2)

    def test_shapes_and_warnings(self):
        self.approve_all()
        masked, r = Masker(self.d).mask(CONFIG)
        self.assertRegex(masked, r"secret 9 \$9\$")          # ハッシュ方式の印は残る
        self.assertRegex(masked, r"key 7 [0-9A-F]{12}\n")     # 16 進数は 16 進数のまま
        self.assertFalse(any("IPv6" in w for w in r["warnings"]))
        self.assertFalse(any("8.8.8.8" in w for w in r["warnings"]))

    def test_hashlist(self):
        self.approve_all()
        Masker(self.d).mask(CONFIG)
        data, _ = hashlist.export([self.d], b"k" * 32)
        self.assertTrue(hashlist.scan("架空商事 東京 VLAN 設定", data))
        self.assertTrue(hashlist.scan("Kakuu-Shoji.co.jp dns", data))
        self.assertTrue(hashlist.scan("ＫＫＳＨＯＪＩ core", data))
        self.assertFalse(hashlist.scan("Catalyst 9300 17.9.4 802.1X RADIUS 設定", data))
        self.assertNotIn("架空商事", str(data))


if __name__ == "__main__":
    unittest.main()
