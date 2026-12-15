import { randomUUID } from 'node:crypto';
import { accessSync, constants } from 'node:fs';
import {
  activeExecutions, bindSession, claimPending, executionStatus, fireDueSchedules, loadRunContext, markIntent,
  resetToPending, setWaiting, settleExecution,
} from '../core/plain.js';

const SUCCESS = new Set(['completed']);

export async function resolveAttachments(store, attachments) {
  if (attachments.length === 0) return { images: [], files: [] };
  if (!store) throw new Error('this DSH deployment serves no attachment storage');
  const images = [];
  const files = [];
  for (const attachment of attachments) {
    if (attachment.kind === 'image') {
      const stored = await store.readImage({ kind: 'image', attachmentId: attachment.attachmentId, mediaType: attachment.mediaType, name: attachment.name, bytes: attachment.bytes, width: attachment.width, height: attachment.height });
      images.push({ type: 'image', mediaType: stored.ref.mediaType, data: Buffer.from(stored.data).toString('base64'), name: attachment.name });
      continue;
    }
    const path = store.fileHostPath({ kind: 'file', attachmentId: attachment.attachmentId, name: attachment.name, bytes: attachment.bytes });
    if (!path) throw new Error('attachment ' + attachment.name + ' has no readable path in this deployment');
    accessSync(path, constants.R_OK);
    files.push({ name: attachment.name, path });
  }
  return { images, files };
}

function promptText(text, files) {
  if (files.length === 0) return text;
  return text + '\n\n附件（只读引用，按需读取）：\n' + files.map((file) => '- ' + file.name + ': ' + file.path).join('\n');
}

export class Dispatcher {
  constructor({ pool, executor, attachments = () => undefined, now = () => new Date(), tickMs = 15000, pollMs, log = console, checkpoint = async () => {} }) {
    this.pool = pool;
    this.executor = executor;
    this.attachments = attachments;
    this.now = now;
    this.tickMs = tickMs;
    this.pollMs = pollMs;
    this.log = log;
    this.checkpoint = checkpoint;
    this.stopping = false;
    this.active = new Map();
    this.timer = undefined;
    this.ticking = undefined;
  }

  start() {
    this.recovering = this.recover();
    this.recovering.catch((error) => { if (!this.stopping) this.log.warn('[task-flow] recovery failed', error); });
    const loop = () => {
      this.tick().catch((error) => this.log.warn('[task-flow] tick failed', error)).finally(() => {
        if (this.timer !== null) this.timer = setTimeout(loop, this.tickMs);
      });
    };
    this.timer = setTimeout(loop, 0);
  }

  async stop() {
    this.stopping = true;
    clearTimeout(this.timer);
    this.timer = null;
    for (const run of this.active.values()) run.controller.abort('host-stopping');
    await Promise.allSettled([this.ticking, this.recovering, ...[...this.active.values()].map((run) => run.done)]);
  }

  async tick() {
    if (this.stopping) return;
    if (this.ticking) return this.ticking;
    this.ticking = (async () => {
      await this.recovering;
      if (this.stopping) return;
      const fired = await fireDueSchedules(this.pool, this.now());
      if (this.stopping) return;
      const claimed = await claimPending(this.pool, this.now());
      if (this.stopping) return;
      for (const { executionId } of claimed) this.launch(executionId, false);
      await this.pollStopping();
      return { fired, claimed };
    })().finally(() => { this.ticking = undefined; });
    return this.ticking;
  }

  async pollStopping() {
    for (const [executionId, run] of this.active) {
      if ((await executionStatus(this.pool, executionId)) === 'stopping') run.controller.abort('cancelled-by-user');
    }
  }

  cancel(executionId) {
    this.active.get(executionId)?.controller.abort('cancelled-by-user');
  }

  launch(executionId, resume) {
    if (this.stopping) return;
    if (this.active.has(executionId)) return this.active.get(executionId).done;
    const controller = new AbortController();
    const done = this.run(executionId, controller.signal, resume)
      .catch((error) => { if (!this.stopping) this.log.warn('[task-flow] run failed', error); })
      .finally(() => this.active.delete(executionId));
    this.active.set(executionId, { controller, done });
    return done;
  }

  async recover() {
    for (const row of await activeExecutions(this.pool)) {
      if (this.stopping) return;
      if (row.session_id) this.launch(row.uid, true);
      else if (row.create_status === 'pending') await resetToPending(this.pool, row.uid);
      else await settleExecution(this.pool, row.uid, { status: 'failed', report: { reason: 'needs-reconcile', detail: 'host stopped after session creation was sent but before its id was recorded' } });
    }
  }

