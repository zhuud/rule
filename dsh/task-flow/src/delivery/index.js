import { createHash, randomUUID } from 'node:crypto';
import { join } from 'node:path';
import {
  advanceHostStageTx, authorizeActionTx, blockHostStageTx, CAPABILITIES, DELIVERY_ACTIONS, flowPolicy, lockFlowItemTx, parkDeliveryApprovalTx, parkForInputTx, stageBefore,
} from '../core/flow.js';
import { getItem, insertEvent, LedgerError, transaction } from '../core/ledger.js';
import { expandHome } from '../workspace/git.js';
import { runCheck } from './check.js';
import { enqueueNotificationTx, flushOutbox, larkCliSender, reconcileNotification as settleNotification } from './outbox.js';
import { commitTask, fileSummary, findDeliveryCommit, RepoError, takeoverFor, taskTree } from './repo.js';

export { larkCliSender } from './outbox.js';

export const MAX_VERIFY_ROUNDS = 3;

function parseChecks(text) {
  if (!text) return {};
  const parsed = JSON.parse(text);
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('TASK_FLOW_CHECKS must be an object of repo → [command]');
  return parsed;
}

export function loadDeliveryConfig(env = process.env) {
  return {
    checks: parseChecks(env.TASK_FLOW_CHECKS),
    logDir: env.TASK_FLOW_LOG_DIR || '~/.local/state/task-flow/logs',
    maxVerifyRounds: Number(env.TASK_FLOW_MAX_VERIFY_ROUNDS) || MAX_VERIFY_ROUNDS,
    checkTimeoutMs: Number(env.TASK_FLOW_CHECK_TIMEOUT_MS) || 600000,
    feishu: { sender: env.TASK_FLOW_FEISHU_SENDER || 'task-flow-bot', receiver: env.TASK_FLOW_FEISHU_RECEIVER || null },
    env: {},
  };
}

const checksFor = (config, repo) => {
  const list = config.checks?.[repo] ?? config.checks?.['*'] ?? [];
  return list.map((entry) => (typeof entry === 'string' ? entry : entry?.command)).filter((command) => typeof command === 'string' && command.trim() !== '');
};

async function loadRepos(db, workItemId) {
  const { rows } = await db.query(
    "select r.repo, r.real_path, r.base_sha, r.branch, r.state from tb_tf_workspace_repo r join tb_tf_workspace w on w.id = r.workspace_id where w.work_item_id = $1 order by r.repo",
    [workItemId],
  );
  return rows;
}

async function foreignFiles(db, workItemId) {
  const { rows } = await db.query('select repo, foreign_files from tb_tf_attribution where work_item_id = $1', [workItemId]);
  return Object.fromEntries(rows.map((r) => [r.repo, r.foreign_files]));
}

const specVersionOf = (flow) => flow.approved_spec_version ?? flow.spec_version;
const matchesDelivery = ({ row, flow }, plan) => flow?.host_stage === 'deliver' && row.run_state === 'draft' && row.version === plan.itemVersion && specVersionOf(flow) === plan.version;
const noChanges = (repo, tree) => tree.tree === tree.headTree && tree.head === (repo.base_sha ?? tree.head) && tree.files.length === 0;
function commitApproval(repo, tree) {
  return {
    target: repo.repo,
    sha: 'sha256:' + createHash('sha256').update(JSON.stringify([tree.head, tree.tree])).digest('hex'),
    question: '请确认变化集仅含本任务改动，再批准本地提交 → ' + repo.repo + '；HEAD ' + tree.head + '；已验证树 ' + tree.tree,
  };
}

