#!/usr/bin/env bash
# 只在新建的临时实例内操作。全量物理备份之后创建两笔隔离分录，只允许回放到第一笔。
set -euo pipefail
cd "$(dirname "$0")/../.."
start=$SECONDS
export POSTGRES_PASSWORD
POSTGRES_PASSWORD=$(openssl rand -hex 24)
id=$(docker run --rm -d --pull never -p 127.0.0.1::5432 -e POSTGRES_PASSWORD \
  --tmpfs /var/lib/postgresql/data --tmpfs /tmp:mode=1777 postgres:17-alpine \
  -c archive_mode=on -c 'archive_command=mkdir -p /tmp/wal && cp %p /tmp/wal/%f')
trap 'docker stop -t 2 "$id" >/dev/null' EXIT
port=$(docker port "$id" 5432/tcp | head -1 | cut -d: -f2)
[[ "$port" =~ ^[0-9]+$ ]]
for i in {1..45}; do
  if docker exec "$id" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
  sleep 1
done
PORTAL_DATABASE_URL="postgresql+asyncpg://postgres:${POSTGRES_PASSWORD}@127.0.0.1:$port/postgres" \
  .venv/bin/alembic -c apps/portal_api/alembic.ini upgrade head >&2
docker exec -i -u postgres "$id" sh -es >&2 <<'SH'
set -e
psql -v ON_ERROR_STOP=1 -c "INSERT INTO ledger_account(code) VALUES ('drill_debit'), ('drill_credit')"
pg_basebackup -U postgres -D /tmp/base -X stream -c fast
pg_verifybackup /tmp/base
for marker in included excluded; do
  psql -v ON_ERROR_STOP=1 <<SQL
BEGIN;
INSERT INTO ledger_txn(id,kind,idempotency_key,actor,memo)
VALUES (gen_random_uuid(),'adjustment','$marker','isolated-drill','');
INSERT INTO ledger_entry(txn_id,account_id,amount_micros)
SELECT t.id,a.id, CASE WHEN a.code='drill_debit' THEN 8000000 ELSE -8000000 END
FROM ledger_txn t CROSS JOIN ledger_account a WHERE t.idempotency_key='$marker'
AND a.code IN ('drill_debit','drill_credit');
COMMIT;
SQL
  if [ "$marker" = included ]; then
    psql -v ON_ERROR_STOP=1 -c "SELECT pg_create_restore_point('ledger_checkpoint')"
  fi
done
psql -c 'SELECT pg_switch_wal()'
test "$(psql -Atc 'SELECT count(*) FROM ledger_txn')" = 2
for i in $(seq 1 40); do
  if [ -n "$(find "$PGDATA/pg_wal/archive_status" -name '*.ready' -print -quit)" ]; then sleep 1; else break; fi
done
cat >> /tmp/base/postgresql.auto.conf <<'END'
restore_command = 'cp /tmp/wal/%f %p'
recovery_target_name = 'ledger_checkpoint'
recovery_target_action = 'promote'
archive_mode = off
listen_addresses = ''
port = 5559
unix_socket_directories = '/tmp'
END
touch /tmp/base/recovery.signal
pg_ctl -D /tmp/base -l /tmp/replay.log -w -t 60 start || { cat /tmp/replay.log; exit 1; }
export PGHOST=/tmp PGPORT=5559
for i in $(seq 1 30); do
  if [ "$(psql -Atc 'SELECT pg_is_in_recovery()')" = f ]; then break; fi
  sleep 1
done
test "$(psql -Atc 'SELECT pg_is_in_recovery()')" = f
test "$(psql -Atc 'SELECT idempotency_key FROM ledger_txn')" = included
test "$(psql -Atc 'SELECT count(*),sum(amount_micros),sum(abs(amount_micros)) FROM ledger_entry')" = '2|0|16000000'
test "$(psql -Atc "SELECT count(*) FROM ledger_account a WHERE balance_micros<>(SELECT coalesce(sum(amount_micros),0) FROM ledger_entry e WHERE e.account_id=a.id)")" = 0
pg_ctl -D /tmp/base stop
SH
printf '{"at":"%s","engine":"PostgreSQL 17","seconds":%d,"backup_verified":true,"before":2,"after":1,"entries":2,"difference":0,"target":"ledger_checkpoint"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$((SECONDS-start))"
