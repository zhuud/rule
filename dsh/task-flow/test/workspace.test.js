import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, realpathSync, rmSync, statSync, symlinkSync, unlinkSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { after, before, test } from 'node:test';
import pg from 'pg';
import { connectionConfig, createPool } from '../src/core/db.js';
import { createFlowItem } from '../src/core/flow.js';
import { createItem, getItem } from '../src/core/ledger.js';
import { migrate } from '../src/core/migrate.js';
import { assertSegment, branchFor, containedPath, discoverRepos, getWorkspace, loadWorkspaceConfig, prepareWorkspace, registerWorkspace, WORKSPACE_PREFIX } from '../src/workspace/index.js';
import { matchRoute } from './router.js';

const skip = process.env.TASK_FLOW_PG_PASSWORD ? false : 'TASK_FLOW_PG_PASSWORD not set; start docker/compose.yml first';
const FAKE_BIN = fileURLToPath(new URL('./fixtures/workspace/bin', import.meta.url));
const GITLAB = fileURLToPath(new URL('../../../skills/gitlab/bin/gitlab', import.meta.url));
const HOST = 'gitlab.test';
const tempDb = 'tf_test_' + randomUUID().replaceAll('-', '').slice(0, 12);
const work = realpathSync(mkdtempSync(join(tmpdir(), 'tf-workspace-')));
const root = join(work, 'root');
const remotes = join(work, 'remotes');
const projectsFile = join(work, 'projects.json');
const ID = { 'grp/alpha': 11, 'grp/beta': 12, 'grp/gamma': 13, 'other/alpha': 14, 'grp/delta': 15, 'evil/..': 16 };
const sshUrl = (path) => `git@${HOST}:${path}.git`;
const gitEnv = { ...process.env, GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com', GIT_CONFIG_NOSYSTEM: '1' };
let admin;
let pool;
let env;
const bound = [];
const ensureWorkspace = async (path, title) => { bound.push({ path, title }); return 'dsh-ws-' + bound.length; };

const run = (cwd, ...args) => execFileSync('git', args, { cwd, env: { ...gitEnv, ...env }, encoding: 'utf8' }).trim();

function makeRemote(path, branch = 'master') {
  const seed = join(work, 'seed', path);
  mkdirSync(seed, { recursive: true });
  run(seed, 'init', '-q', '-b', branch);
  writeFileSync(join(seed, 'README'), path);
  run(seed, 'add', 'README');
  run(seed, 'commit', '-q', '-m', 'init ' + path);
  const bare = join(remotes, path + '.git');
  mkdirSync(dirname(bare), { recursive: true });
  run(work, 'init', '-q', '--bare', '-b', branch, bare);
  run(seed, 'push', '-q', bare, branch);
  return bare;
}

function analysisClone(dir, path, message) {
  const target = join(dir, path.replace('/', '-'));
  run(work, 'clone', '-q', join(remotes, path + '.git'), target);
  run(target, 'remote', 'set-url', 'origin', sshUrl(path));
  if (message) run(target, 'commit', '-q', '--allow-empty', '-m', message);
  return target;
}

const config = (extra = {}) => ({ root, analysisDirs: [], gitlabScript: GITLAB, repoMap: { alpha: 'grp/alpha' }, env, timeoutMs: 60000, ...extra });
const manual = (type, title, meta) => ({ type, title, description: '', source: { kind: 'manual' }, meta });

function snapshot(dir) {
  const files = readdirSync(dir, { recursive: true }).filter((f) => !String(f).startsWith('.git/') && String(f) !== '.git').sort();
  return { files, mtimes: files.map((f) => statSync(join(dir, String(f))).mtimeMs), head: run(dir, 'rev-parse', 'HEAD'), branch: run(dir, 'symbolic-ref', '--short', 'HEAD'), status: run(dir, 'status', '--porcelain', '--untracked-files=all') };
}

before(async () => {
  const paths = Object.keys(ID).filter((p) => !p.includes('..'));
  env = { PATH: FAKE_BIN + ':' + process.env.PATH, HOME: process.env.HOME, FAKE_GLAB_PROJECTS: projectsFile, GITLAB_HOST: HOST, GIT_SSH_COMMAND: 'false', GIT_CONFIG_COUNT: String(paths.length) };
  paths.forEach((p, i) => { env['GIT_CONFIG_KEY_' + i] = `url.${join(remotes, p + '.git')}.insteadOf`; env['GIT_CONFIG_VALUE_' + i] = sshUrl(p); });
  for (const p of paths) makeRemote(p, p === 'grp/delta' ? 'main' : 'master');
  writeFileSync(projectsFile, JSON.stringify(Object.fromEntries(Object.entries(ID).map(([p, id]) => [p, {
    id, path_with_namespace: p, name: p.split('/').pop(), ssh_url_to_repo: sshUrl(p), web_url: 'https://' + HOST + '/' + p, default_branch: p === 'grp/delta' ? 'main' : 'master',
  }]))));
  mkdirSync(root);
  if (skip) return;
  admin = new pg.Client(connectionConfig());
  await admin.connect();
  await admin.query(`create database ${tempDb}`);
  pool = createPool({ ...connectionConfig(), database: tempDb });
  await migrate(pool);
});

after(async () => {
  rmSync(work, { recursive: true, force: true });
  await pool?.end();
  if (admin) {
    await admin.query(`drop database if exists ${tempDb} with (force)`);
    await admin.end();
  }
});

test('workspace config distinguishes the default from a legacy root override', () => {
  const defaults = loadWorkspaceConfig({});
  assert.equal(defaults.root, '~/AI/project');
  assert.equal(defaults.flatRoot, true);
  const explicit = loadWorkspaceConfig({ TASK_FLOW_WORKSPACE_ROOT: '~/Code' });
  assert.equal(explicit.root, '~/Code');
  assert.equal(explicit.flatRoot, false);
});

test('default workspace paths are flat and legacy bindings stay in place', { skip }, async () => {
  const gitlabScript = join(work, 'local-gitlab');
  writeFileSync(gitlabScript, `#!/usr/bin/env node
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { existsSync, mkdirSync, readFileSync } = require('node:fs');
const { dirname, sep } = require('node:path');
const [command, ...args] = process.argv.slice(2);
const arg = (name) => args[args.indexOf(name) + 1];
const path = arg(command === 'repo-resolve' ? '--app' : '--repo');
const project = JSON.parse(readFileSync(process.env.FAKE_GLAB_PROJECTS))[path];
if (command === 'repo-resolve') {
  console.log(JSON.stringify({ ok: true, id: project.id, path, ssh_url: project.ssh_url_to_repo, default_branch: project.default_branch }));
} else {
  assert.equal(command, 'clone');
  const dest = arg('--dest');
  assert.ok(dest.startsWith(process.env.GITLAB_WORKSPACE_ROOT + sep));
  const existing = existsSync(dest);
  const git = (...args) => execFileSync('git', args, { encoding: 'utf8' }).trim();
  if (!existing) {
    mkdirSync(dirname(dest), { recursive: true });
    git('clone', '--quiet', project.ssh_url_to_repo, dest);
    git('-C', dest, 'switch', '--quiet', '--no-track', '-c', arg('--branch'), 'origin/' + arg('--base'));
  }
  const head = git('-C', dest, 'rev-parse', 'HEAD');
  const base_sha = git('-C', dest, 'rev-parse', 'origin/' + arg('--base'));
  console.log(JSON.stringify({ ok: true, head, base_sha, existing }));
}
`, { mode: 0o700 });
  const legacyRoot = join(work, 'Code');
  const defaultRoot = join(work, 'AI', 'project');
  mkdirSync(legacyRoot);
  mkdirSync(defaultRoot, { recursive: true });
  const legacy = { ...config(), ...loadWorkspaceConfig({ TASK_FLOW_WORKSPACE_ROOT: legacyRoot }), gitlabScript };
  const defaults = { ...config(), ...loadWorkspaceConfig({}), root: defaultRoot, gitlabScript };

  const oldItem = await createItem(pool, manual('requirement', '旧工作区', { taskNumber: 'SY-P-20260694', apps: ['grp/alpha'] }));
  const original = await prepareWorkspace(pool, { config: legacy, ensureWorkspace }, oldItem.id);
  const oldPath = join(legacyRoot, '@project', 'SY-P-20260694');
  assert.equal(original.status, 'ready', JSON.stringify(original));
  assert.equal(original.path, oldPath);
  assert.equal(original.repos[0].path, join(oldPath, 'alpha'));
  const stored = await getWorkspace(pool, oldItem.id);
  const beforeCheckout = snapshot(original.repos[0].path);

  const noRebind = { config: defaults, ensureWorkspace: () => assert.fail('rebound an existing workspace') };
  const reused = await prepareWorkspace(pool, noRebind, oldItem.id);
  assert.deepEqual(reused, { ...original, repos: [{ ...original.repos[0], existing: true }] });
  assert.deepEqual(await getWorkspace(pool, oldItem.id), stored);
  assert.deepEqual(snapshot(original.repos[0].path), beforeCheckout);
  assert.equal(existsSync(join(defaultRoot, 'SY-P-20260694')), false);
  await assert.rejects(prepareWorkspace(pool, noRebind, oldItem.id, { baseline: '../master' }), /invalid-baseline/);

  const newItem = await createItem(pool, manual('requirement', '新工作区', { taskNumber: 'SY-P-20260700', apps: ['grp/delta'] }));
  const newPath = join(defaultRoot, 'SY-P-20260700');
  const defaultDeps = { config: defaults, ensureWorkspace };
  const parked = await prepareWorkspace(pool, defaultDeps, newItem.id);
  assert.equal(parked.status, 'needs_input');
  assert.equal(parked.repos[0].issues[0].code, 'baseline-unknown');
  assert.equal((await getWorkspace(pool, newItem.id)).path, newPath);
  symlinkSync(legacyRoot, newPath);
  await assert.rejects(prepareWorkspace(pool, defaultDeps, newItem.id, { baseline: 'main' }), /path-escapes-root/);
  unlinkSync(newPath);
  const created = await prepareWorkspace(pool, defaultDeps, newItem.id, { baseline: 'main' });
  assert.equal(created.status, 'ready', JSON.stringify(created));
  assert.equal(created.path, newPath);
  assert.equal(created.repos[0].path, join(newPath, 'delta'));
  assert.equal(created.repos[0].baseline, 'main');
  assert.equal(bound.at(-1).path, newPath);
  assert.equal(existsSync(join(defaultRoot, '@project')), false);

  const linked = await createItem(pool, manual('bug', '越界工作区', { taskNumber: 'BUG-LINK', apps: ['grp/alpha'] }));
  symlinkSync(legacyRoot, join(defaultRoot, 'BUG-LINK'));
  await assert.rejects(prepareWorkspace(pool, { config: defaults, ensureWorkspace }, linked.id), /path-escapes-root/);
  assert.equal(await getWorkspace(pool, linked.id), null);
});

test('task numbers, repo names and branch prefixes reject traversal', () => {
  for (const bad of ['../x', '..', 'a/b', '.hidden', 'a..b', 'x.lock', '-rf', '', 'a b']) assert.throws(() => assertSegment(bad, 'task-number'), /invalid-task-number/);
  assert.equal(branchFor('requirement', 'REQ-1'), 'feature-REQ-1');
  assert.equal(branchFor('bug', 'BUG-1'), 'fix-BUG-1');
  assert.throws(() => branchFor('task', 'T-1'), /type-has-no-workspace/);
  assert.throws(() => branchFor('bug', '../../etc'), /invalid-task-number/);
});

test('symlinked task directory escaping the root is rejected', async () => {
  const outside = join(work, 'outside');
  mkdirSync(outside);
  mkdirSync(join(root, '@project'), { recursive: true });
  symlinkSync(outside, join(root, '@project', 'LINK-1'));
  await assert.rejects(containedPath(root, ['@project', 'LINK-1', 'alpha']), /path-escapes-root/);
  assert.equal(await containedPath(root, ['@project', 'NEW-1', 'alpha']), join(root, '@project', 'NEW-1', 'alpha'));
});

test('discovery is read-only, verifies remotes, and reports ambiguity', async () => {
  const dir = join(work, 'analysis-amb');
  mkdirSync(dir);
  const a = analysisClone(dir, 'grp/alpha', 'feat: REQ-2002 part one');
  analysisClone(dir, 'other/alpha', 'fix: REQ-2002 part two');
  analysisClone(dir, 'grp/gamma', 'chore: REQ-20021 unrelated');
  const before = snapshot(a);
  const found = await discoverRepos(config({ analysisDirs: [dir] }), ['REQ-2002']);
  assert.deepEqual(found.candidates.map((c) => c.path).sort(), ['grp/alpha', 'other/alpha']);
  assert.equal(found.ambiguous.length, 1);
  assert.equal(found.ambiguous[0].repo, 'alpha');
  assert.deepEqual(snapshot(a), before);
});

test('two-repo requirement and a linked bug yield three independent checkouts on their own branches', { skip }, async () => {
  const dir = join(work, 'analysis');
  mkdirSync(dir);
  analysisClone(dir, 'grp/alpha', 'feat: REQ-1001 order api');
  analysisClone(dir, 'grp/beta', 'feat(REQ-1001): order page');
  analysisClone(dir, 'grp/gamma');
  const cfg = config({ analysisDirs: [dir] });
  const req = await createItem(pool, manual('requirement', '下单改造', { taskNumber: 'REQ-1001', apps: [] }));
  const bug = await createItem(pool, manual('bug', '下单报错', { taskNumber: 'BUG-77', requirementRef: 'REQ-1001', apps: ['alpha'] }));

  const r1 = await prepareWorkspace(pool, { config: cfg, ensureWorkspace }, req.id);
  assert.equal(r1.status, 'ready', JSON.stringify(r1));
  assert.deepEqual(r1.repos.map((r) => r.repo), ['alpha', 'beta']);
  const r2 = await prepareWorkspace(pool, { config: cfg, ensureWorkspace }, bug.id);
  assert.equal(r2.status, 'ready', JSON.stringify(r2));
  const readyVersion = (await getItem(pool, bug.id)).version;

  const checkouts = [
    [join(root, '@project', 'REQ-1001', 'alpha'), 'feature-REQ-1001', 'grp/alpha'],
    [join(root, '@project', 'REQ-1001', 'beta'), 'feature-REQ-1001', 'grp/beta'],
    [join(root, '@project', 'BUG-77', 'alpha'), 'fix-BUG-77', 'grp/alpha'],
  ];
  for (const [path, branch, project] of checkouts) {
    assert.equal(run(path, 'symbolic-ref', '--short', 'HEAD'), branch);
    assert.equal(run(path, 'rev-parse', '--show-toplevel'), path);
    assert.equal(run(path, 'config', '--get', 'remote.origin.url'), sshUrl(project));
    assert.equal(run(path, 'rev-parse', 'HEAD'), run(path, 'rev-parse', 'origin/master'));
  }
  const ws = await getWorkspace(pool, req.id);
  assert.equal(ws.state, 'ready');
  assert.equal(ws.dshWorkspaceId, r1.dshWorkspaceId);
  assert.deepEqual(ws.repos.map((r) => [r.repo, r.projectId, r.baseline, r.branch, r.state]), [['alpha', 11, 'master', 'feature-REQ-1001', 'ready'], ['beta', 12, 'master', 'feature-REQ-1001', 'ready']]);
  assert.equal(ws.repos[0].evidence.kind, 'discovered');
  assert.equal(ws.repos[0].baseSha, run(checkouts[0][0], 'rev-parse', 'origin/master'));
  assert.deepEqual(bound.slice(-2).map((b) => b.path), [join(root, '@project', 'REQ-1001'), join(root, '@project', 'BUG-77')]);
  assert.deepEqual((await getItem(pool, req.id)).meta.apps, ['grp/alpha', 'grp/beta']);

  const again = await prepareWorkspace(pool, { config: cfg, ensureWorkspace }, bug.id);
  assert.equal(again.status, 'ready');
  assert.equal((await getItem(pool, bug.id)).version, readyVersion);
  assert.equal((await getItem(pool, bug.id)).runState, 'draft');
  assert.equal(again.repos[0].existing, true);
});

test('a bug without a related requirement can be saved and prepared', { skip }, async () => {
  const bug = await createItem(pool, manual('bug', '独立缺陷', { taskNumber: 'BUG-88', apps: ['grp/beta'] }));
  assert.equal((await getItem(pool, bug.id)).meta.requirementRef, undefined);
  const result = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, bug.id);
  assert.equal(result.status, 'ready', JSON.stringify(result));
  assert.equal(run(join(root, '@project', 'BUG-88', 'beta'), 'symbolic-ref', '--short', 'HEAD'), 'fix-BUG-88');
});

