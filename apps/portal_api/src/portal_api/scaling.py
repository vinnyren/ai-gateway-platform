"""只读取外部控制器投递的单个 HPA 快照。没有快照不推断运行状态。"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class Sample(BaseModel):
    at: datetime
    cpu: int = Field(ge=0)
    phase: str
    desired: int = Field(ge=0)
    current: int = Field(ge=0)
    ready: int = Field(ge=0)


class ControllerEvent(BaseModel):
    at: datetime
    reason: str = Field(max_length=100)
    message: str = Field(max_length=300)


class Drill(BaseModel):
    workload: str
    started_at: datetime
    completed_at: datetime
    before: dict[str, str]
    removed: str
    after: dict[str, str]
    restore_ms: int = Field(gt=0)
    requests: tuple[int, int, int]
    responders: tuple[list[str], list[str], list[str]]
    samples: list[Sample] = Field(min_length=1, max_length=250)
    events: list[ControllerEvent] = Field(max_length=100)

    def checked(self, name: str, now: datetime) -> "Drill":
        start, during, end = map(set, self.responders)
        if (
            name != self.workload
            or not self.started_at < self.completed_at <= now + timedelta(seconds=30)
            or len(set(self.before.values())) < 2
            or len(set(self.after.values())) < 2
            or self.removed not in self.before
            or self.removed in self.after
            or min(self.requests) < 1
            or start != set(self.before)
            or end != set(self.after)
            or not during
            or not during <= start - {self.removed}
            or not all(self.started_at <= row.at <= self.completed_at for row in self.samples)
        ):
            raise ValueError("inconsistent local drill evidence")
        return self


class ScalingView(BaseModel):
    drill: Drill | None = None
    status: str
    observed_at: datetime | None = None
    name: str | None = None
    minimum: int | None = None
    maximum: int | None = None
    current: int | None = None
    desired: int | None = None
    target_cpu: int | None = None
    current_cpu: int | None = None
    last_scale: datetime | None = None
    conditions: list[str] = Field(default_factory=list)


def cpu(metrics: list[dict[str, Any]], key: str) -> int | None:
    for metric in metrics:
        if metric.get("resource", {}).get("name") == "cpu":
            value = metric["resource"][key].get("averageUtilization")
            return int(value) if value is not None else None
    return None


def summarize(data: dict[str, Any], stamp: datetime, now: datetime) -> ScalingView:
    if data["kind"] != "HorizontalPodAutoscaler" or data["apiVersion"] != "autoscaling/v2":
        raise ValueError("unsupported scaling snapshot")
    spec, status = data["spec"], data["status"]
    current, desired = int(status["currentReplicas"]), int(status["desiredReplicas"])
    conditions = {x["type"]: x["status"] for x in status.get("conditions", [])}
    if now - stamp > timedelta(minutes=5) or stamp > now + timedelta(seconds=30):
        state = "快照已过期或时钟异常"
    elif conditions.get("ScalingActive") != "True" or conditions.get("AbleToScale") != "True":
        state = "控制器异常或证据不足"
    elif conditions.get("ScalingLimited") == "True":
        state = "已触及伸缩边界"
    else:
        state = "扩容中" if desired > current else "缩容中" if desired < current else "副本数稳定"
    return ScalingView(
        status=state,
        drill=Drill.model_validate(data["drill"]).checked(data["metadata"]["name"], now)
        if "drill" in data
        else None,
        observed_at=stamp,
        name=data["metadata"]["name"],
        minimum=spec.get("minReplicas", 1),
        maximum=spec["maxReplicas"],
        current=current,
        desired=desired,
        target_cpu=cpu(spec["metrics"], "target"),
        current_cpu=cpu(status.get("currentMetrics", []), "current"),
        last_scale=status.get("lastScaleTime"),
        conditions=[
            label + " · " + {"True": "是", "False": "否"}.get(conditions.get(code, ""), "未知")
            for code, label in (
                ("AbleToScale", "可伸缩"),
                ("ScalingActive", "指标就绪"),
                ("ScalingLimited", "已限幅"),
            )
        ],
    )


def read(path: str) -> ScalingView:
    if not path:
        return ScalingView(status="未接入伸缩快照")
    try:
        with Path(path).open("rb") as src:
            data = json.loads(src.read(1048577))
        return summarize(data, datetime.fromisoformat(data["observed_at"]), datetime.now(UTC))
    except (TypeError, KeyError, ValueError, OSError, AttributeError, OverflowError):
        return ScalingView(status="快照缺失或格式不支持")
