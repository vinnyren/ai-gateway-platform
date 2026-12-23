"""Join the v1.9 checklist to the actual admin guide, code anchors and acceptance limits."""

import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification"
WEB = ROOT / "apps/portal_web"
MATRIX = ROOT / "docs/proposals/shuheng-v1.9/matrix.md"

# Each group follows the numbered specification, not menu ordering.
CHECKS = {
    "GW": """
公开入口依赖独立 LiteLLM，演示只允许保留域名返回样本
协议适配需启用消息转换，外部兼容性按端点验收
协议映射属于代码契约，新协议仍须新增适配器
区分流式结束、主动断连、部分用量和首包
仅发布成功的别名进入目录，内部别名不进入公开调用
版本切换需代理支持及回读，预检不代表运行时生效
OpenAPI 由服务生成，gRPC 监听和证书属于部署
多模态需相应的部署类型和计量维度，文本测试不可替代
归一化规则按协议执行，检查字段保留与拒绝
统一异常响应不应包含上游密钥或原始报错
相同请求号须匹配主体和参数，重放不重复扣费
工具和结构化响应由上游能力决定，需逐模型确认
批任务依赖网关进程和队列，部分失败须逐行查看
直连、中转、协议转换的真实可达性分别验收
后台登记引用并复核，需网关插件与实际工具服务
服务地址从库读取，仍需部署管理凭据和下发通道
""",
    "CH": """
空库新增渠道，验证角色、状态及变更留痕
未采集与真实异常分开，健康值依赖计量或探测
价目、可见性、启用渠道共同决定可用目录
企业订阅先登记复核，个人端点不得混用
共享连接加密保存，轮换不返回原密钥，主密钥由部署提供
正式准入需真实试跑，隔离样本不得进入生产
区分受控试跑、验真基线、独立审批和时效
发布与保存分开，模型版本与价目变化后须重验
自托管实例需独立指标端点，未返回的指标保持未知
复核采集地址后拉取，手工快照和外部余额分开
上游价变更须经版本确认，缺失价格不能默认为零
适用范围、可见性与库存受控，内部模型无公开售价
按提供商聚合成本，超额和排队由网关执行
""",
    "RT": """
发布后核对策略版本，模拟结果不可替代运行时回读
熔断窗口需要真实失败序列与共享状态
重试次数、错误分类与跨渠道切换分别核对
降级引用仅能指向可用模型，拒绝环路
配置入口限制后核查限额和计数恢复
等级与标签必须来自授权数据
请求亲和依赖缓存寿命和故障重选
版本灰度需实际流量，未命中不表示失效
后台配置策略，向量库、缓存后端与嵌入模型依赖部署
排队依赖网关进程，需验证取消与超时释放
跨阶段预算受请求总时限约束
缺采购价不能误判为最低成本
规则冲突和兜底路径须在发布前预演
推荐分依赖真实质量评估，人工输入与在线评测区分
内部路由保存后回读，公开组仍需代理投影
""",
    "IAM": """
组织数据隔离与白牌应用范围分别核对
本地身份提供方是替身，企业登录需实际身份源
角色与成员独立授权，个人权限不能自授
条件规则有范围限制，最终由服务端判定
用户由登录或目录产生，停用后复查会话与令牌
空库建立部门、人员和项目，未授权实验不可调用
演示目录和实名结果不代表 SCIM、LDAP 或法定查验
复核结果需审计记录，后台补偿依赖调度
会话与设备撤销仍须外部身份提供方配合
应急登录需要单独信任域及预先保管的恢复凭据
""",
    "KEY": """
签发一次展示，使用和吊销需同步数据面
限制范围、模型和配额须以服务端判定为准
阈值告警依赖实时用量，外发需收件服务
轮换期间两把密钥的过期、撤销分别验证
应急处置需核查下游撤销和操作记录
临时凭证必须限期、限范围，到期自动回收
环境分组不能扩大组织权限
命名与策略钩子在签发和变更时复核
""",
    "BIL": """
仅计入有来源的用量事件，重放不重复入账
按生效版本换算，币种与舍入均须保留
每笔关联请求与分录，内部参考成本不扣客户款
导出按账期及权限隔离，未结算与定稿分开
缺归属需处理，不能默认分配给演示部门
价目由提交人与复核人分别操作，回退保留历史
缺失成本时停止估算，依赖上游与运营录入
缓存命中、峰谷时区及套餐优先级影响计价
余额调整需审核和借贷平衡
日终核对依赖任务运行，检查差异与补偿
计量单位和精度属于协议常量，单价取版本数据
预测需要历史样本，外部投递需接收端
兑换率与计量版本绑定，余额订阅和补点核对资金流水
组合模型按实际阶段记录分摊，缺阶段不可按单模型推算
首版发布与历史回放分别核对，变价后补点暂停
预算范围与报告维度按组织鉴权
""",
    "CUS": """
逐层核查组织、团队和最终用户归属
匿名与缺失客户不得冒认其他组织
预算与通知依赖消费事件和发送任务
管理动作依赖下游接口，回读失败应保留状态
""",
    "WAL": """
分开实付、赠款和授信，退款只回原资金来源
使用沙箱支付回调和对公登记，未连接生产商户
阈值和停服状态以余额及信用状态联合判断
预占与结算依赖共享存储，失败须释放
核对申请与开票回执，税务开具需外验
冻结、审核、退回与驳回需原单及支付通道
批次授权、额度与一次性兑换分别检查
组织实付余额可订阅和退订，外部收款仅沙箱
账期、逾期与回款需财务操作，未接银行清算
余额补点需明确同意，外部银行卡自动充值未实扣
核对点账、资金分录、汇率与差异冻结
升级补差与退订在同一事务记账，禁止实付与模拟互转
""",
    "SEC": """
限制规则须在实际网关验证，界面成功仅代表配置已受理
访问来源和组织范围分别生效
加密密钥与存储托管属部署，界面只能查看状态或轮换业务凭证
审核依赖外部服务和超时策略，隔离用例使用本地服务
规则需覆盖输入、流式输出和误报，非通用识别保证
义务清单需要责任人和真实凭证，样本不能代签
风险处置依赖实际触发计数和设备信息
合规导出以数据范围和留存证据为限
仿真与正式发布分别留痕
护栏引用需复核登记，实际执行依赖插件
""",
    "OBS": """
按请求号检索，区分样本和真实凭据来源
指标依赖事件入库，无样本保持空态
操作审计写入持久库，外部锚定需独立存储
平台链路可回查，外部采集器需单独部署
分级留存由策略控制，清理任务与销毁证据分开
回放不等同在线推理，导入文件需校验清单
抽检依赖授权样本和人工标注，不能以示例评分替代
采样和计量分离，采样关闭不免计费
请求、尝试与用量可交叉核对，缺索引须重试
退出投递不影响强制审计和计量
Lens 依赖真实请求索引，离线评测与在线结果区分
建议需人工授权和效果复查，不能直接改线上策略
""",
    "OPS": """
失败分析需事件和日志，不能把空表当成功
外发须配置接收端，演练接收器不代表实际送达
受控重试由任务执行器处理，不能只更新状态
已测本地副本和切换，异地多活另验
长期演示取消固定扩容数，真实数据来自集群快照
审批、试跑、投影和回退需各自证据
恢复报告来自实际演练，基础设施恢复保留运维权限
公开状态需要独立发布，外部订阅投递另验
""",
    "POR": """
登录前展示取公开目录，不应显示个人别名
仪表盘取当前用户范围和真实用量
个人编程真实请求仅限所有者，公开样本按保留域名隔离
示例地址读取网关配置，示例代码不执行付费请求
审批防自批并验证提交时版本
站内信与外部送达分别核对
命令索引随角色过滤，直达链接再次鉴权
引导完成度应来自业务事件，沙箱体验不等于真实上线
白牌复用同一后台，内部页面与接口按配置收回
""",
    "FIN": """
部门、项目、人员和令牌额度对照同一用量
未归属用量进入异常处理
只读成本报表与正式过账分开
演示容差只试算，过账需正式制度、独立复核和财务回执
分摊须核对总额、舍入与未归属成本
建议依据样本量，不能自动改价
审批通过后核对有效期和执行回读
""",
    "VER": """
题库有初始模板，编辑后需审题及新版基线
执行依赖已复核采集器及相同版本基线
抽检依赖调度和外部采集，个人套餐不进入自动探测
按分组结果判定异常，样本不足不得背书
处置与复核留痕，关联工单和渠道状态
公开页只使用有效结果，隔离演练不可公示通过
版本变化须重新验真，旧基线留作历史
""",
    "OPE": """
开户、成员、权限及账本需由真实组织关联
邀请奖励和赠额仅在受控场景验证，外部活动未上线
受理、证据、指派、关闭及赔付留痕
应用接入需审核和授权令牌，真实合作方另验
按实际消费、成本与时间窗口汇总
赔付需按影响计算并复核，外部支付未执行
余额订阅可查净额和续费，真实商户资金另验
""",
    "PRX": """
离线节点记录，不部署代理
只核查模拟检查结果，不连接真实出口
仅隔离标识，不绑定真实账号
故障演练不切换真实线路
仅隔离事件审计
""",
    "SUB": """
离线保险箱只接收无效标识
隔离协议演练，不连接订阅账号
只验证隔离状态变化，不轮换真实账号
配额与冷却为隔离样本
风险状态和退役仅在实验域验证
""",
}