export function createDelivery({ pool, config = loadDeliveryConfig(), sender = larkCliSender(), now = () => new Date(), fence }) {
  const { signal, checkpoint = async () => {} } = fence ?? {};
  const gitCfg = { env: config.env ?? {}, signal, checkpoint };
  const working = new Set();
  let sending;
  const drain = () => {
    sending ??= flushOutbox(pool, sender, { checkpoint, signal }).finally(() => { sending = undefined; });
    return sending;
  };
  const logRoot = expandHome(config.logDir);

  async function block(uid, reason, detail) {
    return transaction(pool, (client) => blockHostStageTx(client, uid, reason, detail));
  }

  async function verify(uid) {
    const start = await transaction(pool, async (client) => {
      const { row, flow } = await lockFlowItemTx(client, uid);
      if (flow?.host_stage !== 'verify' || row.run_state !== 'draft') return null;
      const version = specVersionOf(flow);
      const { rows: [{ round }] } = await client.query('select coalesce(max(round), 0) + 1 as round from tb_tf_verify_run where work_item_id = $1 and spec_version = $2', [row.id, version]);
      const runUid = randomUUID();
      const { rows: [run] } = await client.query('insert into tb_tf_verify_run (uid, work_item_id, spec_version, round) values ($1, $2, $3, $4) returning id', [runUid, row.id, version, round]);
      await insertEvent(client, row.id, 'verify.started', row.version, { runId: runUid, round, specVersion: version });
      return { rowId: row.id, runId: run.id, runUid, round, version, policyType: flow.policy_type, flow };
    });
    if (!start) return null;
    const repos = (await loadRepos(pool, start.rowId)).filter((r) => r.state === 'ready');
    if (repos.length === 0) return finishRun(uid, start, 'failed', () => block(uid, 'workspace-required'));
    const missing = repos.filter((r) => checksFor(config, r.repo).length === 0).map((r) => r.repo);
    if (missing.length) return finishRun(uid, start, 'failed', () => block(uid, 'checks-not-configured', { repos: missing }));
    const foreign = await foreignFiles(pool, start.rowId);
    const failures = [];
    for (const repo of repos) {
      let tree;
      try {
        tree = await taskTree(gitCfg, repo.real_path, foreign[repo.repo] ?? {}, repo.base_sha);
      } catch (error) {
        failures.push({ repo: repo.repo, command: '(git)', exitCode: null, tail: String(error.code ?? error.message) });
        continue;
      }
      await pool.query(
        'insert into tb_tf_change_set (run_id, work_item_id, repo, base_sha, head_sha, tree_digest, files, excluded) values ($1, $2, $3, $4, $5, $6, $7, $8)',
        [start.runId, start.rowId, repo.repo, repo.base_sha, tree.head, tree.tree, JSON.stringify(tree.files), JSON.stringify(tree.excluded)],
      );
      for (const [index, command] of checksFor(config, repo.repo).entries()) {
        const logPath = join(logRoot, uid, start.runUid, repo.repo + '-' + (index + 1) + '.log');
        await checkpoint();
        const result = await runCheck({ command, cwd: repo.real_path, logPath, timeoutMs: config.checkTimeoutMs, env: config.env, signal });
        await pool.query(
          'insert into tb_tf_verification (run_id, work_item_id, repo, command, exit_code, timed_out, head_sha, tree_digest, log_path, log_bytes, log_sha256, output_tail, started_at, ended_at)'
            + ' values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)',
          [start.runId, start.rowId, repo.repo, command, result.exitCode, result.timedOut, tree.head, tree.tree, result.log.path, result.log.bytes, result.log.sha256, result.tail, result.startedAt, result.endedAt],
        );
        if (result.exitCode !== 0) failures.push({ repo: repo.repo, command, exitCode: result.exitCode, tail: result.tail.slice(-800), log: result.log.path });
      }
    }
    if (failures.length === 0) return finishRun(uid, start, 'passed', () => transaction(pool, (client) => advanceHostStageTx(client, uid, { key: 'verify:' + start.runUid })));
    if (start.round >= config.maxVerifyRounds) return finishRun(uid, start, 'failed', () => block(uid, 'verify-exhausted', { rounds: start.round, failures: failures.map(({ repo, command, exitCode }) => ({ repo, command, exitCode })) }));
    const context = failures.map((f) => '验证失败（第 ' + start.round + '/' + config.maxVerifyRounds + ' 轮）' + f.repo + ' · ' + f.command + ' · 退出码 ' + f.exitCode + (f.log ? ' · 日志 ' + f.log : '') + '\n' + f.tail);
    return finishRun(uid, start, 'failed', () => transaction(pool, (client) => advanceHostStageTx(client, uid, { to: stageBefore(start.flow, 'verify'), key: 'verify:' + start.runUid, context })));
  }

  async function finishRun(uid, start, status, next) {
    await pool.query('update tb_tf_verify_run set status = $2, updated_at = now() where id = $1', [start.runId, status]);
    const { rows: [w] } = await pool.query('select version from tb_tf_work_item where id = $1', [start.rowId]);
    await insertEvent(pool, start.rowId, 'verify.' + status, w.version, { runId: start.runUid, round: start.round });
    return next();
  }

  async function deliver(uid) {
    const plan = await transaction(pool, async (client) => {
      const { row, flow } = await lockFlowItemTx(client, uid);
      if (flow?.host_stage !== 'deliver' || row.run_state !== 'draft') return null;
      const version = specVersionOf(flow);
      const policy = await flowPolicy(client, flow);
      const { rows: [run] } = await client.query("select id from tb_tf_verify_run where work_item_id = $1 and spec_version = $2 and status = 'passed' order by round desc limit 1", [row.id, version]);
      const { rows: changes } = run ? await client.query('select repo, head_sha, tree_digest from tb_tf_change_set where run_id = $1', [run.id]) : { rows: [] };
      const { rows: inflight } = await client.query("update tb_tf_delivery set status = 'unknown', error = $3, updated_at = now() where work_item_id = $1 and version = $2 and status = 'pending' returning uid, target", [row.id, version, { code: 'interrupted-before-settle' }]);
      for (const d of inflight) await insertEvent(client, row.id, 'delivery.unknown', row.version, { deliveryId: d.uid, target: d.target });
      const { rows: existing } = await client.query('select * from tb_tf_delivery where work_item_id = $1 and version = $2', [row.id, version]);
      return { rowId: row.id, itemVersion: row.version, version, policy, verified: run ? Object.fromEntries(changes.map((c) => [c.repo, c])) : null, existing, title: row.title, taskNumber: row.document.meta?.taskNumber ?? null };
    });
    if (!plan) return null;
    if (plan.existing.some((d) => d.status === 'unknown')) return block(uid, 'delivery-unknown', { deliveries: plan.existing.filter((d) => d.status === 'unknown').map((d) => d.uid) });
    if (!plan.verified) return transaction(pool, (client) => advanceHostStageTx(client, uid, { to: 'verify', key: 'deliver:reverify:' + randomUUID() }));
    const repos = (await loadRepos(pool, plan.rowId)).filter((r) => r.state === 'ready');
    const selected = DELIVERY_ACTIONS.filter((action) => plan.policy.actions[action] !== 'off');
    const skippedActions = DELIVERY_ACTIONS.filter((action) => plan.policy.actions[action] === 'off').map((action) => ({ action, reason: CAPABILITIES[action] ? 'policy-off' : 'capability-off' }));
    const foreign = await foreignFiles(pool, plan.rowId);
    const done = (action, repo) => plan.existing.find((d) => d.action === action && d.target === repo && ['succeeded', 'skipped'].includes(d.status));

    for (const action of selected) {
      if (action !== 'localCommit') continue;
      const pending = repos.filter((repo) => !done(action, repo.repo));
      const trees = new Map();
      for (const repo of pending) {
        const tree = await taskTree(gitCfg, repo.real_path, foreign[repo.repo] ?? {}, repo.base_sha).catch((error) => ({ error }));
        const verified = plan.verified[repo.repo];
        if (!tree.error && (!verified || verified.head_sha !== tree.head || verified.tree_digest !== tree.tree)) {
          return transaction(pool, (client) => advanceHostStageTx(client, uid, { to: 'verify', key: 'deliver:stale:' + randomUUID(), context: [] }));
        }
        trees.set(repo.repo, tree);
      }
      const paused = await transaction(pool, async (client) => {
        const state = await lockFlowItemTx(client, uid);
        if (!matchesDelivery(state, plan)) return { stale: true };
        const { row, flow } = state;
        const need = [];
        const at = now();
        for (const repo of pending) {
          const tree = trees.get(repo.repo);
          if (tree.error || noChanges(repo, tree)) continue;
          const approval = commitApproval(repo, tree);
          const result = await authorizeActionTx(client, row, flow, { action, verifyOwnership: true, ...approval }, at);
          if (result.reason === 'authorization-revoked') return { blocked: result.reason };
          if (!result.authorized) need.push(approval);
        }
        return need.length ? parkDeliveryApprovalTx(client, state, { action, targets: need }, at) : null;
      });
      if (paused) return paused;
      for (const repo of pending) {
        const stopped = await commitRepo(uid, plan, repo, trees.get(repo.repo), foreign[repo.repo] ?? {});
        if (stopped) return stopped;
      }
    }

    return transaction(pool, async (client) => {
      const state = await lockFlowItemTx(client, uid);
      if (!matchesDelivery(state, plan)) return { stale: true };
      const { row } = state;
      const { rows } = await client.query('select status from tb_tf_delivery where work_item_id = $1 and version = $2', [row.id, plan.version]);
      const statuses = rows.map((r) => r.status);
      if (statuses.includes('unknown')) return blockHostStageTx(client, uid, 'delivery-unknown');
      if (statuses.includes('failed')) return blockHostStageTx(client, uid, statuses.includes('succeeded') ? 'delivery-partial' : 'delivery-failed');
      if (rows.length === 0) {
        await client.query("insert into tb_tf_delivery (uid, work_item_id, action, target, version, status, receipt) values ($1, $2, 'localCommit', '*', $3, 'skipped', $4) on conflict do nothing",
          [randomUUID(), row.id, plan.version, { reason: selected.length ? 'no-repos' : 'all-actions-off', actions: skippedActions }]);
      }
      const outcome = await advanceHostStageTx(client, uid, { key: 'deliver:' + uid + ':' + plan.version });
      if (outcome.completed) {
        const result = outcome.item.result;
        const body = ['[task-flow] 已完成：' + plan.title, result?.oneLiner, ...(result?.data?.takeover ?? []).map((t) => t.repo + ' · ' + t.branch + ' · ' + t.head?.slice(0, 12) + '\n推送：' + t.pushCommand)].filter(Boolean).join('\n');
        await enqueueNotificationTx(client, row.id, outcome.item.version, { dedupeKey: uid + ':completed:' + plan.version, body, feishu: config.feishu });
      }
      return outcome;
    });
  }

  async function commitRepo(uid, plan, repo, tree, foreign) {
    const existing = plan.existing.find((d) => d.action === 'localCommit' && d.target === repo.repo);
    if (tree?.error) {
      await upsertFinal(plan, repo, existing, 'failed', null, { code: tree.error.code ?? 'git-error', ...(tree.error.detail ?? {}) });
      return;
    }
    if (noChanges(repo, tree)) {
      await upsertFinal(plan, repo, existing, 'skipped', { reason: 'no-changes', excluded: tree.excluded }, null);
      return;
    }
    const intent = await transaction(pool, async (client) => {
      const { row, flow } = await lockFlowItemTx(client, uid);
      if (!matchesDelivery({ row, flow }, plan)) return { stop: { stale: true } };
      const approval = commitApproval(repo, tree);
      const auth = await authorizeActionTx(client, row, flow, { action: 'localCommit', verifyOwnership: true, ...approval }, now());
      if (auth.reason === 'authorization-revoked') return { stop: { blocked: auth.reason } };
      if (!auth.authorized) return { stop: await parkDeliveryApprovalTx(client, { row, flow }, { action: 'localCommit', targets: [approval] }, now()) };
      const { rows: [d] } = await client.query(
        "insert into tb_tf_delivery (uid, work_item_id, action, target, version, status, attempts) values ($1, $2, 'localCommit', $3, $4, 'pending', 1)"
          + " on conflict (work_item_id, action, target, version) do update set status = 'pending', attempts = tb_tf_delivery.attempts + 1, error = null, updated_at = now()"
          + " where tb_tf_delivery.status = 'failed' returning uid, attempts",
        [randomUUID(), row.id, repo.repo, plan.version],
      );
      if (d) await insertEvent(client, row.id, 'delivery.intent', row.version, { deliveryId: d.uid, action: 'localCommit', target: repo.repo, attempt: d.attempts });
      return d ?? null;
    });
    if (!intent) return;
    if (intent.stop) return intent.stop;
    const message = (plan.taskNumber ? plan.taskNumber + ' ' : '') + plan.title;
    await checkpoint();
    try {
      const committed = await commitTask(gitCfg, repo.real_path, { branch: repo.branch, expected: { head: tree.head, tree: tree.tree, foreign, baseSha: repo.base_sha }, message, deliveryUid: intent.uid });
      const takeover = await takeoverFor(gitCfg, { repo: repo.repo, path: repo.real_path, branch: repo.branch, baseSha: repo.base_sha });
      await settle(intent.uid, 'succeeded', { commit: committed.commit, created: committed.created, branch: repo.branch, baseSha: repo.base_sha, files: fileSummary(committed.files), excluded: committed.excluded, takeover }, null);
    } catch (error) {
      if (!(error instanceof RepoError)) throw error;
      await settle(intent.uid, error.definite ? 'failed' : 'unknown', null, { code: error.code, ...error.detail });
    }
  }

  async function settle(deliveryUid, status, receipt, error) {
    await transaction(pool, async (client) => {
      const { rows: [d] } = await client.query('update tb_tf_delivery set status = $2, receipt = $3, error = $4, updated_at = now() where uid = $1 returning work_item_id, target', [deliveryUid, status, receipt, error]);
      const { rows: [w] } = await client.query('select version from tb_tf_work_item where id = $1', [d.work_item_id]);
      await insertEvent(client, d.work_item_id, 'delivery.' + status, w.version, { deliveryId: deliveryUid, target: d.target, ...(error ? { error: error.code } : {}), ...(receipt?.commit ? { commit: receipt.commit } : {}) });
    });
  }

  async function upsertFinal(plan, repo, existing, status, receipt, error) {
    if (existing) return settle(existing.uid, status, receipt, error);
    const uid = randomUUID();
    await pool.query("insert into tb_tf_delivery (uid, work_item_id, action, target, version, status) values ($1, $2, 'localCommit', $3, $4, 'pending')", [uid, plan.rowId, repo.repo, plan.version]);
    return settle(uid, status, receipt, error);
  }

  // Production has one elected host; serialize stage work and owner reconciliation on that host.
  async function forItem(uid, work) {
    if (working.has(uid)) return { busy: true };
    working.add(uid);
    try { return await work(); } finally { working.delete(uid); }
  }

  const runItem = (uid) => forItem(uid, async () => {
    let outcome = null;
    for (let step = 0; step < 6; step += 1) {
      const { rows: [state] } = await pool.query('select f.host_stage from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id where w.uid = $1', [uid]);
      if (state?.host_stage === 'verify') outcome = await verify(uid);
      else if (state?.host_stage === 'deliver') outcome = await deliver(uid);
      else break;
      if (!outcome) break;
    }
    return outcome;
  });

  async function recoverHostStages() {
    const { rows: checks } = await pool.query("select w.uid from tb_tf_verify_run v join tb_tf_work_item w on w.id = v.work_item_id where v.status = 'running' group by w.uid order by w.uid");
    for (const { uid } of checks) {
      await transaction(pool, async (client) => {
        const { row, flow } = await lockFlowItemTx(client, uid);
        const { rows } = await client.query("update tb_tf_verify_run set status = 'failed', updated_at = now() where work_item_id = $1 and status = 'running' returning uid, round", [row.id]);
        for (const run of rows) await insertEvent(client, row.id, 'verify.interrupted', row.version, { runId: run.uid, round: run.round });
        if (flow?.host_stage === 'verify' && row.run_state === 'draft') await blockHostStageTx(client, uid, 'verify-interrupted');
      });
    }
    const { rows: deliveries } = await pool.query("select w.uid from tb_tf_delivery d join tb_tf_work_item w on w.id = d.work_item_id where d.status = 'pending' group by w.uid order by w.uid");
    for (const { uid } of deliveries) {
      await transaction(pool, async (client) => {
        const { row, flow } = await lockFlowItemTx(client, uid);
        const { rows } = await client.query("update tb_tf_delivery set status = 'unknown', error = $2, updated_at = now() where work_item_id = $1 and status = 'pending' returning uid, target, version", [row.id, { code: 'interrupted-before-settle' }]);
        for (const delivery of rows) await insertEvent(client, row.id, 'delivery.unknown', row.version, { deliveryId: delivery.uid, target: delivery.target });
        if (flow?.host_stage === 'deliver' && row.run_state === 'draft' && rows.some((d) => d.version === specVersionOf(flow))) await blockHostStageTx(client, uid, 'delivery-unknown');
      });
    }
    const { rows: workspaces } = await pool.query("select w.uid from tb_tf_workspace s join tb_tf_work_item w on w.id = s.work_item_id where s.state = 'preparing' order by s.id");
    for (const { uid } of workspaces) {
      await transaction(pool, async (client) => {
        const { row, flow } = await lockFlowItemTx(client, uid);
        await client.query("update tb_tf_workspace set state = 'needs_input', state_detail = $2, updated_at = now() where work_item_id = $1 and state = 'preparing'", [row.id, { code: 'workspace-interrupted' }]);
        if (flow && row.stage === 'prepare' && row.run_state === 'draft') await parkForInputTx(client, uid, { reason: 'workspace-interrupted', resumeStage: 'prepare', question: '请先核对旧宿主留下的检出目录，再手动准备工作区。', event: 'workspace.needs_input' });
      });
    }
  }

  async function runHostStages() {
    const { rows } = await pool.query("select w.uid from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id where f.host_stage is not null and w.run_state = 'draft' order by f.updated_at limit 20");
    const results = [];
    for (const { uid } of rows) results.push({ itemId: uid, outcome: await runItem(uid) });
    const notifications = await drain();
    return { results, notifications };
  }

  // 结果未知只由本人发起核对：按提交尾注查本任务分支，不重放
  async function checkDelivery(itemUid, evidence) {
    const item = await getItem(pool, itemUid);
    const { rows } = await pool.query("select d.*, w.id as row_id from tb_tf_delivery d join tb_tf_work_item w on w.id = d.work_item_id where w.uid = $1 and d.status = 'unknown' order by d.id", [item.id]);
    if (rows.length === 0) throw new LedgerError(409, 'nothing-to-reconcile');
    const repos = Object.fromEntries((await loadRepos(pool, rows[0].row_id)).map((r) => [r.repo, r]));
    const outcomes = [];
    for (const d of rows) {
      const repo = repos[d.target];
      const sha = repo ? await findDeliveryCommit(gitCfg, repo.real_path, { baseSha: repo.base_sha, branch: repo.branch, deliveryUid: d.uid }) : null;
      if (sha) {
        const takeover = await takeoverFor(gitCfg, { repo: repo.repo, path: repo.real_path, branch: repo.branch, baseSha: repo.base_sha });
        await settle(d.uid, 'succeeded', { commit: sha, created: true, branch: repo.branch, baseSha: repo.base_sha, reconciled: true, takeover }, null);
      } else if (repo && evidence) {
        await settle(d.uid, 'failed', null, { code: 'not-applied', reconciled: true, evidence });
      }
      outcomes.push({ deliveryId: d.uid, target: d.target, status: sha ? 'succeeded' : repo && evidence ? 'failed' : 'unknown', commit: sha });
    }
    return { reconciled: outcomes, note: outcomes.some((outcome) => outcome.status === 'unknown')
      ? '未找到提交：请先确认旧宿主及 Git 进程均已停止，再核对分支并记录依据。不会自动重放。'
      : '确认未生效的目标需本人重新运行交付阶段' };
  }

  async function reconcile(itemUid, evidence = '') {
    if (typeof evidence !== 'string' || evidence.length > 500) throw new LedgerError(400, 'invalid-delivery-reconciliation');
    const result = await forItem(itemUid, () => checkDelivery(itemUid, evidence.trim()));
    if (result.busy) throw new LedgerError(409, 'delivery-in-progress');
    return result;
  }

  function reconcileNotification(args) {
    if (sending) throw new LedgerError(409, 'notification-send-in-progress');
    return settleNotification(pool, args);
  }

  async function takeover(itemUid) {
    const item = await getItem(pool, itemUid);
    const { rows: [ref] } = await pool.query('select id from tb_tf_work_item where uid = $1', [item.id]);
    const repos = (await loadRepos(pool, ref.id)).filter((r) => r.state === 'ready');
    return { itemId: item.id, repos: await Promise.all(repos.map((r) => takeoverFor(gitCfg, { repo: r.repo, path: r.real_path, branch: r.branch, baseSha: r.base_sha }))) };
  }

  // 推送能力关闭（§4.5）：拒绝并给出人工接管入口
  async function requestPush(itemUid, target) {
    const output = await takeover(itemUid);
    await transaction(pool, async (client) => {
      const { row } = await lockFlowItemTx(client, itemUid);
      await insertEvent(client, row.id, 'delivery.refused', row.version, { action: 'push', target: target ?? null, reason: 'capability-off' });
    });
    return { refused: 'capability-off', reason: '执行会话未隔离凭据，宿主推送保持关闭；请按人工接管命令自行推送', takeover: output };
  }

  return { recoverHostStages, runHostStages, runItem, reconcile, reconcileNotification, takeover, requestPush, flushOutbox: drain };
}
