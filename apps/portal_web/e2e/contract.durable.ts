import { recordClick } from "./record-click.mjs";
import { readFile } from "node:fs/promises";
import { expect } from "@playwright/test";
import { test } from "./durable-helpers";
import { button, close, login, open, row, runId, submit } from "./staff-helpers";

test("自托管渠道从零登记后修正未试跑的契约并重新读取", async ({ page }) => {
  page.on("console", recordClick);
  const key = await readFile(process.env.TEST_PROXY_KEY_FILE!, "utf8");
  const name = "draft-" + runId().toLowerCase();
  await login(page, "admin", "/admin/channels");
  const create = await open(page, "新建渠道");
  await button(create, "使用自托管地址").click();
  await create.getByLabel("名称", { exact: true }).fill(name);
  await create.getByLabel("对外模型名").fill(name);
  await button(create, "创建").click();
  await expect(create).toBeHidden();
  const launch = () => button(row(page, name), "模型发布").click();
  await launch();
  const dialog = page.getByRole("dialog", { name: "模型发布" });
  await dialog.getByLabel("新连接名称").fill(name);
  await dialog.getByLabel("供应商密钥").fill(key.trim());
  const action = async (label: string) => {
    const res = page.waitForResponse(
      (r) =>
        r.url().includes("/api/v1/model-releases/") &&
        ["POST", "PUT"].includes(r.request().method()),
    );
    await button(dialog, label).click();
    const response = await res;
    expect(response.ok()).toBeTruthy();
    await expect(dialog.getByText("正在处理…")).toHaveCount(0);
  };
  await action("登记连接");
  await dialog.getByLabel("新配额池名称").fill(name);
  await action("按上方总量建池");
  await action("分配并绑定渠道");
  await dialog.getByText("修正试跑契约").click();
  await dialog.getByLabel("新契约名").fill("next-" + name);
  await dialog.getByLabel("修正计费单位").selectOption("request");
  await action("确认修正契约");
  await expect(dialog).toContainText("契约 next-" + name);
  await page.reload();
  await launch();
  await expect(dialog).toContainText("契约 next-" + name);
  // 尚未试跑的独立草稿不能干扰后续成本路由的合格供给检查。
  await close(dialog);
  await submit(await open(row(page, name), "停用"), name);
  await expect(row(page, name)).toContainText("已停用");
});
