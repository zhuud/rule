import { realpath, rm } from 'node:fs/promises';
import { git, inside, isDir, realRoot, WorkspaceError } from './git.js';

async function workspaceRow(pool, itemUid) {
  const { rows } = await pool.query('select w.* from tb_tf_workspace w join tb_tf_work_item i on i.id = w.work_item_id where i.uid = $1', [itemUid]);
  return rows[0];
}

async function repoState(cfg, repo) {
  const state = { repo: repo.repo, path: repo.real_path, dirty: null, unpushed: null };
  try {
    const status = await git(cfg, repo.real_path, ['status', '--porcelain']);
    if (status.code === 0) state.dirty = status.out.split('\n').filter(Boolean).length;
    const local = await git(cfg, repo.real_path, ['rev-list', '--count', 'HEAD', '--not', '--remotes']);
    if (local.code === 0 && /^\d+$/.test(local.out)) state.unpushed = Number(local.out);
  } catch {
    // 目录已不存在或不是 git 仓库：如实返回未知
  }
  return state;
}

export async function listItemSessions(pool, itemUid) {
  const { rows } = await pool.query(
    `select distinct session_id from (
       select e.session_id from tb_tf_execution e join tb_tf_work_item i on i.id = e.work_item_id where i.uid = $1 and e.session_id is not null
       union select c.session_id from tb_tf_plain_config c join tb_tf_work_item i on i.id = c.work_item_id where i.uid = $1 and c.session_id is not null
     ) s order by session_id`,
    [itemUid],
  );
  return rows.map((row) => ({ id: row.session_id }));
}

export async function previewCleanup(pool, config, itemUid) {
  const row = await workspaceRow(pool, itemUid);
  let workspace = null;
  if (row && row.state !== 'removed') {
    let repos = [];
    try {
      const cfg = { ...config, root: await realRoot(config.root) };
      const { rows } = await pool.query('select * from tb_tf_workspace_repo where workspace_id = $1 order by repo', [row.id]);
      repos = await Promise.all(rows.map((repo) => repoState(cfg, repo)));
    } catch {
      // 工作区根目录不可读：只给出登记路径，不猜测改动数量
    }
    workspace = { path: row.real_path, branch: row.branch, state: row.state, repos };
  }
  return { workspace, sessions: await listItemSessions(pool, itemUid) };
}

export async function removeWorkspace(pool, config, itemUid) {
  const row = await workspaceRow(pool, itemUid);
  if (!row) return { ok: true, alreadyRemoved: true, reason: 'no-workspace' };
  if (row.state === 'removed') return { ok: true, alreadyRemoved: true, path: row.real_path };
  const root = await realRoot(config.root);
  const path = row.real_path;
  if (!inside(root, path) || (await realpath(path).catch(() => null)) !== path) throw new WorkspaceError('path-escapes-root', 400, { path });
  if (await isDir(path)) await rm(path, { recursive: true, force: true });
  await pool.query("update tb_tf_workspace set state = 'removed', state_detail = $2, updated_at = now() where id = $1",
    [row.id, { removedAt: new Date().toISOString(), reason: 'archived-cleanup' }]);
  return { ok: true, path, removed: true };
}
