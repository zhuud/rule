import { archiveItem, createItem, editItem, getItem, LedgerError, listIntents, listItems, restoreItem } from '../core/ledger.js';
import {
  createPlainItem, editPlainItem, getPlainByItemIds, getSettings, listHistory, PERMISSIONS, requestCancel, requestPlainRun, tokensUsedToday, updateSettings,
} from '../core/plain.js';
import {
  configureFlowItem, createFlowItem, decideInteraction, editSpec, expireInteractions, getFlowDetail, getTypePolicies, listInbox, projectFlow, requestStage, updateTypePolicy,
} from '../core/flow.js';
import { SchemaError } from '../core/schema.js';
import { executionActivity } from '../executor/activity.js';
import { listItemSessions, previewCleanup, removeWorkspace } from '../workspace/cleanup.js';
import { readJson, writeJson } from './http.js';

export const API_PREFIX = '/api/task-flow/v1';

function fail(res, error) {
  if (error instanceof LedgerError) return writeJson(res, error.status, { ok: false, error: error.code, ...error.detail });
  if (error instanceof SchemaError) return writeJson(res, 400, { ok: false, error: 'schema-invalid', schema: error.schema, message: error.message });
  if (error instanceof SyntaxError || error?.message === 'body-too-large') return writeJson(res, 400, { ok: false, error: 'bad-request' });
  throw error;
}

const method = (req, res, expected) => {
  if (req.method === expected) return true;
  writeJson(res, 405, { ok: false, error: 'method-not-allowed' });
  return false;
};

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
const FILE_MAX = 20 * 1024 * 1024;

async function readBytes(req, limit) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limit) throw new LedgerError(413, 'attachment-too-large', { max: limit });
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

export function attachmentCapability(store) {
  if (!store) return { available: false, reason: 'DSH 附件存储不可用：宿主未提供 attachments 服务，无法上传或随 Prompt 发送附件' };
  if (typeof store.saveImage !== 'function' || typeof store.saveFileStream !== 'function' || typeof store.fileHostPath !== 'function') {
    return { available: false, reason: 'DSH 附件存储接口不完整（缺 saveImage/saveFileStream/fileHostPath），附件已停用' };
  }
  return { available: true, maxFileBytes: FILE_MAX, imageTypes: [...IMAGE_TYPES] };
}

