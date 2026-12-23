import { expect } from "@playwright/test";
import { test, enter, model } from "./durable-helpers";
import { button, close, open, row, runId, submit } from "./staff-helpers";

for (const replace of [false, true])
  test(
    replace
      ? "双节点在途吊销并换发，旧钥失效、新钥两端可用"
      : "同一令牌保留已受理流，紧急吊销后两个节点拒绝新请求",
    async ({ page }) => {
      const peer = process.env.TEST_SECOND_GATEWAY;
      if (!peer || !/^http:\/\/127\.0\.0\.1:\d+$/.test(peer))
        throw Error("副本须为本机隔离实例");
      await enter(page, "tokens");
      const name = "stream-" + runId();
      await page.getByLabel("名称", { exact: true }).fill(name);
      await button(page, "签发").click();
      const issued = page.getByRole("dialog", { name: "令牌已签发" });
      const key = (await issued.locator("code").innerText()).trim();
      await close(issued);
      const call = (url: string, long = false, credential = key) =>
        page.request.post(url + "/v1/chat/completions", {
          headers: { Authorization: "Bearer " + credential },
          data: {
            model,
            stream: true,
            temperature: 0,
            max_tokens: long ? 1024 : 4,
            messages: [
              {
                role: "user",
                content: long
                  ? "Print the numbers from 1 to 1000 in order, separated by commas, with no other text. Start with 1, 2, 3, 4, 5, 6, 7, 8, 9, 10,"
                  : "hi",
              },
            ],
          },
          timeout: 60000,
        });
      let revoked = false;
      const successor = "successor-" + runId();
      try {
        // 先在副本完成一次鉴权，保证吊销前副本已有该令牌的鉴权缓存。
        expect((await call(peer)).status()).toBe(200);
        const recent = await open(
          row(page, name),
          "监测与应急",
          "监测与应急 · " + name,
        );
        await expect(recent).toContainText("近七天影响面");
        await expect(async () => {
          await button(recent, "重新核对").click();
          await expect(recent).toContainText(/[1-9]\d* 次调用 ·/, {
            timeout: 1200,
          });
        }).toPass({ timeout: 18000 });
        const impact = recent;
        let ended = false;
        const running = call("", true).finally(() => {
          ended = true;
        });
        await expect(async () => {
          await button(impact, "重新核对").click();
          await expect(impact).toContainText("在途请求 1", { timeout: 200 });
        }).toPass({ intervals: [50, 100], timeout: 4500 });
        const confirm = await open(
          impact,
          replace ? "立即吊销并换发" : "泄露紧急吊销",
        );
        if (replace) await confirm.getByLabel("应急换发名称").fill(successor);
        const label = confirm.locator("label").filter({
          hasText: replace ? "核对编号后四位" : "输入令牌 ID 后四位",
        });
        const suffix = (await label.innerText()).trim().slice(-4);
        await label.locator("input").fill(suffix);
        expect(ended).toBe(false);
        const start = Date.now();
        await submit(confirm, undefined, replace ? "无宽限换发" : "立即吊销");
        revoked = true;
        const denied = await Promise.all([call(""), call(peer)]);
        const elapsed = Date.now() - start;
        expect(denied.map((r) => r.status())).toEqual([401, 401]);
        expect(elapsed).toBeLessThan(5000);
        const result = await running;
        expect(result.status()).toBe(200);
        expect((await result.text()).includes("[DONE]")).toBeTruthy();
        if (replace) {
          const fresh = (await impact.locator("code").innerText()).trim();
          expect(fresh.startsWith("sk-") && fresh !== key).toBe(true);
          await button(impact, "已安全保存").click();
          const ok = await Promise.all([
            call("", false, fresh),
            call(peer, false, fresh),
          ]);
          expect(ok.map((r) => r.status())).toEqual([200, 200]);
        }
        console.log(
          "INFLIGHT 1, NODES 2, DENY ms",
          elapsed,
          "stream completed",
          result.headers()["x-request-id"] ||
            result.headers()["x-litellm-call-id"],
        );
      } finally {
        if (!revoked || replace) {
          await page.goto("/admin/my/tokens");
          await button(row(page, revoked ? successor : name), "吊销").click();
          await button(page, "吊销").last().click();
        }
      }
    },
  );
