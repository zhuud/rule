import { randomUUID } from 'node:crypto';
import { insertEvent, LedgerError, transaction } from '../core/ledger.js';
import { runTrusted } from '../sources/runner.js';

export async function enqueueNotificationTx(client, workItemId, itemVersion, { dedupeKey, body, feishu = {} }) {
  const receiver = feishu.receiver || null;
  const { rows: [row] } = await client.query(
    'insert into tb_tf_outbox (uid, work_item_id, dedupe_key, sender, receiver, body, status, last_error) values ($1, $2, $3, $4, $5, $6, $7, $8)'
      + ' on conflict (dedupe_key) do nothing returning uid, status',
    [randomUUID(), workItemId, dedupeKey, feishu.sender || 'task-flow-bot', receiver, body, receiver ? 'pending' : 'skipped', receiver ? null : 'receiver-not-configured'],
  );
  if (row) await insertEvent(client, workItemId, 'notification.queued', itemVersion, { messageId: row.uid, status: row.status });
  return row ?? null;
}

async function record(pool, id, status, error, evidence, expected) {
  return transaction(pool, async (client) => {
    const { rows: [row] } = await client.query(
      "update tb_tf_outbox set status = $2, last_error = $3, sent_at = case when $2 = 'sent' then coalesce(sent_at, now()) else sent_at end, updated_at = now() where uid::text = $1 and status = $4 returning uid, work_item_id, attempts",
      [id, status, error, expected],
    );
    if (!row) throw new LedgerError(409, 'notification-state-changed');
    const { rows: [item] } = await client.query('select version from tb_tf_work_item where id = $1', [row.work_item_id]);
    await insertEvent(client, row.work_item_id, 'notification.' + status, item.version, {
      messageId: id, attempt: row.attempts, ...(error ? { error } : {}), ...(evidence ? { evidence, reconciled: true } : {}),
    });
    return { messageId: id, status, error };
  });
}

export async function reconcileNotification(pool, { messageId, outcome, evidence }) {
  if (typeof messageId !== 'string' || !['sent', 'not-sent'].includes(outcome) || typeof evidence !== 'string' || !evidence.trim() || evidence.length > 500) {
    throw new LedgerError(400, 'invalid-notification-reconciliation');
  }
  // An owner confirms an observed outcome. Neither outcome queues a resend.
  return record(pool, messageId, outcome === 'sent' ? 'sent' : 'failed', outcome === 'sent' ? null : 'confirmed-not-sent', evidence.trim(), 'unknown');
}

export async function flushOutbox(pool, sender, { limit = 20, checkpoint = async () => {}, signal } = {}) {
  if (!sender) return [];
  const { rows } = await pool.query("select id from tb_tf_outbox where status = 'pending' order by id limit $1", [limit]);
  const results = [];
  for (const { id } of rows) {
    // Persist uncertainty before invoking the sender; neither a process crash nor a lost receipt can requeue it.
    const { rows: [message] } = await pool.query(
      "update tb_tf_outbox set status = 'unknown', attempts = attempts + 1, last_error = 'send-receipt-unconfirmed', updated_at = now() where id = $1 and status = 'pending' returning *", [id],
    );
    if (!message) continue;
    await checkpoint();
    let error = null;
    try {
      await sender.send({ messageId: message.uid, sender: message.sender, receiver: message.receiver, text: message.body, signal });
    } catch (cause) {
      signal?.throwIfAborted();
      error = String(cause?.message ?? cause).slice(0, 500);
    }
    results.push(await record(pool, message.uid, error === null ? 'sent' : 'unknown', error, null, 'unknown'));
  }
  return results;
}

// lark-cli 机器人身份发送文本；oc_ 开头为群，否则按 open_id 发私聊
export function larkCliSender({ bin = 'lark-cli', timeoutMs = 30000, env } = {}) {
  return {
    async send({ messageId, receiver, text, signal }) {
      const target = receiver.startsWith('oc_') ? '--chat-id' : '--user-id';
      const result = await runTrusted({ file: bin, args: ['im', '+messages-send', '--as', 'bot', target, receiver, '--text', text, '--idempotency-key', messageId], timeoutMs, signal, ...(env ? { env } : {}) });
      if (result.spawnError) throw new Error('lark-cli 无法启动：' + result.spawnError.message);
      if (result.timedOut) throw new Error('lark-cli 超时');
      if (result.signal || result.overflow) throw new Error('lark-cli 响应未确认');
      if (result.exitCode !== 0) throw new Error('lark-cli 退出码 ' + result.exitCode);
      let receipt;
      try { receipt = JSON.parse(result.stdout); } catch { throw new Error('lark-cli 响应非 JSON'); }
      if (receipt?.ok !== true) throw new Error('lark-cli 未确认发送');
    },
  };
}
