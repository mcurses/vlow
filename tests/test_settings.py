import pytest

from vlow import settings


def test_defaults_normalize():
    out = settings.normalize({})
    assert out["board"] == "" and out["stream_to_start_tab"] is False
    assert out["hotkey"] == "fn" and out["mode"] == "toggle"


@pytest.mark.parametrize("board, expected", [
    ("", ""), (None, ""), ("me/laptop/vlow", "me/laptop/vlow"), ("  a/b/c  ", "a/b/c")])
def test_board_valid(board, expected):
    assert settings.normalize({"board": board})["board"] == expected


@pytest.mark.parametrize("board", ["a/b", "a/b/c/d", "a//c", "/b/c", "a/b/", "abc", "///"])
def test_board_invalid(board):
    with pytest.raises(ValueError, match="board must be"):
        settings.normalize({"board": board})


@pytest.mark.parametrize("raw, expected", [
    (True, True), (False, False), ("true", True), ("True", True), ("1", True), ("yes", True),
    ("false", False), ("0", False), ("no", False), ("", False), (1, True), (0, False)])
def test_stream_to_start_tab(raw, expected):
    assert settings.normalize({"stream_to_start_tab": raw})["stream_to_start_tab"] is expected


def test_stream_to_start_tab_written_to_toml():
    toml = settings.to_toml(settings.normalize({"stream_to_start_tab": "yes", "board": "a/b/c"}))
    assert "stream_to_start_tab = true" in toml
    assert 'board = "a/b/c"' in toml
