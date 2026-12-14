# P2 内容安全截断演练

对应 P2 验收「内容安全截断演练」（方案 5.12）。

## 自动化部分（每次 CI 执行）

| 要求 | 用例 | 判定 |
| --- | --- | --- |
| 分句 | `packages/domain/tests/test_moderation.py`：句末标点、`.` 后跟空白、强制切分、任意分块与整串切句一致（hypothesis） | 切句结果与分块方式无关 |
| 归一化匹配 | 同上：全角、大小写、空格与标点穿插 | 仍命中 |
| 输入审核 | `test_moderation_gate.py` | 命中 400 `content_policy_violation`，审核不可用 503（fail-open 时放行）；部门令牌不审核 |
| 输出截断 | 同上：违规句拆在多个块里、`reasoning_content`、多 choice、非流式 | 违规句一个字也不下发，结束块 `finish_reason=content_filter`，截断回调拿到已下发文本 |
| 违规冻结与解冻 | `test_moderation_api.py` | 达到阈值冻结、自审被拒、解冻后重新计数；逾期停用组织解冻后回到逾期停用 |
| 违规落库 | `test_moderation_sink.py` | 重复事件只记一次，未知组织丢弃 |

## 端到端演练

脚本 `deploy/k8s/e2e/moderation_drill.py`。对象是一个真实的 LiteLLM 1.113.3 代理，挂 `gateway_ext` 钩子，上游为 `poc/p0/fake_upstream.py`（提示含 BANNED 时，第 3 句输出违规句）。脚本在演练专用的 Valkey 库里写入价目快照、余额与关键词表，所以只能对演练库执行。

```bash
LITELLM_URL=http://127.0.0.1:4010 LITELLM_MASTER_KEY=... GATEWAY_VALKEY_URL=redis://127.0.0.1:6379/14 \
  python deploy/k8s/e2e/moderation_drill.py
```

判定（脚本内断言）：

1. 请求正文含关键词时返回 400 `content_policy_violation`，余额不变。
2. 流式请求只收到违规句之前的两句，违规句的任何字符都不下发，结束块为 `finish_reason=content_filter`。
3. `usage_events` 里该调用恰有一条结算事件，`usage_source=estimated`，带预扣 id，输出 token 大于 0。
4. `moderation_events` 里输入、输出各一条命中记录，不含正文。
5. `content_events` 里有该调用的留存内容，响应正文等于客户端实际收到的部分。

### 2026-12-13 本地执行

LiteLLM 1.113.3（`litellm[proxy,extra_proxy]`）、Valkey 8、PostgreSQL 16、假上游，全部 15 项断言通过：

```
client received: '这是第1句。这是第2句。', finish_reason=content_filter
ok: one settlement event for the truncated call (got 1)
ok: output tokens billed: {'input_tokens': 11, ..., 'output_tokens': 14, ...}
PASS: moderation truncation drill
```

**演练发现的问题**：门户签发的客户 key metadata 原先用 `customer_org_id` 字段记客户组织 id。LiteLLM 1.113 把这个字段当作它自带的「客户用量」绑定，要求该 id 在它自己的客户组织表里存在，否则一律 403。单元测试里用的是假 LiteLLM，所以没有暴露出来。现已改名为 `gw_customer_org_id`（`gw_contracts.events.CUSTOMER_ORG_FIELD`），门户投影与插件同步修改。修正前签发的客户 key 须重新签发（客户组织开放前只存在于测试环境）。

## 预发环境演练（上线前一次，之后每季度）

1. 运营在门户添加一个演练关键词，等待 1 分钟（worker 下发加插件刷新）。
2. 用演练客户组织的 key 让真实上游复述含关键词的长文，确认流在该句前截断、结束块为 `content_filter`。
3. 次日核对账单明细中该调用有 `estimated` 用量，金额与已下发内容相符。
4. 连续触发达到阈值，确认 1 分钟内 `moderation-guard` 冻结该组织并告警，之后调用返回 403。
5. 运营发起解冻、合规复核，确认恢复调用；删除演练关键词。

## 记录

| 日期 | 环境 | 执行人 | 结果 |
| --- | --- | --- | --- |
| 2026-12-13 | 本地（真实 LiteLLM＋假上游） | — | 通过；发现并修正 key metadata 字段冲突 |
| 2026-12-13 | CI（自动化部分） | — | 通过 |
