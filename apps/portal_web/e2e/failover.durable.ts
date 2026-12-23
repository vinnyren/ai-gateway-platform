import { once } from "node:events";
import { spawn, type ChildProcess } from "node:child_process";
import { expect } from "@playwright/test";
import { button, login, open, row, runId, submit } from "./staff-helpers";
import { test, model, channel, withKey } from "./durable-helpers";

// Only a child owned by this test may be stopped. Register this local replica
// through the channel, pricing and publication UI before running the drill.
test("最低价自托管节点实停、转移、半开后再熔断及人工处置", async ({
  page,
  browser,
  baseURL,
}) => {
  test.setTimeout(110000);
  const weight = process.env.TEST_BREAKER_GGUF,
    file = process.env.TEST_PROXY_KEY_FILE;
  const url = "http://127.0.0.1:19897";
  if (
    !weight ||
    !file ||
    process.env.TEST_PROXY_LISTENER !== "http://host.docker.internal:19897/v1"
  )
    throw Error("需要隔离故障节点");
  let child: ChildProcess | undefined;
  const start = async () => {
    child = spawn(
      "llama-server",
      [
        "-m",
        weight,
        "--host",
        "127.0.0.1",
        "--port",
        "19897",
        "--api-key-file",
        file,
        "--no-webui",
        "--alias",
        process.env.E2E_WEIGHT_ALIAS || "qwen2.5-0.5b-instruct",
        "--jinja",
        "-c",
        "4096",
        "-np",
        "1",
        "-t",
        "3",
      ],
      { stdio: "ignore" },
    );
    await expect
      .poll(
        async () => (await fetch(url + "/health").catch(() => null))?.status,
        { timeout: 30000 },
      )
      .toBe(200);
    expect(child.exitCode).toBeNull();
  };
  const stop = async () => {
    if (child && child.exitCode === null && child.signalCode === null) {
      const done = once(child, "exit");
      child.kill("SIGTERM");
      await done;
    }
    child = undefined;
  };
  const second = await browser.newPage({ baseURL });
  const customer = await browser.newPage({ baseURL });
  try {
    await start();
    await login(page, "admin", "/admin/routing");
    await login(second, "admin2", "/admin/routing");
    await button(page, "编辑策略").click();
    await page.getByLabel("默认策略").selectOption("cost-based-routing");
    await page.getByLabel("会话亲和").uncheck();
    await page.getByLabel("按近期故障调整重试率").uncheck();
    await page.getByLabel("默认选路档位").selectOption("economy");
    await page.getByLabel("质量底线（分）").fill("0");
    for (const label of ["移除评分", "移除选路规则"])
      while (await button(page, label).count())
        await button(page, label).first().click();
    for (const [key, value] of [
      ["共享熔断故障率", "50"],
      ["熔断样本数", "2"],
      ["冷却时长（秒）", "8"],
      ["同组重试次数", "2"],
      ["允许失败次数", "10"],
      ["跨渠道总尝试上限", "4"],
    ])
      await page.getByLabel(key).fill(value);
    const note = "实停转移 " + runId();
    await page.getByLabel("变更原因").fill(note);
    await button(page, "运行仿真").click();
    await button(page, "提交审批").click();
    await expect(button(page, "撤回变更")).toBeVisible();
    await second.reload();
    await expect(
      second.getByRole("article").filter({ hasText: note }),
    ).toBeVisible();
    await submit(
      await open(second, "批准并发布"),
      "仅限实停隔离实例",
      "确认发布",
    );
    await expect(second.getByText("回读一致", { exact: true })).toBeVisible();
    const state = async (expected: string) => {
      await expect(async () => {
        await page.goto("/admin/routing");
        const table = page.getByRole("table").filter({ hasText: "最近熔断" });
        await expect(row(table, channel).getByRole("cell").nth(1)).toHaveText(
          expected,
          { timeout: 900 },
        );
      }).toPass({ timeout: 13000, intervals: [250, 500, 900] });
    };
    await second.goto("/admin/runtime");
    const duty = second.locator("details").filter({
      has: second.locator("summary").filter({ hasText: "值班与回执" }),
    });
    await duty.locator("summary").click();
    await button(duty, "刷新回执").click();
    const routingRow = () =>
      row(page.getByRole("table").filter({ hasText: "最近熔断" }), channel);
    // 隔离节点可能在上轮故障中断后仍锁定。只能从工单处置，不能清缓存跳过。
    await page.goto("/admin/routing");
    await expect(routingRow()).toBeVisible();
    if (
      (await routingRow().getByRole("cell").nth(1).innerText()) ===
      "熔断（需人工）"
    ) {
      await routingRow().getByRole("link", { name: "查看工单" }).click();
      const pending = page
        .getByRole("region", { name: "渠道预案与工单" })
        .getByRole("article")
        .filter({ hasText: "共享熔断器假恢复" })
        .filter({ has: button(page, "处理工单") });
      await submit(
        await open(pending, "处理工单"),
        "专用节点已重启，继续受控探测",
      );
      await state("半开待探测");
    }
    await withKey(customer, async (key) => {
      const send = async () => {
        const response = await customer.request.post("/v1/chat/completions", {
          headers: { Authorization: "Bearer " + key },
          data: {
            model,
            max_tokens: 5,
            messages: [{ role: "user", content: "Say OK " + runId() }],
          },
        });
        expect(response.headers()["x-gateway-simulated"]).toBeUndefined();
        const id =
          response.headers()["x-request-id"] ||
          response.headers()["x-litellm-call-id"];
        console.log("REAL", response.status(), id);
        expect(response.status()).toBe(200);
        expect((await response.json()).usage.total_tokens).toBeGreaterThan(0);
      };
      // 新启动时可能仍在上次摘除窗口内，等冷却结束后用实际请求预热。
      let recovered = 0;
      await expect(async () => {
        await send();
        const report = page.waitForResponse(
          (r) => new URL(r.url()).pathname === "/api/v1/routing",
        );
        await page.goto("/admin/routing");
        recovered = Date.parse(
          (await (await report).json()).circuits[channel].recovered,
        );
        const table = page.getByRole("table").filter({ hasText: "最近熔断" });
        await expect(row(table, channel).getByRole("cell").nth(1)).toHaveText(
          "正常",
          { timeout: 900 },
        );
      }).toPass({ timeout: 30000, intervals: [1000, 2000] });
      // 上次若停在半开，首个成功只负责重置窗口，需再预热一条样本。
      await send();
      // 10 分钟内重复演练时，再次停机本身就是假恢复。
      for (
        let round = Date.now() - recovered < 600000 ? 2 : 1;
        round <= 2;
        round++
      ) {
        await stop();
        const begin = Date.now();
        await send();
        await state(round === 1 ? "熔断" : "熔断（需人工）");
        const delay = Date.now() - begin;
        expect(delay).toBeLessThanOrEqual(10000);
        console.log("REMOVED", round, delay, "ms");
        if (round === 2) {
          await routingRow().getByRole("link", { name: "查看工单" }).click();
          const desk = page.getByRole("region", { name: "渠道预案与工单" });
          const order = desk
            .getByRole("article")
            .filter({ hasText: "共享熔断器假恢复" })
            .filter({ has: button(page, "处理工单") });
          await expect(order).toHaveCount(1, { timeout: 5000 });
          const text = await order.innerText();
          const opened = Number(/circuit:(\d+)/.exec(text)?.[1]);
          expect(opened).toBeGreaterThanOrEqual(Math.floor(begin / 1000) - 1);
          const ticket = /#(\d+)/.exec(text)?.[1];
          expect(ticket).toBeTruthy();
          const elapsed = Date.now() - begin;
          expect(elapsed).toBeLessThan(5000);
          await button(duty, "刷新回执").click();
          await expect(
            duty
              .getByRole("article")
              .filter({ hasText: "渠道工单 #" + ticket })
              .first(),
          ).toContainText("P1");
          console.log(
            "MANUAL",
            ticket,
            "UI ms",
            elapsed,
            "DUTY ms",
            Date.now() - begin,
          );
          await send();
          await start();
          // 冷却后即使故障进程已恢复也不可回切。用另一个角色的界面重新回读。
          await expect
            .poll(() => Date.now() - begin, { timeout: 13000 })
            .toBeGreaterThan(8500);
          await send();
          await second.goto("/admin/routing");
          const table = second
            .getByRole("table")
            .filter({ hasText: "最近熔断" });
          await expect(row(table, channel)).toContainText("熔断（需人工）");
          const resolution = "核对备用渠道与恢复节点 " + runId();
          await submit(await open(order, "处理工单"), resolution);
          await expect(desk).toContainText(resolution);
          await expect(
            desk.getByRole("article").filter({ hasText: "circuit:" + opened }),
          ).toHaveCount(1);
        } else {
          await send();
          await start();
        }
        await state("半开待探测");
        await send();
        await state("正常");
        await send();
      }
    });
    // 测试进程退出前先从投影摘除，避免后续验收被故意停机的渠道污染。
    await page.goto("/admin/channels");
    const channelRow = row(page, channel);
    await submit(await open(channelRow, "停用"), "隔离熔断演练结束");
    await expect(button(channelRow, "启用")).toBeVisible();
  } finally {
    await stop();
    await second.close();
    await customer.close();
  }
});
