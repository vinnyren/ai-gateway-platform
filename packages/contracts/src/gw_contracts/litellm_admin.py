"""LiteLLM Admin API 客户端（只用 MIT 核心端点，ADR-0002）。

门户是主数据的唯一来源，LiteLLM 里的 team / key 都是投影：
- 部门 → team，team_id 由门户确定性生成，重复投影是幂等的
- 令牌 → key，key_alias = 门户令牌 id；门户只保存 key 的哈希（token_id）
- 渠道 → 部署（/model/new），model_info.id = 渠道名，重复投影是幂等的
"""

import hashlib
from dataclasses import dataclass
from typing import Any

import httpx


class LiteLLMAdminError(Exception):
    """LiteLLM Admin API 调用失败。status=0 表示没有收到响应（连接失败、超时），
    此时请求是否已在 LiteLLM 生效未知，调用方必须按「可能已生效」处理。"""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"LiteLLM admin API {status}: {body[:300]}")
        self.status = status
        self.body = body


@dataclass(frozen=True, slots=True)
class TeamBudget:
    """LiteLLM 原生预算。max_budget 的单位与 model_info 中注册的成本价一致（元）。"""

    max_budget: float
    budget_duration: str  # 如 1d、1w、1mo


@dataclass(frozen=True, slots=True)
class IssuedKey:
    plaintext: str  # 只在签发时返回一次给调用方，门户不落库
    key_hash: str


def hash_key(plaintext: str) -> str:
    """与 LiteLLM 的 hash_token 一致：sk- 开头的明文取 SHA-256 十六进制。"""
    return hashlib.sha256(plaintext.encode()).hexdigest()


# /model/update 是合并语义（1.113 实测）：省略或传 null 都清不掉已有字段。
# 现状里有、期望里没有这些字段时，只能删掉部署再新建
_CLEARABLE_PARAMS = frozenset(
    {
        "api_base",
        "rpm",
        "tpm",
        "timeout",
        "max_retries",
        "input_cost_per_token",
        "output_cost_per_token",
        "cache_read_input_token_cost",
        "cache_creation_input_token_cost",
        "output_cost_per_reasoning_token",
    }
)


@dataclass(frozen=True, slots=True)
class Deployment:
    """一个 LiteLLM 部署的期望状态。litellm_params 可含 api_key（只写不读）。"""

    model_id: str
    model_name: str
    litellm_params: dict[str, Any]
    model_info: dict[str, Any]

    def payload(self) -> dict[str, Any]:
        return {
            "model_name": self.model_name,
            "litellm_params": self.litellm_params,
            "model_info": {**self.model_info, "id": self.model_id},
        }


