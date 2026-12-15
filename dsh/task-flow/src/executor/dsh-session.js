import { randomUUID } from 'node:crypto';
import { attemptTurns } from './turns.js';

function wireArgs(namespace, method, request) {
  if (namespace === 'agentPresets' && method === 'list') return {};
  if (namespace === 'session' && method === 'modelCatalog') return {};
  if (namespace === 'session' && method === 'list') return { _request: request };
  return { request };
}

export function createOwnerPeer(ctx) {
  const controller = new AbortController();
  const peer = {
    id: `task-flow-owner:${randomUUID()}`,
    ctx,
    principal: { kind: 'owner' },
    signal: controller.signal,
    interactions: 'none',
    dispose() { controller.abort(); return Promise.resolve(); },
  };
  ctx.effect(() => () => { peer.dispose(); }, 'task-flow owner peer');
  return peer;
}

const sleep = (ms, signal) => new Promise((resolve) => {
  const timer = setTimeout(done, ms);
  function done() { clearTimeout(timer); signal?.removeEventListener('abort', done); resolve(); }
  if (signal?.aborted) done();
  else signal?.addEventListener('abort', done, { once: true });
});

export function pendingApproval(events) {
  const decided = new Set(events.filter((event) => event.type === 'approval/decided').map((event) => event.data?.id));
  return events.findLast((event) => event.type === 'approval/asked' && !decided.has(event.data?.id))?.data;
}

export function countTokens(events) {
  let total = 0;
  for (const event of events) {
    const usage = event.type === 'assistant/message' ? event.data?.usage : undefined;
    if (usage) total += usage.totalTokens ?? (usage.inputTokens ?? 0) + (usage.outputTokens ?? 0);
  }
  return total;
}

export function lastAssistantText(events) {
  const message = events.findLast((event) => event.type === 'assistant/message')?.data?.message;
  const content = Array.isArray(message?.content) ? message.content : [];
  return content.filter((part) => part?.type === 'text').map((part) => part.text).join('\n').slice(0, 4000) || null;
}

export class DshSessionExecutor {
  constructor({ gateway, peer, workspaceRegistry, commands, agents }) {
    this.gateway = gateway;
    this.peer = peer;
    this.workspaceRegistry = workspaceRegistry;
    this.commands = commands;
    this.agents = agents;
  }

  invoke(namespace, method, request, signal) {
    return this.gateway.invoke({ namespace, method, args: wireArgs(namespace, method, request), peer: this.peer, ...(signal ? { signal } : {}) });
  }

  async stream(namespace, method, request) {
    return this.gateway.stream({ namespace, method, args: { request }, peer: this.peer });
  }

  async ensureWorkspace(path, title) {
    if (!this.workspaceRegistry) throw new Error('workspace registry unavailable');
    const workspace = await this.workspaceRegistry.create(path, title);
    return workspace.id;
  }

  async create({ workspaceId, title, agentPreset, checkpoint }) {
    const { sessionId } = await this.invoke('session', 'create', { workspaceId, ...(agentPreset ? { agentPreset } : {}) });
    if (title) {
      await checkpoint?.();
      await this.invoke('session', 'rename', { sessionId, title });
    }
    return sessionId;
  }

  async setPermission(sessionId, preset) {
    if (!this.commands) throw new Error('command dispatcher unavailable');
    const result = await this.commands.execute(sessionId, '/permission ' + preset, AbortSignal.timeout(30000));
    if (result?.kind !== 'success') throw new Error(result?.text ?? 'permission command failed');
  }

  async prompt(sessionId, text, extra = [], requestId = 'task-flow-' + randomUUID()) {
    await this.invoke('session', 'prompt', { sessionId, requestId, mode: 'queue', content: [{ type: 'text', text }, ...extra] });
    return requestId;
  }

  async selectModel(sessionId, model, reasoningEffort) {
    const slash = model.indexOf('/');
    const route = slash < 0 ? { model } : { provider: model.slice(0, slash), model: model.slice(slash + 1) };
    await this.invoke('session', 'selectModel', { sessionId, ...route, ...(reasoningEffort ? { reasoningEffort } : {}) });
  }

