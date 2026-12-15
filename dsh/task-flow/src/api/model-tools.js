import { LedgerError } from '../core/ledger.js';
import { createModelTools, findPromptBinding } from '../core/tools.js';
import { attemptTurns, sessionTurns } from '../executor/turns.js';

function callingPrompt({ agent, rootCallId, callId, signal }) {
  signal?.throwIfAborted();
  const session = agent?.session;
  if (!session?.id || !Number.isInteger(session.seq) || !callId) return;
  const events = session.snapshotEvents(Math.max(0, session.seq - 2048));
  const current = [...sessionTurns(events)].at(-1);
  if (!current?.requestId || current.end || attemptTurns(events, current.requestId).length === 0) return;
  const assistant = current.events.findLast((event) => event.type === 'assistant/message' && event.data.turn === current.turn)?.data.message;
  // PTC subcalls inherit the model's root call, not a model-supplied identifier.
  if (!assistant?.content?.some((block) => block.type === 'tool-call' && block.id === (rootCallId ?? callId))) return;
  return { sessionId: session.id, requestId: current.requestId, signal };
}

export function registerModelTools(registry, activeFence) {
  const when = async ({ agent, signal }) => {
    const fence = activeFence();
    if (!fence || !agent?.session?.id) return false;
    try {
      signal?.throwIfAborted();
      return Boolean(await findPromptBinding(fence.pool, agent.session.id));
    } catch (error) {
      if (fence.signal.aborted) return false;
      throw error;
    }
  };
  const disposers = createModelTools().map(({ name, description, inputSchema, handler }) => registry.register({
    name,
    description,
    parameters: inputSchema,
    output: { schema: { type: 'object' }, render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }] },
    execute(args, exec) {
      const fence = activeFence();
      if (!fence) throw new LedgerError(503, 'host-inactive');
      const binding = callingPrompt(exec);
      if (!binding) throw new LedgerError(403, 'attempt-binding-unavailable');
      return handler(fence.pool, binding, args);
    },
  }, { when }));
  return () => disposers.forEach((dispose) => dispose());
}
