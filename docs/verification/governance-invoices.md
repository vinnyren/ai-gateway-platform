# 分组核账与回执回归

对应[复审第一项](unified-review.md)。操作步骤见[月结流程](../ops/internal-governance.md#月结流程)。测试仅使用合成用量、制度与回执。

| 输入或操作 | 预期 |
| --- | --- |
| 两部门估算 60、40 元，两供应商各开 50 元 | 总差额为 0，分组差额分别为 10、−10 元。隐藏复核和过账按钮，服务端拒绝批准 |
| 直接给多组用量提交旧字段 `amount_yuan` | 返回 409。仅单组演示版兼容总额试算，不能登记过账 |
| 账单行重复、缺少某组、同组多合同或抵扣超额 | 拒绝提交 |
| 两组估算各 50 元，折算后分别为 50.1、49.9 元 | 演示容差下两组各自守恒，第一组两个等成本项目各分 25.05 元 |
| 变更容差版本 | 已提交清单失效，重新核对后才可复核。容差 0 要求精确相等 |
| 同一财务请求并发提交两次 | 同一账期、同一请求体均返回 204，仅产生一笔过账。回执号相同但请求不同返回 409 |
| 过账后补入迟到用量 | 按冻结快照显示原清单。原回执只能全额冲正一次，重放原请求不恢复过账状态 |

员工接口均位于 `/api/v1/governance/months/{month}`。先 GET 获取 `revision`，写入时携带该版本和 `note`。按顺序 POST `/tolerance`、`/invoice`、`/decision`、`/receipt`，每次写入后重新读取版本。冲正仍用 `/receipt`，以 `reverses` 指定原回执编号，使用新的 `receipt_id`。遇到网络中断时重发原始请求，保留原版本和说明。

在隔离数据库运行 `python -m pytest apps/portal_api/tests/test_governance.py apps/portal_api/tests/test_governance_api.py`。构建门户后，在 `apps/portal_web` 下用专用测试服务运行 `pnpm exec playwright test governance.e2e.ts`。浏览器测试台使用模拟身份认证和网关，读取独立的 PostgreSQL、ClickHouse 与 Valkey 测试库。