test('unknown baseline parks as needs-input and an explicit baseline resumes', { skip }, async () => {
  const req = await createItem(pool, manual('requirement', '新仓需求', { taskNumber: 'REQ-3003', apps: ['grp/delta'] }));
  const parked = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, req.id);
  assert.equal(parked.status, 'needs_input');
  assert.equal(parked.parked, true);
  assert.deepEqual(parked.repos[0].issues.map((i) => i.code), ['baseline-unknown']);
  assert.deepEqual(parked.repos[0].issues[0].hints, ['main']);
  assert.match(parked.question, /delta · 基线 master 在远端不存在.*main/);
  assert.equal(existsSync(join(root, '@project', 'REQ-3003', 'delta')), false);
  const item = await getItem(pool, req.id);
  assert.equal(item.runState, 'needs_input');
  assert.equal((await getWorkspace(pool, req.id)).state, 'needs_input');

  const resumed = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, req.id, { baseline: 'main' });
  assert.equal(resumed.status, 'ready', JSON.stringify(resumed));
  assert.equal(resumed.repos[0].baseline, 'main');
});

test('a flow item parks through flow.js with a question resuming at prepare', { skip }, async () => {
  const { item } = await createFlowItem(pool, { item: { title: '流程需求', meta: { taskNumber: 'REQ-3004', apps: ['grp/delta'] } }, flow: { type: 'requirement' } });
  const parked = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, item.id);
  assert.equal(parked.parked, true);
  assert.ok(parked.interactionId);
  const { rows } = await pool.query('select kind, status, resume_stage, question from tb_tf_interaction where uid = $1', [parked.interactionId]);
  assert.deepEqual([rows[0].kind, rows[0].resume_stage], ['question', 'prepare']);
  assert.equal(rows[0].question, parked.question);
  const events = (await pool.query("select e.kind, e.item_version from tb_tf_event e join tb_tf_work_item w on w.id = e.work_item_id where w.uid = $1 and e.kind like 'workspace.%'", [item.id])).rows;
  assert.deepEqual(events.map((e) => e.kind), ['workspace.needs_input']);
  assert.equal((await getItem(pool, item.id)).runState, 'needs_input');
});

