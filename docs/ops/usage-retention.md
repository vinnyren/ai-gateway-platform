# 用量明细留存与升级

客户调用由网关生成预扣号 `hold_id`。客户端可以重复使用 `call_id`，同一天、同一组织也可能同号。查账时从 PostgreSQL 的 `usage_record.settle_key`（`usage:<hold_id>`）定位交易，并核对 `customer_org_id`。

## 既有环境升级

1. 先暂停旧版 `prune-usage-records` 和 `archive-usage`，确认没有旧任务仍在运行。旧清理程序只检查调用号，升级后也不能恢复运行旧版本。若有未完成的归档，保留暂存分区。
2. 在新 worker 镜像中执行 `python -m portal_worker migrate-clickhouse`。Helm 的 `migrate-clickhouse` Job 执行同一命令。迁移 0008 和 0009 给 `usage_event` 和 `usage_event_archiving` 添加 `hold_id` 并扩展排序键。0010 给 `usage_archive_call` 添加 `principal_id` 与 `hold_id` 并扩展排序键。三步均可重试。旧行新增字段读为空串。
3. 在用量库核对下列查询。多副本环境要检查每个副本。明细表与暂存表的排序键必须一致，末列为 `hold_id`。归档索引的排序键应为 `call_id, principal_id, hold_id`。
4. 切换至新版 worker 和门户清理任务。确认新增客户结算的明细包含预扣号，金额与 PG 相符。恢复新版归档，确认暂存分区已处理，再恢复新版清理。旧 worker 在切换期间写入的无预扣号明细按旧数据处理。若回滚应用，保持旧归档和清理任务暂停。

```sql
SELECT name, sorting_key
FROM system.tables
WHERE database = currentDatabase()
  AND name IN ('usage_event', 'usage_event_archiving', 'usage_archive_call')
ORDER BY name
```

网关与 worker 也需要更新到包含新版 `gw_contracts.billing_state` 的镜像。余额预扣保存北京时间的日、月字段，限额启用时重建在途计数。新版 worker 遇到旧网关缺少这些字段的在途余额预扣时，按原预扣时间补齐。套餐用量单独计数。

## 清理告警排查

`prune-usage-records` 默认检查 90 天前的明细，仍有效的套餐用量继续留在 PG。每批仅删除能逐笔证明已留存的行。无法证明的记录保留在 PG，任务返回非零，日志记录总数和最多 5 个结算键样本。

1. 用样本在 PG 核对 `hold_id`、`settle_key`、组织和发生时间。缺少预扣号、结算键与预扣号不符时保留原行。无样本但任务失败时，先检查迁移版本和 ClickHouse 连接。
2. 在 ClickHouse 用参数绑定下列查询，`org` 为客户组织 UUID，`hold` 为非空网关预扣号。明细的 `bill_micros` 为零可以表示套餐支付，空值表示缺少结算金额。正在归档的分区可能只在暂存表中，等归档成功后再运行清理。
3. 若仅命中归档索引，按 `month` 在 `usage_archive` 查找应核对的所有 `prefix`。迟到事件可能产生多个前缀。新版在归档时刻之后附加随机批次号，避免同一秒补归档时覆盖已核验的对象。旧前缀仍按元数据读取。按各自的 `manifest.json` 校验每日文件解压后的 SHA-256 和行数，再按组织与预扣号核对明细。
4. 旧数据如果只剩调用号，无法据此证明是哪一笔结算。保留 PG 原始记录，排查事件流、历史备份和已验证的归档文件。禁止根据同号或同日自动填入预扣号。旧版表合并或已清理的数据不会由迁移自动恢复。

```sql
SELECT call_id, occurred_at, bill_micros, price_version
FROM usage_event FINAL
PREWHERE principal_kind = 'customer_org'
  AND principal_id = {org:String} AND hold_id = {hold:String}
WHERE bill_micros IS NOT NULL;

SELECT call_id, month
FROM usage_archive_call FINAL
WHERE principal_id = {org:String} AND hold_id = {hold:String};
```
