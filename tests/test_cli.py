"""CLI とクリップボードのテスト（作り物のデータのみ。クリップボードは差し替える）。"""
import json

import pytest

from maskmap import clip
from maskmap.cli import main


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--project", "CLI-1"]) == 0
    assert main(["add", "customer", "架空商事", "--variant", "kkshoji"]) == 0
    assert main(["add", "hostname", "kkshoji-tky-core01"]) == 0
    return tmp_path


@pytest.fixture
def board(monkeypatch):
    box = {"text": ""}
    monkeypatch.setattr(clip, "paste", lambda: box["text"])
    monkeypatch.setattr(clip, "copy", lambda t: box.__setitem__("text", t))
    return box


def test_no_args_prints_help(capsys):
    assert main([]) == 1
    assert "usage" in capsys.readouterr().out.lower()


def test_default_dict_in_workdir(workdir):
    data = json.loads((workdir / "maskmap.json").read_text(encoding="utf-8"))
    assert data["project"] == "CLI-1"


def test_missing_dict(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["list"]) == 1
    assert "辞書がありません" in capsys.readouterr().err


def test_clip_roundtrip(workdir, board):
    original = "架空商事の kkshoji-tky-core01 (10.20.10.1/24) で VLAN 30 を追加したい"
    board["text"] = original
    assert main(["clip-mask"]) == 0
    masked = board["text"]
    assert "架空商事" not in masked and "kkshoji" not in masked and "10.20.10.1" not in masked
    assert "VLAN 30" in masked
    assert main(["clip-unmask"]) == 0
    assert board["text"] == original


def test_clip_untouched_on_pending(workdir, board, tmp_path):
    (tmp_path / "c.txt").write_text("hostname other-host\n", encoding="utf-8")
    assert main(["detect", "c.txt"]) == 0
    board["text"] = "架空商事"
    assert main(["clip-mask"]) == 2          # 未レビューがあるので止まる
    assert board["text"] == "架空商事"       # クリップボードは変わらない


def test_clip_untouched_on_wrong_project(workdir, board, tmp_path, monkeypatch):
    board["text"] = "架空商事"
    assert main(["clip-mask"]) == 0
    masked = board["text"]
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    main(["init", "--project", "CLI-2"])
    from maskmap.dictionary import Dictionary
    if Dictionary.load(other / "maskmap.json").tag == Dictionary.load(tmp_path / "maskmap.json").tag:
        pytest.skip("tag collision")
    assert main(["clip-unmask"]) == 3
    assert board["text"] == masked


def test_export_hashes(workdir, capsys):
    assert main(["export-hashes", "-o", "h.json", "--key", str(workdir / "k")]) == 0
    data = json.loads((workdir / "h.json").read_text())
    assert data["hashes"] and "架空商事" not in json.dumps(data, ensure_ascii=False)
