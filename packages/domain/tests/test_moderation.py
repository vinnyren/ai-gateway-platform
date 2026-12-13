from hypothesis import given
from hypothesis import strategies as st

from gw_domain.moderation import KeywordRules, SentenceBuffer, Term, estimate_tokens, normalize


def test_sentence_buffer_holds_partial_sentence() -> None:
    buf = SentenceBuffer(max_chars=50)
    assert buf.feed("你好，") == ""
    assert buf.feed("世界。今天") == "你好，世界。"
    assert buf.feed("天气 BAN") == ""
    assert buf.feed("NED 很好！") == "今天天气 BANNED 很好！"
    assert buf.feed("pi is 3.14") == ""  # 小数点不是句末
    assert buf.feed(". Next") == "pi is 3.14."
    assert buf.flush() == " Next"
    assert buf.flush() == ""


def test_sentence_buffer_forces_cut_without_punctuation() -> None:
    buf = SentenceBuffer(max_chars=10)
    assert buf.feed("abcdefgh") == ""
    assert buf.feed("ijkl") == "abcdefghij"
    assert buf.pending == "kl"


@given(st.lists(st.text(max_size=30), max_size=20), st.integers(1, 40))
def test_sentence_buffer_loses_nothing(chunks: list[str], max_chars: int) -> None:
    buf = SentenceBuffer(max_chars=max_chars)
    out = "".join(buf.feed(c) for c in chunks) + buf.flush()
    assert out == "".join(chunks)


def test_keyword_rules_resist_spacing_and_width() -> None:
    rules = KeywordRules([Term("banned", "prohibited"), Term("违禁词", "illegal"), Term(" ", "x")])
    assert len(rules) == 2
    assert rules.match("this is B A N N E D") == ("prohibited",)
    assert rules.match("ＢＡＮＮＥＤ") == ("prohibited",)
    assert rules.match("违​禁·词 and banned") == ("prohibited", "illegal")
    assert rules.match("clean text") == ()
    assert KeywordRules([]).match("anything") == ()
    assert normalize("A-b c") == "abc"


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("hello") == 2
    assert estimate_tokens("你好 abc") == 4
