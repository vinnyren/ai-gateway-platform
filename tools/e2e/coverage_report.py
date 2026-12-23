"""从本机 Playwright trace 汇总 OpenAPI 操作与 2xx 响应。不输出原始 URL、认证头或请求正文。"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

SRC = Path(__file__).resolve().parents[2] / "apps/portal_web/src"
SPECIAL = {
    "/api/v1/routing/internal": "views/ops/personal/api.ts",
    "/api/v1/customer-management/{org_id}/teams/{team_id}/observations.csv": (
        "views/ops/CustomerManagementPage.vue"
    ),
    "/api/v1/customer-orgs/{org_id}/billing-digest": "views/customer/BillingDigest.vue",
    "/api/v1/customer-orgs/{org_id}/statements/current/export": "views/customer/BillingDigest.vue",
    "/api/v1/customer-orgs/{org_id}/billing-digest/exports/{job_id}": (
        "views/customer/BillingDigest.vue"
    ),
    "/api/v1/customer-orgs/{org_id}/point-wallet/refill": "views/customer/PointRefill.vue",
    "/api/v1/daily-closing.csv": "views/ops/DailyClosing.vue",
    "/api/v1/gateway/management/openapi": "views/ops/ManagementApi.vue",
    "/api/v1/gateway/management/schema": "views/ops/ManagementApi.vue",
    "/api/v1/governance/retention/evidence.csv": "views/control/RetentionMatrix.vue",
    "/api/v1/status/feed.xml": "views/ServiceStatus.vue",
    "/api/v1/lens/v1/traces": "views/ops/LensPage.vue",
    "/api/v1/lens/internal-view/skills/{fingerprint}": "views/ops/LensInsightsPage.vue",
    "/api/v1/governance/retention/evidence.json": "views/control/GovernancePage.vue",
    "/api/v1/insights/traffic.csv": "views/ops/TrafficPanel.vue",
    "/api/v1/customer-management/{org_id}/usage.csv": "views/ops/CustomerUsageReport.vue",
    "/api/v1/insights.csv": "views/ops/InsightsPage.vue",
    "/api/v1/governance/months/{month}/allocation.csv": "views/control/GovernancePage.vue",
    "/api/v1/redeem-batches/{batch_id}/export": "views/ops/RedeemPage.vue",
    "/api/v1/payment-orders/{order_id}/voucher": "views/ops/PaymentsPage.vue",
    "/api/v1/reports/department-costs.csv": "views/control/CostReportPage.vue",
    "/api/v1/statements/{statement_id}/export": "views/ops/StatementsPage.vue",
    "/api/v1/web-config": "auth.ts",
}
Operation = tuple[str, str]


def sources() -> dict[Operation, list[str]]:
    schema = json.loads((SRC / "api/openapi.json").read_text())
    files = {
        p.relative_to(SRC).as_posix(): p.read_text()
        for p in SRC.rglob("*")
        if p.suffix in (".vue", ".ts") and not p.name.endswith((".d.ts", ".test.ts"))
    }
    operations = {}
    for path, methods in schema["paths"].items():
        for method in methods:
            verb = method.upper()
            if verb not in {"GET", "PUT", "DELETE", "POST", "PATCH"}:
                continue
            refs = []
            direct = re.compile(r"api\." + verb + r"""\(\s*['"]""" + re.escape(path) + r"""['"]""")
            for name, code in files.items():
                custom = SPECIAL.get(path) == name and (
                    path.split("{")[0] in code
                    or (
                        path == "/api/v1/routing/internal"
                        and "send('/routing/internal', 'PUT'" in code
                    )
                )
                statement = (
                    path.endswith("/{statement_id}/export")
                    and name.endswith("BillingPage.vue")
                    and "/api/v1/statements/" in code
                )
                calibration = (
                    path.endswith("/calibration")
                    and path in code
                    and "api." + verb + "(url" in code
                )
                probe = (
                    name == "views/ops/ProbeVerification.vue"
                    and "download('/api/v1/integrations/probes/' + path" in code
                    and (
                        (
                            path == "/api/v1/integrations/probes/evidence/{event_id}"
                            and "`evidence/${entry.id}`" in code
                        )
                        or (
                            path == "/api/v1/integrations/probes/{channel_id}/dataset"
                            and "`${id.value}/dataset`" in code
                        )
                    )
                )
                if direct.search(code) or custom or statement or calibration or probe:
                    refs.append(name)
            operations[(verb, path)] = refs
    return operations


def completed_clicks(data: bytes, pages: Counter[str], labels: dict[str, set[str]]) -> None:
    # 只按当前文件的 callId 关联。不同会话可能重用标识。
    pending: dict[str, str] = {}
    routes: dict[str, str] = {}
    for line in data.splitlines():
        if b'"method":"click"' in line:
            event = json.loads(line)
            if event["type"] == "before" and event["method"] == "click":
                pending[event["callId"]] = event["params"].get("selector", "")
        elif b'"phase":"action"' in line and b'"type":"frame-snapshot"' in line:
            snap = json.loads(line)["snapshot"]
            if snap["callId"] in pending and snap["isMainFrame"]:
                path = urlsplit(snap["frameUrl"]).path
                # 禁止输出动态 ID、URL 参数、身份信息和选择器正文。
                if re.fullmatch(
                    r"/(?:(?:admin|ops|control|console)(?:/[a-z-]+){0,2}|models|about/licenses)",
                    path,
                ):
                    routes[snap["callId"]] = path
        elif b'"type":"after"' in line:
            event = json.loads(line)
            call = event.get("callId", "")
            if call not in pending or "error" in event:
                continue
            page = routes.get(call, "登录或其他")
            pages[page] += 1
            selector = pending.pop(call).split(" >> ")[-1]
            match = re.fullmatch(
                r'internal:role=(?:button|tab|link)\[name="([一-鿿 A-Za-z/·]{1,24})"[si]\]',
                selector,
            )
            if match and match[1] in PUBLIC_LABELS:
                labels.setdefault(page, set()).add(match[1])


# 仅提取测试源码里写死的控件名。过滤对测试夹具、输入值的动态选择。
PUBLIC_LABELS = {
    label
    for source in (SRC.parent / "e2e").glob("*.ts")
    for label in re.findall(r"""['"]([一-鿿 A-Za-z/·]{1,24})['"]""", source.read_text())
}


def report(dirs: list[Path], *, readback: Path | None = None) -> str:
    ops = sources()
    patterns = {
        op: re.compile(re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(op[1])))
        for op in sorted(ops, key=lambda item: item[1].count("{"))
    }
    counts: dict[Operation, Counter[int]] = {key: Counter() for key in ops}
    pages: Counter[str] = Counter()
    labels: dict[str, set[str]] = {}
    traces = 0
    for root in dirs:
        result = json.loads((root / ".last-run.json").read_text())
        if result["status"] != "passed" or result["failedTests"]:
            raise ValueError("请先修复失败的用例，并用空输出目录重新运行整组测试")
        files = list(root.glob("*/trace.zip"))
        if not files:
            raise ValueError("需要 --trace on 产生的测试记录")
        for trace in files:
            traces += 1
            with ZipFile(trace) as z:
                for name in z.namelist():
                    if not re.fullmatch(r"\d+-trace\.(trace|network)", name):
                        continue
                    if name.endswith(".trace"):
                        completed_clicks(z.read(name), pages, labels)
                        continue
                    with z.open(name) as stream:
                        for line in stream:
                            event = json.loads(line)
                            if event["type"] != "resource-snapshot":
                                continue
                            meta = event["snapshot"]
                            if not meta.get("_frameref"):
                                continue
                            request = meta["request"]
                            url = urlsplit(request["url"])
                            if url.hostname not in ("localhost", "127.0.0.1"):
                                continue
                            for op, pattern in patterns.items():
                                if request["method"] == op[0] and pattern.fullmatch(url.path):
                                    counts[op][meta["response"]["status"]] += 1
                                    break

    def successes(statuses: Counter[int]) -> int:
        return sum(n for code, n in statuses.items() if 200 <= code < 300)

    n = sum(bool(successes(c)) for c in counts.values())
    extra: set[Operation] = set()
    if readback:
        logs = readback.read_text().splitlines()
        if not logs or not re.fullmatch(r"PASS \d+ receipts, \d+ trace views, .*", logs[-1]):
            raise ValueError("需要通过的实机回读日志")
        for log_line in logs:
            hit = re.fullmatch(
                r"PASS (PUT) (/api/v1/routing/internal), read-back matched original settings",
                log_line,
            )
            if hit:
                extra.add((hit[1], hit[2]))
        if not extra or not extra.issubset(ops):
            raise ValueError("缺少相关路由的写入及回读证据")
    total = sum(bool(successes(c)) or op in extra for op, c in counts.items())
    lines = [
        "# 门户 API 与浏览器测试矩阵",
        "",
        f"OpenAPI 共 {len(ops)} 个操作，{n} 个在常规跟踪中观察到 2xx。"
        f"共 {traces} 条 Playwright 跟踪记录，含 {sum(pages.values())} 次已完成的点击。",
        "",
        *(
            [
                f"计入[实机专项](shuheng-reaudit.md)后共 {total} 个操作有成功响应。"
                "专项断言 HTTP 200 并回读配置。实机流量单列。",
                "",
            ]
            if extra
            else []
        ),
        "统计仅保留方法、路径模板与响应次数。静态引用是入口线索，"
        "浏览器请求可能来自页面加载、刷新或操作后的查询。"
        "仅统计浏览器帧的网络记录，排除测试脚本单独发出的 API 请求。负状态值表示未取得 HTTP 响应。"
        "点击次数包含重复控件、登录及确认步骤，不能当作唯一按钮数量或所有组合覆盖率。"
        "拒绝分支、输入值、业务结果与角色边界以用例断言为准。",
        "",
        "| 操作 | 前端入口 | 2xx 次数 | 其他状态及次数 |",
        "| --- | --- | ---: | --- |",
    ]
    for (verb, path), files_for_op in sorted(ops.items(), key=lambda p: p[0][1]):
        statuses = counts[(verb, path)]
        refs = "、".join(f"[{Path(f).stem}](../../apps/portal_web/src/{f})" for f in files_for_op)
        other = "、".join(f"{k} × {v}" for k, v in sorted(statuses.items()) if not 200 <= k < 300)
        result = str(successes(statuses)) + (" + 实机通过" if (verb, path) in extra else "")
        lines.append(f"| `{verb} {path}` | {refs or '待核对'} | {result} | {other or '—'} |")
    lines.extend(
        [
            "",
            "## 页面点击",
            "",
            "按点击当时的主页面分组，含对话框。仅列出可与测试源码对应的固定名称，"
            "正则、动态名称、图标、选项及表格行操作可能只计次数。",
            "",
            "| 页面 | 点击次数 | 部分固定名称 |",
            "| --- | ---: | --- |",
        ]
    )
    for page, total in sorted(pages.items()):
        visible = "、".join(sorted(labels.get(page, set()))) or "—"
        lines.append(f"| {page} | {total} | {visible} |")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path, nargs="+")
    parser.add_argument("--readback", type=Path)
    args = parser.parse_args()
    print(report(args.traces, readback=args.readback))