# Prefer the service in use where the original design only linked a nearby module.
EXTRA = {
    "GW-01": "api/catalog_routes",
    "GW-07": "grpc_server",
    "GW-15": "api/endpoint_routes",
    "GW-16": "service_endpoints",
    "CH-01": "api/channel_routes",
    "CH-02": "supply_guard",
    "CH-04": "supplier",
    "CH-05": "api/release_routes",
    "CH-06": "personal/__init__",
    "CH-07": "supplier",
    "CH-08": "catalog_release",
    "CH-09": "api/supplier_routes",
    "CH-10": "supplier",
    "CH-11": "supplier",
    "CH-12": "catalog_release",
    "CH-13": "supplier",
    "RT-15": "internal_models",
    "IAM-07": "api/org_routes",
    "IAM-09": "sessions",
    "WAL-08": "api/offer_routes",
    "WAL-10": "point_refill",
    "WAL-11": "point_funding",
    "WAL-12": "api/offer_routes",
    "BIL-07": "business",
    "BIL-10": "closing",
    "BIL-13": "point_funding",
    "OBS-09": "api/traffic_routes",
    "OPS-05": "scaling",
    "OPS-07": "restore_report",
    "OPS-08": "api/status_routes",
    "OPE-03": "api/commerce_routes",
    "OPE-05": "business",
    "OPE-06": "ticket_impact",
    "OPE-07": "api/offer_routes",
    "VER-01": "probes/editor",
    "VER-02": "probes/collector",
    "VER-03": "probe_schedule",
    "FIN-04": "governance",
    "POR-03": "personal/__init__",
}


