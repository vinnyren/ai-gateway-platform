# P1 调用内容加密销毁演练

对应 P1 验收「内容加密销毁演练」（方案 5.13、ADR-0016）。演练只针对一个专门新建的部门，
走与每日 `shred-content` 任务相同的代码路径，用 `--as-of` 把「今天」设到留存期满之后，
使该部门当天的内容提前到期。

## 步骤与判定

脚本：`deploy/k8s/e2e/content_shred_drill.py`（在 portal-api Pod 内执行，读取 Pod 的 `PORTAL_*` 配置）。

| 步骤 | 做法 | 通过条件 |
| --- | --- | --- |
| 1. 产生内容 | 新建演练部门（留存开启）、员工与令牌，经 LiteLLM 发一次带随机标记的调用 | 调用 200 |
| 2. 确认可恢复 | 等 portal_worker 把内容加密写入对象存储，用当日数据密钥解开 | 180 秒内出现对象，解密内容含标记 |
| 3. 销毁 | `python -m portal_api.maintenance shred-content --as-of <留存期满后> --department <演练部门>` | 退出码 0 |
| 4. 核对 | 查 `content_key`、对象存储、审计 | 包裹密钥置空、`destroyed_at`/`purged_at` 有值；对象已删；取不到也不会重新生成该日密钥（截留的密文无法再解密）；`content_key.destroy` 与 `content_key.purge` 两条审计带 `drill: as of …` 标注；其他主体近期密钥未被销毁 |

`--as-of` 必须与 `--department` 同时给出，CLI 拒绝单独使用，避免误销毁全部内容。

## 生产环境执行

```bash
kubectl -n <ns> exec -i deploy/<release>-gateway-platform-portal-api -- python - < deploy/k8s/e2e/content_shred_drill.py
```

演练部门、员工与令牌会留在门户中（名称前缀 `e2e-销毁演练-`），演练后由管理员吊销令牌。
如需演练真实部门的某一天，直接执行第 3 步的命令（不跑脚本），并事先走内部审批。

## 记录

| 日期 | 环境 | 结果 |
| --- | --- | --- |
| 2026-12-13 | 本地：LiteLLM 1.113.3（派生镜像同配置、gateway_ext 插件）、portal_worker、PostgreSQL 17、Valkey、SeaweedFS 4.57 | 通过：1 个对象，`keys_destroyed=1 days_purged=1 objects_deleted=1`，四项核对全部通过 |
| 每次 CI | kind 端到端（`deploy/k8s/e2e/run.sh`「内容加密销毁演练」一步） | 见 CI「K8s 端到端（kind）」任务日志 |

## 已知限制

- 数据库备份中保留的已销毁密钥，在备份过期前仍可能恢复内容（ADR-0016「Consequences」）；
  实际完成销毁的时间 = 销毁日 + 备份保留期，需在合规确认单中写明。
