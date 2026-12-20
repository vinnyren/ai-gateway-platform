"""确定性、纯内存的合成状态转换。没有可扩展目标、凭据、地址、计时器或外部调用。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Action = Literal[
    "new", "verify", "run", "fault", "recover", "drift", "invalidate", "reject", "advance", "retire"
]
Fixture = Literal["sample_a", "sample_b"]


class LabInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    action: Action
    fixture: Fixture = "sample_a"
    allowance: Literal[2, 5, 10] = 5


class LabState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    generation: int = 0
    marker: str = "未创建"
    quota: int = 5
    spent: int = 0
    accepted: int = 0
    refused: int = 0
    round_no: int = 1
    status: Literal["empty", "active", "invalid", "quarantined", "retired"] = "empty"
    verified: bool = False
    paused: bool = False
    sample_a: bool = True
    sample_b: bool = True
    drift: bool = False
    affected: int = 0


class LabCheck(BaseModel):
    label: str
    ok: bool
    detail: str


class LabResult(BaseModel):
    state: LabState
    action: Action
    fixture: Fixture
    passed: bool
    message: str
    checks: list[LabCheck]


def checks(state: LabState) -> list[LabCheck]:
    """仅核验虚拟样本，不代表外部服务可用性。"""
    cases = [
        (
            "标识来源",
            state.generation > 0 and state.marker == f"INVALID-LAB-{state.generation}",
            "仅平台自造的无效标识",
        ),
        ("生命周期", state.status == "active", "失效、隔离和退役均拒绝使用"),
        ("协议样本", not state.drift, "固定样本格式 LAB-1，变更后必须重新核验"),
        ("虚拟节点甲", state.sample_a, "仅检查内存故障标志"),
        ("虚拟节点乙", state.sample_b, "任一异常均停止模拟"),
        ("本轮配额", not state.paused and state.spent < state.quota, "耗尽后推进虚拟轮次再核验"),
    ]
    return [LabCheck(label=label, ok=ok, detail=detail) for label, ok, detail in cases]


def transition(previous: LabState, change: LabInput) -> LabResult:
    s = previous.model_copy()
    op = change.action

    def done(message: str, ok: bool = True) -> LabResult:
        if not ok:
            s.refused += 1
        return LabResult(
            state=s, action=op, fixture=change.fixture, passed=ok, message=message, checks=checks(s)
        )

    if op == "new":
        if s.status not in ("empty", "retired"):
            return done("请先退役本轮样本。", False)
        n = s.generation + 1
        s = LabState(
            generation=n, marker=f"INVALID-LAB-{n}", quota=change.allowance, status="active"
        )
        return done("已创建无效标识。请先完成六项离线核验。")
    if s.status in ("empty", "retired"):
        return done("本轮尚未开始或已退役，禁止继续使用。", False)
    if op == "retire":
        s.affected = s.quota - s.spent
        s.status = "retired"
        s.verified = False
        return done(f"已退役，废止本轮余量 {s.affected} 次。生产调用和账务均未变化。")
    if s.status in ("invalid", "quarantined"):
        return done("已隔离失效或异常样本。只能退役，不能重启。", False)
    if op in ("fault", "recover"):
        healthy = op == "recover"
        if change.fixture == "sample_a":
            s.sample_a = healthy
        else:
            s.sample_b = healthy
        s.verified = False
        return done(
            "已恢复虚拟节点，须重新核验。"
            if healthy
            else "已模拟故障。禁止执行，不自动改用其他节点。"
        )
    if op == "drift":
        s.drift = True
        s.verified = False
        return done("已模拟样本版本不一致。重新核验时将拒绝。")
    if op == "invalidate":
        s.status = "invalid"
        s.verified = False
        return done("模拟标识失效。所有后续使用都将被拒绝。")
    if op == "reject":
        s.status = "quarantined"
        s.verified = False
        return done("收到合成拒绝事件，已隔离。请确认影响后退役。", False)
    if op == "advance":
        if not s.paused:
            return done("配额未耗尽，无须推进虚拟轮次。", False)
        s.round_no += 1
        s.spent = 0
        s.paused = False
        s.verified = False
        return done("已推进一轮并恢复模拟配额。请重新核验。")
    if op == "verify":
        s.verified = all(c.ok for c in checks(s))
        if s.drift:
            s.status = "quarantined"
        return done(
            "六项检查全部通过。" if s.verified else "核验未通过，查看下方未通过项。", s.verified
        )
    if not s.verified or not all(c.ok for c in checks(s)):
        return done("当前样本不可用，已拒绝执行且未扣减配额。", False)
    s.spent += 1
    s.accepted += 1
    if s.spent >= s.quota:
        s.verified = False
        s.paused = True
        return done("本轮配额已耗尽。样本进入冷却，需推进虚拟轮次。")
    return done("已处理一条固定合成样本，扣减 1 次模拟配额。")
