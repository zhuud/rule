import { existsSync } from 'node:fs';
import { requestHash } from '../core/ledger.js';
import { assertRan, MiB, parseJson, runTrusted, SourceError } from './runner.js';

export const LARK_DEFAULTS = {
  cli: ['/opt/homebrew/bin/lark-cli', '/usr/local/bin/lark-cli'].find((path) => existsSync(path)) ?? '/opt/homebrew/bin/lark-cli',
  timeoutMs: 60 * 1000,
  maxOutputBytes: MiB,
  maxPages: 40,
  pageSize: 50,
};
const AUTH_CODES = new Set([99991661, 99991663, 99991664, 99991665, 99991668, 99991677, 99991679]);
const AUTH_TEXT = /auth login|not logged in|need.{0,20}login|token.{0,20}(expired|invalid)|unauthori[sz]ed|99991(661|663|664|665|668|677|679)/i;
const GUID = /^[A-Za-z0-9-]{1,200}$/;
const PAGE_TOKEN = /^[A-Za-z0-9_\-=+/.]{1,1024}$/;

function rejectOutput(result) {
  const body = parseJson(result.stdout.trim()) ?? parseJson(result.stderr.trim());
  const code = Number(body?.code ?? body?.error?.code);
  if (AUTH_CODES.has(code) || AUTH_TEXT.test(result.stderr) || AUTH_TEXT.test(result.stdout)) {
    return new SourceError('AUTH_REQUIRED', '飞书需要本人登录；运行 lark-cli auth login');
  }
  return new SourceError('LARK_REJECTED', 'lark-cli 返回失败：' + (body?.msg ?? body?.error?.message ?? 'exit ' + result.exitCode).toString().slice(0, 300));
}

function httpsUrl(value) {
  if (typeof value !== 'string') return undefined;
  try { return new URL(value).protocol === 'https:' ? value : undefined; } catch { return undefined; }
}

function dueAt(due) {
  const ms = Number(due?.timestamp);
  return Number.isFinite(ms) && ms > 0 ? new Date(ms).toISOString() : undefined;
}

// 由消息建的任务标题是原文：去掉开头的 @人 与图片占位
export function cleanTitle(summary) {
  return String(summary ?? '').replace(/\[图片\]/g, ' ').replace(/^(\s*@[^\s@]+)+/, '').replace(/\s+/g, ' ').trim().slice(0, 500);
}

export function normalizeLarkTask(task, syncedAt) {
  if (!task || typeof task !== 'object' || typeof task.guid !== 'string' || !GUID.test(task.guid)) {
    throw new SourceError('INVALID_RESPONSE', '飞书任务缺少有效 GUID');
  }
  if (task.summary !== undefined && typeof task.summary !== 'string') throw new SourceError('INVALID_RESPONSE', '飞书任务标题不是字符串');
  const url = httpsUrl(task.url);
  const due = dueAt(task.due);
  const item = {
    type: 'task',
    title: cleanTitle(task.summary) || '(无标题)',
    description: typeof task.description === 'string' ? task.description : '',
    source: { kind: 'lark', mode: 'adapter', externalId: task.guid, ...(url ? { url } : {}), rawType: 'task', syncedAt },
    meta: { ...(due ? { dueAt: due } : {}), links: url ? [url] : [] },
  };
  item.source.contentHash = requestHash(item);
  return item;
}

export const CONTEXT_HEADING = '## 来源上下文';
const CONTEXT_MAX = 30000;
const LINE_MAX = 1500;
const WINDOW_BEFORE_MS = 30 * 60 * 1000;
const WINDOW_AFTER_MS = 6 * 3600 * 1000;
const SEARCH_BACK_MS = 7 * 24 * 3600 * 1000;

export function htmlToText(html) {
  return String(html ?? '')
    .replace(/<img[^>]*>/gi, '[图片]')
    .replace(/<br\s*\/?>|<\/p>|<\/figure>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&')
    .replace(/\n{2,}/g, '\n').trim();
}

const flat = (value) => htmlToText(value).replace(/!\[Image\]\([^)]*\)/g, '[图片]').replace(/\s+/g, ' ').trim();
// 搜索词取原消息最长一段正文（去掉 @人 与图片）的开头与结尾：转发到别处的同一件事常只保留后半句
export function searchPhrases(text) {
  const parts = flat(text).replace(/@[^\s@]+/g, ' ').replace(/\[图片\]/g, ' ').split(/[，,。；;！!？?\s]+/).filter(Boolean);
  const longest = parts.sort((a, b) => b.length - a.length)[0] ?? '';
  const trim = (p) => p.replace(/^[\p{P}\p{S}]+|[\p{P}\p{S}]+$/gu, '');
  return [...new Set([longest.slice(0, 40), longest.slice(-16)].map(trim))].filter((p) => p.length >= 6);
}