def runtime_inventory() -> list[str]:
    """Flag regression of named deployments and enumerate remaining coupling for review."""
    files = sorted(
        path
        for base in ("apps", "packages")
        for path in (ROOT / base).glob("*/src/**/*")
        if path.is_file()
        and path.suffix in {".ts", ".vue", ".py"}
        and not path.name.endswith((".test.ts", ".spec.ts", ".d.ts"))
    )
    markers = {
        "指定厂商地址或模型": (
            r"ark\.cn-beijing\.volces\.com|qianfan\.baidubce\.com|deepseek-v4[.-]1-flash|"
            r"ernie-5\.5-flash-preview|ernie-light-dt-1\.0|glm-5\.3|"
            r"exp/(ark-1214|ark-glm|ernie-preview|ernie-light)"
        ),
        "测试脚本或造数路由": r"tools/e2e|/e2e/|from portal_fakes|\bFakeLiteLLM\b",
        "演练传输或保留域名": r"\bMockTransport\b|\.invalid\b",
        "合成实验样本": r"\bsample_[ab]\b",
        "外部证据文件": r"probe_receipts_file|ledger_drill_file",
        "外部程序入口": r"subprocess\.run|create_subprocess_exec|os\.system\(",
        "套餐凭证防误用": r"sk-sp-|coding\.dashscope\.aliyuncs\.com",
    }
    sources = {path: path.read_text().splitlines() for path in files}
    lines = [
        "## 业务代码中的固定值与外部依赖",
        "",
        f"检查 apps 和 packages 下 src 中的 {len(files)} 份 Python、Vue、TypeScript 源文件，"
        "排除前端测试和声明文件。下表给出匹配行数及各文件首次命中位置。"
        "按字面量筛查会包括注释，无法识别拼接值、数据库内容或外部部署配置。"
        "演练、凭证保护和外部程序的使用条件见验收报告。",
        "",
        "| 检查项 | 匹配行 | 源文件 |",
        "| --- | ---: | --- |",
    ]
    for label, pattern in markers.items():
        search = re.compile(pattern, re.IGNORECASE)
        hits = [
            (path, n)
            for path, content in sources.items()
            for n, line in enumerate(content, 1)
            if search.search(line)
        ]
        links = " · ".join(
            f"[{path.name}](../../{path.relative_to(ROOT)}#L{n})"
            for path, n in dict(reversed(hits)).items()
        )
        lines.append(f"| {label} | {len(hits)} | {links or '—'} |")
    return [*lines, ""]