  async run(executionId, signal, resume) {
    const context = await loadRunContext(this.pool, executionId);
    if (!context) return;
    const { execution, intents, plain } = context;
    const create = intents['session.create'];
    const send = intents['session.send'];
    let sessionId = execution.session_id ?? undefined;
    let since = send.result?.since;
    let requestId = send.result?.requestId;
    let sendState = send.status;
    const fail = (reason, detail) => settleExecution(this.pool, executionId, { status: 'failed', report: { reason, detail } });
    try {
      if (!resume || !sessionId) {
        const reuse = create.payload.reuseSessionId;
        await markIntent(this.pool, create.id, 'sent');
        if (reuse) {
          sessionId = reuse;
        } else {
          if (!plain?.workspacePath) return await fail('workspace-required', 'the card names no workspace');
          await this.checkpoint();
          const workspaceId = await this.executor.ensureWorkspace(plain.workspacePath, 'task-flow');
          await this.checkpoint();
          sessionId = await this.executor.create({ workspaceId, title: execution.title, agentPreset: plain.agentPreset ?? undefined, checkpoint: this.checkpoint });
        }
        await bindSession(this.pool, executionId, sessionId);
        await markIntent(this.pool, create.id, 'confirmed', { sessionId, reused: Boolean(reuse) });
        const followUp = execution.trigger_kind === 'continue';
        if (!followUp && plain?.permission) {
          await this.checkpoint();
          await this.executor.setPermission(sessionId, plain.permission);
        }
        if (!followUp && plain?.model) {
          await this.checkpoint();
          await this.executor.selectModel(sessionId, plain.model, plain.reasoningEffort);
        }
        const { images, files } = followUp ? { images: [], files: [] } : await resolveAttachments(this.attachments(), plain?.attachments ?? []);
        if (this.stopping) return;
        if (signal.aborted) return await settleExecution(this.pool, executionId, { status: 'cancelled', report: { reason: String(signal.reason ?? 'cancelled') } });
        since = Date.now();
        requestId = 'task-flow-' + randomUUID();
        await markIntent(this.pool, send.id, 'sent', { since, requestId });
        sendState = 'sent';
        await this.checkpoint();
        try {
          await this.executor.prompt(sessionId, promptText(send.payload.text, files), images, requestId);
          await markIntent(this.pool, send.id, 'confirmed');
          sendState = 'confirmed';
        } catch (error) {
          if (this.stopping) return;
          await markIntent(this.pool, send.id, 'unknown');
          sendState = 'unknown';
        }
      } else {
        if (send.status === 'pending') return await fail('needs-reconcile', 'prompt was never sent before the host stopped');
      }
      const observeOnly = sendState === 'sent' || sendState === 'unknown';
      const timeoutMs = (plain?.turnTimeoutSec ?? 1800) * 1000;
      await this.checkpoint();
      const end = await this.executor.watchTurn(sessionId, {
        requestId,
        timeoutMs,
        signal,
        observeOnly,
        checkpoint: this.checkpoint,
        ...(this.pollMs ? { pollMs: this.pollMs } : {}),
        onWaiting: (waiting) => setWaiting(this.pool, executionId, waiting),
      });
      if (this.stopping || signal.reason === 'host-stopping') return;
      if (observeOnly || end.status === 'unknown') {
        await markIntent(this.pool, send.id, 'unknown', { since, requestId, observedStatus: end.status });
        return await fail('needs-reconcile', 'prompt receipt or exact turn could not be confirmed');
      }
      const report = { reason: end.status, sessionId, text: end.text ?? null };
      if (end.status === 'cancelled') {
        return await settleExecution(this.pool, executionId, { status: 'cancelled', report: { ...report, reason: 'cancelled-by-user' }, tokens: end.tokens ?? 0 });
      }
      if (end.status === 'timeout') return await settleExecution(this.pool, executionId, { status: 'failed', report: { ...report, reason: 'turn-timeout', timeoutMs }, tokens: end.tokens ?? 0 });
      await settleExecution(this.pool, executionId, { status: SUCCESS.has(end.status) ? 'succeeded' : 'failed', report, tokens: end.tokens ?? 0 });
    } catch (error) {
      if (this.stopping) return;
      if (sendState === 'sent') await markIntent(this.pool, send.id, 'unknown').catch(() => {});
      await fail(['sent', 'unknown'].includes(sendState) ? 'needs-reconcile' : 'executor-error', error instanceof Error ? error.message : String(error));
    }
  }
}
