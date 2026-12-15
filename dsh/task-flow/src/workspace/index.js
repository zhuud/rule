import { randomUUID } from 'node:crypto';
import { mkdir, realpath, stat } from 'node:fs/promises';
import { dirname, join, parse, sep } from 'node:path';
import { parkForInputTx } from '../core/flow.js';
import { editItem, getItem, insertEvent, LedgerError, lockItemAnyVersion, transaction } from '../core/ledger.js';
import { readJson, writeJson } from '../api/http.js';
import { SourceError } from '../sources/runner.js';
import { assertBaseline, assertSegment, containedPath, expandHome, FULL_SHA, git, gitDirs, gitlab, inside, isDir, parseRemote, realRoot, WorkspaceError } from './git.js';

export { WorkspaceError, assertSegment, containedPath, parseRemote } from './git.js';

export const WORKSPACE_PREFIX = '/api/task-flow/v1/workspaces';
export const PROJECT_DIR = '@project';
const BRANCH_PREFIX = { requirement: 'feature-', bug: 'fix-' };
const EVIDENCE_MAX = 5;

export function loadWorkspaceConfig(env = process.env) {
  const root = env.TASK_FLOW_WORKSPACE_ROOT;
  return {
    root: root || '~/AI/project',
    flatRoot: !root,
    analysisDirs: (env.TASK_FLOW_ANALYSIS_DIRS ?? '').split(':').filter(Boolean),
    gitlabScript: env.TASK_FLOW_GITLAB_SCRIPT || '~/.agents/skills/gitlab/bin/gitlab',
    repoMap: {},
    defaultBaseline: 'master',
  };
}

export function branchFor(type, taskNumber) {
  const prefix = BRANCH_PREFIX[type];
  if (!prefix) throw new WorkspaceError('type-has-no-workspace', 400, { type });
  return prefix + assertSegment(taskNumber, 'task-number');
}

async function resolvedConfig(config, existingRoot) {
  const root = existingRoot ?? await realRoot(config.root);
  return { ...config, root, resolved: true, gitlabScript: expandHome(config.gitlabScript), defaultBaseline: config.defaultBaseline ?? 'master' };
}

async function checkedWorkspacePath(path) {
  const { root } = parse(path);
  if (!root || !inside(root, path) || (await containedPath(root, path.slice(root.length).split(sep))) !== path) {
    throw new WorkspaceError('path-escapes-root', 400, { path });
  }
  return path;
}

const tokenPattern = (term) => new RegExp('(^|[^A-Za-z0-9])' + term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '($|[^A-Za-z0-9])');

async function scanRepo(cfg, dir, patterns) {
  const origin = await git(cfg, dir, ['config', '--get', 'remote.origin.url']);
  const remote = origin.code === 0 ? parseRemote(origin.out) : undefined;
  if (!remote) return undefined;
  const evidence = [];
  const refs = await git(cfg, dir, ['for-each-ref', '--format=%(refname:short)', 'refs/heads', 'refs/remotes']);
  for (const ref of refs.code === 0 ? refs.out.split('\n') : []) {
    if (patterns.some((p) => p.test(ref))) evidence.push({ kind: 'branch', ref });
  }
  const log = await git(cfg, dir, ['log', '--all', '-n', '500', '--format=%H%x09%s']);
  for (const line of log.code === 0 ? log.out.split('\n') : []) {
    const [sha, subject = ''] = line.split('\t');
    if (FULL_SHA.test(sha) && patterns.some((p) => p.test(subject))) evidence.push({ kind: 'commit', sha, subject: subject.slice(0, 200) });
  }
  return evidence.length ? { dir, origin: origin.out, host: remote.host, path: remote.path, evidence: evidence.slice(0, EVIDENCE_MAX) } : undefined;
}

