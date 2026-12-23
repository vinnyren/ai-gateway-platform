-- 只读核对本轮隔离门户库。金额以微元计，外部系统收付不在此查询范围内。
WITH billing AS (
 SELECT u.call_id,u.succeeded,u.unpriced,u.usage,u.bill_micros,u.cost_micros,u.ledger_txn_id,
 u.settle_key=t.idempotency_key AND u.customer_org_id=t.customer_org_id AND t.kind='consumption'
 AND (select sum(amount_micros) from ledger_entry e where e.txn_id=t.id)=0
 AND (select sum(amount_micros) from ledger_entry e where e.txn_id=t.id and amount_micros>0)=u.bill_micros AS ok
 FROM usage_record u left join ledger_txn t ON t.id=u.ledger_txn_id
)
SELECT json_build_object(
'usage', (select json_build_object('records',count(*),'distinct_calls',count(distinct call_id),'transactions',count(distinct ledger_txn_id),'matched',count(*) filter(where ok and succeeded and not unpriced),'cost_micros',sum(cost_micros),'billed_micros',sum(bill_micros),'input',sum((usage->>'input_tokens')::int),'output',sum((usage->>'output_tokens')::int),'cache_read',sum((usage->>'cache_read_tokens')::int)) from billing),
'personal_calls',(select count(*) from usage_record u join channel c on (c.id::text=u.channel_id or c.name=u.channel_id or c.model=u.model) where c.personal_connection_id is not null),
'empty_holds',(select count(*) from closing_hold),
'ledger',(select json_object_agg(kind,n) from (select kind,count(*) n from ledger_txn group by 1) a),
'tasks',(select json_object_agg(task,exit_code) from maintenance_run),
'channel_setup',(select json_object_agg(model_kind,n) from (select model_kind,count(*) n from channel group by 1) a),
'audit',(select count(*) from audit_log),
'departments',(select count(*) from department),
'approvals',(select count(*) from approval),
'point_events',(select count(*) from point_txn),
'pending_unmatched',(select count(*) from ledger_txn t where t.kind='consumption' and not exists (select 1 from usage_record u where t.id=u.ledger_txn_id))
);
