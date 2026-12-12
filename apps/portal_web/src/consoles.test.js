import { describe, expect, it } from "vitest";
import { enabledConsoles } from "./consoles";
describe("enabledConsoles", () => {
    it("包含全部三套控制台", () => {
        expect(enabledConsoles(true).map((c) => c.key)).toEqual([
            "operations",
            "internal-control",
            "customer",
        ]);
    });
    it("白牌实例关闭内控后台", () => {
        expect(enabledConsoles(false).map((c) => c.key)).not.toContain("internal-control");
    });
});
