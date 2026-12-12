import { Layout, Menu, Result } from "antd";
import { Link, Navigate, Route, Routes } from "react-router-dom";

import { enabledConsoles } from "./consoles";

// TODO(P1)：从品牌配置读取功能开关
const consoles = enabledConsoles(true);

export function App() {
  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Layout.Header>
        <Menu
          theme="dark"
          mode="horizontal"
          items={consoles.map((c) => ({ key: c.key, label: <Link to={c.path}>{c.title}</Link> }))}
        />
      </Layout.Header>
      <Layout.Content style={{ padding: 24 }}>
        <Routes>
          {consoles.map((c) => (
            <Route key={c.key} path={`${c.path}/*`} element={<Result title={c.title} />} />
          ))}
          <Route path="*" element={<Navigate to={consoles[0].path} replace />} />
        </Routes>
      </Layout.Content>
    </Layout>
  );
}
