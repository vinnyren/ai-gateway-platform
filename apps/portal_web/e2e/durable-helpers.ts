import { expect, type Page, test as base } from "@playwright/test";
import { button, close, row, runId } from "./staff-helpers";

export const model = process.env.TEST_PROXY_ALIAS || "";
export const channel = process.env.TEST_PROXY_CHANNEL || "";
export const user = process.env.TEST_PROXY_USER || "local-client";
export const test = base.extend<{ isolated: void }>({
  isolated: [
    async ({ page, baseURL }, use) => {
      if (
        !baseURL ||
        !/^http:\/\/localhost:\d+$/.test(baseURL) ||
        baseURL.endsWith(":8890") ||
        !model ||
        !channel ||
        process.env.E2E_VERIFY_LOCAL !== "durable"
      ) {
        throw new Error("只允许明确指定的隔离持久实例和自建模型");
      }
      const requests: string[] = [];
      page.on("request", (r) => {
        if (new URL(r.url()).pathname.startsWith("/e2e/"))
          requests.push(r.method());
      });
      page.on("pageerror", (e) =>
        expect.soft(e.name, "页面异常").toBeUndefined(),
      );
      await expect((await page.request.get("/healthz")).status()).toBe(200);
      await expect((await page.request.get("/demo")).status()).toBe(200);
      await use();
      expect(requests, "不能使用演示夹具").toEqual([]);
    },
    { auto: true },
  ],
});

export async function enter(page: Page, path: string, account = user) {
  await page.goto("/admin/my/" + path);
  await button(page, "登录 / 注册").click();
  await page.getByLabel("用户名").fill(account);
  await button(page, "登录").click();
  await expect(page).toHaveURL("/admin/my/" + path);
}
export async function withKey(
  page: Page,
  run: (key: string, name: string) => Promise<void>,
  account = user,
  group = "",
) {
  await enter(page, "tokens", account);
  const name = "live-" + runId();
  await page.getByLabel("名称", { exact: true }).fill(name);
  if (group) await page.getByLabel("应用分组").fill(group);
  await button(page, "签发").click();
  const issued = page.getByRole("dialog", { name: "令牌已签发" });
  const value = (await issued.locator("code").innerText()).trim();
  await close(issued);
  try {
    expect(value.startsWith("sk-")).toBe(true);
    page.on("request", (r) => {
      if (new URL(r.url()).pathname.startsWith("/api/")) {
        expect.soft((r.postData() || "").includes(value)).toBe(false);
        expect
          .soft((r.headers().authorization || "").includes(value))
          .toBe(false);
      }
    });
    await run(value, name);
  } finally {
    await page.goto("/admin/my/tokens");
    await button(row(page, name), "吊销").click();
    await button(page, "吊销").last().click();
    await expect(button(row(page, name), "吊销")).toHaveCount(0);
  }
}
