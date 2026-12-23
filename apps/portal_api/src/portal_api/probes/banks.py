"""版本化的五库生成器与确定性评分。只接收枚举特征或数字答案，不接收模型正文。"""

import hashlib
import json
import math
import uuid
from collections import Counter
from dataclasses import dataclass
from statistics import median
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

SCORER = "probe-v1"
Bank = Literal["F", "C", "S", "R", "E"]
Scope = Literal["daily", "full"]
SIZES: dict[Bank, int] = {"F": 50, "C": 200, "S": 100, "R": 20, "E": 160}
Feature = (
    Literal["list", "text", "json", "A", "B", "C", "other"]
    | Annotated[int, Field(strict=True, ge=-(10**9), le=10**9)]
)
Version = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9./:_-]{0,199}$")]


@dataclass(frozen=True)
class Question:
    key: str
    bank: Bank
    prompt: str
    expected: int | None = None
    difficulty: str | None = None


def questions(month: str, scope: Scope = "full") -> list[Question]:
    items = []
    for bank, count in SIZES.items():
        if scope == "daily" and bank not in ("F", "R"):
            continue
        for i in range(count):
            key = f"{bank}{i:03}"
            if bank == "F":
                prompt = (
                    f"简短列出 {i + 2} 的前两个正整数倍。",
                    f"Name two uses for a box with {i + 2} compartments.",
                    f"为编号 {i + 2} 的档案写一条标题，并附简短说明。",
                    f"用一句话回答，如何整理 {i + 2} 本书？",
                    f"列出 {i + 2} 的两个相邻整数，附带简短解释。",
                )[i % 5]
                items.append(Question(key, bank, prompt))
            elif bank == "S":
                prompt = f"为编号 {i} 选择一个颜色，A 红，B 黄，C 蓝，仅输出字母。"
                items.append(Question(key, bank, prompt))
            elif bank == "R":
                items.append(Question(key, bank, "只写整数，37 加 19 等于多少？", 56))
            else:
                seed = i + (int(month.replace("-", "")) * 173 if bank == "E" else 0)
                a, b = 11 + seed % 997, 2 + (seed * 13) % 41
                level = i % 5
                if level == 0:
                    prompt, answer, difficulty = f"{a} + {b}", a + b, "easy"
                elif level == 1:
                    prompt = f"A queue starts with {a} jobs and receives {b} more. How many now?"
                    answer, difficulty = a + b, "easy"
                elif level == 2:
                    prompt, answer, difficulty = f"{a} × {b} - 9", a * b - 9, "medium"
                elif level == 3:
                    prompt = f"代码打印的整数是什么？x = {a}; print(x * {b} - 9)"
                    answer, difficulty = a * b - 9, "medium"
                else:
                    prompt = f"取 ({a} × {a} + {b}) 除以 97 的非负余数"
                    answer, difficulty = (a * a + b) % 97, "hard"
                prefix = "校验清单中的数字" if bank == "E" else "计算"
                items.append(
                    Question(key, bank, f"{prefix}，仅输出整数。{prompt}", answer, difficulty)
                )
    return items


def dataset_name(period: str, items: list[Question]) -> str:
    name = f"banks-1/{period}"
    content = [(q.key, q.prompt) for q in items]
    if content == [(q.key, q.prompt) for q in questions(period)]:
        return name
    return name + ".r" + hashlib.sha256(json.dumps(content).encode()).hexdigest()[:16]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sample(EvidenceModel):
    key: str = Field(pattern=r"^[FCSRE][0-9]{3}$")
    http: int = Field(strict=True, ge=100, le=599)
    upstream: Version | None
    feature: Feature | None
    elapsed_ms: int = Field(strict=True, ge=1, le=600000)
    first_ms: int | None = Field(strict=True, ge=0, le=600000)
    tokens: int = Field(strict=True, ge=0, le=1000000)
    cost_micros: int = Field(strict=True, ge=0, le=10**9)

    @model_validator(mode="after")
    def timings(self) -> Self:
        if self.first_ms is not None and self.first_ms > self.elapsed_ms:
            raise ValueError("首字时间不能大于总耗时")
        return self


