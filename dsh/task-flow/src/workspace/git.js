import { lstat, readdir, realpath } from 'node:fs/promises';
import { homedir } from 'node:os';
import { isAbsolute, join, sep } from 'node:path';
import { assertRan, childEnv, MiB, parseJson, runTrusted, SourceError } from '../sources/runner.js';

export class WorkspaceError extends Error {
  constructor(code, status = 400, detail = {}) {
    super(code);
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

const SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const REF = /^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$/;
export const FULL_SHA = /^[0-9a-f]{40}$/;

const badRefTail = (value) => value.includes('..') || value.endsWith('.') || value.endsWith('.lock') || value.endsWith('/') || value.includes('//') || value.includes('/.');

export function assertSegment(value, label) {
  if (typeof value !== 'string' || !SEGMENT.test(value) || badRefTail(value)) throw new WorkspaceError('invalid-' + label, 400, { value: String(value).slice(0, 80) });
  return value;
}

export function assertBaseline(value) {
  if (typeof value !== 'string' || !(FULL_SHA.test(value) || (REF.test(value) && !badRefTail(value)))) throw new WorkspaceError('invalid-baseline', 400, { value: String(value).slice(0, 80) });
  return value;
}

export const inside = (root, path) => path !== root && path.startsWith(root.endsWith(sep) ? root : root + sep);

export function expandHome(path) {
  if (path === '~') return homedir();
  return path.startsWith('~/') ? join(homedir(), path.slice(2)) : path;
}

export async function realRoot(root) {
  const path = expandHome(root ?? '');
  if (!isAbsolute(path)) throw new WorkspaceError('workspace-root-not-configured', 503);
  try {
    return await realpath(path);
  } catch {
    throw new WorkspaceError('workspace-root-missing', 503, { root: path });
  }
}

export async function containedPath(root, segments) {
  let current = root;
  let missing = false;
  for (const segment of segments) {
    const next = join(current, segment);
    if (missing) { current = next; continue; }
    try {
      current = await realpath(next);
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      missing = true;
      current = next;
      continue;
    }
    if (!inside(root, current)) throw new WorkspaceError('path-escapes-root', 400, { segment });
  }
  return current;
}

export function parseRemote(url) {
  const text = String(url ?? '').trim();
  let m = text.match(/^(?:https?|ssh|git):\/\/(?:[^@/]+@)?([^/:]+)(?::\d+)?\/(.+?)(?:\.git)?\/?$/);
  if (m) return { host: m[1], path: m[2] };
  m = text.match(/^(?:[^@/]+@)?([^:/]+):(.+?)(?:\.git)?\/?$/);
  if (m) return { host: m[1], path: m[2] };
  return undefined;
}

export const gitEnv = (cfg) => ({ ...childEnv(), ...cfg.env, GIT_TERMINAL_PROMPT: '0', GIT_OPTIONAL_LOCKS: '0', LC_ALL: 'C' });

export async function git(cfg, cwd, args, { timeoutMs = 30000 } = {}) {
  const result = await runTrusted({ file: 'git', args: cwd ? ['-C', cwd, ...args] : args, timeoutMs, maxOutputBytes: MiB, signal: cfg.signal, env: gitEnv(cfg) });
  assertRan(result, 'git ' + args[0]);
  return { code: result.exitCode, out: result.stdout.trim(), err: result.stderr.trim() };
}

const GITLAB_EXIT = { 2: 'AUTH', 3: 'AMBIGUOUS', 4: 'NOT_FOUND', 5: 'REFUSED' };

export async function gitlab(cfg, args) {
  const env = { ...childEnv(), ...cfg.env, GITLAB_WORKSPACE_ROOT: cfg.root };
  if (cfg.gitlabHost) env.GITLAB_HOST = cfg.gitlabHost;
  const result = await runTrusted({ file: cfg.gitlabScript, args, timeoutMs: cfg.timeoutMs ?? 600000, signal: cfg.signal, env });
  assertRan(result, 'gitlab ' + args[0]);
  const out = parseJson(result.stdout.trim().split('\n').pop() ?? '');
  if (!out || typeof out !== 'object') throw new SourceError('BAD_OUTPUT', 'gitlab ' + args[0] + ' 输出不是 JSON', { stderr: result.stderr.slice(-300) });
  if (result.exitCode === 0 && out.ok === true) return { ok: true, out };
  return { ok: false, code: GITLAB_EXIT[result.exitCode] ?? out.code ?? 'FAIL', exitCode: result.exitCode, message: out.message ?? result.stderr.trim().slice(-300), out };
}

export async function isDir(path) {
  try {
    return (await lstat(path)).isDirectory();
  } catch {
    return false;
  }
}

export async function gitDirs(dir) {
  const found = [];
  if (await exists(join(dir, '.git'))) found.push(dir);
  for (const entry of await readdir(dir, { withFileTypes: true }).catch(() => [])) {
    if (!entry.isDirectory() || entry.name.startsWith('.')) continue;
    const child = join(dir, entry.name);
    if (await exists(join(child, '.git'))) found.push(child);
  }
  return found;
}

async function exists(path) {
  try {
    await lstat(path);
    return true;
  } catch {
    return false;
  }
}
