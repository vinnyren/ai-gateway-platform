/** 三套控制台按角色路由区分（方案 2.2）。白牌实例关闭内控后台（ADR-0003）。 */
export type ConsoleKey = "operations" | "internal-control" | "customer";

export interface ConsoleDef {
  key: ConsoleKey;
  path: string;
  title: string;
}

export const CONSOLES: readonly ConsoleDef[] = [
  { key: "operations", path: "/ops", title: "运营后台" },
  { key: "internal-control", path: "/control", title: "内控后台" },
  { key: "customer", path: "/console", title: "客户控制台" },
];

export function enabledConsoles(internalControlEnabled: boolean): ConsoleDef[] {
  return CONSOLES.filter((c) => internalControlEnabled || c.key !== "internal-control");
}
