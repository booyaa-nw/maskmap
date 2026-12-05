"""Office Open XML（.docx / .xlsx / .pptx と、マクロ付きの .docm / .xlsm / .pptm）の置き換えと戻し。

標準ライブラリだけで処理する。zip の中の XML を、文字の部分だけ書き換え、それ以外は 1 バイトも変えない
（名前空間の接頭辞や mc:Ignorable などをそのまま保つため、XML を組み立て直さない）。

- 段落（w:p / a:p）、共有文字列（si）、コメント（text）の中の文字要素（t）は、段落単位でつなげて処理する。
  1 つの値が複数の「ラン」（書式の区切り）に分かれていても見落とさない。変更は元のランに割り振る。
- 変更履歴の削除部分（w:delText）は、挿入側と混ぜずに別に処理する。
- それ以外の、子要素を持たない要素の文字（数式、セルの値、文書のプロパティ、シート名一覧など）も処理する。
- 属性は、名前や説明などを持つもの（name / descr / title / tooltip / display / location）と、外部リンク先の Target を処理する。
- 埋め込まれた Office ファイルは再帰的に処理する。画像やバイナリ（OLE、VBA）は置き換えできないので警告する。
"""
from __future__ import annotations

import difflib
import html
import io
import re
import zipfile

OOXML_EXT = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm", ".potx"}
_LEGACY_EXT = {".doc", ".xls", ".ppt"}

_TOKEN = re.compile(r"<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<[^>]+>", re.S)
_TAG = re.compile(r"<(/?)([\w.-]+:)?([\w.-]+)((?:\s[^>]*?)?)(/?)>", re.S)
_ATTR = re.compile(r"""([\w.-]+:)?([\w.-]+)\s*=\s*("([^"]*)"|'([^']*)')""")

GROUP_ELEMS = {"p", "si", "is", "text"}      # 段落に相当する入れ物
RUN_TEXT = {"t"}                             # 段落の中の文字要素
SEPARATE_TEXT = {"delText", "instrText"}    # 段落の中でも別扱い（削除された文字、フィールドコード）
MASK_ATTRS = {"name", "descr", "title", "tooltip", "display", "location", "instr"}


def _dec(s: str) -> str:
    return html.unescape(s)


def _enc(s: str, attr: bool = False) -> str:
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if attr:
        s = s.replace('"', "&quot;")
    return s


def apply_to_runs(runs: list[str], new_full: str) -> list[str]:
    """runs をつなげた文字列が new_full になるよう、変更を元のランに割り振る。"""
    old = "".join(runs)
    if old == new_full:
        return runs
    owners = []
    for i, r in enumerate(runs):
        owners += [i] * len(r)
    out = [""] * len(runs)
    sm = difflib.SequenceMatcher(None, old, new_full, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i1, i2):
                out[owners[k]] += old[k]
        else:
            if i1 < len(old):
                r = owners[i1]
            elif old:
                r = owners[-1]
            else:
                r = 0
            out[r] += new_full[j1:j2]
    assert "".join(out) == new_full
    return out


class _Scan:
    """XML を走査し、文字の位置を集める。"""

    def __init__(self, xml: str):
        self.xml = xml
        self.groups: dict[tuple, list[tuple[int, int]]] = {}   # (段落の番号, 種類) -> [(開始, 終了)]
        self.leaves: list[tuple[int, int]] = []
        self.attrs: list[tuple[int, int]] = []
        self._scan()

    def _scan(self):
        xml = self.xml
        stack = []          # 開いている要素の (ローカル名, 文字の開始位置, 子要素があったか)
        group_stack = []    # 開いている段落の番号
        gid = 0
        for m in _TOKEN.finditer(xml):
            tm = _TAG.fullmatch(m.group(0))
            if not tm:
                continue
            closing, _, local, attrs, selfclose = tm.groups()
            if not closing:
                self._collect_attrs(m.start() + tm.start(4), attrs)
                if stack:
                    stack[-1][2] = True
                if selfclose:
                    continue
                stack.append([local, m.end(), False])
                if local in GROUP_ELEMS:
                    gid += 1
                    group_stack.append(gid)
                continue
            # 閉じタグ
            while stack and stack[-1][0] != local:
                stack.pop()
            if not stack:
                continue
            name, start, had_child = stack.pop()
            end = m.start()
            if local in GROUP_ELEMS and group_stack:
                g = group_stack.pop()
                if not had_child and start < end:
                    self.leaves.append((start, end))   # 子要素のない text 要素など
                continue
            if had_child or start >= end:
                continue
            if local in RUN_TEXT and group_stack:
                self.groups.setdefault((group_stack[-1], "t"), []).append((start, end))
            elif local in SEPARATE_TEXT and group_stack:
                self.groups.setdefault((group_stack[-1], local), []).append((start, end))
            else:
                self.leaves.append((start, end))

    def _collect_attrs(self, base: int, attrs: str):
        if not attrs:
            return
        external = re.search(r"""TargetMode\s*=\s*["']External["']""", attrs) is not None
        for am in _ATTR.finditer(attrs):
            local = am.group(2)
            if local in MASK_ATTRS or (local == "Target" and external):
                g = 4 if am.group(4) is not None else 5
                self.attrs.append((base + am.start(g), base + am.end(g)))