export async function discoverRepos(config, terms) {
  const cfg = config.resolved ? config : await resolvedConfig(config);
  const patterns = terms.map((term) => tokenPattern(assertSegment(term, 'task-number')));
  const byPath = new Map();
  for (const raw of cfg.analysisDirs ?? []) {
    const dir = await realpath(expandHome(raw)).catch(() => undefined);
    if (!dir || !(await isDir(dir))) continue;
    for (const repoDir of await gitDirs(dir)) {
      const hit = await scanRepo(cfg, repoDir, patterns);
      if (!hit) continue;
      const seen = byPath.get(hit.path);
      if (seen) seen.dirs.push(hit.dir);
      else byPath.set(hit.path, { path: hit.path, host: hit.host, dirs: [hit.dir], evidence: hit.evidence });
    }
  }
  const candidates = [];
  const rejected = [];
  for (const candidate of byPath.values()) {
    const resolved = await gitlab(cfg, ['repo-resolve', '--app', candidate.path]);
    const remote = resolved.ok ? parseRemote(resolved.out.ssh_url) : undefined;
    if (!resolved.ok || resolved.out.path !== candidate.path || remote?.host !== candidate.host) {
      rejected.push({ path: candidate.path, dirs: candidate.dirs, reason: resolved.ok ? 'remote-mismatch' : resolved.code });
      continue;
    }
    candidates.push({ ...candidate, project: resolved.out });
  }
  const byName = new Map();
  for (const c of candidates) {
    const name = c.path.split('/').pop();
    byName.set(name, [...(byName.get(name) ?? []), c]);
  }
  const ambiguous = [...byName.entries()].filter(([, list]) => list.length > 1).map(([name, list]) => ({ repo: name, candidates: list.map((c) => ({ path: c.path, dirs: c.dirs })) }));
  return { candidates, rejected, ambiguous };
}

async function resolveApps(cfg, item) {
  const apps = item.meta?.apps ?? [];
  const reasons = [];
  const repos = [];
  if (apps.length === 0) {
    const found = await discoverRepos(cfg, [item.meta.taskNumber]);
    if (found.ambiguous.length) reasons.push({ code: 'repo-ambiguous', ambiguous: found.ambiguous });
    else if (found.candidates.length === 0) reasons.push({ code: 'no-related-repo', rejected: found.rejected });
    else for (const c of found.candidates) repos.push({ project: c.project, evidence: { kind: 'discovered', dirs: c.dirs, hits: c.evidence } });
    return { repos, reasons, discovered: reasons.length === 0 };
  }
  for (const app of apps) {
    const mapped = cfg.repoMap?.[app];
    const resolved = await gitlab(cfg, ['repo-resolve', '--app', mapped ?? app]);
    if (resolved.ok) repos.push({ project: resolved.out, evidence: { kind: mapped ? 'repo-map' : 'app', app } });
    else if (resolved.code === 'AUTH') throw new SourceError('AUTH_REQUIRED', 'GitLab 未登录：' + resolved.message);
    else reasons.push({ code: resolved.code === 'AMBIGUOUS' ? 'repo-ambiguous' : 'repo-not-found', app, candidates: resolved.out.candidates ?? [] });
  }
  return { repos, reasons, discovered: false };
}

async function remoteHasRef(cfg, url, baseline) {
  if (FULL_SHA.test(baseline)) return true;
  const r = await git(cfg, null, ['ls-remote', url, 'refs/heads/' + baseline, 'refs/tags/' + baseline], { timeoutMs: 60000 });
  if (r.code !== 0) throw new SourceError('GIT_FAILED', 'ls-remote 失败：' + r.err.slice(-200));
  return r.out.length > 0;
}

