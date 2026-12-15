(() => {
  'use strict';

  const TF = window.TF;
  const { esc } = TF;
  const lanes = [
    ['待规划', 'planning'],
    ['待办', 'pending'],
    ['进行中', 'running'],
    ['已完成', 'done'],
    ['已失败', 'failed'],
  ];

  function stage(item, lane) {
    const status = item.interaction?.status;
    if (item.paused) return ['已暂停', 'waiting'];
    if (status === 'stale') return ['审批已失效', 'blocked'];
    if (status === 'pending') return [item.stage, 'waiting'];
    return [item.stage, lane];
  }

  function progress(item) {
    if (!item.total) return '<span class="board-progress-empty">未拆解</span>';
    const total = item.total;
    const done = Math.min(Math.max(item.done, 0), total);
    return `<span class="board-progress">
      <progress value="${esc(done)}" max="${esc(total)}" aria-label="拆解项完成进度"></progress>
      <span>${esc(done)}/${esc(total)}</span>
    </span>`;
  }

  function card(item, lane) {
    const [label, tone] = stage(item, lane);
    const relation = item.req && item.req !== item.id ? item.req : item.tag;
    return `<li>
      <a class="board-task" href="#item/${esc(encodeURIComponent(item.id))}">
        <span class="board-task-meta">
          <span class="board-item-id" title="${esc(item.id)}">${esc(item.id)}</span>
          <span>${esc(item.source)} ${esc(item.type)}</span>
        </span>
        <strong class="board-task-title">${esc(item.title)}</strong>
        <span class="board-task-context">
          <span class="board-task-state" data-tone="${tone}">${esc(label)}</span>
          ${relation ? `<span class="board-relation" title="${esc(relation)}">${esc(relation)}</span>` : ''}
        </span>
        <span class="board-task-foot">
          <span class="board-owner">${esc(item.assignee)} <span>${esc(TF.timeLabel(item))}</span></span>
          ${progress(item)}
        </span>
      </a>
    </li>`;
  }

  TF.demoBodies.board = items => {
    if (!items.length) return '<p class="board-no-results" role="status">没有符合筛选条件的工作项。</p>';

    const pending = items.filter(item => item.interaction?.status === 'pending').length;
    return `<section class="board-workspace" aria-label="任务状态看板">
      <div class="board-caption">
        <p role="status">${items.length} 个工作项</p>
        <a class="board-inbox" href="#inbox"><i aria-hidden="true"></i>待我处理 <b>${pending}</b></a>
      </div>
      <p class="board-scroll-hint">横向滑动查看其余状态</p>
      <div class="board-columns" tabindex="0" role="region" aria-label="五列任务状态">
        ${lanes.map(([label, key]) => {
          const group = items.filter(item => TF.stageCol(item) === label);
          return `<section class="board-lane" data-lane="${key}">
            <h2 class="board-lane-title"><i aria-hidden="true"></i>${label}<span>${group.length}</span></h2>
            ${group.length ? `<ul>${group.map(item => card(item, key)).join('')}</ul>` : '<p class="board-empty">暂无任务</p>'}
          </section>`;
        }).join('')}
      </div>
    </section>`;
  };
})();