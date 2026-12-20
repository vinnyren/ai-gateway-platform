"""Loopback-only sign-in and navigation for the durable demo. Never create business data."""

import json
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

GUIDE = Path(__file__).resolve().parents[2] / "apps/portal_web/src/featureGuide.ts"
STAFF = {
    "admin": "平台管理员",
    "admin2": "网关复核管理员",
    "ops": "运营专员",
    "finance": "财务复核",
    "compliance": "合规专员",
    "reviewer": "合规复核",
    "auditor": "只读审计",
    "lead1": "员工（需分配部门权限）",
}
CUSTOMERS = {"demo": "预付费管理员", "monthly": "月结管理员", "member": "普通成员"}

STYLE = """
* { box-sizing:border-box }
body { margin:0; background:#f4f6f9; color:#182d41; font:15px/1.65 system-ui,sans-serif }
main { width:min(1060px,100%); margin:auto; padding:clamp(16px,4vw,48px) }
header { border-bottom:1px solid #d7e2e7; padding-bottom:16px; margin-bottom:22px }
h1 { font-size:26px; margin:4px 0 }
p { color:#516170; margin:4px 0 }
small,code,a { color:#076663 }
small { font-weight:600 }
input,button { font:inherit; color:inherit }
form,nav { display:grid; gap:10px;
  grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr)) }
button,input,nav a { padding:12px 16px; border:1px solid #ccd9df;
  border-radius:8px; background:white; min-width:0 }
button,nav a { text-align:left; text-decoration:none; cursor:pointer; overflow-wrap:anywhere }
button:hover,nav a:hover { border-color:#07827b; background:#f6fffc }
:focus-visible { outline:3px solid #007971; outline-offset:2px }
code { float:right; margin-left:8px }
h2 { font-size:17px; margin:26px 0 10px }
input { width:100% }
label { display:block; margin:12px 0 }
strong { display:block; font-size:16px; color:#172f43; margin-bottom:4px }
[hidden] { display:none }
"""


def page(title: str, content: str) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · 本机演示</title><style>{STYLE}</style></head>
<body><main><header><small>枢衡 / 本机演示</small><h1>{title}</h1></header>
{content}</main></body></html>""",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "strict-origin"},
    )


def login(staff: bool, hidden: str) -> HTMLResponse:
    roles = STAFF if staff else CUSTOMERS
    buttons = "".join(
        f'<button type="submit" name="username" value="{user}"><code>{user}</code>{name}</button>'
        for user, name in roles.items()
    )
    return page(
        "员工登录" if staff else "客户登录 / 注册",
        f"""
    <p>仅限本机体验，点击身份即可登录。实际可见内容由角色与授权范围决定。</p>
    <h2>选择演示身份</h2><form method="post">{hidden}{buttons}</form>
    <h2>其他账号</h2><form method="post" style="align-items:end">{hidden}
    <label style="margin:0">用户名<input name="username" autocomplete="off" required></label>
    <button type="submit">登录</button></form>""",
    )


def guide() -> HTMLResponse:
    cards = []
    for line in GUIDE.read_text().splitlines():
        if not line.strip().startswith("["):
            continue
        key, name, priority, slug, state, note = map(
            escape, json.loads(line.strip().removesuffix(","))
        )
        account = (
            "demo"
            if slug.startswith("my/")
            else {"cost-report": "finance", "content-access": "compliance"}.get(slug, "admin")
        )
        cards.append(f"""<a href="/admin/{slug}?topic={key}"><code>{account}</code>
            <small>{key} · {priority} · {state}</small><strong>{name}</strong><p>{note}</p></a>""")
    return page(
        "体验指南",
        f"""
    <p>进入<a href="/admin">统一后台</a>。卡片右上角为建议账号。
    标注 demo 的功能请使用客户登录，可输入自己注册的客户账号。其他功能使用员工登录。
    空库首次使用请先创建部门、添加员工并分配权限，再查看分摊明细。</p>
    <p>配置与历史记录会保留。个人编程调用消耗本人套餐额度。独立收付服务只处理测试账。运行中心可验证本机隔离节点和模型，不转发个人套餐。</p>
    <label>查找功能<input id="search" type="search"
    placeholder="输入功能、编号、优先级或账号"></label>
    <h2 aria-live="polite"><span id="count">{len(cards)}</span> 项功能</h2>
    <nav>{"".join(cards)}</nav>
    <script>
    const input=document.getElementById('search')
    input.addEventListener('input',()=>{{
      const term=input.value.trim().toLowerCase()
      let n=0
      for(const link of document.querySelectorAll('nav a')){{
        link.hidden=!link.textContent.toLowerCase().includes(term)
        if(!link.hidden) n++
      }}
      document.getElementById('count').textContent=n
    }})
    </script>""",
    )


class LocalOnly:
    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        self.origins = {f"http://{host}:{port}" for host in ("localhost", "127.0.0.1")}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            req = Request(scope)
            if req.url.path.startswith("/e2e/"):
                return await Response(status_code=404)(scope, receive, send)
            if req.method not in {"GET", "HEAD"}:
                origin = req.headers.get("origin")
                if origin is not None and origin not in self.origins:
                    return await Response(status_code=403)(scope, receive, send)
        await self.app(scope, receive, send)


def mount(app: FastAPI, port: int) -> None:
    app.add_middleware(LocalOnly, port=port)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "e2e"])
    app.add_api_route("/demo", guide, include_in_schema=False)

    @app.get("/demo/models", include_in_schema=False)
    async def legacy() -> RedirectResponse:
        return RedirectResponse("/admin/insights?scope=personal&metric=tokens", status_code=303)
