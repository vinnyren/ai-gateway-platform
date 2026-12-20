"""用页面说明生成逐项核对表，核实编号和原优先级，禁止用按钮数替代业务验收。"""

import json
import re
from collections import Counter
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification"
WEB = ROOT / "apps/portal_web"
BROWSER = {
    "GW": "protocol",
    "CH": "model-releases",
    "RT": "routing",
    "IAM": "identity",
    "KEY": "identity",
    "BIL": "staff-products",
    "CUS": "customer-management",
    "WAL": "staff-money",
    "SEC": "staff-system",
    "OBS": "insights",
    "OPS": "incident",
    "POR": "layout",
    "FIN": "governance",
    "VER": "probes",
    "OPE": "commerce",
    "SUB": "offline-lab",
    "PRX": "offline-lab",
    "GW-13": "batch",
    "GW-06": "routing",
    "GW-11": "routing",
    "GW-08": "channel-models",
    "GW-14": "zz-gateway",
    "GW-16": "zz-gateway",
    "IAM-01": "customer-management",
    "IAM-06": "staff-control",
    "IAM-07": "staff-control",
    "CH-02": "alert-dispatch",
    "CH-04": "supply-control",
    "CH-05": "staff-products",
    "CH-07": "supply-control",
    "CH-09": "supply-control",
    "CH-10": "supply-control",
    "CH-13": "supply-control",
    "KEY-03": "alert-dispatch",
    "KEY-07": "customer-management",
    "BIL-06": "point-gateway",
    "BIL-07": "commerce",
    "BIL-15": "point-gateway",
    "BIL-16": "customer-management",
    "WAL-02": "sandbox-payments",
    "WAL-03": "alert-dispatch",
    "WAL-04": "point-gateway",
    "WAL-06": "sandbox-payments",
    "SEC-02": "routing",
    "SEC-05": "staff-organizations",
    "SEC-07": "staff-organizations",
    "SEC-08": "governance",
    "SEC-09": "staff-organizations",
    "SEC-10": "staff-organizations",
    "OBS-04": "lens",
    "OBS-05": "governance",
    "OBS-06": "lens",
    "OBS-07": "lens",
    "OBS-08": "zzz-customer-directory",
    "OBS-10": "customer-management",
    "OPS-02": "alert-dispatch",
    "OPS-03": "alert-dispatch",
    "OPS-04": "platform",
    "OPS-05": "platform",
    "OPS-06": "model-releases",
    "OPS-07": "platform",
    "POR-05": "staff-control",
    "POR-06": "alert-dispatch",
    "POR-09": "zz-gateway",
    "FIN-02": "routing",
    "FIN-03": "staff-control",
    "FIN-06": "staff-control",
    "FIN-07": "staff-control",
    "VER-01": "supply-control",
    "VER-02": "supply-control",
    "VER-03": "supply-control",
    "VER-05": "supply-control",
    "OPE-01": "customer-management",
    "OPE-03": "supply-control",
    "OPE-06": "supply-control",
    "IAM-05": "detail-controls",
    "CH-01": "staff-products",
    "CH-03": "zzzz-product",
    "CH-08": "zzzz-product",
    "CH-11": "supply-control",
    "CH-12": "zzzz-product",
    "BIL-04": "commerce",
    "BIL-05": "governance",
    "BIL-10": "closing",
    "BIL-12": "commerce",
    "BIL-14": "zzzz-product",
    "WAL-05": "commerce",
    "WAL-10": "point-wallet",
    "WAL-11": "point-wallet",
    "WAL-12": "commerce",
    "WAL-08": "commerce",
    "POR-03": "playground",
    "POR-04": "playground",
    "POR-08": "playground",
    "VER-06": "incident",
    "OBS-11": "lens",
    "OBS-12": "intelligence",
    "CH-06": "plan-receipts",
    "SEC-04": "services",
    "FIN-01": "routing",
}
DOC = (
    "链接旁列出可查看说明的演示账号。demo 从客户入口登录，其余从员工入口登录。"
    "用例列定位同域浏览器场景，不能证明该行所有分支均已通过。"
    "分类沿用最初的验证边界。原列沙箱的 Playground 已在 41 项复查时实测，其余 7 项见后续报告。"
)
KEYS = {
    "本地": "已落地的本地业务路径，限说明所列范围",
    "部分": "有入口或部分逻辑，仍缺具体行为",
    "联测": "已开展 SDK、真实套餐或隔离服务联测。范围见联调报告，生产条件另验",
    "沙箱": "模拟资金或模拟外部依赖",
    "外验": "依赖真实集群、故障域或恢复演练",
    "隔离": "仅内部实验边界，未开放生产能力",
}


