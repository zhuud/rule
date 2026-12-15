import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { ajv } from '../core/schema.js';
import { assertRan, MiB, parseJson, runTrusted, SourceError } from './runner.js';

const SKILL = join(homedir(), '.agents', 'skills', 'sy-pm');
export const PM_DEFAULTS = {
  script: join(SKILL, 'scripts', 'pm'),
  schemaPath: join(SKILL, 'schema', 'pull.schema.json'),
  timeoutMs: 15 * 60 * 1000,
  maxOutputBytes: MiB,
  maxCalls: 32,
};
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const SPLIT_CODES = new Set(['LIMIT_EXCEEDED', 'OUTPUT_LIMIT']);
const DAY = 86400000;
const validators = new Map();

function validator(schemaPath) {
  if (!validators.has(schemaPath)) validators.set(schemaPath, ajv.compile(JSON.parse(readFileSync(schemaPath, 'utf8'))));
  return validators.get(schemaPath);
}

const toDay = (text) => Date.parse(text + 'T00:00:00Z');
const fromDay = (ms) => new Date(ms).toISOString().slice(0, 10);

function shanghaiToday(now) {
  return new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 10);
}

function shiftMonth(text, step) {
  const [y, m, d] = text.split('-').map(Number);
  const index = y * 12 + m - 1 + step;
  const year = Math.floor(index / 12);
  const month = index % 12;
  const last = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  return fromDay(Date.UTC(year, month, Math.min(d, last)));
}

export function pmWindow(config = {}, now = new Date()) {
  if (config.start === undefined && config.end === undefined) {
    const today = shanghaiToday(now);
    return { start: shiftMonth(today, -1), end: shiftMonth(today, 1) };
  }
  const { start, end } = config;
  if (!DATE.test(start ?? '') || !DATE.test(end ?? '') || Number.isNaN(toDay(start)) || Number.isNaN(toDay(end))) {
    throw new SourceError('CONFIG_ERROR', 'PM 排期窗口须为成对的 YYYY-MM-DD');
  }
  const days = (toDay(end) - toDay(start)) / DAY;
  if (days < 0 || days >= 365) throw new SourceError('CONFIG_ERROR', 'PM 排期窗口含两端 1 至 365 天');
  return { start, end };
}

function needsFull(cursor, config, now, full) {
  if (full || !cursor?.since) return true;
  const hours = config.reconcileHours ?? 24;
  return !cursor.lastFullAt || now.getTime() - Date.parse(cursor.lastFullAt) >= hours * 3600000;
}

async function pullOnce(options, range, since) {
  const args = ['pull', '--assignee', 'me', ...(since ? ['--since', since] : []), '--start', range.start, '--end', range.end];
  const result = await runTrusted({ file: options.script, args, timeoutMs: options.timeoutMs, maxOutputBytes: options.maxOutputBytes, env: options.env });
  assertRan(result, 'sy-pm pull');
  if (result.exitCode !== 0) {
    const error = parseJson(result.stderr.trim());
    const code = typeof error?.code === 'string' ? error.code : 'SCRIPT_FAILED';
    throw new SourceError(code, typeof error?.message === 'string' ? error.message : 'sy-pm pull 退出码 ' + result.exitCode, { range });
  }
  const output = parseJson(result.stdout);
  const validate = validator(options.schemaPath);
  if (output === undefined || !validate(output)) {
    throw new SourceError('INVALID_RESPONSE', 'sy-pm pull 输出不符合 pull.schema.json', { range, errors: validate.errors ?? null });
  }
  return output;
}

export function createPmAdapter(overrides = {}) {
  const options = { ...PM_DEFAULTS, ...overrides };
  return async function fetchPm({ config = {}, cursor, now = new Date(), full = false }) {
    const isFull = needsFull(cursor, config, now, full);
    const since = isFull ? undefined : cursor.since;
    const queue = [pmWindow(config, now)];
    const items = [];
    const stamps = [];
    let calls = 0;
    while (queue.length > 0) {
      const range = queue.shift();
      if (++calls > options.maxCalls) throw new SourceError('LIMIT_EXCEEDED', 'PM 窗口拆分次数超过上限，游标不动', { calls });
      try {
        const output = await pullOnce(options, range, since);
        items.push(...output.items);
        stamps.push(output.nextCursor);
      } catch (error) {
        if (!(error instanceof SourceError) || !SPLIT_CODES.has(error.code) || range.start === range.end) throw error;
        const mid = fromDay(toDay(range.start) + Math.floor((toDay(range.end) - toDay(range.start)) / DAY / 2) * DAY);
        queue.unshift({ start: range.start, end: mid }, { start: fromDay(toDay(mid) + DAY), end: range.end });
      }
    }
    const next = stamps.reduce((min, stamp) => (Date.parse(stamp) < Date.parse(min) ? stamp : min));
    return {
      items,
      cursor: { since: next, lastFullAt: isFull ? next : cursor.lastFullAt },
      stats: { calls, full: isFull },
    };
  };
}
