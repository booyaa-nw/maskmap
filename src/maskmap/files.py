"""ファイル形式ごとの読み書き（テキスト / Office / PDF）。"""
from __future__ import annotations

import sys
from pathlib import Path

from . import ooxml

_ENCODINGS = ("utf-8-sig", "utf-8", "cp932", "euc-jp")


def kind_of(path: str) -> str:
    low = path.lower()
    if path == "-":
        return "text"
    if any(low.endswith(e) for e in ooxml.OOXML_EXT):
        return "ooxml"
    if low.endswith(".pdf"):
        return "pdf"
    ooxml.check_legacy(path)
    return "text"


def read_text(path: str) -> tuple[str, str]:
    """(文字列, 文字コード) を返す。業務 PC の設定ファイルは Shift_JIS（cp932）のこともある。"""
    if path == "-":
        return sys.stdin.read(), "utf-8"
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), "utf-8-sig"
    for enc in _ENCODINGS[1:]:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path}: 文字コードを判定できませんでした")


def write_text(path: str | None, text: str, encoding: str = "utf-8"):
    if not path or path == "-":
        sys.stdout.write(text)
        return
    # 改行コードは元のまま（newline="" で変換しない）
    with open(path, "w", encoding=encoding, newline="") as f:
        f.write(text)


def pdf_text(path: str, warnings: list[str]) -> str:
    """PDF から文字を取り出す（PDF は入力専用。書き戻しはしない）。pypdf が必要。"""
    try:
        from pypdf import PdfReader
    except ImportError as ex:
        raise ValueError("PDF の読み込みには pypdf が必要です（pip install pypdf）") from ex
    reader = PdfReader(path)
    pages = []
    empty = []
    for i, page in enumerate(reader.pages, 1):
        t = page.extract_text() or ""
        if not t.strip():
            empty.append(i)
        pages.append(f"===== page {i} =====\n{t}\n")
    if empty:
        warnings.append(f"文字を取り出せないページがあります（スキャン画像の可能性。置き換えできません）: {empty}")
    if any(len(p.images) for p in reader.pages):
        warnings.append("PDF に画像が含まれています。画像の中の文字は置き換えできません")
    return "".join(pages)


def document_texts(path: str, warnings: list[str]) -> list[str]:
    """検出（detect）用に、ファイルの中の文字をすべて取り出す。"""
    k = kind_of(path)
    if k == "ooxml":
        return ooxml.extract_texts(Path(path).read_bytes(), warnings)
    if k == "pdf":
        return [pdf_text(path, warnings)]
    return [read_text(path)[0]]


def default_output(path: str, suffix: str) -> str | None:
    """出力先の既定値。テキストは標準出力、Office と PDF は同じ場所に別名で保存する。"""
    k = kind_of(path)
    if k == "text":
        return None
    p = Path(path)
    if k == "pdf":
        return str(p.with_name(f"{p.stem}.{suffix}.txt"))
    return str(p.with_name(f"{p.stem}.{suffix}{p.suffix}"))
