# T08 recovery rehearsal — hand-back

- Status: **hand_back**
- Run: 2026-12-05T08:02:57Z (isolated Docker project `tf-t08`, PostgreSQL 18, `TASK_FLOW_PG_PORT=55440`, random password; no external services/credentials/remote Git).
- Baseline: `node --test` passed 55/55 (0 failed, 0 skipped).
- Scenario (2) evidence: two local `apply()` hosts contended for `task-flow:active-host`; first acquired the advisory lock and the second logged `another host holds the dispatcher lock; scheduling disabled here`. Query observed exactly one granted advisory lock (`STARTUP_ONE_LOCK=true SECOND_HOST_DISABLED=true`).
- Failure evidence: terminating the first host lock connection produced PostgreSQL error `57P01 terminating connection due to administrator command`; the process then exited 1 with Node unhandled `error` event from `node:events:505 throw er`. The plugin lock client is not given an error handler and does not recover/reacquire or safely stop on lock loss.
- Production defect: `dsh/task-flow/src/api/plugin.js` lock client created at lines 72–77; connection termination is an external contract/interface failure for host lock-loss recovery. The required safe recovery premise is false until this is fixed and regression-tested.
- Teardown: `docker compose -p tf-t08 -f docker/compose.yml down -v` completed; no container, volume, or network remains.
- Unresolved risk: do not enable release rehearsal or claim T08 ready until lock-loss handling is implemented outside this task boundary, then rerun all four failure classes plus dump/restore.

## Run 2/3 — 2026-12-05T08:20:42Z

- Started fresh `tf-t08` (`docker compose -p tf-t08 -f docker/compose.yml up --pull never -d --wait --wait-timeout 30`) on loopback port 55440 with a random password, probes off and no notification recipient. Used fake DSH contexts and a fake notification sender.
- `node --test --test-timeout=25000`: 56 tests passed, 0 failed, 0 skipped. New T08 regression verifies one startup lock; `pg_terminate_backend(pid, 1000)` does not exit the process; lock is released; remounting the standby gives it the only granted lock. It does not prove fencing of work already in flight.
- `node --input-type=module` offline `flushOutbox()` probe: fake sender records acceptance and throws to simulate lost acknowledgement. First flush returns `pending`; second flush invokes `send()` again with the same UUID and reports `sent`. Sender calls: 2; no read-back. Same UUID is not proof of deduplication, and this run did not access Feishu to verify it.
- `src/delivery/outbox.js:19–38` and the `tb_tf_outbox` status contract (`migrations/0006_delivery.sql:157`) are outside this brief. The current sender exposes no receipt lookup; unknown delivery to a receiver is treated as retryable rather than parked for reconciliation.
- Further unresolved fence: `src/executor/runner.js:57–73,115–137` can continue an already-entered tick or send across an awaited boundary after `stop()`. `src/delivery/index.js:199–207,226–254` exposes no abort/fencing hook for an in-flight host stage. The plugin patch stops new ticks and route kicks after lock loss; it is not a proof that an old, already-entered generation cannot write.
- Stopped at the out-of-boundary defects. Full active-attempt recovery, lost command receipt, explicit delivery reconciliation and dump/restore manifest comparison were not completed. No artifact manifest was generated.
- EXIT trap ran `docker compose -p tf-t08 -f docker/compose.yml down -v`; Docker confirmed container, volume and network removal. No external action was enabled.

## Run 3/3 — 2026-12-05T11:24:50Z — ready

Production changes from run 2's hand-back were already present; this run edited only `test/t08-recovery.test.js` and this record. Reproduce from `dsh/task-flow` with Docker already holding `postgres:18` locally and port 55440 free:

~~~sh
set -eu
export TASK_FLOW_PG_HOST=127.0.0.1 TASK_FLOW_PG_PORT=55440
export TASK_FLOW_PG_USER=taskflow TASK_FLOW_PG_DATABASE=taskflow
TASK_FLOW_PG_PASSWORD=$(openssl rand -hex 24); export TASK_FLOW_PG_PASSWORD
export TASK_FLOW_DISPATCHER=1 TASK_FLOW_PROBES=0 TASK_FLOW_FEISHU_RECEIVER= TASK_FLOW_CHECKS='{}' TASK_FLOW_TICK_MS=40
[ -z "$(docker ps -aq --filter label=com.docker.compose.project=tf-t08)$(docker volume ls -q --filter label=com.docker.compose.project=tf-t08)$(docker network ls -q --filter label=com.docker.compose.project=tf-t08)" ] || exit 1
trap 'docker compose -p tf-t08 -f docker/compose.yml down -v' EXIT
trap 'exit 130' INT; trap 'exit 143' TERM
docker compose -p tf-t08 -f docker/compose.yml up --pull never -d --wait --wait-timeout 30
TASK_FLOW_T08_REHEARSAL=1 node --test --test-timeout=30000
~~~

- Suite: **58 passed, 0 failed, 0 skipped**. Existing `test/plain.test.js:286` reattached a confirmed execution without a new session or prompt. Existing `test/delivery.test.js:265` parked local delivery with an unknown result, kept Git HEAD unchanged on rerun, and reused the same delivery row only after explicit reconciliation. Push remained disabled.
- Lock and prompt receipt: two plugin instances, one advisory lock. The old host entered the fake prompt once and recorded the send as `sent`. `pg_terminate_backend(pid, 1000)` broke its lock connection without exiting the host process. After standby restart, a different PID held the sole lock, observed the existing session, and parked the original attempt as `failed / needs-reconcile` with send intent `unknown`. Releasing the old callback after takeover did not change the ledger snapshot; total attempts, sessions and prompts were each one.
- Notification: fake receiver stored the message ID and threw to simulate a lost receipt; the outbox remained `unknown` and the next flush made no send. Owner confirmation moved the row to `sent`; a further flush made no send. Sender calls and stored attempts: one each.
- Backup: `docker compose exec -T postgres pg_dump -U taskflow -Fc taskflow` via project `tf-t08`; verified archive bytes against the manifest before `pg_restore --exit-on-error` into a freshly created database in the same isolated project. The test compares full row values in ID order, including pending/unknown delivery, pending/unknown intents and pending/sent outbox state. Before/after counts: work item 3, plain config 3, execution 2, intent 6, delivery 2, outbox 2, event 14. Before/after ledger SHA-256: `457fcf8ee6202256d90ef171b73465e9c19266cb6e6884d404c7485301724d2b`.
- Manifest: `task-flow.dump`, 152225 bytes, SHA-256 `683d6aebe1bd049b0643e47d7f299a4d06d2bb099686368a0b05ed8e12fb8098`. The ledger checksum and manifest are run-specific because IDs and timestamps vary. The restore DB and temporary dump/manifest directory were removed by the test; `down -v` removed the disposable container, volume and network.
- Remaining limits: tested backend termination, not machine or Docker loss. Takeover required restarting the standby. Fake gateways prove local no-replay behavior, not remote receipt identity or availability. No real DSH, PM, Feishu, Wharf, credentials or remote Git were used; no external capability was enabled.

## Lead 独立复验

`TASK_FLOW_T08_REHEARSAL=1`、全新 PG18.7 卷，60/60 通过、零跳过。恢复前后逐表逐行一致。归档 152251 字节，SHA-256 `5c9ee61481cc70d10a6179649194d18998c65dd95e74499eb24e1e1797c64470`；账本 SHA-256 `8913061d0af514af713c599cb1a1d17afb58247729bc2146200a1383e4f510c6`。归档、恢复库与 `tf-t08` 容器/卷/网络均已清理。外部回执由夹具模拟；断库后接任需要重启 standby。
