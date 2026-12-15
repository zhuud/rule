import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { test } from 'node:test';
import { trusted, writeJson } from '../src/api/http.js';
import { API_PREFIX, createRoutes } from '../src/api/routes.js';
import { DshSessionExecutor } from '../src/executor/dsh-session.js';
import { matchRoute } from './router.js';

const uid = (n) => '12345678-0000-4000-8000-' + String(n).padStart(12, '0');
const ITEM = uid(1);
const OTHER_ITEM = uid(2);
const EXECUTION = uid(3);
const OTHER_EXECUTION = uid(4);
const SESSION = uid(5);
const REQUEST_ID = 'task-flow-' + uid(6);
const TIME = Date.parse('2026-12-07T01:00:00Z');
const ISO = (offset) => new Date(TIME + offset).toISOString();
const text = (value) => ({ type: 'text', text: value });
const user = (source, content, offset) => ({ type: 'user/message', time: TIME + offset, data: { source, content } });
const prompt = (rpcId = REQUEST_ID) => user({ kind: 'user', rpcId }, [text('private user prompt')], 1);
const start = (turn) => ({ type: 'turn/start', data: { turn } });
const end = (turn) => ({ type: 'turn/end', data: { turn, reason: { kind: 'completed' } } });
const catalog = (childId, name, offset) => ({ type: 'subagent/catalog', data: { childId, name, childCreatedAt: TIME + offset } });
const settled = (senderSessionId, stopReason, offset, closing = null) => user(
  { kind: 'subagent-settled', senderSessionId, stopReason },
  closing === null
    ? [text('Runtime summary.'), text('It left no closing message.')]
    : [text('Runtime summary.'), text('Its closing message:'), text(closing), text('Structured result: private raw value')],
  offset,
);

function fixture(t, { status = 'succeeded', session = SESSION, requestId = REQUEST_ID, events = [] } = {}) {
  const db = new DatabaseSync(':memory:');
  t.after(() => db.close());
  db.exec(
    `create table tb_tf_work_item (id integer, uid text);
     create table tb_tf_execution (id integer, uid text, work_item_id integer, session_id text, status text);
     create table tb_tf_intent (execution_id integer, work_item_id integer, kind text, result text);`,
  );
  const addItem = db.prepare('insert into tb_tf_work_item values (?, ?)');
  addItem.run(1, ITEM);
  addItem.run(2, OTHER_ITEM);
  const addExecution = db.prepare('insert into tb_tf_execution values (?, ?, ?, ?, ?)');
  addExecution.run(1, EXECUTION, 1, session, status);
  addExecution.run(2, OTHER_EXECUTION, 2, uid(7), 'running');
  const addIntent = db.prepare('insert into tb_tf_intent values (?, ?, ?, ?)');
  addIntent.run(1, 1, 'session.create', JSON.stringify({ requestId: 'wrong-kind' }));
  addIntent.run(1, 2, 'session.send', JSON.stringify({ requestId: 'wrong-intent-owner' }));
  addIntent.run(1, 1, 'session.send', JSON.stringify({ requestId }));
  const queries = [];
  const reads = [];
  const executor = events === null ? undefined : new DshSessionExecutor({ gateway: { async *stream(call) {
    assert.equal(call.namespace, 'session');
    assert.equal(call.method, 'follow');
    const { address, maxMessages } = call.args.request;
    reads.push([address.sessionId, maxMessages]);
    const replay = typeof events === 'function' ? events() : events;
    yield { type: 'snapshot', records: replay.map((event) => ({ type: 'event', event })) };
  } } });
  const routes = createRoutes({
    pool: { async query(sql, [item, execution]) {
      queries.push([item, execution]);
      return { rows: db.prepare(sql).all({ $1: item, $2: execution }) };
    } },
    executor,
    guarded: (handler) => (req, res) => trusted(req) ? handler(req, res) : writeJson(res, 403, { ok: false, error: 'forbidden' }),
  });
  async function get({ item = ITEM, execution = EXECUTION, query = {}, origin = 'http://127.0.0.1:1', method = 'GET' } = {}) {
    const params = new URLSearchParams(query);
    if (execution !== null) params.set('executionId', execution);
    const pathname = API_PREFIX + '/items/' + item + '/activity';
    const request = { method, url: pathname + '?' + params, headers: { host: '127.0.0.1:1', origin }, socket: { remoteAddress: '127.0.0.1' } };
    let code, body;
    await matchRoute(routes, pathname).handler(request, { writeHead(value) { code = value; }, end(value) { body = JSON.parse(value); } });
    return { status: code, body };
  }
  return { get, reads, queries };
}

const response = (observable, dispatches = []) => ({ status: 200, body: { ok: true, executionId: EXECUTION, observable, dispatches } });

