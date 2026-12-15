"""ClickHouse HTTP 接口的最小客户端（只用 HTTP 接口，不引入驱动依赖）。

portal_worker 写入用量明细与日汇总，portal_api 查询报表，共用此客户端。
查询参数一律走 ClickHouse 的服务端参数（``{name:Type}`` 占位、``param_name`` 传值），不拼接 SQL。
"""

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import httpx


class ClickHouseError(Exception):
    pass


class ClickHouse:
    def __init__(self, client: httpx.AsyncClient, database: str) -> None:
        self._client = client
        self.database = database

    @classmethod
    def create(
        cls, url: str, database: str, user: str = "default", password: str = "", timeout: float = 30
    ) -> "ClickHouse":
        return cls(
            httpx.AsyncClient(
                base_url=url,
                headers={"X-ClickHouse-User": user, "X-ClickHouse-Key": password},
                timeout=timeout,
            ),
            database,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(
        self,
        sql: str,
        body: bytes | None = None,
        *,
        use_db: bool = True,
        params: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> str:
        query_params: dict[str, str] = {"query": sql} if body is not None else {}
        query_params.update({f"param_{k}": str(v) for k, v in (params or {}).items()})
        query_params.update({k: str(v) for k, v in (settings or {}).items()})
        # 64 位整数按 JSON 数字输出（默认值随版本变过），金额是 Int64，必须稳定
        query_params["output_format_json_quote_64bit_integers"] = "0"
        if use_db:
            query_params["database"] = self.database
        response = await self._client.post(
            "/", params=query_params, content=body if body is not None else sql.encode()
        )
        if response.status_code != 200:
            raise ClickHouseError(response.text.strip()[:500])
        return response.text

    async def command(
        self,
        sql: str,
        *,
        use_db: bool = True,
        params: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> None:
        """执行语句；settings 为本次查询的 ClickHouse 设置（经 URL 参数传递）。"""
        await self._post(sql, use_db=use_db, params=params, settings=settings)

    async def query(
        self, sql: str, params: Mapping[str, Any] | None = None, *, use_db: bool = True
    ) -> list[dict[str, Any]]:
        text = await self._post(
            sql.rstrip().rstrip(";") + " FORMAT JSONEachRow", params=params, use_db=use_db
        )
        return [json.loads(line) for line in text.splitlines() if line]

    async def export(
        self,
        sql: str,
        sink: Callable[[bytes], None],
        params: Mapping[str, Any] | None = None,
        *,
        fmt: str = "JSONEachRow",
    ) -> None:
        """流式导出查询结果（归档用）：结果按块交给 sink，不整体放进内存。

        wait_end_of_query 让服务端算完再回响应，查询中途出错时得到非 200 状态，而不是半截结果。
        """
        query_params = {f"param_{k}": str(v) for k, v in (params or {}).items()}
        query_params.update(
            {
                "database": self.database,
                "wait_end_of_query": "1",
                "output_format_json_quote_64bit_integers": "0",
            }
        )
        statement = sql.rstrip().rstrip(";") + f" FORMAT {fmt}"
        async with self._client.stream(
            "POST", "/", params=query_params, content=statement.encode()
        ) as response:
            if response.status_code != 200:
                raise ClickHouseError((await response.aread()).decode().strip()[:500])
            async for chunk in response.aiter_bytes():
                sink(chunk)

    async def insert(self, table: str, rows: Iterable[Mapping[str, Any]]) -> int:
        payload = "\n".join(json.dumps(row, ensure_ascii=False, default=str) for row in rows)
        if not payload:
            return 0
        # 同步插入：返回即已落盘，之后才能在 Valkey 中确认消息
        await self._post(
            f"INSERT INTO {table} SETTINGS async_insert=0 FORMAT JSONEachRow", payload.encode()
        )
        return payload.count("\n") + 1
