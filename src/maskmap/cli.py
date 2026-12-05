"""maskmap のコマンド（booyaa のツール）。案件の作業ディレクトリで実行する。

辞書は作業ディレクトリの maskmap.json（-d / --dict で変更可）。辞書には本物の値が入るので、
案件フォルダ（会社の境界の中）の外に置かないこと。

  maskmap init --project ID
  maskmap detect FILE...                  ルールで候補を探し、未レビューとして辞書に追加
  maskmap list [--status candidate]
  maskmap mark STATUS VALUE... | --all-pending   approved / rejected / public
  maskmap add KIND VALUE [--variant V ...]       手で追加（approved）。Copilot で見つけた名前など
  maskmap allow VALUE...                  公開の値として警告しない（8.8.8.8 などは既定で許可）
  maskmap mask IN [-o OUT]                テキスト / .docx .xlsx .pptx（マクロ付きも可）/ .pdf（文字だけを .txt に）
  maskmap unmask IN [-o OUT]              IN が - なら標準入力
  maskmap clip-mask                       クリップボードの文を置き換える（チャットに貼る前）
  maskmap clip-unmask                     クリップボードの文を元に戻す（AI の回答をコピーした後）
  maskmap export-hashes -o OUT [DICT...]  出口の関門（EVO-X3）用のハッシュの一覧
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import files, hashlist, ooxml
from .detect import detect_candidates
from .dictionary import KINDS, Dictionary
from .transform import Masker, PendingReviewError

DEFAULT_KEY = Path.home() / ".maskmap" / "hash.key"
DEFAULT_DICT = "maskmap.json"


def run_file(m: Masker, cmd: str, src: str, dst: str | None, encoding: str | None = None) -> dict:
    """1 つのファイルを mask / unmask する。dst が None ならテキストは標準出力へ。"""
    r = m.new_report()
    kind = files.kind_of(src)
    if dst is None:
        dst = files.default_output(src, "masked" if cmd == "mask" else "restored")
    if dst and dst != "-" and Path(dst).resolve() == Path(src).resolve():
        raise ValueError("入力と同じファイルには書き込みません")
    if cmd == "mask" and m.d.pending():
        raise PendingReviewError(f"{len(m.d.pending())} 件の候補が未レビューです")

    if kind == "ooxml":
        if cmd == "unmask":
            fn = lambda t: m.unmask(t, report=r)[0]
        else:
            data = Path(src).read_bytes()
            m.prepare(ooxml.extract_texts(data, []))
            fn = lambda t: m.mask(t, report=r, save=False)[0]
        out = ooxml.transform(Path(src).read_bytes(), fn, r["warnings"])
        Path(dst).write_bytes(out)
    else:
        if kind == "pdf":
            if cmd == "unmask":
                raise ValueError("PDF は入力専用です。成果物は Word や Excel、テキストで受け取って戻してください")
            text, enc = files.pdf_text(src, r["warnings"]), "utf-8"
        else:
            text, enc = files.read_text(src)
            if cmd == "mask":
                # 置き換え後は英数字だけになりうるので、元の文字コードを辞書に覚えておき、戻すときに使う
                m.d.data["text_encoding"] = enc
            elif text.isascii():
                enc = m.d.data.get("text_encoding", enc)
        if encoding:
            enc = encoding
        if cmd == "mask":
            m.prepare([text])
            out, _ = m.mask(text, report=r, save=False)
        else:
            out, _ = m.unmask(text, report=r)
        files.write_text(dst, out, enc)
    if cmd == "mask":
        m.d.save()
    r["warnings"][:] = list(dict.fromkeys(r["warnings"]))
    r["output"] = dst or "-"
    return r


def _print_report(r: dict):
    out = f" → {r['output']}" if r.get("output", "-") != "-" else ""
    print(f"[maskmap] 案件 {r['project']}: 名前 {r['names']} / IP {r['ips']} / MAC {r['macs']} 件{out}", file=sys.stderr)
    for w in r.get("warnings", []):
        print(f"  警告: {w}", file=sys.stderr)
    for u in r.get("unmapped", []):
        print(f"  戻せなかった値（要確認）: {u}", file=sys.stderr)


def run_clip(m: Masker, cmd: str) -> dict:
    """クリップボードの文を mask / unmask して書き戻す。失敗したらクリップボードは変えない。"""
    from . import clip
    text = clip.paste()
    if not text:
        raise ValueError("クリップボードに文字がありません")
    r = m.new_report()
    if cmd == "mask":
        if m.d.pending():
            raise PendingReviewError(f"{len(m.d.pending())} 件の候補が未レビューです")
        m.prepare([text])
        out, _ = m.mask(text, report=r, save=False)
        m.d.save()
    else:
        out, _ = m.unmask(text, report=r)
    clip.copy(out)
    r["output"] = "-"
    return r


def main(argv=None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-d", "--dict", default=DEFAULT_DICT,
                        help=f"案件の辞書（既定: 作業ディレクトリの {DEFAULT_DICT}）")
    ap = argparse.ArgumentParser(prog="maskmap", description="顧客固有の値の置き換えと戻し")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("init", parents=[common], help="辞書を作る"); p.add_argument("--project", required=True)
    p = sub.add_parser("detect", parents=[common], help="ルールで候補を探す"); p.add_argument("files", nargs="+")
    p = sub.add_parser("list", parents=[common], help="辞書の一覧"); p.add_argument("--status")
    p = sub.add_parser("add", parents=[common], help="手で追加（approved）")
    p.add_argument("kind", choices=sorted(KINDS)); p.add_argument("value")
    p.add_argument("--variant", action="append", default=[])
    p = sub.add_parser("mark", parents=[common], help="レビュー")
    p.add_argument("status", choices=["approved", "rejected", "public", "candidate"])
    p.add_argument("values", nargs="*"); p.add_argument("--all-pending", action="store_true")
    p = sub.add_parser("allow", parents=[common], help="公開の値として許可"); p.add_argument("values", nargs="+")
    for name, h in (("mask", "置き換える"), ("unmask", "元に戻す")):
        p = sub.add_parser(name, parents=[common], help=h); p.add_argument("input"); p.add_argument("-o", "--output")
        p.add_argument("--encoding", help="テキストの出力の文字コード（例: cp932）")
    sub.add_parser("clip-mask", parents=[common], help="クリップボードの文を置き換える")
    sub.add_parser("clip-unmask", parents=[common], help="クリップボードの文を元に戻す")
    p = sub.add_parser("export-hashes", parents=[common], help="出口の関門用のハッシュの一覧")
    p.add_argument("others", nargs="*", help="まとめる他の案件の辞書")
    p.add_argument("-o", "--output", required=True); p.add_argument("--key", default=str(DEFAULT_KEY))
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1

    if a.cmd == "init":
        Dictionary.create(a.dict, a.project)
        print(f"作成しました: {a.dict}", file=sys.stderr)
        return 0
    if not Path(a.dict).exists():
        print(f"辞書がありません: {a.dict}（先に `maskmap init --project 案件ID` を実行するか、-d で指定してください）",
              file=sys.stderr)
        return 1
    if a.cmd == "export-hashes":
        ds = [Dictionary.load(x) for x in [a.dict, *a.others]]
        data, skipped = hashlist.export(ds, hashlist.load_or_create_key(Path(a.key)))
        hashlist.write(data, Path(a.output))
        print(f"{len(data['hashes'])} 件を書き出しました: {a.output}", file=sys.stderr)
        for s in skipped:
            print(f"  短すぎるため除外（{hashlist.MIN_LEN} 文字未満）: {s}", file=sys.stderr)
        return 0

    d = Dictionary.load(a.dict)
    if a.cmd == "detect":
        n = 0
        for f in a.files:
            warnings = []
            for text in files.document_texts(f, warnings):
                for kind, value, source in detect_candidates(text):
                    n += d.add_candidate(kind, value, f"{source} {Path(f).name}")
            for w in dict.fromkeys(warnings):
                print(f"  警告（{f}）: {w}", file=sys.stderr)
        d.save()
        print(f"候補を {n} 件追加しました（未レビュー {len(d.pending())} 件）", file=sys.stderr)
        return 0
    if a.cmd == "list":
        for e in d.entries:
            if a.status and e.get("status") != a.status:
                continue
            v = f" (+{', '.join(e['variants'])})" if e.get("variants") else ""
            print(f"{e.get('status'):9} {e['kind']:9} {e['real']}{v} -> {e.get('fake') or '-'}  [{e.get('source', '')}]")
        return 0
    if a.cmd == "add":
        e = d.find(a.value)
        if e:
            e["status"] = "approved"; e["kind"] = a.kind
            e.setdefault("variants", [])
            e["variants"] += [v for v in a.variant if v not in e["variants"]]
        else:
            d.entries.append({"kind": a.kind, "real": a.value, "variants": a.variant, "fake": None,
                              "status": "approved", "source": "manual"})
        d.save()
        return 0
    if a.cmd == "allow":
        for v in a.values:
            if v not in d.data["allow"]:
                d.data["allow"].append(v)
        d.save()
        return 0
    if a.cmd == "mark":
        targets = d.pending() if a.all_pending else [d.find(v) for v in a.values]
        for v, e in zip(a.values or [None] * len(targets), targets):
            if e is None:
                print(f"見つかりません: {v}", file=sys.stderr)
                continue
            if e.get("fake") and a.status != "approved":
                print(f"置き換え済みの対応は外せません（一貫性のため）: {e['real']}", file=sys.stderr)
                continue
            e["status"] = a.status
        d.save()
        return 0

    m = Masker(d)
    try:
        if a.cmd in ("clip-mask", "clip-unmask"):
            r = run_clip(m, a.cmd.split("-")[1])
        else:
            r = run_file(m, a.cmd, a.input, a.output, a.encoding)
    except PendingReviewError as ex:
        print(f"中止: {ex}。`maskmap list --status candidate` で確認し、mark でレビューしてください", file=sys.stderr)
        return 2
    except ValueError as ex:
        print(f"中止: {ex}", file=sys.stderr)
        return 3
    _print_report(r)
    if a.cmd.startswith("clip-"):
        print("[maskmap] クリップボードを書き換えました", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
