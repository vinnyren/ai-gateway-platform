import { expect, type Page } from "@playwright/test";
import { test, model, withKey } from "./durable-helpers";
import { button, login, open, submit, runId } from "./staff-helpers";

function verifyPolicy(enable: boolean) {
  test(
    (enable ? "启用" : "撤销") + "语义缓存授权并回读",
    async ({ page, browser, baseURL }) => {
      const review = await browser.newPage({ baseURL });
      try {
        await login(page, "admin", "/admin/routing");
        await login(review, "admin2", "/admin/routing");
        await button(page, "编辑策略").click();
        await page.getByLabel("目标后端").selectOption("qdrant-semantic");
        const panel = page.getByRole("group", { name: "语义缓存授权范围" });
        const name = "验收组织-" + model;
        await panel.getByLabel("查找客户组织").fill(name);
        await panel
          .getByRole("checkbox", { name: new RegExp(name) })
          .setChecked(enable);
        await page
          .getByLabel("缓存后端")
          .selectOption(enable ? "qdrant-semantic" : "off");
        if (enable) {
          await page.getByLabel("相似度阈值").fill("95");
          await page.getByLabel("有效期（秒）", { exact: true }).fill("3600");
        } else await page.getByLabel("目标后端").selectOption("none");
        const note = "授权限本地隔离组织的合成问句-" + runId();
        await page.getByLabel("变更原因").fill(note);
        await button(page, "运行仿真").click();
        await expect(
          page.getByRole("region", { name: "仿真报告" }),
        ).toContainText("近 30 天");
        await button(page, "提交审批").click();
        await expect(button(page, "撤回变更")).toBeVisible();
        await review.reload();
        await expect(
          review.getByRole("article").filter({ hasText: note }),
        ).toBeVisible();
        await submit(
          await open(review, "批准并发布"),
          "核对本机表征服务和授权范围",
          "确认发布",
        );
        await expect(
          review.getByText("回读一致", { exact: true }),
        ).toBeVisible();
        await page.reload();
        await expect(page.getByText("回读一致", { exact: true })).toBeVisible();
        await button(page, "编辑策略").click();
        await expect(page.getByLabel("缓存后端")).toHaveValue(
          enable ? "qdrant-semantic" : "off",
        );
        if (enable)
          await expect(panel.getByText(/网关当前授权 1 个主体/)).toBeVisible();
      } finally {
        await review.close();
      }
    },
  );
}

verifyPolicy(true);

async function ask(page: Page, key: string, content: string, use = true) {
  const r = await page.request.post("/v1/chat/completions", {
    headers: { Authorization: "Bearer " + key },
    data: {
      model,
      messages: [{ role: "user", content }],
      max_tokens: 8,
      ...(use ? { cache: { "use-cache": true } } : {}),
    },
  });
  const kind = r.headers()["x-shuheng-cache"];
  console.log("semantic", r.status(), kind, r.headers()["x-request-id"]);
  expect(r.status()).toBe(200);
  const data = await r.json();
  expect(data.choices.length).toBeGreaterThan(0);
  return { kind, id: data.id };
}

test("真实语义命中与隔离 · 同义、无关、未选择、不同令牌", async ({
  page,
  browser,
  baseURL,
}) => {
  const second = await browser.newPage({ baseURL });
  try {
    await withKey(page, async (key) => {
      const a = await ask(page, key, "如何重置密码");
      expect(a.kind).toBe("miss");
      await expect
        .poll(async () => (await ask(page, key, "请问如何重置密码")).kind, {
          timeout: 10000,
          intervals: [1000],
        })
        .toBe("hit");
      const same = await ask(page, key, "请问如何重置密码");
      expect(same.id).toBe(a.id);
      expect((await ask(page, key, "怎么开具发票")).kind).toBe("miss");
      expect((await ask(page, key, "如何重置密码", false)).kind).toBe("miss");
      await withKey(second, async (other) => {
        expect((await ask(second, other, "如何重置密码")).kind).toBe("miss");
      });
    });
  } finally {
    await second.close();
  }
});

test("未授权组织两次相同问题均跳过语义缓存", async ({ page }) => {
  const user = process.env.TEST_PROXY_SECOND_USER;
  expect(user).toBeTruthy();
  await withKey(
    page,
    async (key) => {
      for (let i = 0; i < 2; i++)
        expect((await ask(page, key, "如何重置密码")).kind).toBe("miss");
    },
    user,
  );
});

verifyPolicy(false);

test("撤回授权后的真实单轮重复请求", async ({ page }) => {
  await withKey(page, async (key) => {
    for (let i = 0; i < 2; i++)
      expect((await ask(page, key, "请问如何重置密码")).kind).toBe("miss");
  });
});
