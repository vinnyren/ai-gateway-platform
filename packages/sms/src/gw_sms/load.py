# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-core SmsLoad / LoadServer. Modified: rewritten in Python.
"""平滑加权轮询：多个厂商账号按权重分摊发送量（Nginx 同款算法）。

每次选取时所有节点的当前权重加上各自权重，取当前权重最大者，再把它减去总权重。
权重 5:1:1 的三个节点，7 次选取的顺序为 a a b a c a a，而不是 a a a a a b c。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Protocol


class Weighted(Protocol):
    @property
    def config_id(self) -> str: ...

    @property
    def weight(self) -> int: ...


@dataclass
class _Node[T: Weighted]:
    item: T
    weight: int
    current: int = 0


class SmoothWeightedLoad[T: Weighted]:
    def __init__(self) -> None:
        self._nodes: list[_Node[T]] = []
        self._lock = threading.Lock()

    def add(self, item: T, weight: int | None = None) -> None:
        """加入节点；同一 config_id 已存在时替换。"""
        weight = item.weight if weight is None else weight
        if weight < 1:
            raise ValueError("weight 必须 ≥ 1")
        with self._lock:
            self._nodes = [n for n in self._nodes if n.item.config_id != item.config_id]
            self._nodes.append(_Node(item, weight))

    def remove(self, config_id: str) -> None:
        with self._lock:
            self._nodes = [n for n in self._nodes if n.item.config_id != config_id]

    def items(self) -> list[T]:
        with self._lock:
            return [n.item for n in self._nodes]

    def pick(self, exclude: frozenset[str] = frozenset()) -> T | None:
        """选一个节点；exclude 里的 config_id 本轮跳过（用于失败后换下一个厂商）。"""
        with self._lock:
            nodes = [n for n in self._nodes if n.item.config_id not in exclude]
            if not nodes:
                return None
            total = 0
            best: _Node[T] | None = None
            for node in nodes:
                total += node.weight
                node.current += node.weight
                if best is None or node.current > best.current:
                    best = node
            assert best is not None
            best.current -= total
            return best.item