class ProbeTrace(EvidenceModel):
    trace_id: uuid.UUID
    channel_id: uuid.UUID
    model: str = Field(min_length=1, max_length=128)
    version: Version
    dataset: str = Field(pattern=r"^banks-1/20[0-9]{2}-(0[1-9]|1[0-2])(?:\.r[a-f0-9]{16})?$")
    captured_at: AwareDatetime
    samples: list[Sample] = Field(min_length=1, max_length=sum(SIZES.values()))

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({s.key for s in self.samples}) != len(self.samples):
            raise ValueError("样本编号重复")
        return self


class BankScore(BaseModel):
    bank: Bank
    valid: int
    expected: int
    score: float | None
    threshold: float | None
    levels: dict[str, float]
    distribution: dict[str, int]


class Measurement(BaseModel):
    banks: list[BankScore]
    success_percent: float
    median_first_ms: float | None
    tokens_per_second: float | None
    cost_micros: int
    attempted: int
    reported: list[str]
    reasons: list[str]
    verdict: Literal["pass", "warning", "inconclusive"]


class Calibration(BaseModel):
    positive: dict[str, float]
    negative: dict[str, float]
    thresholds: dict[str, float]
    max_first_ms: float
    min_tokens_per_second: float
    min_success: float


def _similarity(left: Counter[str], right: Counter[str]) -> float:
    divergence = 0.0
    for key in left.keys() | right.keys():
        a, b = left[key] / left.total(), right[key] / right.total()
        mean = (a + b) / 2
        divergence += sum(p * math.log2(p / mean) / 2 for p in (a, b) if p)
    return 100 * (1 - divergence)


def _bank(
    bank: Bank,
    items: list[Question],
    valid: dict[str, Sample],
    baseline: dict[str, Sample],
    threshold: float | None,
) -> BankScore:
    taken = [q for q in items if q.key in valid]
    counts = Counter(str(valid[q.key].feature) for q in taken)
    levels: dict[str, float] = {}
    score = None
    if taken:
        if bank == "S":
            reference = Counter(str(baseline[q.key].feature) for q in items)
            score = _similarity(counts, reference)
        elif bank == "F":
            score = (
                100
                * sum(valid[q.key].feature == baseline[q.key].feature for q in taken)
                / len(taken)
            )
        elif bank == "R":
            mode = Counter(str(baseline[q.key].feature) for q in items).most_common(1)[0][0]
            score = 100 * counts[mode] / len(taken)
        else:
            for level in ("easy", "medium", "hard"):
                subset = [q for q in taken if q.difficulty == level]
                if subset:
                    levels[level] = round(
                        100 * sum(valid[q.key].feature == q.expected for q in subset) / len(subset),
                        2,
                    )
            score = 100 * sum(valid[q.key].feature == q.expected for q in taken) / len(taken)
    return BankScore(
        bank=bank,
        valid=len(taken),
        expected=len(items),
        score=None if score is None else round(score, 2),
        threshold=threshold,
        levels=levels,
        distribution=dict(counts) if bank in ("F", "S", "R") else {},
    )


