import { expect } from "@playwright/test";
import { test, enter, model, withKey } from "./durable-helpers";
import {
  button,
  decide,
  download,
  login,
  open,
  runId,
  submit,
} from "./staff-helpers";
import { execFileSync } from "node:child_process";

test("本月未出账也可下载已入账明细并逐行核对", async ({ page }) => {
  await enter(page, "billing");
  const file = await download(
    page,
    () => button(page, "下载本月用量").click(),
    /本月用量.*xlsx/,
  );
  const rows = JSON.parse(
    execFileSync(
      "python",
      [
        "-c",
        `import io,sys,json,openpyxl
book=openpyxl.load_workbook(io.BytesIO(sys.stdin.buffer.read()))
print(json.dumps(list(book["本月用量"].iter_rows(min_row=6,values_only=True))))`,
      ],
      { input: file },
    ).toString(),
  );
  const actual = rows.find((item: unknown[]) => item[0] === model);
  expect(actual[1]).toBeGreaterThan(0);
  expect(actual[2]).toBeGreaterThan(0);
  console.log("current", JSON.stringify(rows));
});

test("客户采样经双人批准后产生实流量，再恢复全量", async ({
  page,
  browser,
  baseURL,
}) => {
  const label = "验收组织-" + model;
  const checker = await browser.newPage({ baseURL });
  const customer = await browser.newPage({ baseURL });
  const tag = runId();
  try {
    await login(page, "admin", "/admin/customer-management");
    await login(checker, "compliance", "/admin/approvals");
    await page.getByRole("searchbox", { name: "客户组织" }).fill(label);
    await button(page, label).click();
    async function configure(percent: string) {
      const dialog = await open(page, "申请正文采样");
      await dialog.getByLabel("正文留存比例").fill(percent);
      if (percent !== "100") {
        await dialog.getByLabel("授权天数").fill("1");
      }
      await dialog.getByLabel("授权依据编号").fill("S-" + tag);
      const note = "核对正文采样-" + percent + "-" + tag;
      await submit(dialog, note);
      await checker.reload();
      await decide(checker, note, "批准", true);
      await button(page, "刷新").click();
      await expect(
        page
          .getByText(percent === "100" ? /正文全量|全量留存/ : /正文采样 25%/)
          .first(),
      ).toBeVisible();
    }
    await configure("25");
    await withKey(customer, async (key) => {
      const run = async (i: number) => {
        const res = await page.request.post("/v1/chat/completions", {
          headers: { Authorization: "Bearer " + key },
          data: {
            model,
            messages: [{ role: "user", content: "Check-" + tag + "-" + i }],
            max_tokens: 1,
          },
        });
        expect(res.status()).toBe(200);
      };
      try {
        for (let i = 0; i < 24; i++) await run(i);
      } finally {
        await configure("100");
      }
      await run(24);
      console.log("sample-marker", tag);
    });
  } finally {
    await checker.close();
    await customer.close();
  }
});

test("登录客户可筛选实际商品、复制名称与试算，未登录不可见", async ({
  page,
}) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "模型广场" })).toBeVisible();
  await expect(page.getByTitle("复制模型名 " + model)).toHaveCount(0);
  await enter(page, "models");
  await expect(page.getByTitle("复制模型名 " + model)).toBeVisible();
  await button(page, "对话").click();
  await page.getByLabel("搜索模型").fill("missing-" + runId());
  await expect(page.getByTitle("复制模型名 " + model)).toHaveCount(0);
  await button(page, "清空筛选").click();
  await page.getByLabel("搜索模型").fill(model);
  await page.getByTitle("复制模型名 " + model).click();
  await expect
    .poll(() => page.evaluate(() => navigator.clipboard.readText()))
    .toBe(model);
  await button(page, "费用试算").click();
  const quote = page.getByText(/预估费用 ¥/);
  await expect(quote).toBeVisible();
  const before = await quote.innerText();
  await page
    .locator("label")
    .filter({ hasText: "输入 token" })
    .locator("input:visible")
    .fill("8000");
  await page.keyboard.press("Tab");
  await expect(quote).not.toHaveText(before);
  await button(page, "收起试算").click();
});