def main() -> None:
    routes = (WEB / "src/router.ts").read_text()
    src = (WEB / "src/featureGuide.ts").read_text()
    rows = [
        json.loads(line.strip().removesuffix(","))
        for line in src.splitlines()
        if line.strip().startswith("[")
    ]
    matrix = (ROOT / "docs/proposals/shuheng-v1.9/matrix.md").read_text().splitlines()
    spec = {
        r[0]: r
        for line in matrix
        if re.match(r"^\| [A-Z]+-\d\d \| .+ \| P[0-2]", line)
        if (r := [v.strip() for v in line.split("|")[1:-1]])
    }
    assert len(rows) == len(spec) == len({x[0] for x in rows}) == 164
    title = "枢衡 v1.9 逐项核对"
    md = [
        f"# {title}",
        "",
        DOC,
        "",
        "[可筛选清单](shuheng-items.html) · [21 项联调与实测](integration21.md) · "
        "[41 项复查](shuheng-41.md) · [19 项本机验收](shuheng-19.md) · "
        "[前轮验证](shuheng-completion.md) · "
        "[原清单](../proposals/shuheng-v1.9/matrix.md)",
        "",
        "| 优先级 | 总计 | " + " | ".join(KEYS) + " |",
        "| --- | ---: |" + " ---: |" * len(KEYS),
    ]
    for priority in ("P0", "P1", "P2", "合计"):
        counter = Counter(row[4] for row in rows if row[2] == priority or priority == "合计")
        md.append(
            f"| {priority} | {sum(counter.values())} | "
            + " | ".join(str(counter[k]) for k in KEYS)
            + " |"
        )
    md += (
        [""]
        + ["- " + k + "　" + v for k, v in KEYS.items()]
        + [
            "",
            "| 编号 | 功能 | 优先级 | 边界 | 本机入口 | 操作及验证范围 | 同域场景 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    trs = []
    for key, name, priority, page, state, note in rows:
        assert name == spec[key][1] and priority == spec[key][2][:2] and state in KEYS
        case = BROWSER.get(key, BROWSER[key.split("-")[0]])
        file = WEB / f"e2e/{case}.e2e.ts"
        assert file.is_file()
        assert re.search(r"""page\(\s*["']""" + re.escape(page) + r"""["']""", routes), key
        entry = "/admin/" + page
        url = "http://localhost:8890" + entry + "?topic=" + key
        user = (
            "demo"
            if page.startswith("my/")
            else {"cost-report": "lead1", "content-access": "compliance"}.get(page, "admin")
        )
        extra = ""
        if key.startswith(("PRX-", "SUB-")) or key in {"OPS-04", "OPS-05", "WAL-05"}:
            extra = "services.local.ts"
        elif key in {"WAL-02", "WAL-06", "WAL-08", "WAL-10", "OPE-02", "OPE-07"}:
            extra = "receipts.ledger.ts"
        path = WEB / "e2e" / extra
        assert not extra or path.is_file()
        md_extra = f" · [本机专项](../../{path.relative_to(ROOT)})" if extra else ""
        html_extra = f'<br><a href="../../{path.relative_to(ROOT)}">本机专项</a>' if extra else ""
        md.append(
            f"| {key} | {name} | {priority} | {state} | [{entry}]({url}) · `{user}` | {note} | "
            f"[{case}](../../{file.relative_to(ROOT)}){md_extra} |"
        )
        trs.append(
            f'<tr data-p="{priority}" data-s="{state}" data-user="{user}">'
            f"<td>{key}</td><td>{escape(name)}</td>"
            f"<td>{priority}</td><td>{state}</td>"
            f'<td>{escape(note)}</td><td><a target="_blank" '
            f'rel="noreferrer" href="{url}">{entry}</a><br><code>{user}</code></td>'
            f'<td><a href="../../{file.relative_to(ROOT)}">{case}</a>{html_extra}</td></tr>'
        )
    (OUT / "shuheng-items.md").write_text("\n".join(md) + "\n")
    options = "".join(f"<option>{key}</option>" for key in KEYS)
    page_html = Path(__file__).with_suffix(".html").read_text()
    (OUT / "shuheng-items.html").write_text(
        page_html.replace("_DOC_", DOC)
        .replace("_OPTIONS_", options)
        .replace("_ROWS_", "\n".join(trs))
        .replace("_KEYS_", "　".join(k + " · " + v for k, v in KEYS.items()))
    )


if __name__ == "__main__":
    main()
