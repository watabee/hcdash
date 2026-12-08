import pyte

from hcdash.termview import _UNKNOWN, _color, screen_text


def screen(data: bytes, cols=20, rows=4):
    s = pyte.Screen(cols, rows)
    pyte.ByteStream(s).feed(_UNKNOWN.sub(b"", data))
    return s


def test_colors():
    assert _color("default") is None
    assert _color("red") == "red"
    assert _color("brown") == "yellow"
    assert _color("brightbrown") == "bright_yellow"
    assert _color("brightblue") == "bright_blue"
    assert _color("0a141e") == "#0a141e"


def test_unknown_sequences_are_dropped():
    s = screen(b"a\x1b[=5;1ub\x1b[?2026$pc\x1b[>1ud")
    assert "".join(s.buffer[0][x].data for x in range(4)) == "abcd"


def test_screen_text_styles_and_wide_chars():
    s = screen("\x1b[1;32mok\x1b[0m 日本\r\nx".encode())
    text = screen_text(s, 0, 2, 20)
    assert [line.rstrip() for line in str(text).split("\n")] == ["ok 日本", "x"]
    first = text.spans[0]
    assert str(text)[first.start:first.end] == "ok" and first.style.bold and first.style.color.name == "green"


def test_long_kitty_sequences_parse_whole():
    """Text committed by an input method arrives as one long kitty sequence."""
    import textual._xterm_parser as parser
    from hcdash.app import allow_long_key_sequences

    old = parser._MAX_SEQUENCE_SEARCH_THRESHOLD
    try:
        allow_long_key_sequences()
        keys = []
        p = parser.XTermParser()
        seq = "\x1b[115;;26085:26412:35486:12391:12398:20837:21147u"
        for token in p.feed(seq):
            keys.append(token)
        for token in p.feed(""):
            keys.append(token)
        assert "".join(k.character or "" for k in keys) == "日本語での入力"
    finally:
        parser._MAX_SEQUENCE_SEARCH_THRESHOLD = old
