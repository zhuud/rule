import { lstat, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { runTrusted } from '../sources/runner.js';
import { gitEnv } from '../workspace/git.js';

const OUT_MAX = 16 << 20;
export const TRAILER = 'Task-Flow-Delivery';

export class RepoError extends Error {
  constructor(code, detail = {}, { definite = true } = {}) {
    super(code);
    this.code = code;
    this.detail = detail;
    this.definite = definite;
  }
}

// 不裁剪输出：porcelain 首列可能是空格
async function gitRaw(cfg, dir, args, { env = {}, timeoutMs = 60000 } = {}) {
  const result = await runTrusted({ file: 'git', args: ['-C', dir, ...args], timeoutMs, maxOutputBytes: OUT_MAX, signal: cfg.signal, env: { ...gitEnv(cfg), GIT_LITERAL_PATHSPECS: '1', ...env } });
  if (result.spawnError || result.timedOut || result.overflow || result.signal) {
    throw new RepoError('git-not-completed', { args: args.slice(0, 2), timedOut: result.timedOut, signal: result.signal ?? null }, { definite: false });
  }
  return { code: result.exitCode, out: result.stdout, err: result.stderr.trim() };
}

async function gitOk(cfg, dir, args, options) {
  const r = await gitRaw(cfg, dir, args, options);
  if (r.code !== 0) throw new RepoError('git-failed', { args: args.slice(0, 2), stderr: r.err.slice(-300) });
  return r.out.trim();
}

// 路径 → 内容摘要（文件已删除为 null）
export async function dirtyFiles(cfg, dir) {
  const status = await gitRaw(cfg, dir, ['status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames']);
  if (status.code !== 0) throw new RepoError('git-failed', { args: ['status'], stderr: status.err.slice(-300) });
  const files = {};
  for (const entry of status.out.split('\0')) {
    if (entry.length < 4) continue;
    const path = entry.slice(3);
    const exists = await lstat(join(dir, path)).then(() => true, () => false);
    files[path] = exists ? await gitOk(cfg, dir, ['hash-object', '--', path]) : null;
  }
  return files;
}

// 只把归属本任务的改动写入临时索引，得到可提交的树；不触碰用户索引
export async function taskTree(cfg, dir, foreign = {}, baseSha) {
  const head = await gitOk(cfg, dir, ['rev-parse', 'HEAD']);
  const current = await dirtyFiles(cfg, dir);
  const ours = [];
  const excluded = [];
  for (const [path, hash] of Object.entries(current)) {
    if (!Object.hasOwn(foreign, path)) ours.push(path);
    else excluded.push({ path, reason: foreign[path] === hash ? 'pre-existing' : 'mixed-ownership' });
  }
  const tmp = await mkdtemp(join(tmpdir(), 'tf-index-'));
  try {
    const env = { GIT_INDEX_FILE: join(tmp, 'index') };
    await gitOk(cfg, dir, ['read-tree', head], { env });
    for (let i = 0; i < ours.length; i += 200) await gitOk(cfg, dir, ['add', '-A', '--', ...ours.slice(i, i + 200)], { env });
    const tree = await gitOk(cfg, dir, ['write-tree'], { env });
    const base = baseSha || head;
    const numstat = await gitRaw(cfg, dir, ['diff-tree', '-r', '-z', '--no-renames', '--numstat', base, tree]);
    const files = [];
    const parts = numstat.out.split('\0').filter(Boolean);
    for (const part of parts) {
      const [added, deleted, path] = part.split('\t');
      if (path !== undefined) files.push({ path, added: added === '-' ? null : Number(added), deleted: deleted === '-' ? null : Number(deleted) });
    }
    const headTree = await gitOk(cfg, dir, ['rev-parse', head + '^{tree}']);
    return { head, tree, headTree, ours: ours.sort(), excluded, files };
  } finally {
    await rm(tmp, { recursive: true, force: true });
  }
}

export const fileSummary = (files) => ({
  count: files.length,
  added: files.reduce((sum, f) => sum + (f.added ?? 0), 0),
  deleted: files.reduce((sum, f) => sum + (f.deleted ?? 0), 0),
  list: files.slice(0, 200),
});

// 本地提交：先校验分支与 HEAD，再 commit-tree + CAS update-ref；只有 update-ref 之后的不确定才算结果未知
export async function commitTask(cfg, dir, { branch, expected, message, deliveryUid }) {
  const current = (await gitRaw(cfg, dir, ['symbolic-ref', '-q', '--short', 'HEAD'])).out.trim();
  if (current !== branch) throw new RepoError('branch-mismatch', { expected: branch, actual: current || null });
  const now = await taskTree(cfg, dir, expected.foreign, expected.baseSha);
  if (now.head !== expected.head || now.tree !== expected.tree) throw new RepoError('verification-stale', { head: now.head, tree: now.tree });
  if (now.tree === now.headTree) return { commit: now.head, created: false, files: now.files, excluded: now.excluded };
  const body = message + '\n\n' + TRAILER + ': ' + deliveryUid + '\n';
  const sha = await gitOk(cfg, dir, ['commit-tree', now.tree, '-p', now.head, '-m', body]);
  await cfg.checkpoint?.();
  let moved;
  try {
    moved = await gitRaw(cfg, dir, ['update-ref', '-m', 'task-flow local commit', 'refs/heads/' + branch, sha, now.head]);
  } catch (error) {
    throw new RepoError('update-ref-unknown', { commit: sha, cause: error.code }, { definite: false });
  }
  if (moved.code !== 0) throw new RepoError('head-moved', { stderr: moved.err.slice(-300) });
  if (now.ours.length) {
    for (let i = 0; i < now.ours.length; i += 200) {
      await cfg.checkpoint?.();
      await gitRaw(cfg, dir, ['reset', '-q', 'HEAD', '--', ...now.ours.slice(i, i + 200)]);
    }
  }
  return { commit: sha, created: true, files: now.files, excluded: now.excluded };
}

export async function findDeliveryCommit(cfg, dir, { baseSha, branch, deliveryUid }) {
  const range = baseSha ? baseSha + '..refs/heads/' + branch : 'refs/heads/' + branch;
  const log = await gitRaw(cfg, dir, ['log', '--format=%H%x1f%B%x1e', '-n', '500', range]);
  if (log.code !== 0) throw new RepoError('git-failed', { args: ['log'], stderr: log.err.slice(-300) });
  for (const record of log.out.split('\x1e')) {
    const [sha, message = ''] = record.trim().split('\x1f');
    if (sha && message.split('\n').some((line) => line.trim() === TRAILER + ': ' + deliveryUid)) return sha;
  }
  return null;
}

const shellQuote = (value) => "'" + String(value).replaceAll("'", "'\\''") + "'";

export async function takeoverFor(cfg, { repo, path, branch, baseSha }) {
  const head = (await gitRaw(cfg, path, ['rev-parse', '--verify', '-q', 'refs/heads/' + branch])).out.trim();
  if (!head) return { repo, path, branch, head: null, commits: [], pushCommand: null };
  const log = await gitRaw(cfg, path, ['log', '--format=%H%x09%s', '-n', '100', baseSha ? baseSha + '..' + head : head]);
  const commits = log.out.split('\n').filter(Boolean).map((line) => { const [sha, ...subject] = line.split('\t'); return { sha, subject: subject.join('\t') }; });
  return { repo, path, branch, head, commits, pushCommand: 'git -C ' + shellQuote(path) + ' push origin ' + head + ':refs/heads/' + branch };
}
