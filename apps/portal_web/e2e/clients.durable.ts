import { expect } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { test, model, withKey } from "./durable-helpers";
import { exampleCode } from "../src/playground";

test("文档中心三种客户端逐字核对并执行流式请求", async ({ page, baseURL }) => {
  const cwd = process.env.TEST_SDK_DIR;
  expect(cwd).toBeTruthy();
  expect(model).toMatch(/^[a-z0-9.-]+$/);
  await withKey(page, async (key) => {
    await page.goto("/admin/my/overview");
    const desk = page.getByRole("region", { name: "开发者工具" });
    await desk.getByRole("button", { name: /文档中心/ }).click();
    await desk.getByLabel("示例模型").selectOption(model);
    for (const [language, bin, args] of [
      ["curl", "/bin/sh", ["-s"]],
      ["Python", "python", ["-"]],
      ["Node.js", "node", ["--input-type=module"]],
    ] as const) {
      await desk.getByLabel("接入语言").selectOption(language);
      const sample = exampleCode(
        baseURL + "/v1",
        { model, max_tokens: 256, temperature: 0.7 },
        language,
      );
      expect(await desk.locator("pre code").innerText()).toBe(sample);
      let answer = "";
      try {
        answer = execFileSync(bin, [...args], {
          env: {
            PATH: process.env.PATH,
            API_KEY: key,
            NO_PROXY: "localhost,127.0.0.1",
            LANG: "en_US.UTF-8",
          },
          cwd,
          input: sample,
          encoding: "utf8",
          timeout: 20000,
          stdio: ["pipe", "pipe", "pipe"],
        });
      } catch (ex) {
        const msg = String((ex as { stderr: string }).stderr);
        console.log(
          "failure category",
          msg
            .match(
              /(?:Error|SyntaxError|TypeError|APIConnectionError|NotFoundError|RateLimitError): [a-zA-Z0-9 ._:-]{0,58}/g,
            )
            ?.map((t) => t.replace(/sk-.*/, "***")),
          msg.match(/ERR_[A-Z_]+/g),
        );
        throw Error(language + " 调用失败");
      }
      expect(answer.trim().length).toBeGreaterThan(0);
      if (language === "curl")
        expect(
          answer.includes("[DONE]") && answer.includes("total_tokens"),
        ).toBe(true);
      console.log("sdk", language, answer.length);
    }
  });
});