def _process_xml(xml: str, fn) -> str:
    """fn(list[str]) -> list[str]：文字列（デコード済み）の一覧を受け取り、変換後の一覧を返す。"""
    sc = _Scan(xml)
    edits = []   # (開始, 終了, 新しい文字列)
    for spans in sc.groups.values():
        runs = [_dec(xml[a:b]) for a, b in spans]
        new_full = fn("".join(runs))
        if new_full != "".join(runs):
            for (a, b), r_old, r_new in zip(spans, runs, apply_to_runs(runs, new_full)):
                if r_old != r_new:
                    edits.append((a, b, _enc(r_new)))
    for a, b in sc.leaves:
        old = _dec(xml[a:b])
        new = fn(old)
        if new != old:
            edits.append((a, b, _enc(new)))
    for a, b in sc.attrs:
        old = _dec(xml[a:b])
        new = fn(old)
        if new != old:
            edits.append((a, b, _enc(new, attr=True)))
    if not edits:
        return xml
    edits.sort()
    out, pos = [], 0
    for a, b, s in edits:
        if a < pos:
            continue   # 重なり（起きない想定）
        out.append(xml[pos:a]); out.append(s); pos = b
    out.append(xml[pos:])
    return "".join(out)


def all_texts(xml: str) -> list[str]:
    sc = _Scan(xml)
    texts = ["".join(_dec(xml[a:b]) for a, b in spans) for spans in sc.groups.values()]
    texts += [_dec(xml[a:b]) for a, b in sc.leaves + sc.attrs]
    return texts


def _is_xml_part(name: str) -> bool:
    return name.endswith((".xml", ".rels", ".vml"))


def _is_ooxml_name(name: str) -> bool:
    return any(name.lower().endswith(e) for e in OOXML_EXT)


def extract_texts(data: bytes, warnings: list[str], where: str = "") -> list[str]:
    texts = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            raw = z.read(info)
            if _is_xml_part(info.filename):
                try:
                    texts += all_texts(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    warnings.append(f"{where}{info.filename}: UTF-8 ではないため読めませんでした")
            elif _is_ooxml_name(info.filename):
                texts += extract_texts(raw, warnings, f"{where}{info.filename}/")
    return texts


def transform(data: bytes, fn, warnings: list[str], where: str = "") -> bytes:
    """zip の各部品に fn を適用した新しい zip を返す。変更のない部品は元のバイト列のまま。"""
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as dst:
        for info in src.infolist():
            raw = src.read(info)
            name = info.filename
            if _is_xml_part(name):
                try:
                    xml = raw.decode("utf-8")
                except UnicodeDecodeError:
                    warnings.append(f"{where}{name}: UTF-8 ではないため処理できませんでした（要確認）")
                else:
                    new = _process_xml(xml, fn)
                    if new != xml:
                        raw = new.encode("utf-8")
            elif _is_ooxml_name(name):
                raw = transform(raw, fn, warnings, f"{where}{name}/")
            elif name.lower().endswith(".bin"):
                warnings.append(f"{where}{name}: バイナリ（OLE や VBA マクロ）は置き換えできません。中身を手で確認してください")
            elif "/media/" in name or name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".emf", ".wmf", ".tif", ".tiff", ".svg")):
                warnings.append(f"{where}{name}: 画像の中の文字は置き換えできません")
            dst.writestr(info, raw, compress_type=info.compress_type)
    src.close()
    return buf.getvalue()


def check_legacy(path: str):
    low = path.lower()
    if any(low.endswith(e) for e in _LEGACY_EXT):
        raise ValueError("古い形式（.doc / .xls / .ppt）には対応していません。Office で .docx / .xlsx / .pptx に保存し直してください")
