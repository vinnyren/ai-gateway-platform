import { expect } from "@playwright/test";
import { existsSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test, withKey, model } from "./durable-helpers";

// The operator controls the isolated infrastructure. This test keeps the issued key
// in browser-test memory only and cannot stop a server, promote a database or change a route.
test("隔离站点切换后原令牌可再次推理并查询切换前后用量", async ({
  page,
  baseURL,
}) => {
  const dir = process.env.SITE_TEST_DIR;
  test.skip(!dir, "需要独立的恢复演练环境");
  if (!dir || !baseURL || existsSync(join(dir, "resumed")))
    throw Error("需要新演练目录");
  test.setTimeout(12 * 60 * 1000);
  page.setDefaultTimeout(20000);
  await withKey(page, async (key) => {
    const receipts: string[] = [];
    for (const step of ["before", "after", "again"]) {
      const result = await page.request.post("/v1/chat/completions", {
        headers: { authorization: "Bearer " + key },
        data: {
          model,
          stream: false,
          messages: [
            {
              role: "user",
              content:
                "Write Python that prints the number " + receipts.length + ".",
            },
          ],
          max_tokens: 32,
        },
      });
      expect(result.status()).toBe(200);
      const body = await result.json();
      expect(body.choices[0].message.content.length).toBeGreaterThan(0);
      expect(body.usage.total_tokens).toBeGreaterThan(0);
      const id = result.headers()["x-litellm-call-id"];
      expect(id).toMatch(/^[a-zA-Z0-9_-]{1,100}$/);
      expect(receipts).not.toContain(id);
      receipts.push(id);
      await page.goto("/admin/my/usage?call=" + encodeURIComponent(id));
      if (step === "after") {
        const signIn = page.getByRole("button", {
          name: "登录 / 注册",
          exact: true,
        });
        await page
          .getByRole("row")
          .filter({ hasText: model })
          .or(signIn)
          .first()
          .waitFor({ timeout: 20000 });
        if (await signIn.isVisible()) {
          await signIn.click();
          await page
            .getByLabel("用户名")
            .fill(process.env.TEST_PROXY_USER || "local-client");
          await page.getByRole("button", { name: "登录", exact: true }).click();
        }
      }
      await expect(
        page.getByRole("row").filter({ hasText: model }),
      ).toBeVisible({ timeout: 20000 });
      writeFileSync(
        join(dir, step + ".json"),
        JSON.stringify({
          id,
          status: result.status(),
          tokens: body.usage.total_tokens,
        }),
        { flag: "wx", mode: 0o600 },
      );
      if (step === "before") {
        await expect
          .poll(() => existsSync(join(dir, "resumed")), {
            timeout: 600000,
            intervals: [500],
          })
          .toBe(true);
      }
    }
    await page.goto("/admin/my/usage?call=" + receipts[0]);
    await expect(
      page.getByRole("row").filter({ hasText: model }),
    ).toBeVisible();
  });
});