def score(
    trace: ProbeTrace,
    reference: ProbeTrace,
    scope: Scope,
    calibration: Calibration | None = None,
    custom: list[Question] | None = None,
) -> Measurement:
    items = custom or questions(trace.dataset.split("/")[1], scope)
    expected = {q.key: q for q in items}
    baseline = {s.key: s for s in reference.samples}
    if not expected.keys() <= baseline.keys():
        raise ValueError("基准样本不完整")
    valid: dict[str, Sample] = {}
    unknown: set[str] = set()
    for sample in trace.samples:
        if sample.key not in expected:
            raise ValueError("题号不属于本轮抽检")
        if sample.http == 429:
            unknown.add("额度耗尽或限流")
        elif sample.http != 200:
            unknown.add("上游响应异常")
        elif not sample.upstream:
            unknown.add("上游版本未知")
        elif sample.upstream != trace.version:
            unknown.add("回报型号不一致")
        elif sample.first_ms is None or not sample.tokens or sample.feature is None:
            unknown.add("计量或答案缺失")
        elif (
            (sample.key[0] == "F" and sample.feature not in ("list", "text", "json", "other"))
            or (sample.key[0] == "S" and sample.feature not in ("A", "B", "C", "other"))
            or (sample.key[0] in "CRE" and not isinstance(sample.feature, int))
        ):
            raise ValueError("答案特征与题库不符")
        else:
            valid[sample.key] = sample
    if len(valid) != len(items):
        unknown.add("有效样本不足")
    banks = [
        _bank(bank, subset, valid, baseline, calibration.thresholds[bank] if calibration else None)
        for bank in SIZES
        if (subset := [q for q in items if q.bank == bank])
    ]
    success = round(100 * sum(s.http == 200 for s in trace.samples) / len(trace.samples), 2)
    first = median(s.first_ms for s in valid.values() if s.first_ms is not None) if valid else None
    rate = (
        round(
            sum(s.tokens for s in valid.values())
            * 1000
            / sum(s.elapsed_ms for s in valid.values()),
            2,
        )
        if valid
        else None
    )
    warnings = []
    if calibration:
        for metric in banks:
            if metric.score is not None and metric.score < calibration.thresholds[metric.bank]:
                warnings.append(f"{metric.bank} 库低于校准线")
            if (
                metric.bank == "C"
                and metric.levels.get("hard", 100) < calibration.thresholds["hard"]
            ):
                warnings.append("难题回归")
        if first is not None and first > calibration.max_first_ms:
            warnings.append("首字延迟偏高")
        if rate is not None and rate < calibration.min_tokens_per_second:
            warnings.append("吞吐偏低")
        if success < calibration.min_success:
            warnings.append("可用性偏低")
    return Measurement(
        banks=banks,
        success_percent=success,
        median_first_ms=first,
        tokens_per_second=rate,
        attempted=len(trace.samples),
        cost_micros=sum(s.cost_micros for s in trace.samples),
        reported=sorted({s.upstream for s in trace.samples if s.upstream}),
        reasons=sorted(unknown) + warnings,
        verdict="inconclusive" if unknown else "warning" if warnings else "pass",
    )


def calibrate(
    base: ProbeTrace,
    positive: ProbeTrace,
    negative: ProbeTrace,
    *,
    custom: list[Question] | None = None,
) -> tuple[Measurement, Calibration]:
    results = [score(t, base, "full", custom=custom) for t in (base, positive, negative)]
    if any(r.verdict != "pass" for r in results):
        raise ValueError("校准需要三组版本明确、计量完整的全量样本")
    reference, good, bad = results

    def metrics(result: Measurement) -> dict[str, float]:
        scores: dict[str, float] = {b.bank: b.score for b in result.banks if b.score is not None}
        return {**scores, "hard": next(b for b in result.banks if b.bank == "C").levels["hard"]}

    repeated = next(b for b in reference.banks if b.bank == "R")
    if repeated.score is None or repeated.score <= 50:
        raise ValueError("一致性基准没有多数答案，不能校准")
    pos, neg = metrics(good), metrics(bad)
    if any(value <= neg[key] for key, value in pos.items()):
        raise ValueError("正负样本无法区分所有题库或难题子集，不能校准")
    assert good.median_first_ms is not None and good.tokens_per_second is not None
    return reference, Calibration(
        positive=pos,
        negative=neg,
        thresholds={k: round((v + neg[k]) / 2, 3) for k, v in pos.items()},
        max_first_ms=good.median_first_ms * 1.5,
        min_tokens_per_second=round(good.tokens_per_second * 0.7, 2),
        min_success=95,
    )