def main() -> None:
    check = {
        f"{group}-{n:02}": reason
        for group, items in CHECKS.items()
        for n, reason in enumerate(items.strip().splitlines(), 1)
    }
    spec = {
        r[0]: r
        for line in MATRIX.read_text().splitlines()
        if re.match(r"^\| [A-Z]+-\d\d \| .+ \| P[0-2]", line)
        if (r := [v.strip() for v in line.split("|")[1:-1]])
    }
    rows = [
        json.loads(line.strip().removesuffix(","))
        for line in (WEB / "src/featureGuide.ts").read_text().splitlines()
        if line.strip().startswith("[")
    ]
    evidence = {
        r[0]: r
        for line in (OUT / "shuheng-items.md").read_text().splitlines()
        if line.startswith("| ")
        and (r := [v.strip() for v in line.split("|")[1:-1]])
        and r[0] in spec
    }
    assert len(rows) == len(spec) == 164
    assert check.keys() == spec.keys() == evidence.keys() == {row[0] for row in rows}
    assert Counter(row[2] for row in rows) == {"P0": 59, "P1": 78, "P2": 27}
    cases = json.loads((OUT / "shuheng-reaudit/verification.json").read_text())["browser_cases"]
    passed_files = {case["file"] for case in cases}
    lines = [
        "# 枢衡 v1.9 逐项复审记录",
        "",
        "[验收范围与实测结果](shuheng-reaudit.md) · [业务流程](shuheng-flows.md) · "
        "[原始清单](../proposals/shuheng-v1.9/matrix.md)",
        "",
        "按原优先级排序。功能名链接至统一后台，代码链接到实现或原方案锚点。"
        "原标记来自页面说明，沿用此前的验证范围。单项核对列记录判断所依赖的数据、配置条件和不能外推的边界。"
        "场景链接用于定位相关浏览器测试，单个场景无法证明该行全分支或外部系统已验收。",
        "",
        "功能名旁为演示账号。demo 从客户入口登录，其他账号从员工入口登录。"
        "每行的常规测试文件均有[通过记录](shuheng-reaudit/verification.json)。"
        "专项链接仅对应实际核验的部分步骤，包括[空库建档](shuheng-reaudit/empty.log.txt)、"
        "[个人调用](shuheng-reaudit/live.log.txt)和[路由回读](shuheng-reaudit/roundtrip.log.txt)。",
        "",
    ]
    for p in ("P0", "P1", "P2"):
        current = [entry for entry in rows if entry[2] == p]
        lines.extend(
            [
                f"## {p} · {len(current)} 项",
                "",
                "| 编号 | 后台功能 | 原标记 | 单项核对 | 代码 | 相关场景 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for key, name, priority, page, stage, _ in current:
            planned = spec[key]
            assert name == planned[1] and priority == planned[2][:2]
            path = next(iter(re.findall(r"\]\(([^)]+)\)", planned[7])))
            owner = (MATRIX.parent / path).resolve()
            if key.startswith(("PRX-", "SUB-")):
                owner = ROOT / "apps/portal_api/src/portal_api/offline_lab.py"
            if key in EXTRA:
                owner = ROOT / f"apps/portal_api/src/portal_api/{EXTRA[key]}.py"
            assert owner.is_file(), owner
            e = evidence[key]
            assert e[1:4] == [name, priority, stage]
            account = e[4].split(" · ")[-1]
            case = e[6]
            if key in ("CH-06", "CH-08", "RT-15", "OBS-01", "OBS-09", "POR-03", "BIL-01"):
                case += " · [个人实机](../../apps/portal_web/e2e/personal-lab.mjs)"
            if key in ("CH-01", "CH-04", "CH-05", "KEY-01", "IAM-03", "IAM-06", "BIL-15"):
                case += " · [空库建档](../../apps/portal_web/e2e/personal-onboard.mjs)"
            if key in ("GW-16", "CH-01", "CH-04", "BIL-15"):
                case += " · [空库首配](../../apps/portal_web/e2e/bootstrap.empty.ts)"
            if (
                key in ("WAL-01", "WAL-10", "WAL-11", "BIL-13", "BIL-07")
                and "commerce." not in case
            ):
                case += " · [余额实付](../../apps/portal_web/e2e/commerce.e2e.ts)"
            files = set(re.findall(r"/e2e/([^/)]+\.ts)\)", case))
            assert files and files <= passed_files, (key, files - passed_files)
            src = f"[{owner.name}](../../{owner.relative_to(ROOT)})"
            link = f"[{name}](http://localhost:8890/admin/{page}?topic={key}) · {account}"
            lines.append(f"| {key} | {link} | {stage} | {check[key]} | {src} | {case} |")
        lines.append("")
    lines.extend(runtime_inventory())
    (OUT / "shuheng-review-matrix.md").write_text("\n".join(lines))


if __name__ == "__main__":
    main()