test('an existing checkout with untracked files is left untouched', { skip }, async () => {
  const dest = join(root, '@project', 'BUG-99', 'alpha');
  mkdirSync(dirname(dest), { recursive: true });
  run(work, 'clone', '-q', join(remotes, 'grp/alpha.git'), dest);
  run(dest, 'remote', 'set-url', 'origin', sshUrl('grp/alpha'));
  writeFileSync(join(dest, 'notes.txt'), 'wip');
  const before = snapshot(dest);
  const bug = await createItem(pool, manual('bug', '脏目录', { taskNumber: 'BUG-99', apps: ['alpha'] }));
  const result = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, bug.id);
  assert.equal(result.status, 'needs_input');
  assert.deepEqual(result.repos[0].issues.map((i) => i.code), ['dirty']);
  assert.deepEqual(result.repos[0].issues[0].entries, ['?? notes.txt']);
  assert.match(result.question, /alpha · 已有检出有未提交或未跟踪的改动/);
  assert.deepEqual(snapshot(dest), before);
});

test('origin mismatch and repo-name traversal from GitLab are refused', { skip }, async () => {
  const dest = join(root, '@project', 'BUG-100', 'alpha');
  mkdirSync(dirname(dest), { recursive: true });
  run(work, 'clone', '-q', join(remotes, 'other/alpha.git'), dest);
  run(dest, 'remote', 'set-url', 'origin', sshUrl('other/alpha'));
  const bug = await createItem(pool, manual('bug', '目录碰撞', { taskNumber: 'BUG-100', apps: ['alpha'] }));
  const result = await prepareWorkspace(pool, { config: config(), ensureWorkspace }, bug.id);
  assert.deepEqual(result.repos[0].issues.map((i) => i.code), ['origin-mismatch']);
  assert.equal(run(dest, 'config', '--get', 'remote.origin.url'), sshUrl('other/alpha'));

  const evil = await createItem(pool, manual('bug', '恶意仓库名', { taskNumber: 'BUG-101', apps: ['evil'] }));
  await assert.rejects(prepareWorkspace(pool, { config: config({ repoMap: { evil: 'evil/..' } }), ensureWorkspace }, evil.id), /invalid-repo/);
  await assert.rejects(createItem(pool, manual('bug', '越界编号', { taskNumber: '../etc', apps: [] })));
});

