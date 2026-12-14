"""内容安全的纯计算部分（方案 5.12）：按句切分流式输出、关键词匹配、截断时的 token 估算。

输出侧必须「整句送审通过后再下发」：真实上游会把一个词拆到多个块里，边收边下发、事后截断会
泄露违规内容的前缀（PoC 报告「真实上游补测」#9）。SentenceBuffer 只放出到最后一个句末标点
为止的文本，其余留在缓冲里等下一块；一直没有句末标点时，缓冲超过 max_chars 才强制切开。
"""

import math
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

# 句末标点：中英文句号问号叹号、分号、换行、省略号。英文句点须后跟空白才算句末（避开 3.14）
_TERMINATORS = frozenset("。！？!?；;\n…")


def _boundary(text: str) -> int:
    """最后一个句末之后的位置；没有句末返回 0。"""
    for i in range(len(text) - 1, -1, -1):
        ch = text[i]
        if ch in _TERMINATORS:
            return i + 1
        if ch == "." and i + 1 < len(text) and text[i + 1].isspace():
            return i + 1
    return 0


class SentenceBuffer:
    def __init__(self, max_chars: int = 200) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        self.max_chars = max_chars
        self.pending = ""

    def feed(self, text: str) -> str:
        """追加一块文本，返回可以送审的整句部分（可能为空）。"""
        self.pending += text
        cut = _boundary(self.pending)
        if cut == 0 and len(self.pending) >= self.max_chars:
            cut = self.max_chars
        ready, self.pending = self.pending[:cut], self.pending[cut:]
        return ready

    def flush(self) -> str:
        """流结束：剩余不成句的部分。"""
        rest, self.pending = self.pending, ""
        return rest


def normalize(text: str) -> str:
    """匹配前的归一化：全半角与兼容字符统一（NFKC）、大小写折叠，去掉一切非字母数字字符，
    避免用空格、标点、零宽字符把敏感词隔开来绕过。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in "LN")


@dataclass(frozen=True)
class Term:
    term: str
    label: str


class KeywordRules:
    """运营维护的关键词表。厂商接口是主审核，关键词表是补充（也用于开发、测试与演练）。"""

    def __init__(self, terms: Iterable[Term]) -> None:
        self._terms = [(normalize(t.term), t.label) for t in terms if normalize(t.term)]

    def __len__(self) -> int:
        return len(self._terms)

    def match(self, text: str) -> tuple[str, ...]:
        """命中的标签（去重、保持首次出现顺序）；未命中返回空元组。"""
        if not self._terms:
            return ()
        haystack = normalize(text)
        labels: dict[str, None] = {}
        for term, label in self._terms:
            if term in haystack:
                labels[label] = None
        return tuple(labels)


def _is_cjk(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def estimate_tokens(text: str) -> int:
    """粗估 token 数（宁多勿少）：全角字符各算 1 个，其余每 3 个字符算 1 个。

    只在拿不到分词器时作兜底；网关优先用 LiteLLM 的本地分词器计数。
    """
    wide = sum(1 for ch in text if _is_cjk(ch))
    return wide + math.ceil((len(text) - wide) / 3)