export function createRoutes({ pool, ready = Promise.resolve(), health, guarded = (handler) => handler, dispatcher, executor, attachments = () => undefined, now = () => new Date(), delivery, workspaceConfig }) {
  const kick = () => {
    dispatcher?.tick().catch(() => {});
    delivery?.runHostStages().catch(() => {});
  };
  async function runCleanup(itemId, requested) {
    const result = {};
    if (requested.workspace === true) {
      try { result.workspace = await removeWorkspace(pool, workspaceConfig, itemId); }
      catch (error) { result.workspace = { ok: false, reason: error instanceof Error ? error.message : String(error) }; }
    }
    if (requested.session === true) {
      const archived = [];
      const failed = [];
      for (const { id } of await listItemSessions(pool, itemId)) {
        if (typeof executor?.archiveSession !== 'function') { failed.push({ id, reason: 'executor-unavailable' }); continue; }
        try { await executor.archiveSession(id); archived.push(id); }
        catch (error) { failed.push({ id, reason: error instanceof Error ? error.message : String(error) }); }
      }
      result.session = { ok: failed.length === 0, archived, failed };
    }
    return result;
  }
  const needDelivery = () => {
    if (!delivery) throw new LedgerError(503, 'delivery-unavailable');
    return delivery;
  };
  const withDb = (handler) => guarded(async (req, res) => {
    if (!pool) return writeJson(res, 503, { ok: false, error: 'database-unavailable' });
    try {
      await ready;
      await handler(req, res);
    } catch (error) {
      fail(res, error);
    }
  });

  const actions = {
    create: async (body) => {
      if (body.flow !== undefined) {
        const created = await createFlowItem(pool, body, now());
        kick();
        return { status: 201, body: { ok: true, ...created } };
      }
      if (body.plain === undefined) return { status: 201, body: { ok: true, item: await createItem(pool, body.item) } };
      const created = await createPlainItem(pool, body.item, body.plain, now());
      kick();
      return { status: 201, body: { ok: true, ...created } };
    },
    archive: async (body) => {
      const result = await archiveItem(pool, { itemId: body.itemId, expectedVersion: body.expectedVersion });
      const cleanup = body.cleanup && typeof body.cleanup === 'object' ? await runCleanup(body.itemId, body.cleanup) : null;
      return { status: 200, body: { ok: true, ...result, ...(cleanup ? { cleanup } : {}) } };
    },
    restore: (body) => restoreItem(pool, { itemId: body.itemId, expectedVersion: body.expectedVersion }).then((result) => ({ status: 200, body: { ok: true, ...result } })),
    edit: (body) => editItem(pool, body.itemId, body.expectedVersion, body.patch).then((item) => ({ status: 200, body: { ok: true, item } })),
    editPlain: (body) => editPlainItem(pool, body.itemId, body.expectedVersion, body.plain, now()).then((result) => ({ status: 200, body: { ok: true, ...result } })),
    configureFlow: (body) => configureFlowItem(pool, body, now()).then((result) => ({ status: 200, body: { ok: true, ...result } })),
    run: (body, req) => runAction(body, req, false),
    continue: (body, req) => runAction(body, req, true),
    cancel: async (body) => {
      const result = await requestCancel(pool, body.itemId, body.expectedVersion);
      dispatcher?.cancel(result.executionId);
      return { status: 200, body: { ok: true, ...result } };
    },
    decide: async (body) => {
      const result = await decideInteraction(pool, body, now());
      if (result.rejected) return { status: 409, body: { ok: false, error: result.rejected, replacementId: result.replacementId } };
      kick();
      return { status: 200, body: { ok: true, ...result } };
    },
    editSpec: (body) => editSpec(pool, body, now()).then((result) => ({ status: 200, body: { ok: true, ...result } })),
    policy: async (body) => ({ status: 200, body: { ok: true, policy: await updateTypePolicy(pool, body) } }),
    settings: async (body) => ({ status: 200, body: { ok: true, settings: await updateSettings(pool, body.patch) } }),
    reconcile: async (body) => ({ status: 200, body: { ok: true, ...(await needDelivery().reconcile(body.itemId, body.evidence)) } }),
    takeover: async (body) => ({ status: 200, body: { ok: true, ...(await needDelivery().takeover(body.itemId)) } }),
    push: async (body) => {
      const result = await needDelivery().requestPush(body.itemId, body.target);
      return { status: 409, body: { ok: false, error: result.refused, reason: result.reason, takeover: result.takeover } };
    },
    reconcileNotification: async (body) => ({ status: 200, body: { ok: true, notification: await needDelivery().reconcileNotification(body) } }),
    flushNotifications: async () => ({ status: 200, body: { ok: true, notifications: await needDelivery().flushOutbox() } }),
  };

  async function runAction(body, req, continueSession) {
    const flowRun = !continueSession && typeof body.itemId === 'string' && (await pool.query('select 1 from tb_tf_flow f join tb_tf_work_item w on w.id = f.work_item_id where w.uid::text = $1', [body.itemId])).rows.length > 0;
    const intent = flowRun ? await requestStage(pool, { idempotencyKey: req.headers['idempotency-key'], itemId: body.itemId, expectedVersion: body.expectedVersion }) : await requestPlainRun(pool, {
      idempotencyKey: req.headers['idempotency-key'],
      itemId: body.itemId,
      expectedVersion: body.expectedVersion,
      prompt: body.prompt,
      continueSession,
    });
    kick();
    return { status: intent.replayed ? 200 : 202, body: { ok: true, ...intent } };
  }

  async function capabilities() {
    const safe = async (work) => { try { return { available: true, value: await work() }; } catch (error) { return { available: false, reason: error instanceof Error ? error.message : String(error) }; } };
    return {
      attachments: attachmentCapability(attachments()),
      permissions: PERMISSIONS,
      presets: executor ? await safe(() => executor.presets()) : { available: false, reason: 'DSH 会话执行器不可用' },
      models: executor ? await safe(() => executor.modelCatalog()) : { available: false, reason: 'DSH 会话执行器不可用' },
      executor: dispatcher && (dispatcher.available?.() ?? true) ? { available: true } : { available: false, reason: '执行器未启动：数据库不可用或另一宿主持有调度锁' },
    };
  }

  return [
    {
      kind: 'exact',
      path: API_PREFIX + '/health',
      handler: guarded(async (req, res) => {
        if (method(req, res, 'GET')) writeJson(res, 200, await health());
      }),
    },
    {
      kind: 'exact',
      path: API_PREFIX + '/items',
      handler: withDb(async (req, res) => {
        if (!method(req, res, 'GET')) return;
        const query = new URL(req.url, 'http://local').searchParams;
        const page = await listItems(pool, { limit: query.get('limit') ?? undefined, cursor: query.get('cursor') ?? undefined, archived: query.get('archived') === '1' });
        const plain = await getPlainByItemIds(pool, page.items.map((item) => item.id));
        writeJson(res, 200, { ok: true, ...page, plain: Object.fromEntries(plain) });
      }),
    },
    {
      kind: 'prefix',
      path: API_PREFIX + '/items',
      handler: withDb(async (req, res) => {
        if (!method(req, res, 'GET')) return;
        const url = new URL(req.url, 'http://local');
        const { pathname } = url;
        if (!pathname.startsWith(API_PREFIX + '/items/')) return writeJson(res, 404, { ok: false, error: 'not-found' });
        const rest = pathname.slice((API_PREFIX + '/items/').length).split('/');
        const id = decodeURIComponent(rest[0] ?? '');
        if (rest.length === 1) {
          const base = await getItem(pool, id);
          const flow = await getFlowDetail(pool, id);
          const item = projectFlow(base, flow);
          const plain = (await getPlainByItemIds(pool, [id])).get(id) ?? null;
          return writeJson(res, 200, { ok: true, item, plain, flow, history: await listHistory(pool, id) });
        }
        if (rest.length === 2 && rest[1] === 'cleanup') {
          await getItem(pool, id);
          return writeJson(res, 200, { ok: true, ...(await previewCleanup(pool, workspaceConfig, id)) });
        }
        if (rest.length === 2 && rest[1] === 'intents') {
          await getItem(pool, id);
          return writeJson(res, 200, { ok: true, intents: await listIntents(pool, id) });
        }
        if (rest.length === 2 && rest[1] === 'activity') {
          return writeJson(res, 200, await executionActivity(pool, executor, id, url.searchParams.get('executionId')));
        }
        writeJson(res, 404, { ok: false, error: 'not-found' });
      }),
    },
    {
      kind: 'exact',
      path: API_PREFIX + '/config',
      handler: withDb(async (req, res) => {
        if (!method(req, res, 'GET')) return;
        const settings = await getSettings(pool);
        writeJson(res, 200, { ok: true, settings, usage: await tokensUsedToday(pool, settings, now()), capabilities: await capabilities(), flow: await getTypePolicies(pool) });
      }),
    },
    {
      kind: 'exact',
      path: API_PREFIX + '/inbox',
      handler: withDb(async (req, res) => {
        if (!method(req, res, 'GET')) return;
        await expireInteractions(pool, now());
        const query = new URL(req.url, 'http://local').searchParams;
        writeJson(res, 200, { ok: true, ...(await listInbox(pool, { limit: query.get('limit') ?? undefined })) });
      }),
    },
    {
      kind: 'exact',
      path: API_PREFIX + '/attachments',
      handler: guarded(async (req, res) => {
        if (!method(req, res, 'POST')) return;
        const store = attachments();
        const capability = attachmentCapability(store);
        if (!capability.available) return writeJson(res, 503, { ok: false, error: 'attachments-unavailable', reason: capability.reason });
        const query = new URL(req.url, 'http://local').searchParams;
        const name = (query.get('name') ?? 'attachment').replace(/[\\/\r\n]/g, '_').slice(0, 200);
        const mediaType = String(req.headers['content-type'] ?? 'application/octet-stream').split(';')[0].trim().toLowerCase();
        try {
          if (IMAGE_TYPES.has(mediaType)) {
            const data = new Uint8Array(await readBytes(req, FILE_MAX));
            await store.validateImage?.({ data, mediaType, name });
            const ref = await store.saveImage({ data, mediaType, name });
            return writeJson(res, 201, { ok: true, attachment: { kind: 'image', attachmentId: String(ref.attachmentId), name: ref.name ?? name, bytes: ref.bytes ?? data.byteLength, mediaType: ref.mediaType ?? mediaType, width: ref.width, height: ref.height } });
          }
          const data = await readBytes(req, FILE_MAX);
          const ref = await store.saveFileStream({ data: (async function* () { yield new Uint8Array(data); })(), name });
          writeJson(res, 201, { ok: true, attachment: { kind: 'file', attachmentId: String(ref.attachmentId), name: ref.name || name, bytes: ref.bytes ?? data.length, mediaType } });
        } catch (error) {
          if (error instanceof LedgerError) return writeJson(res, error.status, { ok: false, error: error.code, ...error.detail });
          writeJson(res, 400, { ok: false, error: 'attachment-rejected', reason: error instanceof Error ? error.message : String(error) });
        }
      }),
    },
    {
      kind: 'exact',
      path: API_PREFIX + '/action',
      handler: withDb(async (req, res) => {
        if (!method(req, res, 'POST')) return;
        const body = await readJson(req);
        const action = Object.hasOwn(actions, body?.action) ? actions[body.action] : undefined;
        if (!action) return writeJson(res, 400, { ok: false, error: 'unknown-action' });
        const { status, body: payload } = await action(body, req);
        writeJson(res, status, payload);
      }),
    },
  ];
}
