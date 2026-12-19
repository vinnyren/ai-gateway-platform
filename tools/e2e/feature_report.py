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
    "GW": "zz-gateway",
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
    "SUB": "platform",
    "PRX": "platform",
    "GW-13": "batch",
    "IAM-05": "detail-controls",
    "CH-01": "staff-products",
    "CH-03": "zzzz-product",
    "CH-08": "zzzz-product",
    "CH-11": "staff-products",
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
    "SEC-04": "staff-organizations",
    "FIN-01": "budget-checks",
}
DOC = (
    "链接旁列出可查看说明的演示账号。demo 从客户入口登录，其余从员工入口登录。"
    "用例列定位同域浏览器场景，不能证明该行所有分支均已通过。"
    "原清单保留流程、验收用例和代码锚点。"
)
KEYS = {
    "本地": "已有本地业务路径，按说明范围核验",
    "部分": "有入口或部分逻辑，仍缺具体行为",
    "兼容": "已有接入路径，需要供应商或身份源联试",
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
        "[可筛选清单](shuheng-items.html) · [测试结论](shuheng-completion.md) · "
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
            "| 编号 | 功能 | 优先级 | 边界 | 本机入口 | 操作和待补内容 | 同域场景 |",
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
        url = "http://localhost:8890" + entry
        user = (
            "demo"
            if page.startswith("my/")
            else {"cost-report": "lead1", "content-access": "compliance"}.get(page, "admin")
        )
        md.append(
            f"| {key} | {name} | {priority} | {state} | [{entry}]({url}) · `{user}` | {note} | "
            f"[{case}](../../{file.relative_to(ROOT)}) |"
        )
        trs.append(
            f'<tr data-p="{priority}" data-s="{state}" data-user="{user}">'
            f"<td>{key}</td><td>{escape(name)}</td>"
            f"<td>{priority}</td><td>{state}</td>"
            f'<td>{escape(note)}</td><td><a target="_blank" '
            f'rel="noreferrer" href="{url}">{entry}</a><br><code>{user}</code></td>'
            f'<td><a href="../../{file.relative_to(ROOT)}">{case}</a></td></tr>'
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