const localTime = (ms) => {
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, '0');
  const offset = -d.getTimezoneOffset();
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds())
    + (offset >= 0 ? '+' : '-') + pad(Math.floor(Math.abs(offset) / 60)) + ':' + pad(Math.abs(offset) % 60);
};
const parseLocal = (text) => { const ms = new Date(String(text ?? '').replace(' ', 'T')).getTime(); return Number.isFinite(ms) ? ms : undefined; };
const messageLine = (m) => '- [' + (m.create_time ?? '') + '] ' + (m.sender?.name ?? m.sender?.id ?? '?') + '：' + flat(m.content).slice(0, LINE_MAX);

// 补读任务背后的对话：任务详情与评论、来源消息、消息所在群聊的前后窗口与话题。只读，失败不影响建卡
export function createLarkEnricher(options) {
  const call = async (args) => {
    const result = await runTrusted({ file: options.cli, args: [...args, '--as', 'user', '--format', 'json'], timeoutMs: options.timeoutMs, maxOutputBytes: options.maxOutputBytes, env: options.env });
    assertRan(result, 'lark-cli');
    const body = parseJson(result.stdout);
    if (result.exitCode !== 0 || body === undefined || body.ok === false || (body.code !== undefined && body.code !== 0)) throw rejectOutput(result);
    return body.data ?? {};
  };
  const messages = (data) => (Array.isArray(data.messages) ? data.messages : Array.isArray(data.items) ? data.items : []);
  return async function enrichLark(item, now = new Date()) {
    const guid = item.source.externalId;
    const sections = [];
    const gaps = [];
    const attempt = async (label, work) => {
      try { return await work(); } catch (error) {
        if (error instanceof SourceError && error.code === 'AUTH_REQUIRED') throw error;
        gaps.push(label + '：' + String(error?.message ?? error).slice(0, 200));
        return undefined;
      }
    };
    const task = (await attempt('任务详情', () => call(['api', 'GET', '/open-apis/task/v2/tasks/' + guid, '--params', JSON.stringify({ user_id_type: 'open_id' })])))?.task;
    const createdMs = Number(task?.created_at) || now.getTime();
    const sources = (task?.origin?.refer_resources ?? []).filter((r) => r?.type === 'message' && r.source_message?.content).slice(0, 2);
    const seen = new Set();
    for (const ref of sources) {
      const text = htmlToText(ref.source_message.content);
      sections.push('### 原消息\n' + text.slice(0, LINE_MAX * 2));
      const phrases = searchPhrases(text);
      if (phrases.length === 0) { gaps.push('原消息正文过短，未定位所在会话'); continue; }
      const found = [];
      for (const phrase of phrases) {
        const data = await attempt('定位原消息', () => call(['im', '+messages-search', '--query', phrase, '--start', localTime(createdMs - SEARCH_BACK_MS), '--end', localTime(createdMs + 10 * 60 * 1000), '--page-size', '10', '--no-reactions']));
        for (const m of messages(data ?? {})) if (!found.some((f) => f.message_id === m.message_id)) found.push(m);
      }
      // 同一件事常被转发到多个群或话题：取建任务前后一天内的前三条
      const hits = found.filter((m) => phrases.some((p) => flat(m.content).includes(p)) && Math.abs((parseLocal(m.create_time) ?? createdMs) - createdMs) <= 24 * 3600 * 1000).slice(0, 3);
      if (hits.length === 0) gaps.push('未在可见会话中找到原消息');
      for (const hit of hits) {
        const key = hit.thread_id || hit.chat_id;
        if (!key || seen.has(key)) continue;
        seen.add(key);
        const at = parseLocal(hit.create_time) ?? createdMs;
        const where = '「' + (hit.chat_name ?? hit.chat_id) + '」';
        const listed = hit.thread_id
          ? await attempt('话题 ' + where, () => call(['im', '+threads-messages-list', '--thread', hit.thread_id, '--order', 'asc', '--page-size', '50', '--no-reactions']))
          : await attempt('群聊 ' + where, () => call(['im', '+chat-messages-list', '--chat-id', hit.chat_id, '--start', localTime(at - WINDOW_BEFORE_MS), '--end', localTime(at + WINDOW_AFTER_MS), '--order', 'asc', '--page-size', '50', '--no-reactions']));
        const list = messages(listed ?? {}).slice(0, 50);
        if (list.length === 0) continue;
        const link = httpsUrl(hit.message_app_link);
        sections.push('### ' + (hit.thread_id ? '话题 ' : '群聊 ') + where + (link ? ' [打开](' + link + ')' : '') + '（' + list.length + ' 条）\n' + list.map(messageLine).join('\n'));
      }
    }
    const comments = await attempt('任务评论', () => call(['api', 'GET', '/open-apis/task/v2/comments', '--params', JSON.stringify({ resource_type: 'task', resource_id: guid, page_size: 50 })]));
    const commentLines = (comments?.items ?? []).map((c) => '- ' + (c.creator?.id ?? '?') + '：' + flat(c.content).slice(0, LINE_MAX));
    if (commentLines.length > 0) sections.push('### 任务评论\n' + commentLines.join('\n'));
    const head = [CONTEXT_HEADING + '（自动获取 ' + localTime(now.getTime()) + '）', '- 飞书任务：' + (item.source.url ?? guid) + (task?.description ? '\n- 任务描述：' + task.description : '')];
    if (sources.length === 0) head.push('- 任务不是从消息创建的，没有可追溯的对话');
    if (gaps.length > 0) head.push('> 上下文获取不完整：' + gaps.join('；'));
    const description = [head.join('\n'), ...sections].join('\n\n');
    return { description: description.length > CONTEXT_MAX ? description.slice(0, CONTEXT_MAX) + '\n…（已截断）' : description, complete: gaps.length === 0 };
  };
}