test('activity projects dispatches across verified continuation turns of one execution', async (t) => {
  const [complete, cancelled, failed, unknown, unrelated, manual, older] = [11, 12, 13, 14, 15, 16, 17].map(uid);
  const events = [
    start(1), prompt('older-request'), catalog(older, 'older', 2), end(1),
    start(2), prompt(), catalog(complete, 'coder', 3), catalog(cancelled, 'runner', 4),
    catalog(unknown, undefined, 5), catalog('bogus-child-id', 'private invalid child', 6),
    { type: 'tool/use', data: { args: { prompt: 'private tool argument' } } }, end(2),
    start(3), settled(complete, 'completed', 7, 'Status: ready.\nTests passed.'), settled(cancelled, 'aborted', 8),
    catalog(failed, 'reviewer', 9), end(3),
    start(4), settled(failed, 'error', 10), end(4),
    start(5), settled(unknown, undefined, 11), end(5),
    start(6), settled(unrelated, 'completed', 12, 'private unknown child result'), end(6),
    start(7), prompt('manual-request'), catalog(manual, 'private manual child', 13), settled(complete, 'error', 14, 'private manual result'), end(7),
  ];
  const { get, reads } = fixture(t, { events });
  assert.deepEqual(await get({ query: { sessionId: 'caller-session', requestId: 'manual-request' } }), response(true, [
    { id: complete, name: 'coder', state: 'completed', startedAt: ISO(3), settledAt: ISO(7), result: 'Status: ready.\nTests passed.' },
    { id: cancelled, name: 'runner', state: 'cancelled', startedAt: ISO(4), settledAt: ISO(8), result: null },
    { id: unknown, name: unknown, state: 'unknown', startedAt: ISO(5), settledAt: ISO(11), result: null },
    { id: failed, name: 'reviewer', state: 'failed', startedAt: ISO(9), settledAt: ISO(10), result: null },
  ]));
  assert.deepEqual(reads, [[SESSION, 200]]);
});

test('activity enforces same-origin admission and execution ownership before reading events', async (t) => {
  const { get, reads, queries } = fixture(t);
  assert.deepEqual(await get({ origin: 'https://foreign.test' }), { status: 403, body: { ok: false, error: 'forbidden' } });
  assert.equal((await get({ method: 'POST' })).status, 405);
  assert.deepEqual(queries, []);
  for (const args of [{ item: OTHER_ITEM }, { execution: OTHER_EXECUTION }, { execution: uid(99) }, { execution: null }, { execution: 'invalid' }]) {
    assert.deepEqual(await get(args), { status: 404, body: { ok: false, error: 'execution-not-found' } });
  }
  assert.deepEqual(reads, []);
  assert.deepEqual(queries, [[OTHER_ITEM, EXECUTION], [ITEM, OTHER_EXECUTION], [ITEM, uid(99)]]);
});

test('activity keeps unsettled children running only with current attempt evidence', async (t) => {
  const child = uid(21);
  const original = [start(1), prompt(), catalog(child, 'coder', 4), end(1)];
  const { get } = fixture(t, { status: 'running', events: original });
  const dispatch = { id: child, name: 'coder', state: 'running', startedAt: ISO(4), settledAt: null, result: null };
  assert.deepEqual(await get(), response(true, [dispatch]));
  const interrupted = fixture(t, { status: 'running', events: [...original, start(2), prompt('manual-request'), end(2)] });
  assert.deepEqual(await interrupted.get(), response(true, [{ ...dispatch, state: 'unknown' }]));
  const finished = fixture(t, { events: original });
  assert.deepEqual(await finished.get(), response(true, [{ ...dispatch, state: 'unknown' }]));
});

test('activity distinguishes trusted empty history from unavailable history', async (t) => {
  const empty = fixture(t, { events: [start(1), prompt(), end(1)] });
  assert.deepEqual(await empty.get(), response(true));
  for (const options of [
    { events: [] },
    { events: null },
    { events: () => { throw new Error('private session not found'); } },
    { events: [start(2), settled(uid(18), 'completed', 3), end(2)] },
    { events: [{ ...start(1), seq: 8 }, { ...prompt(), seq: 9 }, { ...end(1), seq: 11 }] },
    { events: [start(1), prompt(), end(1), start(2), prompt(), end(2)] },
    { session: null },
    { requestId: null },
  ]) {
    const { get, reads } = fixture(t, options);
    assert.deepEqual(await get(), response(false));
    if (options.events === null || options.session === null || options.requestId === null) assert.deepEqual(reads, []);
  }
});

test('activity bounds the child closing text and allows empty completion', async (t) => {
  const [long, empty] = [22, 23].map(uid);
  const { get } = fixture(t, { events: [
    start(1), prompt(), catalog(long, 'long', 1), catalog(empty, 'empty', 2), end(1),
    start(2), settled(long, 'completed', 3, 'x'.repeat(3999) + '🧪private suffix'), settled(empty, 'completed', 4), end(2),
  ] });
  const { body: { dispatches } } = await get();
  assert.equal(dispatches[0].result, 'x'.repeat(3999) + '�');
  assert.deepEqual(dispatches[1], { id: empty, name: 'empty', state: 'completed', startedAt: ISO(2), settledAt: ISO(4), result: null });
});