async function precheck(cfg, { dest, project, branch, baseline }) {
  const issues = [];
  const info = await stat(dest);
  if (!info.isDirectory()) return [{ code: 'path-collision', detail: '目标不是目录' }];
  if (typeof process.getuid === 'function' && info.uid !== process.getuid()) issues.push({ code: 'not-owned', uid: info.uid });
  const top = await git(cfg, dest, ['rev-parse', '--show-toplevel']);
  if (top.code !== 0 || (await realpath(top.out).catch(() => '')) !== dest) return [...issues, { code: 'path-collision', detail: '目录已存在但不是独立 git 仓库' }];
  const origin = await git(cfg, dest, ['config', '--get', 'remote.origin.url']);
  const have = parseRemote(origin.out);
  const want = parseRemote(project.ssh_url);
  if (!have || have.host !== want?.host || have.path !== project.path) issues.push({ code: 'origin-mismatch', origin: origin.out });
  const status = await git(cfg, dest, ['status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none']);
  if (status.code !== 0 || status.out) issues.push({ code: 'dirty', entries: status.out.split('\n').slice(0, 20) });
  const current = await git(cfg, dest, ['symbolic-ref', '-q', '--short', 'HEAD']);
  if (current.code !== 0 || ![branch, project.default_branch].includes(current.out)) issues.push({ code: 'unexpected-branch', branch: current.out || null });
  const local = await git(cfg, dest, ['rev-parse', '--verify', '-q', 'refs/heads/' + branch]);
  if (local.code === 0) {
    const upstream = await git(cfg, dest, ['for-each-ref', '--format=%(upstream:short)', 'refs/heads/' + branch]);
    if (upstream.out && upstream.out !== 'origin/' + branch) issues.push({ code: 'tracking-mismatch', upstream: upstream.out });
    const baseRef = FULL_SHA.test(baseline) ? baseline : 'refs/remotes/origin/' + baseline;
    const known = await git(cfg, dest, ['rev-parse', '--verify', '-q', baseRef + '^{commit}']);
    if (known.code === 0 && (await git(cfg, dest, ['merge-base', '--is-ancestor', known.out, local.out])).code !== 0) issues.push({ code: 'baseline-mismatch', baseline });
  }
  return issues;
}

async function claim(pool, item, taskNumber, branch, taskDir) {
  return transaction(pool, async (client) => {
    const row = await lockItemAnyVersion(client, item.id);
    const other = await client.query('select w.id from tb_tf_workspace w where w.real_path = $1 and w.work_item_id <> $2', [taskDir, row.id]);
    if (other.rows.length) throw new WorkspaceError('workspace-owned-by-other-item', 409, { path: taskDir });
    const { rows } = await client.query(
      `insert into tb_tf_workspace (uid, work_item_id, task_number, branch, real_path) values ($1, $2, $3, $4, $5)
       on conflict (work_item_id) do update set task_number = excluded.task_number, branch = excluded.branch,
         state = 'preparing', state_detail = null, updated_at = now()
       where tb_tf_workspace.real_path = excluded.real_path or tb_tf_workspace.state = 'removed'
       returning id, uid, dsh_workspace_id`,
      [randomUUID(), row.id, taskNumber, branch, taskDir],
    );
    if (!rows.length) throw new WorkspaceError('workspace-preparing', 409);
    return { workspace: rows[0], itemRowId: row.id };
  });
}

async function saveRepo(pool, workspaceId, repo) {
  const { rows } = await pool.query('select workspace_id from tb_tf_workspace_repo where real_path = $1', [repo.dest]);
  if (rows.length && String(rows[0].workspace_id) !== String(workspaceId)) {
    repo.state = 'needs_input';
    repo.issues = [{ code: 'owned-by-other-item' }];
    return;
  }
  await pool.query(
    `insert into tb_tf_workspace_repo (workspace_id, repo, project_id, project_path, real_path, baseline, base_sha, branch, head_sha, evidence, state, state_detail)
     values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
     on conflict (workspace_id, repo) do update set project_id = excluded.project_id, project_path = excluded.project_path, real_path = excluded.real_path,
       baseline = excluded.baseline, base_sha = coalesce(excluded.base_sha, tb_tf_workspace_repo.base_sha), branch = excluded.branch, head_sha = excluded.head_sha,
       evidence = excluded.evidence, state = excluded.state, state_detail = excluded.state_detail, updated_at = now()`,
    [workspaceId, repo.name, repo.project.id ?? null, repo.project.path, repo.dest, repo.baseline, repo.baseSha ?? null, repo.branch, repo.head ?? null,
      repo.evidence, repo.state, repo.issues?.length ? { issues: repo.issues } : null],
  );
}

async function settle(pool, workspace, state, detail, dshWorkspaceId) {
  await pool.query('update tb_tf_workspace set state = $2, state_detail = $3, dsh_workspace_id = coalesce($4, dsh_workspace_id), updated_at = now() where id = $1',
    [workspace.id, state, detail, dshWorkspaceId ?? null]);
}

