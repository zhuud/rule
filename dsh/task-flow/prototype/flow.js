(() => {
  'use strict';

  const TF = window.TF;
  const { esc } = TF;
  const milestones = ['梳理', '定案', '实施', '交付', '结果'];
  const ignored = new Map([
    ['排查', [1, 2, 3]],
    ['通用', [3]],
    ['普通', [1, 3]]
  ]);

  function currentMilestone(item) {
    const { stage, type, interaction } = item;
    if (stage === '已完成') return 4;
    if (stage === '已失败') return type === '普通' ? 2 : 0;
    if (/推送|交付|失效/.test(stage) || (stage === '待修订' && interaction?.gate === 'push')) return 3;
    if (/实施|执行中|验证/.test(stage)) return 2;
    if (/计划审批|待修订/.test(stage)) return 1;
    return 0;
  }

  function gateState({ paused, interaction, version }) {
    if (paused) return 'paused';
    if (!interaction) return '';
    if (interaction.status === 'stale' || (interaction.status === 'pending' && interaction.bound !== version)) return 'stale';
    return interaction.status === 'pending' ? 'waiting' : '';
  }

  function actionSummary(item, state) {
    const { interaction, version, done, total } = item;
    if (state === 'paused') return '<p class="demo-flow-note"><strong>已暂停</strong><span>继续后可推进</span></p>';
    if (state === 'stale') {
      return `<p class="demo-flow-note"><strong>版本已变化</strong><span><code>${esc(interaction.bound)}</code> → <code>${esc(version)}</code></span></p>`;
    }
    if (state === 'waiting') {
      const guidance = { approval: '绑定版本', question: '需补充上下文', decision: '需确认执行范围' };
      const message = interaction.kind === 'approval'
        ? `${guidance.approval} <code>${esc(interaction.bound)}</code>` : guidance[interaction.kind];
      return `<p class="demo-flow-note"><span>${message}</span></p>`;
    }
    return total
      ? `<p class="demo-flow-note"><span>拆解项 <strong>${esc(done)} / ${esc(total)}</strong></span></p>` : '';
  }

  function timeline(item) {
    const at = currentMilestone(item);
    const skipped = ignored.get(item.type) || [];
    const states = milestones.map((_, index) => {
      if (index === at) return 'current';
      if (skipped.includes(index)) return 'skip';
      return index < at ? 'passed' : 'future';
    });
    const steps = milestones.map((name, index) => {
      const status = index === at ? `<strong>${esc(item.stage)}</strong>` : '';
      const next = index < at ? ' demo-flow-reached' : '';
      return `<span class="demo-flow-step demo-flow-step-${states[index]}${next}">
        <span class="demo-flow-small-label">${name}</span>
        <i class="demo-flow-mark"></i>${status}
      </span>`;
    });
    const labels = { passed: '已过', current: item.stage, future: '未到', skip: '跳过' };
    const description = milestones.map((name, index) => name + ' ' + labels[states[index]]).join('，');
    return `<div class="demo-flow-track" role="img" aria-label="${esc(description)}">
      <div aria-hidden="true">${steps.join('')}</div>
    </div>`;
  }

  function row(item, groupId) {
    const state = gateState(item);
    const child = groupId && item.id !== groupId;
    const tone = state || (item.stage === '已失败' ? 'stale' : '');
    return `<div class="demo-flow-row${child ? ' demo-flow-child' : ''}" data-flow-state="${tone}">
      <a class="demo-flow-item" href="#item/${esc(encodeURIComponent(item.id))}">
        <span class="demo-flow-meta"><code>${esc(item.id)}</code><span>${esc(item.type)}</span><span>${esc(item.assignee)}</span></span>
        <strong>${esc(item.title)}</strong>
      </a>
      ${timeline(item)}
      ${actionSummary(item, state)}
    </div>`;
  }

  function renderFlow(items) {
    if (!items.length) return '<p class="demo-flow-empty" role="status">没有匹配的需求或工作项</p>';

    const groups = new Map();
    for (const item of items) {
      const id = item.req || (item.type === '需求' ? item.id : '');
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id).push(item);
    }
    const unlinked = groups.get('');
    groups.delete('');
    const groupedRows = [...groups];
    if (unlinked) groupedRows.push(['', unlinked]);

    return `<section class="demo-flow-matrix" aria-label="任务里程矩阵">
      <div class="demo-flow-tools">
        <p><strong>${groups.size}</strong> 组需求 <span aria-hidden="true">/</span> <strong>${items.length}</strong> 个工作项</p>
        <ul class="demo-flow-legend" aria-label="里程标记">
          <li class="demo-flow-step-passed"><i class="demo-flow-mark" aria-hidden="true"></i>已过</li>
          <li class="demo-flow-step-current"><i class="demo-flow-mark" aria-hidden="true"></i>当前</li>
          <li class="demo-flow-step-future"><i class="demo-flow-mark" aria-hidden="true"></i>未到</li>
          <li class="demo-flow-step-skip"><i class="demo-flow-mark" aria-hidden="true"></i>跳过</li>
        </ul>
      </div>
      <div class="demo-flow-sheet">
        <div class="demo-flow-ruler" aria-hidden="true">
          <strong>需求与工作项</strong>
          <div>${milestones.map(name => `<span>${name}</span>`).join('')}</div>
          <strong>推进条件</strong>
        </div>
        ${groupedRows.map(([id, members]) => {
          const ordered = members.slice().sort((a, b) => Number(b.id === id) - Number(a.id === id));
          return `<section class="demo-flow-group">
            <h2>${id ? `<code>${esc(id)}</code>` : '未关联需求'} <small>${members.length} 项</small></h2>
            ${ordered.map(item => row(item, id)).join('')}
          </section>`;
        }).join('')}
      </div>
    </section>`;
  }

  TF.demoBodies.flow = renderFlow;
})();
