"""渠道与合规等级的硬规则（方案 5.16、ADR-0018、cleanroom/channels.md）。

三处共用同一组常量与判断：门户建渠道与签发令牌、价目表校验、LiteLLM 插件的 pre-call 钩子。
内部实验渠道服务的模型名一律以 EXPERIMENT_PREFIX 开头，其余等级一律不以它开头，
所以「这个模型是不是实验模型」只看名字就能判断，不需要查任何配置。
"""

import re
from enum import StrEnum

from gw_domain.pricing import PriceRule

EXPERIMENT_PREFIX = "exp/"
# LiteLLM access group：投影器按合规等级写死，不可配置
PUBLIC_GROUP = "gw-public"
EXPERIMENT_GROUP = "internal-experiment"

CHANNEL_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
# 模型名：可见 ASCII，不含空白；允许 / . : - _（如 exp/claude-sonnet-4.5、qwen3-coder:plus）
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")

TOKENS_PER_MILLION = 1_000_000
MICRO_PER_UNIT = 1_000_000


class ComplianceLevel(StrEnum):
    OFFICIAL = "official"
    DOMESTIC_SUBSCRIPTION = "domestic_subscription"
    INTERNAL_EXPERIMENT = "internal_experiment"


class ModelKind(StrEnum):
    LARGE_CHAT = "large_chat"
    SMALL_CHAT = "small_chat"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    IMAGE = "image_generation"
    AUDIO = "transcription"

    @property
    def mode(self) -> str:
        if self is self.AUDIO:
            return "audio_transcription"
        return "chat" if self in (self.LARGE_CHAT, self.SMALL_CHAT) else self.value


class Provider(StrEnum):
    """上游类型；值即 LiteLLM 的 provider 前缀（openai_compatible 除外）。"""

    COHERE = "cohere"
    HOSTED_VLLM = "hosted_vllm"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    VERTEX_AI = "vertex_ai"
    BEDROCK = "bedrock"
    DEEPSEEK = "deepseek"
    DASHSCOPE = "dashscope"
    VOLCENGINE = "volcengine"
    ZAI = "zai"
    MOONSHOT = "moonshot"
    OPENAI_COMPATIBLE = "openai_compatible"


class ChannelRuleError(ValueError):
    """渠道或令牌白名单违反硬规则。"""


def is_experiment_model(model: str) -> bool:
    return model.startswith(EXPERIMENT_PREFIX)


def access_group(level: ComplianceLevel) -> str:
    return EXPERIMENT_GROUP if level is ComplianceLevel.INTERNAL_EXPERIMENT else PUBLIC_GROUP


def team_groups(*, experiment: bool) -> list[str]:
    """门户 team 的模型白名单：只列 access group，不列具体模型，新渠道上线无需重投影 team。"""
    return [PUBLIC_GROUP, EXPERIMENT_GROUP] if experiment else [PUBLIC_GROUP]


def check_channel(name: str, model: str, level: ComplianceLevel) -> None:
    if not CHANNEL_NAME.fullmatch(name):
        raise ChannelRuleError("channel name must match [a-z0-9][a-z0-9-]{1,62}")
    if not MODEL_NAME.fullmatch(model):
        raise ChannelRuleError(f"invalid model name {model!r}")
    experiment = level is ComplianceLevel.INTERNAL_EXPERIMENT
    if experiment != is_experiment_model(model):
        raise ChannelRuleError(
            f"internal experiment channels must serve {EXPERIMENT_PREFIX}* models and"
            f" other channels must not (got {level.value} / {model})"
        )


def litellm_model(provider: Provider, upstream_model: str) -> str:
    prefix = "openai" if provider is Provider.OPENAI_COMPATIBLE else provider.value
    return f"{prefix}/{upstream_model}"


def check_token_models(models: list[str], *, customer: bool, experiment_access: bool) -> None:
    """令牌白名单：客户组织永不含实验模型；部门须已开通实验权限。"""
    bad = [m for m in models if is_experiment_model(m)]
    if not bad:
        return
    if customer:
        raise ChannelRuleError(f"customer tokens cannot include experiment models {bad}")
    if not experiment_access:
        raise ChannelRuleError(f"department has no experiment access for {bad}")


def _per_token(micros_per_million: int) -> float:
    """微元 / 百万 token → 元 / token（LiteLLM 成本字段的单位）。只在网关边界转 float。"""
    return micros_per_million / (MICRO_PER_UNIT * TOKENS_PER_MILLION)


def litellm_cost_fields(rule: PriceRule) -> dict[str, float]:
    """人民币成本价规则 → LiteLLM model_info 成本字段。分档价与按次费用不进 LiteLLM：
    客户按版本重算。部门硬预算和成本报表使用该估算，正式分摊前须与合同账单核对。"""
    base = rule.base
    fields = {
        "input_cost_per_token": _per_token(base.input),
        "output_cost_per_token": _per_token(base.output),
    }
    if base.cache_read is not None:
        fields["cache_read_input_token_cost"] = _per_token(base.cache_read)
    if base.cache_write is not None:
        fields["cache_creation_input_token_cost"] = _per_token(base.cache_write)
    if base.reasoning is not None:
        fields["output_cost_per_reasoning_token"] = _per_token(base.reasoning)
    return fields


def check_protocol(
    kind: ModelKind,
    provider: Provider,
    base_url: str | None,
    dimensions: int | None,
    max_documents: int | None,
) -> None:
    if provider in (Provider.OPENAI_COMPATIBLE, Provider.HOSTED_VLLM) and not base_url:
        raise ChannelRuleError("自定义上游必须填写 Base URL")
    if kind in (ModelKind.AUDIO, ModelKind.IMAGE) and provider not in (
        Provider.OPENAI,
        Provider.OPENAI_COMPATIBLE,
    ):
        raise ChannelRuleError("图片生成和转写仅支持 OpenAI 及其兼容渠道")
    if kind is ModelKind.RERANK and provider not in (
        Provider.COHERE,
        Provider.HOSTED_VLLM,
        Provider.DASHSCOPE,
        Provider.VERTEX_AI,
    ):
        raise ChannelRuleError("重排仅支持 Cohere、vLLM、DashScope 和 Vertex AI")
    if kind is ModelKind.EMBEDDING and provider not in (
        Provider.OPENAI,
        Provider.OPENAI_COMPATIBLE,
        Provider.GEMINI,
        Provider.VERTEX_AI,
        Provider.BEDROCK,
        Provider.DASHSCOPE,
        Provider.COHERE,
    ):
        raise ChannelRuleError("该供应商不支持向量接口，可改用 OpenAI 兼容协议")
    if kind.mode == "chat" and provider in (Provider.COHERE, Provider.HOSTED_VLLM):
        raise ChannelRuleError("该渠道的供应商仅开放检索模型")
    if dimensions is not None and (
        kind is not ModelKind.EMBEDDING
        or provider not in (Provider.OPENAI, Provider.OPENAI_COMPATIBLE)
    ):
        raise ChannelRuleError("自定义维度仅适用于支持 dimensions 的 OpenAI 及兼容向量模型")
    if max_documents is not None and kind is not ModelKind.RERANK:
        raise ChannelRuleError("文档数上限仅适用于重排模型")
