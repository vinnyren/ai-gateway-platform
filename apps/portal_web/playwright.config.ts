/**
 * 前端端到端测试（上线准备 R-3）。测试台 tools/e2e/harness.py 在一个源站上提供真实的门户后端、
 * 构建产物（先 pnpm build）、模拟 OIDC 与网关调用入口；需要 PostgreSQL、Valkey、ClickHouse。
 */
import { defineConfig, devices } from "@playwright/test";

const port = Number(process.env.E2E_PORT ?? 8790);
const baseURL = `http://localhost:${port}`;

export default defineConfig({
  testDir: "e2e",
  testMatch:
    process.env.E2E_VERIFY_LOCAL === "durable"
      ? "*.durable.ts"
      : process.env.E2E_VERIFY_LOCAL === "ledger"
        ? "*.ledger.ts"
        : process.env.E2E_VERIFY_LOCAL === "1"
          ? "*.local.ts"
          : process.env.E2E_EMPTY === "1"
            ? "*.empty.ts"
            : process.env.E2E_RECOVERY === "1"
              ? "*.recovery.ts"
              : process.env.E2E_WHITE_LABEL === "1"
                ? "*.white.ts"
                : "*.e2e.ts",
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL,
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        ...(process.env.PW_SYSTEM_CHROME ? { channel: "chrome" } : {}),
      },
    },
  ],
  webServer:
    process.env.E2E_VERIFY_LOCAL === "durable"
      ? undefined
      : {
          command: `uv run python ../../tools/e2e/harness.py --port ${port}`,
          url: `${baseURL}/healthz`,
          reuseExistingServer: !process.env.CI,
          timeout: 180_000,
          stdout: "pipe",
          stderr: "pipe",
          gracefulShutdown: { signal: "SIGTERM", timeout: 20_000 },
        },
});
