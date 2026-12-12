export const CONSOLES = [
    { key: "operations", path: "/ops", title: "运营后台" },
    { key: "internal-control", path: "/control", title: "内控后台" },
    { key: "customer", path: "/console", title: "客户控制台" },
];
export function enabledConsoles(internalControlEnabled) {
    return CONSOLES.filter((c) => internalControlEnabled || c.key !== "internal-control");
}