class LiteLLMAdmin:
    def __init__(self, client: httpx.AsyncClient) -> None:
        """client 需已设置 base_url 与 Authorization: Bearer <master key>。"""
        self._client = client

    @classmethod
    def create(cls, base_url: str, master_key: str, timeout: float = 10.0) -> "LiteLLMAdmin":
        return cls(
            httpx.AsyncClient(
                base_url=base_url,
                headers={"Authorization": f"Bearer {master_key}"},
                timeout=timeout,
            )
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise LiteLLMAdminError(0, f"{type(exc).__name__}: {exc}") from exc
        if response.status_code >= 400:
            raise LiteLLMAdminError(response.status_code, response.text)
        if response.status_code == 204 or (method == "DELETE" and not response.content.strip()):
            return None
        return response.json()

    async def liveliness(self) -> None:
        """仅检查代理进程，不发起模型调用。"""
        await self._call("GET", "/health/liveliness")

    # ---- team ----

    async def team_info(self, team_id: str) -> dict[str, Any]:
        data = await self._call("GET", "/team/info", params={"team_id": team_id})
        info: dict[str, Any] = data.get("team_info", data)
        return info

    async def team_exists(self, team_id: str) -> bool:
        try:
            await self._call("GET", "/team/info", params={"team_id": team_id})
        except LiteLLMAdminError as exc:
            # 不同版本对不存在的 team 返回 400 或 404
            if exc.status in (400, 404):
                return False
            raise
        return True

    async def ensure_team(
        self,
        team_id: str,
        alias: str,
        *,
        models: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        budget: TeamBudget | None = None,
    ) -> None:
        """以门户状态全量覆盖 team。budget 为 None 表示不设预算（清除已有上限）。"""
        payload: dict[str, Any] = {
            "team_id": team_id,
            "team_alias": alias,
            "metadata": metadata or {},
            "max_budget": budget.max_budget if budget else None,
            "budget_duration": budget.budget_duration if budget else None,
        }
        if models is not None:
            payload["models"] = models
        if await self.team_exists(team_id):
            await self._call("POST", "/team/update", json=payload)
        else:
            await self._call("POST", "/team/new", json=payload)

    async def set_team_models(self, team_id: str, models: list[str]) -> None:
        """只改 team 的模型白名单（/team/update 是部分更新，不动预算与 metadata）。"""
        await self._call("POST", "/team/update", json={"team_id": team_id, "models": models})

    async def list_teams(self) -> list[dict[str, Any]]:
        data = await self._call("GET", "/team/list")
        teams = data if isinstance(data, list) else data.get("teams", [])
        return [t for t in teams if isinstance(t, dict)]

    async def set_team_blocked(self, team_id: str, blocked: bool) -> None:
        """封禁或解封 team：封禁后该 team 下所有 key 的调用都被拒绝。幂等。"""
        await self._call(
            "POST", "/team/block" if blocked else "/team/unblock", json={"team_id": team_id}
        )

    # ---- key ----

    async def generate_key(
        self,
        alias: str,
        team_id: str,
        *,
        models: list[str],
        metadata: dict[str, Any],
        budget: TeamBudget | None = None,
        expires_in_s: int | None = None,
        limits: dict[str, int] | None = None,
    ) -> IssuedKey:
        """budget 为 key 自身的花费上限（如日熔断），与 team 预算独立。

        expires_in_s：key 从现在起的有效秒数，LiteLLM 据此写 expires，到期后鉴权 401。
        """
        payload: dict[str, Any] = {
            **{
                k: v
                for k, v in (limits or {}).items()
                if k in {"rpm_limit", "tpm_limit", "max_parallel_requests"}
            },
            "key_alias": alias,
            "team_id": team_id,
            "models": models,
            "metadata": metadata,
        }
        if budget is not None:
            payload["max_budget"] = budget.max_budget
            payload["budget_duration"] = budget.budget_duration
        if expires_in_s is not None:
            payload["duration"] = f"{expires_in_s}s"
        endpoint = "/key/generate"
        if metadata.get("service_account_id"):
            payload["key_type"] = "llm_api"
            endpoint = "/key/service-account/generate"
        data = await self._call("POST", endpoint, json=payload)
        plaintext = str(data["key"])
        key_hash = data.get("token_id") or hash_key(plaintext)
        return IssuedKey(plaintext=plaintext, key_hash=str(key_hash))

    async def update_key_metadata(self, key_hash: str, metadata: dict[str, Any]) -> None:
        """整体替换 key 的 metadata（/key/update 不合并：调用方须传完整的一份）。

        key 传哈希即可：LiteLLM 只对 sk- 开头的值再做哈希。
        """
        await self._call("POST", "/key/update", json={"key": key_hash, "metadata": metadata})

    async def find_key_hash(self, alias: str) -> str | None:
        data = await self._call(
            "GET", "/key/list", params={"key_alias": alias, "return_full_object": "true"}
        )
        for key in data.get("keys", []):
            if isinstance(key, dict) and key.get("key_alias") == alias:
                return str(key["token"])
        return None

    async def spend_logs_for_call(self, key_hash: str, call_id: str) -> list[dict[str, Any]]:
        """该 key 下 request_id 或 litellm_call_id 等于 call_id 的 SpendLogs 记录。

        LiteLLM 1.113 起 request_id 参数同时匹配 litellm_call_id 列（PoC #6 时只匹配上游响应 id）；
        按 key 限定范围：call_id 来自客户端可指定的请求头，跨租户并不唯一。
        """
        data = await self._call(
            "GET", "/spend/logs", params={"api_key": key_hash, "request_id": call_id}
        )
        return [row for row in data or [] if isinstance(row, dict)]

    async def delete_keys(self, key_hashes: list[str]) -> None:
        if not key_hashes:
            return
        try:
            await self._call("POST", "/key/delete", json={"keys": key_hashes})
        except LiteLLMAdminError as exc:
            if exc.status != 404:  # 已不存在视为成功，保证吊销幂等
                raise

    # ---- 部署（渠道投影） ----

    async def list_deployments(self) -> list[dict[str, Any]]:
        """全部部署（含 config.yaml 里的），每项有 model_name、litellm_params、model_info。"""
        data = await self._call("GET", "/model/info")
        return [d for d in data.get("data", []) if isinstance(d, dict)]

    async def deployment(self, model_id: str) -> dict[str, Any] | None:
        try:
            data = await self._call("GET", "/model/info", params={"litellm_model_id": model_id})
        except LiteLLMAdminError as exc:
            if exc.status in (400, 404):  # 不存在时 1.113 返回 400
                return None
            raise
        rows = [d for d in data.get("data", []) if isinstance(d, dict)]
        return rows[0] if rows else None

    async def ensure_deployment(self, desired: Deployment) -> None:
        """以门户状态全量覆盖部署，幂等。只在需要清除字段时删除重建（期间该部署短暂不可用）。"""
        current = await self.deployment(desired.model_id)
        if current is not None:
            params = current.get("litellm_params") or {}
            stale = {k for k in _CLEARABLE_PARAMS if params.get(k) is not None}
            info = current.get("model_info") or {}
            clear_info = any(
                info.get(k) is not None and k not in desired.model_info
                for k in (
                    "gw_context_tokens",
                    "gw_dimensions",
                    "gw_max_documents",
                    "gw_request_cost_micros",
                )
            )
            if clear_info or stale - set(desired.litellm_params):
                await self.delete_deployment(desired.model_id)
                current = None
        if current is None:
            await self._call("POST", "/model/new", json=desired.payload())
        else:
            await self._call("POST", "/model/update", json=desired.payload())

    async def delete_deployment(self, model_id: str) -> None:
        """删除部署；不存在视为成功（幂等）。"""
        try:
            await self._call("POST", "/model/delete", json={"id": model_id})
        except LiteLLMAdminError as exc:
            if exc.status not in (400, 404) or "not found" not in exc.body:
                raise