const QUESTIONS = {
  'task-number-missing': () => '请补充业务编号（需求编号或缺陷编号），用于工作区目录与分支名',
  'repo-ambiguous': (r) => '相关仓库有歧义，请选择：' + (r.ambiguous ?? []).map((a) => a.repo + '（' + a.candidates.map((c) => c.path).join(' / ') + '）').join('；') + (r.app ? r.app + '（' + (r.candidates ?? []).map((c) => c.path).join(' / ') + '）' : ''),
  'no-related-repo': () => '分析目录中未发现带本任务编号依据的仓库，请填写应用',
  'repo-not-found': (r) => '应用 ' + r.app + ' 未找到对应仓库，请修正应用或仓库映射',
  'repo-name-collision': (r) => '仓库目录名 ' + r.repo + ' 重名：' + r.paths.join(' / ') + '，请只保留一个',
  'baseline-unknown': (i) => '基线 ' + i.baseline + ' 在远端不存在，请指定基线' + (i.hints?.length ? '（可选：' + i.hints.join(' / ') + '）' : ''),
  dirty: () => '已有检出有未提交或未跟踪的改动，已保持原状，请本人处理后重试',
  'origin-mismatch': (i) => '已有目录的 origin（' + i.origin + '）与目标仓库不一致，已保持原状',
  'path-collision': () => '目标路径已被非本仓库的目录占用，已保持原状',
  'not-owned': () => '已有目录不属于当前用户，已保持原状',
  'unexpected-branch': (i) => '已有检出在分支 ' + (i.branch ?? '（游离）') + '，不是本任务分支或默认分支',
  'tracking-mismatch': (i) => '本任务分支跟踪 ' + i.upstream + '，与 origin 同名分支不一致',
  'baseline-mismatch': (i) => '本任务分支不包含基线 ' + i.baseline,
  'owned-by-other-item': () => '该检出目录已登记给其他任务',
};
const describe = (entry) => (QUESTIONS[entry.code] ?? (() => entry.code + (entry.message ? '：' + entry.message : '')))(entry);

export function workspaceQuestion({ reasons, repos }) {
  return '准备工作区需要补充：' + [...reasons.map(describe), ...repos.flatMap((r) => r.issues.map((i) => r.repo + ' · ' + describe(i)))].join('；');
}

async function recordReady(pool, itemUid, payload) {
  await transaction(pool, async (client) => {
    const row = await lockItemAnyVersion(client, itemUid);
    await insertEvent(client, row.id, 'workspace.ready', row.version, payload);
  });
}

async function needsInput(pool, item, workspace, reasons, repos = []) {
  const detail = { reasons, repos: repos.filter((r) => r.issues?.length).map((r) => ({ repo: r.name, issues: r.issues })) };
  if (workspace) await settle(pool, workspace, 'needs_input', detail);
  const question = workspaceQuestion(detail);
  const parked = await transaction(pool, (client) => parkForInputTx(client, item.id, { reason: 'workspace-needs-input', detail, resumeStage: 'prepare', question, event: 'workspace.needs_input' }));
  return { status: 'needs_input', parked: parked.parked, interactionId: parked.interactionId, question, ...detail };
}

function baselineFor(cfg, item, input, repo) {
  const explicit = input.baselines?.[repo] ?? input.baseline;
  return assertBaseline(explicit ?? cfg.repoBaselines?.[repo] ?? cfg.defaultBaseline);
}

