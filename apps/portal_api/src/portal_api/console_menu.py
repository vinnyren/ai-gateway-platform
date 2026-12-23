"""后台菜单与功能点目录（ADR-0022）。

参考 foundation-platform（MIT）的目录／菜单／功能点三级菜单：功能点的接口权限即 Casbin 的
``(obj, act)``，写成 ``obj:act``。目录随代码发布、不入库，与前端路由同步评审。

- ``points``：本菜单拥有的功能点，自定义角色在角色编辑页按菜单勾选；同一功能点只属于一个菜单。
- ``requires``：只用于显示，持有其中任一功能点即可看到菜单。
- ``domain="department"`` 的功能点在接口里按部门校验，自定义角色的数据范围只约束这一类。
- ``grantable=False`` 的功能点不能放进自定义角色，只给内置 ``platform_admin``（防提权）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True, slots=True)
class Point:
    permission: str  # obj:act
    label: str
    domain: Literal["platform", "department", "global"] = "platform"
    grantable: bool = True


@dataclass(frozen=True, slots=True)
class Menu:
    key: str
    label: str
    path: str | None = None  # 目录没有路径
    points: tuple[Point, ...] = ()
    requires: tuple[str, ...] = ()
    children: tuple[Menu, ...] = ()
    internal_control: bool = False  # 内控模块关闭时整棵隐藏（ADR-0019）

    def visible_with(self) -> set[str]:
        return {p.permission for p in self.points} | set(self.requires)


def _p(permission: str, label: str, **kw: object) -> Point:
    return Point(permission, label, **kw)  # type: ignore[arg-type]


def _d(permission: str, label: str, *, grantable: bool = True) -> Point:
    return Point(permission, label, domain="department", grantable=grantable)


CONTROL = Menu(
    key="control",
    label="企业内控",
    internal_control=True,
    children=(
        Menu(
            "control.departments",
            "部门",
            "/admin/departments",
            points=(
                _d("department:read", "查看部门"),
                _p("department:create", "新建部门"),
                _p("department:update", "修改部门与上级"),
                _d("project:manage", "管理项目"),
                _d("role_binding:manage", "任免部门管理员", grantable=False),
                _d("token:manage", "管理部门令牌"),
                _d("token:issue_own", "为自己签发令牌"),
                _d("token:revoke_own", "吊销自己的令牌"),
                _d("budget:request", "发起预算调整"),
                _d("budget:approve", "审批预算调整"),
                _d("content_retention:request", "发起内容留存开关"),
                _d("content_retention:approve", "审批内容留存开关"),
                _d("department:set_experiment_access", "开通内部实验权限"),
            ),
        ),
        Menu(
            "control.employees",
            "员工",
            "/admin/employees",
            points=(_d("employee:manage", "管理员工"),),
        ),
        Menu(
            "control.cost-report",
            "成本分摊",
            "/admin/cost-report",
            points=(_d("cost_report:read", "查看成本报表"),),
        ),
        Menu(
            "control.governance",
            "成本与留存治理",
            "/admin/governance",
            points=(
                Point("governance:read", "查看跨部门对账与留存", "global"),
                Point("governance:manage", "提交及复核治理凭证", "global"),
            ),
            requires=("governance:read",),
        ),
        Menu(
            "control.content",
            "内容调阅",
            "/admin/content-access",
            points=(
                _d("content:request_access", "发起调阅"),
                _d("content:approve_access", "审批调阅"),
            ),
        ),
    ),
)

ADMIN = Menu(
    "admin",
    "管理工作台",
    "/admin",
    children=(
        Menu("ops.overview", "工作概览", "/admin/overview", requires=("observability:read",)),
        Menu(
            "ops.approvals",
            "审批中心",
            "/admin/approvals",
            points=(_p("approval:read", "查看审批单"),),
            requires=(
                "budget:request",
                "budget:approve",
                "content_retention:request",
                "content_retention:approve",
                "content:request_access",
                "content:approve_access",
            ),
        ),
        Menu("ops.gateway", "Gateway 管理", "/admin/gateway", requires=("integration:read",)),
        Menu("ops.keys", "虚拟密钥策略", "/admin/key-policies", requires=("integration:read",)),
        Menu(
            "ops.intelligence",
            "智能观测",
            "/admin/intelligence",
            requires=("observability:read",),
        ),
        Menu(
            "ops.lensInsights",
            "Lens 组织洞察",
            "/admin/lens-insights",
            requires=("observability:read",),
            internal_control=True,
        ),
        Menu(
            "ops.runtime",
            "运行中心",
            "/admin/runtime",
            points=(
                _p("maintenance:read", "查看任务与告警"),
                _p("maintenance:retry", "重试只读对账", grantable=False),
            ),
        ),
        Menu(
            "ops.insights",
            "模型用量观测",
            "/admin/insights",
            points=(Point("observability:read", "跨组织查看模型用量与导出", "global"),),
        ),
        Menu(
            "ops.lens",
            "Lens 开发者",
            "/admin/lens",
            requires=("observability:read",),
        ),
        Menu(
            "ops.integrations",
            "集成管理",
            "/admin/integrations",
            points=(
                Point("integration:read", "查看接入配置与能力", "global"),
                Point(
                    "integration:manage",
                    "管理网关配置、客户归属和 Lens 策略",
                    "global",
                    grantable=False,
                ),
            ),
        ),
        Menu(
            "ops.customers",
            "客户",
            children=(
                Menu(
                    "ops.customerManagement",
                    "客户管理",
                    "/admin/customer-management",
                    requires=("customer_org:read",),
                ),
                Menu(
                    "ops.customer-orgs",
                    "客户组织",
                    "/admin/customer-orgs",
                    points=(
                        _p("customer_org:read", "查看客户组织"),
                        _p("customer_org:open", "开户"),
                        _p("customer_org:set_tier", "设置价格等级"),
                        _p("member:manage", "管理成员"),
                        _p("ledger:read", "查看账本"),
                        _p("ledger:adjust_request", "发起手工调账"),
                        _p("ledger:adjust_approve", "审批手工调账"),
                        _p("credit:request", "发起授信"),
                        _p("credit:approve", "审批授信"),
                        _p("token:set_limits", "设置令牌限额"),
                    ),
                ),
                Menu(
                    "ops.downstream",
                    "下游客户实验",
                    "/admin/downstream",
                    requires=("integration:read",),
                ),
                Menu(
                    "ops.kyc",
                    "实名审核",
                    "/admin/kyc",
                    points=(
                        _p("kyc:read", "查看实名提交"),
                        _p("kyc:read_own", "查看组织实名状态"),
                        _p("kyc:review", "人工审核"),
                        _p("kyc:reveal", "查看证件号明文"),
                    ),
                ),
                Menu(
                    "ops.compliance",
                    "开户与合规",
                    "/admin/compliance",
                    points=(
                        _p("onboarding:read", "查看开户开关与确认单"),
                        _p("onboarding:manage", "签字与开关开户"),
                    ),
                ),
            ),
        ),
        Menu(
            "ops.products",
            "商品",
            children=(
                Menu(
                    "ops.price-books",
                    "价目表",
                    "/admin/price-books",
                    points=(
                        _p("price_book:read", "查看价目表"),
                        _p("price_book:request", "发起发布"),
                        _p("price_book:approve", "审批发布"),
                    ),
                ),
                Menu(
                    "ops.catalog",
                    "模型上架",
                    "/admin/catalog",
                    points=(_p("catalog:read", "查看上架"), _p("catalog:manage", "上架与下架")),
                ),
                Menu(
                    "ops.plans",
                    "套餐",
                    "/admin/plans",
                    points=(
                        _p("plan:request", "发起发布"),
                        _p("plan:approve", "审批发布"),
                        _p("plan:retire", "下架"),
                    ),
                ),
            ),
        ),
        Menu(
            "ops.finance",
            "资金",
            children=(
                Menu(
                    "ops.payments",
                    "支付订单",
                    "/admin/payments",
                    points=(
                        _p("payment:read", "查看支付订单"),
                        _p("payment:credit_request", "发起对公转账入账"),
                        _p("payment:credit_approve", "审批对公转账入账"),
                        _p("payment:reject", "驳回转账回单"),
                        _p("payment:configure", "设置单日充值与退款上限"),
                    ),
                ),
                Menu(
                    "ops.refunds",
                    "退款",
                    "/admin/refunds",
                    points=(
                        _p("refund:read", "查看退款单"),
                        _p("refund:request", "发起退款审批"),
                        _p("refund:approve", "审批退款"),
                        _p("refund:reject", "驳回退款"),
                        _p("refund:complete", "登记退款完成"),
                    ),
                ),
                Menu(
                    "ops.redeem",
                    "兑换码",
                    "/admin/redeem",
                    points=(
                        _p("redeem:read", "查看批次"),
                        _p("redeem:request", "发起生成"),
                        _p("redeem:approve", "审批生成"),
                        _p("redeem:export", "导出兑换码"),
                    ),
                ),
                Menu(
                    "ops.statements",
                    "月结账单",
                    "/admin/statements",
                    points=(
                        _p("statement:read", "查看账单"),
                        _p("statement:settle_request", "发起核销"),
                        _p("statement:settle_approve", "审批核销"),
                        _p("statement:waive_request", "发起减免"),
                        _p("statement:waive_approve", "审批减免"),
                        _p("statement:configure", "设置逾期宽限"),
                    ),
                ),
            ),
        ),
        Menu(
            "ops.moderation",
            "内容安全",
            "/admin/moderation",
            points=(
                _p("moderation:read", "查看违规事件"),
                _p("moderation:manage_terms", "维护敏感词"),
                _p("moderation:configure", "审核设置"),
                _p("moderation:freeze", "冻结组织"),
                _p("moderation:unfreeze_request", "发起解冻"),
                _p("moderation:unfreeze_approve", "审批解冻"),
            ),
        ),
        Menu("ops.routing", "网关配置中心", "/admin/routing", requires=("integration:read",)),
        Menu(
            "ops.channels",
            "渠道",
            "/admin/channels",
            points=(
                _p("channel:read", "查看渠道"),
                _p("channel:manage", "管理渠道"),
                _p("channel:manage_experiment", "管理内部实验渠道"),
                _p("personal_plan:read", "查看内部个人套餐配置与明细", domain="global"),
                _p("personal_plan:manage", "配置个人渠道、模型与路由", domain="global"),
                _p("personal_plan:invoke", "使用个人套餐试调与 Playground", domain="global"),
            ),
        ),
        Menu(
            "ops.sms",
            "通知",
            "/admin/sms",
            points=(
                _p("sms:read", "查看短信发送记录"),
                _p("sms:manage", "维护短信黑名单"),
                _p("notification:read", "查看通知邮件发送记录"),
            ),
        ),
        CONTROL,
        Menu(
            "ops.system",
            "系统管理",
            children=(
                Menu(
                    "ops.accounts",
                    "员工账号",
                    "/admin/system/accounts",
                    points=(
                        _p("staff_account:read", "查看账号"),
                        _p("staff_account:manage", "停用与启用账号", grantable=False),
                    ),
                ),
                Menu(
                    "ops.roles",
                    "角色",
                    "/admin/system/roles",
                    points=(
                        _p("staff_role:read", "查看角色"),
                        _p("staff_role:manage", "管理角色与授予", grantable=False),
                    ),
                ),
                Menu(
                    "ops.audit",
                    "审计日志",
                    "/admin/system/audit",
                    points=(_p("audit:read", "检索审计日志"),),
                ),
            ),
        ),
    ),
)

# 客户功能与员工功能共享目录结构，按身份域分别投影，同名功能点不能跨域继承。
SELF_SERVICE = Menu(
    "admin",
    "管理工作台",
    "/admin",
    children=(
        Menu("my.overview", "概览", "/admin/my/overview", requires=("customer_org:read",)),
        Menu("my.models", "模型广场", "/admin/my/models", requires=("customer_org:read",)),
        Menu("my.tokens", "令牌", "/admin/my/tokens", requires=("token:issue_own", "token:manage")),
        Menu("my.usage", "调用明细", "/admin/my/usage", requires=("customer_org:read",)),
        Menu(
            "my.notifications", "通知", "/admin/my/notifications", requires=("customer_org:read",)
        ),
        Menu("my.billing", "充值与账单", "/admin/my/billing", requires=("ledger:read",)),
        Menu("my.members", "成员", "/admin/my/members", requires=("member:manage",)),
        Menu("my.kyc", "实名认证", "/admin/my/kyc", requires=("kyc:submit",)),
    ),
)

ROOTS: tuple[Menu, ...] = (ADMIN,)


def walk(menus: Iterable[Menu] = ROOTS) -> Iterator[Menu]:
    for menu in menus:
        yield menu
        yield from walk(menu.children)


def points() -> dict[str, Point]:
    return {p.permission: p for m in walk() for p in m.points}


POINTS: dict[str, Point] = points()
GRANTABLE: frozenset[str] = frozenset(k for k, p in POINTS.items() if p.grantable)
DEPARTMENT_DOMAIN: frozenset[str] = frozenset(
    k for k, p in POINTS.items() if p.domain == "department"
)


@dataclass(frozen=True, slots=True)
class MenuNode:
    key: str
    label: str
    path: str | None
    children: list[MenuNode] = field(default_factory=list)


GLOBAL_ONLY = frozenset(k for k, p in POINTS.items() if p.domain == "global")
INTERNAL_POINTS = frozenset(p.permission for m in walk((CONTROL,)) for p in m.points)


def visible_tree(
    granted: set[str], *, internal_control: bool, customer: bool = False
) -> list[MenuNode]:
    """按功能点过滤菜单树：叶子菜单持有任一功能点才显示，目录有可见子菜单才显示。"""

    if not internal_control and not customer:
        granted = granted - INTERNAL_POINTS

    def keep(menu: Menu) -> MenuNode | None:
        if menu.internal_control and not internal_control:
            return None
        kids = [n for c in menu.children if (n := keep(c)) is not None]
        if menu.children:
            return MenuNode(menu.key, menu.label, menu.path, kids) if kids else None
        if menu.visible_with() & granted:
            return MenuNode(menu.key, menu.label, menu.path)
        return None

    root = keep(SELF_SERVICE if customer else ADMIN)
    return [root] if root else []
