(() => {
  'use strict';

  const TF = window.TF;
  const { esc } = TF;
  const tabs = { pending: '待处理', handled: '已处理', stale: '已失效' };
  const requestLabels = { plan: '计划审批', push: '推送审批', context: '补充信息', scope: '方案选择' };
  const outcomeLabels = { approved: '已批准', rejected: '已退回', answered: '已答复', stale: '已失效' };
  let activeTab = 'pending';
  let selectedId = '';
  let scheduleOpen = false;

  function bucket(item) {
    const request = item.interaction;
    if (!request) return '';
    if (request.status === 'pending' && request.bound !== item.version) return 'stale';
    if (Object.hasOwn(outcomeLabels, request.status) && request.status !== 'stale') return 'handled';
    return request.status;
  }

  function waitLabel(minutes) {
    if (!Number.isFinite(minutes)) return '等待时间未记录';
    if (minutes < 60) return `已等 ${minutes} 分钟`;
    const remainder = minutes % 60;
    return `已等 ${Math.floor(minutes / 60)} 小时${remainder ? ` ${remainder} 分` : ''}`;
  }

  function listEntry(item, current) {
    const request = item.interaction;
    const label = requestLabels[request.gate] || '人工介入';
    const status = activeTab === 'pending'
      ? waitLabel(request.wait)
      : activeTab === 'stale' ? '已失效' : outcomeLabels[request.status];

    return `<li>
      <button type="button" class="inbox-entry" data-inbox-pick="${esc(item.id)}" aria-pressed="${item === current}">
        <span class="inbox-entry-meta"><span class="inbox-kind">${esc(label)}</span><span>${esc(status)}</span></span>
        <strong>${esc(item.title)}</strong>
        <span class="inbox-entry-meta"><code>${esc(item.id)}</code><span>${esc(item.source)}</span></span>
      </button>
    </li>`;
  }

  function reader(item) {
    return `<div class="inbox-review-heading">
      <div class="inbox-review-meta"><code>${esc(item.id)}</code><span>${esc(item.type)}</span><span>${esc(item.assignee)}</span></div>
      <h2 id="inbox-review-title" data-inbox-reader tabindex="-1">${esc(item.title)}</h2>
      <a class="inbox-detail-link" href="#item/${esc(encodeURIComponent(item.id))}">查看任务详情</a>
    </div>${TF.interactionBox(item)}`;
  }

  const finished = item => ['已完成', '已失败', '已取消'].includes(item.stage);

  // 计划开始落在显示时区的今天，或从更早开始、截止在今天及以后仍未结束（跨日）。
  function todayPlan(items) {
    const today = TF.today();
    return items.flatMap(item => {
      const start = TF.dayOf(item.plannedAt);
      if (!start) return [];
      if (start === today) return [{ item, carried: false }];
      const end = TF.dayOf(item.deadlineAt);
      return start < today && end >= today && !finished(item) ? [{ item, carried: true }] : [];
    }).sort((a, b) => Date.parse(a.item.plannedAt) - Date.parse(b.item.plannedAt));
  }

  function schedule(items) {
    const zone = TF.clock.zone, rows = todayPlan(items);
    const zoneOptions = TF.zones.map(z => `<option${z === zone ? ' selected' : ''}>${esc(z)}</option>`).join('');
    const list = rows.length
      ? `<ol>${rows.map(({ item, carried }) => `<li data-plan-id="${esc(item.id)}"><time datetime="${esc(item.plannedAt)}">${esc(TF.timeLabel(item))}${carried ? '<small>跨日</small>' : ''}</time><a href="#item/${esc(encodeURIComponent(item.id))}">${esc(item.title)}</a></li>`).join('')}</ol>`
      : '<p class="inbox-no-requests">今天没有计划开始的任务</p>';
    return `<details class="inbox-schedule" data-inbox-schedule${scheduleOpen ? ' open' : ''}>
      <summary><strong>今日计划</strong><span>${rows.length} 项 · ${esc(TF.today())} · ${esc(zone)}</span></summary>
      <label class="inbox-zone"><span>显示时区</span><select data-inbox-zone aria-label="今日计划显示时区">${zoneOptions}</select></label>
      ${list}
    </details>`;
  }

  TF.demoBodies.inbox = items => {
    const queues = { pending: [], handled: [], stale: [] };
    for (const item of items) {
      const key = bucket(item);
      if (Object.hasOwn(queues, key)) queues[key].push(item);
    }

    queues.pending.sort((a, b) => (b.interaction.wait || 0) - (a.interaction.wait || 0));
    queues.handled.sort((a, b) => (b.interaction.decidedAt || '').localeCompare(a.interaction.decidedAt || ''));
    const queue = queues[activeTab];
    const current = queue.find(item => item.id === selectedId) || queue[0];
    const controls = Object.entries(tabs).map(([key, label]) => `<button type="button" data-inbox-tab="${key}" aria-pressed="${activeTab === key}">${label}<span>${queues[key].length}</span></button>`);
    const list = current
      ? `<ol class="inbox-list">${queue.map(item => listEntry(item, current)).join('')}</ol>`
      : `<p class="inbox-no-requests">没有${tabs[activeTab]}的请求</p>`;
    const note = activeTab === 'pending' && queue.length > 1 ? '<span>等待时间最长优先</span>' : '';

    return `<div class="inbox-desk" data-inbox-view>
      <section class="inbox-queue" aria-labelledby="inbox-queue-title">
        <div class="inbox-queue-heading"><h2 id="inbox-queue-title">处理队列</h2>${note}</div>
        <div class="inbox-tabs" role="group" aria-label="请求状态">${controls.join('')}</div>
        ${list}
      </section>
      <section class="inbox-review" aria-labelledby="inbox-review-title">
        ${current ? reader(current) : '<h2 class="inbox-no-selection" id="inbox-review-title" data-inbox-reader tabindex="-1">当前队列为空</h2>'}
        ${schedule(items)}
      </section>
    </div>`;
  };

  document.addEventListener('toggle', event => {
    if (event.target.matches?.('[data-inbox-schedule]')) scheduleOpen = event.target.open;
  }, true);
  document.addEventListener('change', event => {
    const select = event.target.closest('[data-inbox-zone]');
    if (!select || !TF.zones.includes(select.value)) return;
    TF.clock.zone = select.value;
    TF.redrawDemo();
    document.querySelector('[data-inbox-zone]')?.focus();
  });

  document.addEventListener('click', event => {
    const control = event.target.closest('[data-inbox-tab], [data-inbox-pick]');
    if (!control) return;

    const tab = control.dataset.inboxTab;
    if (Object.hasOwn(tabs, tab)) {
      if (activeTab === tab) return;
      activeTab = tab;
      selectedId = '';
      TF.redrawDemo();
      document.querySelector('[data-inbox-tab][aria-pressed="true"]')?.focus();
    } else if (TF.get(control.dataset.inboxPick)) {
      selectedId = control.dataset.inboxPick;
      TF.redrawDemo();
      document.querySelector('[data-inbox-reader]')?.focus();
    }
  });

  // records.js 提交状态后会重绘页面。把焦点移回新请求，同时保留校验失败时的字段焦点。
  window.addEventListener('submit', event => {
    if (event.target.matches('[data-rd-form]') && !event.target.isConnected) {
      document.querySelector('[data-inbox-reader]')?.focus();
    }
  });
  window.addEventListener('click', event => {
    const control = event.target.closest('[data-rd-action="invalidate"], [data-rd-action="rerequest"]');
    if (control && !control.isConnected) document.querySelector('[data-inbox-reader]')?.focus();
  });
})();