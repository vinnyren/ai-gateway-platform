"""只替换 HTTP 边界。目录和提额队列按每台 FakeLiteLLM 隔离。"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

ROOT = "/management/v1/customer_"


def groups() -> dict[str, Any]:
    return dict(
        default_budgets=[], default_budget_template_id=None, budget_groups_revision="0" * 64
    )


class DownstreamFake:
    def __init__(self) -> None:
        self.orgs: dict[str, dict[str, Any]] = {}
        self.teams: dict[str, dict[str, Any]] = {}
        self.members: dict[str, dict[str, Any]] = {}
        self.legacy: dict[str, dict[str, Any]] = {}
        self.increases: dict[str, dict[str, Any]] = {}
        self.groups = groups()

    def dispatch(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        path = request.url.path
        method = request.method

        def ok(data: Any) -> httpx.Response:
            return httpx.Response(200, json=data)

        def page(rows: list[dict[str, Any]]) -> httpx.Response:
            size = int(request.url.params.get("page_size", "50"))
            start = (int(request.url.params.get("page", "1")) - 1) * size
            return ok(
                {
                    "data": rows[start : start + size],
                    "meta": {
                        "total_pages": (len(rows) + size - 1) // size,
                        "total_count": len(rows),
                    },
                }
            )

        if path.endswith("/daily/activity"):
            return ok(
                {
                    "results": [
                        {
                            "date": request.url.params["end_date"],
                            "metrics": dict(
                                api_requests=27,
                                successful_requests=26,
                                failed_requests=1,
                                prompt_tokens=600,
                                completion_tokens=200,
                                total_tokens=800,
                                spend=1.23,
                            ),
                            "breakdown": {"api_keys": {"sk-do-not-release": {}}},
                        }
                    ]
                }
            )
        if path.startswith("/customer/"):
            if path == "/customer/list":
                search = request.url.params.get("search", "")
                start = (int(request.url.params["page"]) - 1) * 50
                return ok(
                    [
                        row
                        for key, row in self.legacy.items()
                        if search in key or search in (row["alias"] or "")
                    ][start : start + 50]
                )
            if path == "/customer/delete":
                self.legacy.pop(body["user_ids"][0])
                return ok({})
            item = self.legacy.setdefault(body["user_id"], {"spend": 0, "blocked": False})
            item.update(body)
            if "max_budget" in body:
                item["litellm_budget_table"] = {"max_budget": body["max_budget"]}
            return ok(item)
        name, _, tail = path.removeprefix(ROOT).partition("/")
        if name == "portal":
            return ok(
                dict(
                    limits_apply=True,
                    organization_limit=5,
                    teams_per_organization_limit=5,
                    members_per_team_limit=5,
                    organization_count=len(self.orgs),
                    any_limit_reached=len(self.orgs) >= 5,
                )
            )
        if name == "organization_budget_groups" or tail.endswith("/default_budgets"):
            current = self.orgs[tail.split("/")[0]] if tail else self.groups
            if method == "PATCH":
                if body["expected_revision"] != current["budget_groups_revision"]:
                    return httpx.Response(409, json={})
                templates = [{"budget_id": str(uuid4()), **row} for row in body["default_budgets"]]
                current.update(
                    default_budgets=templates,
                    budget_groups_revision=uuid4().hex * 2,
                    default_budget_template_id=next(
                        (
                            row["budget_id"]
                            for row in templates
                            if row["name"] == body["default_budget_template"]
                        ),
                        None,
                    ),
                )
            return ok(current)
        if name == "budget_increase_requests":
            if method == "GET":
                return page(list(self.increases.values())[::-1])
            if method == "POST":
                ident = str(uuid4())
                self.increases[ident] = dict(
                    **body,
                    request_id=ident,
                    status="pending_review",
                    review_notes=None,
                    submitted_at=datetime.now(UTC).isoformat(),
                )
                return ok(self.increases[ident])
            ident, action = tail.split("/")
            self.increases[ident].update(
                status="approved" if action == "approve" else "rejected", **body
            )
            return ok(self.increases[ident])
        rows, key = {
            "organizations": (self.orgs, "customer_org_id"),
            "teams": (self.teams, "customer_team_id"),
            "members": (self.members, "customer_member_id"),
        }[name]
        if method == "GET":
            return page(list(rows.values())) if not tail else ok(rows[tail])
        if method == "DELETE":
            if any(
                row.get("parent_org_id") == tail or tail in row.get("parent_team_ids", [])
                for row in [*self.teams.values(), *self.members.values()]
            ):
                return httpx.Response(409, json={"error": "sk-do-not-release"})
            del rows[tail]
            return httpx.Response(204)
        if method == "POST":
            tail = body[key]
            if tail in rows:
                return httpx.Response(409, json={})
            rows[tail] = groups() if name == "organizations" else {}
        rows[tail].update(body)
        if "budget_id" in body:
            group = (
                self.groups if name == "organizations" else self.orgs[rows[tail]["parent_org_id"]]
            )
            rows[tail]["budget"] = next(
                (r for r in group["default_budgets"] if r["budget_id"] == body["budget_id"]), None
            )
        elif "budget" in body:
            rows[tail]["budget_id"] = None
        return ok(rows[tail])