test('ambiguous discovery parks the item with candidates', { skip }, async () => {
  const req = await createItem(pool, manual('requirement', '歧义需求', { taskNumber: 'REQ-2002', apps: [] }));
  const result = await prepareWorkspace(pool, { config: config({ analysisDirs: [join(work, 'analysis-amb')] }), ensureWorkspace }, req.id);
  assert.equal(result.status, 'needs_input');
  assert.equal(result.reasons[0].code, 'repo-ambiguous');
  assert.match(result.question, /alpha（grp\/alpha \/ other\/alpha）/);
  assert.equal(existsSync(join(root, '@project', 'REQ-2002')), false);
});

test('workspace routes expose prepare and read-back', { skip }, async () => {
  const routes = registerWorkspace([], { pool, config: config(), ensureWorkspace });
  const server = createServer((req, res) => matchRoute(routes, new URL(req.url, 'http://x').pathname).handler(req, res));
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}${WORKSPACE_PREFIX}`;
  try {
    const bug = await createItem(pool, manual('bug', '接口准备', { taskNumber: 'BUG-120', apps: ['alpha'] }));
    const prepared = await (await fetch(`${base}/${bug.id}/prepare`, { method: 'POST', body: '{}' })).json();
    assert.equal(prepared.result.status, 'ready');
    const read = await (await fetch(`${base}/${bug.id}`)).json();
    assert.equal(read.workspace.branch, 'fix-BUG-120');
    const bad = await fetch(`${base}/${bug.id}/prepare`, { method: 'POST', body: JSON.stringify({ baseline: '../master' }) });
    assert.equal(bad.status, 400);
    assert.equal((await fetch(`${base}/not-a-uuid`)).status, 404);
  } finally {
    server.close();
  }
});
