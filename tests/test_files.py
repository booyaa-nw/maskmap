"""Office / PDF のテスト（作り物のデータのみ）。

テスト用のファイルを作るのに python-docx / openpyxl / python-pptx / fpdf2 を使う（無ければ飛ばす）。
maskmap 本体は標準ライブラリだけで動く（PDF の読み込みだけ pypdf が必要）。
"""
import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from maskmap import ooxml
from maskmap.cli import run_file
from maskmap.dictionary import Dictionary
from maskmap.transform import Masker

try:
    import docx, openpyxl, pptx  # noqa: F401
    HAVE_OFFICE = True
except ImportError:
    HAVE_OFFICE = False
try:
    import fpdf, pypdf  # noqa: F401
    HAVE_PDF = True
except ImportError:
    HAVE_PDF = False

REALS = ["架空商事", "kkshoji", "東京本社", "kkshoji-tky-core01", "KakuuPass2026!", "kakuu-shoji.co.jp",
         "10.20.10.1", "10.20.", "61.200.10.", "12:34:56"]


def make_dict(path):
    d = Dictionary.create(path, "TEST-F")
    for kind, real, variants in [
        ("customer", "架空商事", ["kkshoji"]),
        ("site", "東京本社", []),
        ("hostname", "kkshoji-tky-core01", []),
        ("secret", "KakuuPass2026!", []),
        ("domain", "kakuu-shoji.co.jp", []),
        ("prefix", "61.200.10.0/29", []),
    ]:
        d.entries.append({"kind": kind, "real": real, "variants": variants, "fake": None,
                          "status": "approved", "source": "test"})
    d.save()
    return d


def all_xml(data: bytes) -> str:
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n.endswith((".xml", ".rels")):
                out.append(z.read(n).decode("utf-8"))
    return "\n".join(out)


class RunSplit(unittest.TestCase):
    def test_apply_to_runs(self):
        runs = ["顧客は架", "空商", "事です"]
        new = ooxml.apply_to_runs(runs, "顧客はCUSTOMER-Q2Aです")
        self.assertEqual("".join(new), "顧客はCUSTOMER-Q2Aです")
        self.assertTrue(new[0].startswith("顧客は"))
        self.assertTrue(new[-1].endswith("です"))

    def test_raw_xml_preserved(self):
        xml = ('<?xml version="1.0"?><w:document xmlns:w="x" xmlns:mc="m" mc:Ignorable="w14">'
               '<w:p><w:r><w:t>架空</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">商事 &amp; 10.20.10.1</w:t></w:r></w:p>'
               '<w:p><w:del><w:r><w:delText>東京本社</w:delText></w:r></w:del></w:p></w:document>')
        tbl = {"架空商事": "CUSTOMER-X", "東京本社": "SITE-X"}

        def fn(t):
            for k, v in tbl.items():
                t = t.replace(k, v)
            return t.replace("10.20.10.1", "10.99.10.1")
        out = ooxml._process_xml(xml, fn)
        self.assertIn('mc:Ignorable="w14"', out)
        self.assertIn("<w:rPr><w:b/></w:rPr>", out)
        self.assertIn("&amp; 10.99.10.1", out)
        self.assertNotIn("架空", out)
        self.assertIn("<w:delText>SITE-X</w:delText>", out)


