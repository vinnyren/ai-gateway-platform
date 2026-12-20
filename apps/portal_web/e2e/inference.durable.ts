import { expect } from "@playwright/test";
import { button, download, nav } from "./staff-helpers";
import { test, model, withKey } from "./durable-helpers";

test("GW-13 · 真实同步与后台批次计量、跨刷新按原凭据取回、取消", async ({
  page,
}) => {
  await withKey(page, async (key) => {
    await nav(page, "/admin/my/overview");
    const panel = page
      .locator("details")
      .filter({ hasText: "提交文本文件或查询批次" });
    const expand = () => panel.getByText("提交文本文件或查询批次").click();
    await expand();
    await panel.getByLabel("对话模型").selectOption(model);
    await panel.getByLabel("每条输出上限").fill("12");
    const credential = panel.getByLabel("网关令牌", { exact: true });
    const send = async (n: number, background = false) => {
      await credential.fill(key);
      await panel.locator('input[type="file"]').setInputFiles({
        name: "numbers.txt",
        mimeType: "text/plain",
        buffer: Buffer.from("Answer OK.\n".repeat(n)),
      });
      const done = page.waitForResponse(
        (r) =>
          r.url().includes("/v1/shuheng/batches") &&
          r.request().method() === "POST" &&
          (!background || r.url().includes("/submit?")),
      );
      await button(panel, "开始批量调用").click();
      const response = await done;
      expect(response.status()).toBe(202);
      expect(response.headers()["x-gateway-simulated"]).toBeUndefined();
      await expect(credential).toHaveValue("");
    };
    const completed = async () => {
      await expect(panel).toContainText(
        /已完成 · 2 \/ 2 条 · 已报告 [1-9]\d* Token/,
      );
      await expect(panel.locator("li p")).toHaveCount(2);
      const file = await download(
        page,
        () => button(panel, "下载本页结果").click(),
        /batch-.*\.txt/,
      );
      expect(file.toString().match(/HTTP 200 · [1-9]\d* Token/g)).toHaveLength(
        2,
      );
      expect(file.includes(key)).toBe(false);
    };
    await send(2);
    await completed();
    await send(12);
    await button(panel, "取消后续调用").click();
    await expect(panel).toContainText(/已取消 · .* \/ 12 条/);
    await panel.getByLabel("后台执行，离开页面后继续").check();
    await send(2, true);
    const ref = panel.getByLabel("批次号", { exact: true });
    await expect(panel).toContainText("后台批次已提交");
    const id = await ref.inputValue();
    await page.reload();
    await expand();
    await ref.fill(id);
    await expect(async () => {
      await credential.fill(key);
      await button(panel, "查询批次").click();
      await expect(panel).toContainText("已完成 · 2 / 2 条", { timeout: 1000 });
    }).toPass({ timeout: 20000 });
    await completed();
  });
});
test("GW-15 · 通过实际网关执行 MCP、Agent、A2A，核对用量和输出", async ({
  page,
}) => {
  await withKey(page, async (key) => {
    await nav(page, "/admin/my/overview");
    const tools = page
      .locator("details")
      .filter({ hasText: "接入 MCP 或智能体" });
    await tools.getByText("接入 MCP 或智能体").click();
    await tools.getByLabel("工具模型").selectOption(model);
    for (const protocol of ["mcp", "agent", "a2a"]) {
      await tools.getByLabel("调用方式").selectOption(protocol);
      await tools.getByLabel("工具令牌").fill(key);
      await tools.getByLabel("任务文本").fill("Return only the number 8.");
      const done = page.waitForResponse(
        (r) =>
          r.url().includes("/v1/shuheng/" + protocol) &&
          r.request().method() === "POST",
      );
      await button(tools, "发送工具请求").click();
      const res = await done;
      expect(res.status(), protocol).toBe(200);
      expect(res.headers()["x-gateway-simulated"]).toBeUndefined();
      await expect(tools.getByRole("status")).toContainText(
        /已报告 [1-9]\d* Token/,
      );
      await expect(tools.locator("p.whitespace-pre-wrap")).not.toBeEmpty();
      await expect(tools.getByLabel("工具令牌")).toHaveValue("");
    }
  });
});