export async function prepareWorkspace(pool, deps, itemUid, input = {}) {
  const checkpoint = deps.fence?.checkpoint ?? (async () => {});
  const item = await getItem(pool, itemUid);
  const branchPrefix = BRANCH_PREFIX[item.type];
  if (!branchPrefix) throw new WorkspaceError('type-has-no-workspace', 400, { type: item.type });
  if (!item.meta?.taskNumber) return needsInput(pool, item, null, [{ code: 'task-number-missing' }]);
  const taskNumber = assertSegment(item.meta.taskNumber, 'task-number');
  const branch = branchFor(item.type, taskNumber);
  const existing = await workspaceRow(pool, item.id);
  const existingPath = existing && existing.state !== 'removed' && await checkedWorkspacePath(existing.real_path);
  const existingRoot = existingPath && dirname(existingPath);
  const config = deps.config ?? loadWorkspaceConfig();
  const cfg = { ...await resolvedConfig(config, existingRoot), signal: deps.fence?.signal };
  const taskDir = existingPath ?? await containedPath(cfg.root, cfg.flatRoot ? [taskNumber] : [PROJECT_DIR, taskNumber]);

  const { repos: resolved, reasons, discovered } = await resolveApps(cfg, item);
  const names = new Map();
  const repos = [];
  for (const { project, evidence } of resolved) {
    const name = assertSegment(project.path?.split('/').pop(), 'repo');
    if (names.has(name) && names.get(name) !== project.path) reasons.push({ code: 'repo-name-collision', repo: name, paths: [names.get(name), project.path] });
    if (names.has(name)) continue;
    names.set(name, project.path);
    const dest = await containedPath(taskDir, [name]);
    repos.push({ name, project, evidence, dest, branch, baseline: baselineFor(cfg, item, input, name), issues: [] });
  }
  if (reasons.length) return needsInput(pool, item, null, reasons);

  const { workspace } = await claim(pool, item, taskNumber, branch, taskDir);
  for (const repo of repos) {
    if (!(await remoteHasRef(cfg, repo.project.ssh_url, repo.baseline))) {
      const hints = [repo.project.default_branch, item.type === 'bug' && item.meta.requirementRef ? 'feature-' + item.meta.requirementRef : null].filter(Boolean);
      repo.issues.push({ code: 'baseline-unknown', baseline: repo.baseline, hints });
    } else if (await stat(repo.dest).catch(() => null)) {
      repo.issues.push(...await precheck(cfg, repo));
    }
    if (repo.issues.length === 0) {
      const args = ['clone', '--repo', repo.project.path, '--dest', repo.dest, '--branch', repo.branch, '--base', repo.baseline];
      await checkpoint();
      const result = await gitlab(cfg, args);
      if (result.ok) Object.assign(repo, { baseSha: result.out.base_sha, head: result.out.head, existing: result.out.existing });
      else if (result.code === 'AUTH') throw new SourceError('AUTH_REQUIRED', 'GitLab 未登录：' + result.message);
      else repo.issues.push({ code: result.code === 'NOT_FOUND' ? 'baseline-unknown' : result.code === 'REFUSED' ? 'checkout-refused' : 'clone-failed', message: result.message });
    }
    repo.state = repo.issues.length ? 'needs_input' : 'ready';
    await saveRepo(pool, workspace.id, repo);
  }
  if (repos.some((r) => r.state !== 'ready')) return needsInput(pool, item, workspace, [], repos);

  await mkdir(taskDir, { recursive: true });
  if ((await realpath(taskDir)) !== taskDir) throw new WorkspaceError('path-escapes-root', 400, { path: taskDir });
  let dshWorkspaceId = workspace.dsh_workspace_id;
  if (dshWorkspaceId == null && typeof deps.ensureWorkspace !== 'function') throw new WorkspaceError('dsh-binding-unavailable', 503);
  await checkpoint();
  dshWorkspaceId ??= await deps.ensureWorkspace(taskDir, item.title);
  await settle(pool, workspace, 'ready', null, dshWorkspaceId);
  if (discovered) await addDiscoveredApps(pool, itemUid, repos.map((r) => r.project.path));
  await recordReady(pool, item.id, { path: taskDir, repos: repos.map((r) => ({ repo: r.name, branch: r.branch, baseSha: r.baseSha ?? null, head: r.head ?? null })) });
  return { status: 'ready', path: taskDir, branch, dshWorkspaceId, repos: repos.map(({ name, project, dest, baseline, baseSha, head, existing }) => ({ repo: name, projectId: project.id, projectPath: project.path, path: dest, baseline, baseSha: baseSha ?? null, head: head ?? null, existing: Boolean(existing) })) };
}