@unittest.skipUnless(HAVE_OFFICE, "python-docx / openpyxl / python-pptx が無い")
class Office(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.d = make_dict(self.dir / "p.json")

    def tearDown(self):
        self.tmp.cleanup()

    def roundtrip(self, src: Path):
        m = Masker(Dictionary.load(self.d.path))
        r = run_file(m, "mask", str(src), str(self.dir / ("masked" + src.suffix)))
        masked = (self.dir / ("masked" + src.suffix)).read_bytes()
        xml = all_xml(masked)
        for v in REALS:
            self.assertNotIn(v, xml, f"{src.suffix}: {v} が残っている")
        m2 = Masker(Dictionary.load(self.d.path))
        r2 = run_file(m2, "unmask", str(self.dir / ("masked" + src.suffix)), str(self.dir / ("restored" + src.suffix)))
        return r, r2, self.dir / ("masked" + src.suffix), self.dir / ("restored" + src.suffix)

    def test_docx(self):
        import docx
        doc = docx.Document()
        p = doc.add_paragraph("顧客：")
        p.add_run("架空")
        p.add_run("商事").bold = True          # ランをまたぐ
        p.add_run("（kkshoji-tky-core01、管理 IP 10.20.10.1/24）")
        t = doc.add_table(rows=1, cols=2)
        t.cell(0, 0).text = "PSK"
        t.cell(0, 1).text = "KakuuPass2026!"
        doc.sections[0].header.paragraphs[0].text = "東京本社 ネットワーク設計書"
        doc.core_properties.title = "架空商事 設計書"
        doc.core_properties.author = "kkshoji 担当"
        src = self.dir / "design.docx"
        doc.save(src)
        # 外部リンク（.rels の Target）を足す
        r, r2, masked, restored = self.roundtrip(src)
        self.assertGreater(r["names"], 0)
        d2 = docx.Document(masked)                 # 壊れていないこと
        self.assertIn("CUSTOMER-", d2.paragraphs[0].text)
        d3 = docx.Document(restored)
        self.assertEqual(d3.paragraphs[0].text, "顧客：架空商事（kkshoji-tky-core01、管理 IP 10.20.10.1/24）")
        self.assertEqual(d3.tables[0].cell(0, 1).text, "KakuuPass2026!")
        self.assertEqual(d3.sections[0].header.paragraphs[0].text, "東京本社 ネットワーク設計書")
        self.assertEqual(d3.core_properties.title, "架空商事 設計書")
        self.assertEqual(r2["unmapped"], [])

    def test_xlsx(self):
        import openpyxl
        from openpyxl.comments import Comment
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "東京本社"
        ws["A1"] = "ホスト名"; ws["B1"] = "kkshoji-tky-core01"
        ws["A2"] = "IP"; ws["B2"] = "10.20.10.1"
        ws["A3"] = "WAN"; ws["B3"] = "61.200.10.2"
        ws["A4"] = "MAC"; ws["B4"] = "00:1b:54:12:34:56"
        ws["B5"] = '="管理: "&B2'
        ws["B6"] = "=東京本社!B1"
        ws["B1"].comment = Comment("架空商事の担当に確認", "作成者")
        ws["C1"].hyperlink = "https://portal.kakuu-shoji.co.jp/net"
        ws2 = wb.create_sheet("架空商事 一覧")
        ws2["A1"] = "KakuuPass2026!"
        src = self.dir / "list.xlsx"
        wb.save(src)
        r, r2, masked, restored = self.roundtrip(src)
        wb2 = openpyxl.load_workbook(masked)       # 壊れていないこと
        self.assertNotIn("東京本社", wb2.sheetnames)
        s = wb2[wb2.sheetnames[0]]
        self.assertTrue(s["B6"].value.endswith("!B1") and "東京本社" not in s["B6"].value)
        wb3 = openpyxl.load_workbook(restored)
        self.assertEqual(wb3.sheetnames, ["東京本社", "架空商事 一覧"])
        s3 = wb3["東京本社"]
        self.assertEqual(s3["B2"].value, "10.20.10.1")
        self.assertEqual(s3["B3"].value, "61.200.10.2")
        self.assertEqual(s3["B4"].value, "00:1b:54:12:34:56")
        self.assertEqual(s3["B6"].value, "=東京本社!B1")
        self.assertEqual(s3["C1"].hyperlink.target, "https://portal.kakuu-shoji.co.jp/net")
        self.assertIn("架空商事", s3["B1"].comment.text)

    def test_pptx(self):
        import pptx
        prs = pptx.Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = "架空商事 東京本社 更改"
        tf = s.placeholders[1].text_frame
        tf.text = "コア: "
        run = tf.paragraphs[0].add_run(); run.text = "kkshoji-tky"
        run = tf.paragraphs[0].add_run(); run.text = "-core01 (10.20.10.1)"
        s.notes_slide.notes_text_frame.text = "PSK は KakuuPass2026!"
        src = self.dir / "deck.pptx"
        prs.save(src)
        r, r2, masked, restored = self.roundtrip(src)
        pptx.Presentation(masked)                  # 壊れていないこと
        p3 = pptx.Presentation(restored)
        sl = p3.slides[0]
        self.assertEqual(sl.shapes.title.text, "架空商事 東京本社 更改")
        self.assertEqual(sl.placeholders[1].text_frame.text, "コア: kkshoji-tky-core01 (10.20.10.1)")
        self.assertEqual(sl.notes_slide.notes_text_frame.text, "PSK は KakuuPass2026!")

    def test_media_warning(self):
        import docx
        doc = docx.Document()
        doc.add_paragraph("x")
        src = self.dir / "img.docx"
        doc.save(src)
        # 画像と OLE の部品を足す
        with zipfile.ZipFile(src, "a") as z:
            z.writestr("word/media/image1.png", b"\x89PNG")
            z.writestr("word/embeddings/oleObject1.bin", b"\x00")
        m = Masker(Dictionary.load(self.d.path))
        r = run_file(m, "mask", str(src), str(self.dir / "img.masked.docx"))
        self.assertTrue(any("画像" in w for w in r["warnings"]))
        self.assertTrue(any("バイナリ" in w for w in r["warnings"]))


@unittest.skipUnless(HAVE_PDF, "fpdf2 / pypdf が無い")
class Pdf(unittest.TestCase):
    def test_pdf_to_masked_text(self):
        from fpdf import FPDF
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            d = make_dict(t / "p.json")
            pdf = FPDF(); pdf.add_page(); pdf.set_font("Helvetica", size=11)
            pdf.cell(text="hostname kkshoji-tky-core01"); pdf.ln()
            pdf.cell(text="ip address 10.20.10.1 255.255.255.0"); pdf.ln()
            pdf.cell(text="domain kakuu-shoji.co.jp")
            pdf.output(str(t / "a.pdf"))
            m = Masker(Dictionary.load(d.path))
            r = run_file(m, "mask", str(t / "a.pdf"), None)
            out = Path(r["output"]).read_text(encoding="utf-8")
            self.assertTrue(r["output"].endswith("a.masked.txt"))
            for v in ["kkshoji", "10.20.10.1", "kakuu-shoji"]:
                self.assertNotIn(v, out)
            self.assertRegex(out, r"HOST-\w+")
            with self.assertRaises(ValueError):
                run_file(Masker(Dictionary.load(d.path)), "unmask", str(t / "a.pdf"), None)


class TextFiles(unittest.TestCase):
    def test_cp932_and_crlf_preserved(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            d = make_dict(t / "p.json")
            src = t / "c.txt"
            src.write_bytes("! 架空商事\r\nhostname kkshoji-tky-core01\r\n".encode("cp932"))
            run_file(Masker(Dictionary.load(d.path)), "mask", str(src), str(t / "m.txt"))
            raw = (t / "m.txt").read_bytes()
            self.assertIn(b"\r\n", raw)
            raw.decode("cp932")
            run_file(Masker(Dictionary.load(d.path)), "unmask", str(t / "m.txt"), str(t / "r.txt"))
            self.assertEqual((t / "r.txt").read_bytes(), src.read_bytes())


if __name__ == "__main__":
    unittest.main()
