"""后台菜单与功能点目录（ADR-0022）。

参考 foundation-platform（MIT）的目录／菜单／功能点三级菜单：功能点的接口权限即 Casbin 的
``(obj, act)``，写成 ``obj:act``。目录随代码发布、不入库，与前端路由同步评审。

- ``points``：本菜单拥有的功能点，自定义角色在角色编辑页按菜单勾选；同一功能点只属于一个菜单。
- ``requires``：只用于显示，持有其中任一功能点即可看到菜单（如两个后台都有的审批中心）。
- ``domain="department"`` 的功能点在接口里按部门校验，自定义角色的数据范围只约束这一类。
- ``grantable=False`` 的功能点不能放进自定义角色，只给内置 ``platform_admin``（防提权）。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal

Console = Literal["ops", "control"]


@dataclass(frozen=True, slots=True)
class Point:
    permission: str  # obj:act
    label: str
    domain: Literal["platform", "department"] = "platform"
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


OPS = Menu(
    key="ops",
    label="运营后台",
    path="/ops",
    children=(
        Menu(
            "ops.approvals",
            "审批中心",
            "/ops/approvals",
            points=(_p("approval:read", "查看审批单"),),
        ),
        Menu(
            "ops.runtime",
            "运行中心",
            "/ops/runtime",
            points=(
                _p("maintenance:read", "查看任务与告警"),
                _p("maintenance:retry", "重试只读对账", grantable=False),
            ),
        ),
        Menu(
            "ops.customers",
            "客户",
            children=(
                Menu(
                    "ops.customer-orgs",
                    "客户组织",
                    "/ops/customer-orgs",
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
                    "ops.kyc",
                    "实名审核",
                    "/ops/kyc",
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
                    "/ops/compliance",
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
                    "/ops/price-books",
                    points=(
                        _p("price_book:read", "查看价目表"),
                        _p("price_book:request", "发起发布"),
                        _p("price_book:approve", "审批发布"),
                    ),
                ),
                Menu(
                    "ops.catalog",
                    "模型上架",
                    "/ops/catalog",
                    points=(_p("catalog:read", "查看上架"), _p("catalog:manage", "上架与下架")),
                ),
                Menu(
                    "ops.plans",
                    "套餐",
                    "/ops/plans",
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
                    "/ops/payments",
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
                    "/ops/refunds",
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
                    "/ops/redeem",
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
                    "/ops/statements",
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
            "/ops/moderation",
            points=(
                _p("moderation:read", "查看违规事件"),
                _p("moderation:manage_terms", "维护敏感词"),
                _p("moderation:configure", "审核设置"),
                _p("moderation:freeze", "冻结组织"),
                _p("moderation:unfreeze_request", "发起解冻"),
                _p("moderation:unfreeze_approve", "审批解冻"),
            ),
        ),
        Menu(
            "ops.channels",
            "渠道",
            "/ops/channels",
            points=(
                _p("channel:read", "查看渠道"),
                _p("channel:manage", "管理渠道"),
                _p("channel:manage_experiment", "管理内部实验渠道"),
            ),
        ),
        Menu(
            "ops.sms",
            "通知",
            "/ops/sms",
            points=(
                _p("sms:read", "查看短信发送记录"),
                _p("sms:manage", "维护短信黑名单"),
                _p("notification:read", "查看通知邮件发送记录"),
            ),
        ),
        Menu(
            "ops.system",
            "系统管理",
            children=(
                Menu(
                    "ops.accounts",
                    "员工账号",
                    "/ops/system/accounts",
                    points=(
                        _p("staff_account:read", "查看账号"),
                        _p("staff_account:manage", "停用与启用账号", grantable=False),
                    ),
                ),
                Menu(
                    "ops.roles",
                    "角色",
                    "/ops/system/roles",
                    points=(
                        _p("staff_role:read", "查看角色"),
                        _p("staff_role:manage", "管理角色与授予", grantable=False),
                    ),
                ),
                Menu(
                    "ops.audit",
                    "审计日志",
                    "/ops/system/audit",
                    points=(_p("audit:read", "检索审计日志"),),
                ),
            ),
        ),
    ),
)

CONTROL = Menu(
    key="control",
    label="内控后台",
    path="/control",
    internal_control=True,
    children=(
        Menu(
            "control.approvals",
            "审批中心",
            "/control/approvals",
            requires=("approval:read", "budget:request", "content_retention:request"),
        ),
        Menu(
            "control.departments",
            "部门",
            "/control/departments",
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
            "/control/employees",
            points=(_d("employee:manage", "管理员工"),),
        ),
        Menu(
            "control.cost-report",
            "成本分摊",
            "/control/cost-report",
            points=(_d("cost_report:read", "查看成本报表"),),
        ),
        Menu(
            "control.content",
            "内容调阅",
            "/control/content-access",
            points=(
                _d("content:request_access", "发起调阅"),
                _d("content:approve_access", "审批调阅"),
            ),
        ),
    ),
)

ROOTS: tuple[Menu, ...] = (OPS, CONTROL)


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


def visible_tree(granted: set[str], *, internal_control: bool) -> list[MenuNode]:
    """按功能点过滤菜单树：叶子菜单持有任一功能点才显示，目录有可见子菜单才显示。"""

    def keep(menu: Menu) -> MenuNode | None:
        if menu.internal_control and not internal_control:
            return None
        kids = [n for c in menu.children if (n := keep(c)) is not None]
        if menu.children:
            return MenuNode(menu.key, menu.label, menu.path, kids) if kids else None
        if menu.visible_with() & granted:
            return MenuNode(menu.key, menu.label, menu.path)
        return None

    return [n for m in ROOTS if (n := keep(m)) is not None]