async function addDiscoveredApps(pool, itemUid, apps) {
  const current = await getItem(pool, itemUid);
  try {
    await editItem(pool, itemUid, current.version, { meta: { ...current.meta, apps } });
  } catch (error) {
    if (!(error instanceof LedgerError)) throw error;
  }
}

async function workspaceRow(pool, itemUid) {
  const { rows } = await pool.query(
    `select w.* from tb_tf_workspace w join tb_tf_work_item i on i.id = w.work_item_id where i.uid = $1`, [itemUid]);
  return rows[0];
}

export async function getWorkspace(pool, itemUid) {
  const item = await getItem(pool, itemUid);
  const w = await workspaceRow(pool, item.id);
  if (!w) return null;
  const repos = (await pool.query('select * from tb_tf_workspace_repo where workspace_id = $1 order by repo', [w.id])).rows;
  return {
    id: w.uid, itemId: item.id, taskNumber: w.task_number, branch: w.branch, path: w.real_path, state: w.state, detail: w.state_detail, dshWorkspaceId: w.dsh_workspace_id,
    repos: repos.map((r) => ({ repo: r.repo, projectId: r.project_id == null ? null : Number(r.project_id), projectPath: r.project_path, path: r.real_path, baseline: r.baseline, baseSha: r.base_sha, branch: r.branch, head: r.head_sha, evidence: r.evidence, state: r.state, detail: r.state_detail })),
  };
}

function fail(res, error) {
  if (error instanceof WorkspaceError) return writeJson(res, error.status, { ok: false, error: error.code, ...error.detail });
  if (error instanceof LedgerError) return writeJson(res, error.status, { ok: false, error: error.code });
  if (error instanceof SourceError) return writeJson(res, error.code === 'AUTH_REQUIRED' ? 409 : 502, { ok: false, error: error.code, message: error.message });
  if (error instanceof SyntaxError || error?.message === 'body-too-large') return writeJson(res, 400, { ok: false, error: 'bad-request' });
  throw error;
}

export function registerWorkspace(routes, { pool, ready = Promise.resolve(), guarded = (handler) => handler, config, ensureWorkspace, hostFence }) {
  const preparing = new Set();
  routes.push({
    kind: 'prefix',
    path: WORKSPACE_PREFIX,
    handler: guarded(async (req, res) => {
      if (!pool) return writeJson(res, 503, { ok: false, error: 'database-unavailable' });
      try {
        await ready;
        const [id, verb, ...rest] = new URL(req.url, 'http://local').pathname.slice(WORKSPACE_PREFIX.length + 1).split('/').map(decodeURIComponent);
        if (!id || rest.length) return writeJson(res, 404, { ok: false, error: 'not-found' });
        if (!verb && req.method === 'GET') return writeJson(res, 200, { ok: true, workspace: await getWorkspace(pool, id) });
        if (verb === 'prepare' && req.method === 'POST') {
          const body = await readJson(req).catch(() => ({}));
          const input = { baseline: typeof body?.baseline === 'string' ? body.baseline : undefined, baselines: body?.baselines && typeof body.baselines === 'object' ? body.baselines : undefined };
          if (preparing.has(id)) throw new WorkspaceError('workspace-preparing', 409);
          const fence = hostFence?.();
          preparing.add(id);
          try {
            return writeJson(res, 200, { ok: true, result: await prepareWorkspace(fence?.pool ?? pool, { config, ensureWorkspace, fence }, id, input) });
          } finally { preparing.delete(id); }
        }
        if (verb === 'discover' && req.method === 'POST') {
          const item = await getItem(pool, id);
          if (!item.meta?.taskNumber) return writeJson(res, 200, { ok: true, result: { candidates: [], rejected: [], ambiguous: [], reason: 'task-number-missing' } });
          return writeJson(res, 200, { ok: true, result: await discoverRepos(config ?? loadWorkspaceConfig(), [item.meta.taskNumber]) });
        }
        writeJson(res, verb ? 405 : 404, { ok: false, error: verb ? 'method-not-allowed' : 'not-found' });
      } catch (error) {
        fail(res, error);
      }
    }),
  });
  return routes;
}
