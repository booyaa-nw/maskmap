"""クリップボードの読み書き（pyperclip）。"""
from __future__ import annotations


def _pc():
    try:
        import pyperclip
    except ImportError as ex:
        raise ValueError("クリップボードを使うには pyperclip が必要です（booyaa の bootstrap で入ります）") from ex
    return pyperclip


def paste() -> str:
    try:
        return _pc().paste()
    except Exception as ex:  # pyperclip.PyperclipException など
        raise ValueError(f"クリップボードを読めませんでした: {ex}") from ex


def copy(text: str) -> None:
    try:
        _pc().copy(text)
    except Exception as ex:
        raise ValueError(f"クリップボードに書き込めませんでした: {ex}") from ex
