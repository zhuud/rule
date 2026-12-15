(() => {
  'use strict';
  const TF = window.TF;
  const { esc } = TF;
  const viewTitles = { board: '任务看板', flow: '需求流程', inbox: '待我处理' };
  const fields = [
    ['source', '来源', item => item.source],
    ['type', '类型', item => item.type],
    ['req', '需求 ID', item => item.req || (item.type === '需求' ? item.id : '')],
    ['tag', '标签', item => item.tag],
  ];
  const filters = { query: '', source: '', type: '', req: '', tag: '' };
  let synced = false;
  TF.demoBodies = {};

  function matchingItems() {
    const query = filters.query.trim().replace(/^#/, '').toLowerCase();
    return TF.items.filter(item => {
      const values = [item.title, item.id, item.assignee, ...fields.map(([, , value]) => value(item))];
      return values.some(value => String(value ?? '').toLowerCase().includes(query))
        && fields.every(([key, , value]) => !filters[key] || filters[key] === value(item));
    });
  }

  function filterSelect([key, label, value]) {
    const values = [...new Set(TF.items.map(value).filter(Boolean))];
    const options = values.map(entry => `<option value="${esc(entry)}"${filters[key] === entry ? ' selected' : ''}>${esc(entry)}</option>`);
    return `<label class="demo-select"><span>${label}</span><select name="${key}" aria-label="${label}筛选"><option value="">全部</option>${options.join('')}</select></label>`;
  }

  function viewContent(view) {
    const items = matchingItems();
    if (items.length) return TF.demoBodies[view](items);
    return '<div class="demo-empty"><h2>没有匹配的工作项</h2><p>更换关键词或清除筛选后再试。</p></div>';
  }

  TF.redrawDemo = () => {
    const content = document.querySelector('[data-demo-content]');
    if (content) content.innerHTML = viewContent(content.dataset.demoContent);
  };

  function renderView(view) {
    document.body.className = 'demo demo-' + view;
    return `<div class="demo-view">
      <header class="demo-head">
        <h1>${viewTitles[view]}</h1>
        <div class="demo-actions">
          <button class="demo-button" type="button" data-demo-sync>模拟同步</button>
          <button class="demo-button demo-primary" type="button" data-new>新建任务</button>
        </div>
      </header>
      <form class="demo-filters" data-demo-filters aria-label="工作项筛选">
        <label class="demo-search"><input type="search" name="query" aria-label="搜索工作项" placeholder="搜索任务标题、编号或标签" value="${esc(filters.query)}"></label>
        ${fields.map(filterSelect).join('')}
        <button class="demo-clear" type="button" data-demo-clear>清除</button>
      </form>
      <div data-demo-content="${view}">${viewContent(view)}</div>
    </div>`;
  }

  for (const view of Object.keys(viewTitles)) TF.views[view] = () => renderView(view);

  function filter(event) {
    const input = event.target;
    if (!input.closest('[data-demo-filters]') || !Object.hasOwn(filters, input.name)) return;
    if (filters[input.name] === input.value) return;
    filters[input.name] = input.value;
    TF.redrawDemo();
  }

  document.addEventListener('input', filter);
  document.addEventListener('change', filter);
  document.addEventListener('submit', event => {
    if (event.target.matches('[data-demo-filters]')) event.preventDefault();
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-demo-clear], [data-demo-sync], [data-demo-run]');
    if (!button) return;
    if (button.hasAttribute('data-demo-clear')) {
      const form = button.form;
      for (const key of Object.keys(filters)) filters[key] = form.elements.namedItem(key).value = '';
      TF.redrawDemo();
    } else if (button.hasAttribute('data-demo-sync')) {
      TF.dialog('模拟同步', `<div class="demo-sync"><p>重新统计当前页面的 ${TF.items.length} 个示例任务。</p>
        <p>${synced ? '本次会话已模拟同步。' : '示例数据仅保存在当前页面。'}</p>
        <button class="demo-button demo-primary" type="button" data-demo-run>运行本地模拟</button></div>`);
    } else {
      synced = true;
      TF.render();
      document.querySelector('[data-demo-sync]')?.focus();
      TF.toast('已更新本地示例统计');
    }
  });
})();