  cancelTurn(sessionId, requestId) {
    const agent = this.agents?.get(sessionId);
    const session = agent?.session;
    if (!Number.isInteger(session?.seq)) return false;
    const match = attemptTurns(session.snapshotEvents(Math.max(0, session.seq - 2048)), requestId).at(-1);
    if (!match || match.end) return false;
    agent.cancel({ kind: 'user' }, { keepInbox: true });
    return true;
  }

  async archiveSession(sessionId) {
    await this.invoke('workspace', 'archiveSession', { sessionId });
  }

  async presets() {
    return this.invoke('agentPresets', 'list', {});
  }

  async modelCatalog() {
    return this.invoke('session', 'modelCatalog', {});
  }

  async watchTurn(sessionId, { requestId, timeoutMs, signal, pollMs = 1500, onWaiting = () => {}, observeOnly = false, checkpoint }) {
    if (!requestId) return { status: 'unknown' };
    const deadline = Date.now() + timeoutMs;
    let waiting = null;
    let cancellation;
    while (true) {
      if (signal?.reason === 'host-stopping' || (observeOnly && signal?.aborted)) return { status: 'cancelled' };
      const summary = await this.summary(sessionId);
      if (summary === undefined) return { status: 'missing' };
      const turns = attemptTurns(await this.events(sessionId), requestId);
      const match = turns.at(-1);
      const childrenRunning = match?.pendingChildren.size > 0;
      if (match?.end && (match.end.data.reason?.kind !== 'completed' || !childrenRunning)) {
        const reason = match.end.data.reason?.kind ?? 'unknown';
        const status = (reason === 'aborted' && cancellation?.status) || reason;
        const events = turns.flatMap((turn) => turn.events);
        return { status, turnEnd: match.end, tokens: countTokens(events), text: lastAssistantText(events) };
      }
      if (observeOnly) return { status: match && (summary.running || childrenRunning) ? 'running' : 'unknown' };
      const stopping = signal?.aborted || Date.now() >= deadline;
      if (cancellation) {
        if (!match || Date.now() >= cancellation.deadline) return { status: 'unknown' };
      } else if (stopping) {
        if (match?.end && childrenRunning) return { status: signal?.aborted ? 'cancelled' : 'timeout', tokens: countTokens(turns.flatMap((turn) => turn.events)) };
        if (!match || !summary.running) return { status: 'unknown' };
        await checkpoint?.();
        if (signal?.reason === 'host-stopping') return { status: 'cancelled' };
        if (!this.cancelTurn(sessionId, requestId)) return { status: 'unknown' };
        cancellation = { status: signal?.aborted ? 'cancelled' : 'timeout', deadline: Date.now() + 5000 };
        continue;
      }
      const pending = pendingApproval(match?.events ?? []);
      const next = pending ? 'approval' : null;
      if (next !== waiting) {
        waiting = next;
        await onWaiting(waiting, pending);
      }
      await sleep(pollMs, cancellation ? undefined : signal);
    }
  }

  async summary(sessionId) {
    const { items } = await this.invoke('session', 'list', {});
    return items.find((item) => item.sessionId === sessionId);
  }

  async events(sessionId, maxMessages = 200) {
    const iterator = (await this.stream('session', 'follow', { address: { kind: 'session', sessionId }, maxMessages }))[Symbol.asyncIterator]();
    const first = await iterator.next();
    if (typeof iterator.return === 'function') await iterator.return();
    const frame = first.done ? undefined : first.value;
    return (frame?.records ?? []).map((record) => record.event);
  }

  async waitForTurnEnd(sessionId, { since = 0, timeoutMs = 180000, pollMs = 1000 } = {}) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const summary = await this.summary(sessionId);
      if (summary === undefined) return { status: 'missing' };
      if (!summary.running) {
        const events = await this.events(sessionId);
        const ends = events.filter((event) => event.type === 'turn/end' && (event.time ?? 0) >= since);
        if (ends.length > 0) {
          const end = ends[ends.length - 1];
          return { status: end.data?.reason?.kind ?? 'unknown', turnEnd: end, events };
        }
      }
      await sleep(pollMs);
    }
    return { status: 'timeout' };
  }
}
