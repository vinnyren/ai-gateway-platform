import { jsx as _jsx, jsxs as _jsxs } from "react/jsx-runtime";
import { Layout, Menu, Result } from "antd";
import { Link, Navigate, Route, Routes } from "react-router-dom";
import { enabledConsoles } from "./consoles";
// TODO(P1)：从品牌配置读取功能开关
const consoles = enabledConsoles(true);
export function App() {
    return (_jsxs(Layout, { style: { minHeight: "100vh" }, children: [_jsx(Layout.Header, { children: _jsx(Menu, { theme: "dark", mode: "horizontal", items: consoles.map((c) => ({ key: c.key, label: _jsx(Link, { to: c.path, children: c.title }) })) }) }), _jsx(Layout.Content, { style: { padding: 24 }, children: _jsxs(Routes, { children: [consoles.map((c) => (_jsx(Route, { path: `${c.path}/*`, element: _jsx(Result, { title: c.title }) }, c.key))), _jsx(Route, { path: "*", element: _jsx(Navigate, { to: consoles[0].path, replace: true }) })] }) })] }));
}