const isCompleted = (task) => task.completed_at !== undefined && task.completed_at !== null && String(task.completed_at) !== '0' && task.completed_at !== '';

export function createLarkAdapter(overrides = {}) {
  const options = { ...LARK_DEFAULTS, ...overrides };
  const enrich = createLarkEnricher(options);
  return Object.assign(async function fetchLark({ now = new Date() }) {
    const syncedAt = now.toISOString();
    const seen = new Map();
    const tokens = new Set();
    let pageToken;
    let pages = 0;
    do {
      if (++pages > options.maxPages) throw new SourceError('LIMIT_EXCEEDED', '飞书任务超过 ' + options.maxPages + ' 页，游标不动');
      const params = { type: 'my_tasks', completed: false, page_size: options.pageSize, user_id_type: 'open_id', ...(pageToken ? { page_token: pageToken } : {}) };
      const args = ['api', 'GET', '/open-apis/task/v2/tasks', '--as', 'user', '--format', 'json', '--params', JSON.stringify(params)];
      const result = await runTrusted({ file: options.cli, args, timeoutMs: options.timeoutMs, maxOutputBytes: options.maxOutputBytes, env: options.env });
      assertRan(result, 'lark-cli');
      const body = parseJson(result.stdout);
      if (result.exitCode !== 0 || body === undefined || (body.code !== undefined && body.code !== 0)) throw rejectOutput(result);
      const data = body.data;
      if (!data || typeof data !== 'object' || (data.items !== undefined && !Array.isArray(data.items)) || typeof data.has_more !== 'boolean') {
        throw new SourceError('INVALID_RESPONSE', '飞书分页结构不完整，整批丢弃', { page: pages });
      }
      for (const task of data.items ?? []) {
        const item = normalizeLarkTask(task, syncedAt);
        if (!isCompleted(task) && !seen.has(item.source.externalId)) seen.set(item.source.externalId, item);
      }
      pageToken = undefined;
      if (data.has_more) {
        const token = data.page_token;
        if (typeof token !== 'string' || !PAGE_TOKEN.test(token) || tokens.has(token)) {
          throw new SourceError('INVALID_RESPONSE', '飞书分页令牌缺失或重复，整批丢弃', { page: pages });
        }
        tokens.add(token);
        pageToken = token;
      }
    } while (pageToken);
    return { items: [...seen.values()], cursor: { syncedAt }, stats: { pages } };
  }, { enrich });
}
