"""入口请求与上游部署尝试的终态。仅供观测，独立于结算事件。"""

from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from gw_contracts.events import PrincipalKind

TRACE_STREAM = "request_traces"


class RequestTrace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["request", "attempt"]
    request_id: str = Field(min_length=1)
    attempt_id: str = ""
    sequence: int = Field(ge=0, le=2**32 - 1)
    call_id: str
    hold_id: str = ""
    principal_kind: PrincipalKind
    principal_id: str = Field(min_length=1)
    token_id: str = Field(min_length=1)
    project_id: str = ""
    employee_id: str = ""
    model: str
    channel_id: str = ""
    target_model: str = ""
    upstream_version: str = ""
    stream: bool
    stage: str = Field(pattern=r"^[a-z_]{1,48}$")
    succeeded: bool
    error_code: str = Field(default="", pattern=r"^[a-zA-Z0-9_]{0,64}$")
    occurred_at: AwareDatetime
    duration_ms: int | None = Field(default=None, ge=0, le=2**32 - 1)
    first_byte_ms: int | None = Field(default=None, ge=0, le=2**32 - 1)

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.kind == "attempt":
            if not self.attempt_id or self.sequence == 0:
                raise ValueError("attempt requires an id and positive sequence")
        elif self.attempt_id:
            raise ValueError("request cannot carry an attempt id")
        if self.succeeded == bool(self.error_code):
            raise ValueError("only failures must carry an error code")
        return self
