const CONTEXT_KINDS = new Set([
  'runtime-context', 'skill-catalog', 'time-context', 'user-approval', 'liangshen-tool-catalog', 'ptc-mode', 'liangshen-working-context',
]);

export function* sessionTurns(events) {
  let current, previous;
  const finish = (end) => {
    const { sources, ...turn } = current;
    const source = sources.length === 1 ? sources[0] : null;
    if ((source?.kind === 'user' || source?.kind === 'retry') && typeof source.rpcId === 'string' && source.rpcId) {
      turn.requestId = source.rpcId;
      turn.prompt = true;
      turn.pendingChildren = new Set();
    } else if (previous?.requestId && sources.length && sources.every((s) => s?.kind === 'subagent-settled' && previous.pendingChildren.has(s.senderSessionId))) {
      turn.requestId = previous.requestId;
      turn.pendingChildren = new Set(previous.pendingChildren);
      for (const s of sources) turn.pendingChildren.delete(s.senderSessionId);
    }
    if (turn.pendingChildren) {
      for (const event of turn.events) {
        if (event.type === 'subagent/catalog' && typeof event.data?.childId === 'string' && event.data.childId) turn.pendingChildren.add(event.data.childId);
      }
    }
    if (end) turn.end = end;
    previous = end ? turn : undefined;
    return turn;
  };
  for (const event of events) {
    if (event.type === 'turn/start') {
      if (current) previous = undefined;
      current = Number.isInteger(event.data?.turn) ? { turn: event.data.turn, events: [], sources: [] } : undefined;
    }
    if (!current) continue;
    current.events.push(event);
    if (event.type === 'user/message' && !CONTEXT_KINDS.has(event.data?.source?.kind)) {
      current.sources.push(event.data?.source);
    } else if (event.type === 'turn/end') {
      if (event.data?.turn === current.turn) yield finish(event);
      else previous = undefined;
      current = undefined;
    }
  }
  if (current) yield finish();
}

export function attemptTurns(events, requestId) {
  if (!requestId) return [];
  const matched = [...sessionTurns(events)].filter((turn) => turn.requestId === requestId);
  return matched.filter((turn) => turn.prompt).length === 1 ? matched : [];
}
