(() => {
'use strict';
const TF = window.TF, h = TF.esc;
const empty = text => `<p class="rd-empty">${h(text)}</p>`;
const code = text => `<code>${h(text)}</code>`;
const badge = (text, tone = '') => `<span class="rd-badge ${tone}">${h(text)}</span>`;
const nav = (path, title) => `<button type="button" class="rd-link" data-nav="${h(path)}">${h(title)}</button>`;
const action = (item, key, title, extra = '') => `<button type="button" class="btn sm ${extra}" data-rd-action="${key}" data-rd-id="${h(item.id)}">${h(title)}</button>`;
const field = (label, input) => `<label class="rd-field"><span>${h(label)}</span>${input}</label>`;
const pair = (label, value) => `<dt>${h(label)}</dt><dd>${h(value)}</dd>`;
const taskNumber = i => i.taskNumber || i.id;
const branch = i => i.type === '需求' ? 'feature-' + taskNumber(i) : i.type === '缺陷' ? 'fix-' + taskNumber(i) : '';
const workdir = i => branch(i) ? 'project/' + taskNumber(i) + '/' : '';
const target = i => i.interaction.gate === 'push' ? (branch(i) ? 'origin/' + branch(i) : '未指定目标分支') : i.title;
const gateLabels = new Map([['plan','计划审批'], ['push','推送审批'], ['scope','方案选择'], ['context','补充问题']]);
const statusLabels = new Map([['pending','待处理'], ['stale','已失效'], ['approved','已批准'], ['rejected','已拒绝'], ['answered','已答复']]);
const questions = ['本次灰度要覆盖哪些用户或环境？','达到什么条件可以结束观察？'];
const choices = ['仅导出当前筛选的交易','导出本期全部交易'];
const stateOf = i => i.interaction.status === 'pending' && i.interaction.bound !== i.version ? 'stale' : i.interaction.status;
const round = x => x.round > 1 ? ` · 第 ${x.round} 轮` : '';
const priorRequests = i => i.requests?.length ? `<details class="rd-demo" data-rd-prior><summary>此前请求 ${i.requests.length} 条（均不可再批准）</summary><ol class="rd-events">${i.requests.map(r => `<li><small>第 ${h(r.round || 1)} 轮 · ${h(statusLabels.get(r.status) || r.status)}</small><span>绑定 ${h(r.bound)}${r.answer ? ' · ' + h(r.answer) : ''}</span></li>`).join('')}</ol></details>` : '';
const submitButton = (text, primary = true) => `<button type="submit" class="btn sm${primary ? ' primary' : ''}">${h(text)}</button>`;
function form(i, verb, body) {
  return `<form class="rd-form" data-rd-form="${verb}" data-rd-id="${h(i.id)}" data-rd-bound="${h(i.interaction.bound)}" novalidate>${body}<p class="rd-error" role="alert" hidden></p></form>`;
}
function binding(i) {
  const x = i.interaction, push = x.gate === 'push';
  return `<dl class="rd-binding">${pair(push ? '推送目标' : '作用目标', target(i))}${pair(push ? '绑定提交' : '绑定规格', x.bound)}${x.bound !== i.version ? pair(push ? '当前提交' : '当前规格', i.version) : ''}</dl>`;
}
function inputFor(i) {
  const x = i.interaction;
  if (x.kind === 'question') return form(i, 'answer', questions.map((q,n) => field((n+1)+'. '+q, `<textarea name="q${n}" rows="2" required></textarea>`)).join('') + submitButton('提交两项答复'));
  if (x.kind === 'decision') {
    const opts = [...choices, '自定义范围'].map((c,n) => `<label class="rd-opt"><input type="radio" name="scope" value="${n}"${n === 0 ? ' checked' : ''}><span>${h(c)}</span>${n === 0 ? badge('推荐','soft') : ''}</label>`).join('');
    return form(i, 'answer', `<fieldset class="rd-options"><legend>本次交易报表可以导出哪些数据？</legend>${opts}</fieldset><label class="rd-field" data-rd-custom hidden><span>自定义导出范围</span><textarea name="custom" rows="2" disabled></textarea></label>${submitButton('确认选择')}`);
  }
  const push = x.gate === 'push';
  return form(i, 'approve', `<p class="rd-copy">${push ? '批准后进入「交付待执行」。本演示不会推送代码，也不会创建合并请求。' : '批准后按绑定规格进入实施；如果需要修改，请写下意见并退回。'}</p><div class="ix-actions">${submitButton(push ? '批准推送' : '批准计划')}${action(i,'reject','拒绝并反馈')}</div>`);
}
const decisionClock = {format: d => new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false,timeZone:TF.clock.zone}).format(d)};
function handledLine(i,kind,state) {
  const x = i.interaction, time = x.decidedAt ? decisionClock.format(new Date(x.decidedAt)) : '时间未记录';
  const when = x.decidedAt ? `<time datetime="${h(x.decidedAt)}" title="${h(x.decidedAt)}">${h(time)}</time>` : `<small>${h(time)}</small>`;
  const result = state === 'rejected' ? '退回修订' : state === 'approved' && x.gate === 'push' ? '交付待执行，尚未推送' : state === 'approved' ? '按此版本进入实施' : '答复已记录';
  return `<div class="rd-handled"><p class="rd-clear">当前无待处理请求。</p><details><summary aria-label="${h(kind+' '+x.bound+' '+(statusLabels.get(state) || state)+' '+time+'，查看处理记录')}"><span>${h(kind)}</span>${code(x.bound)}<b>${h(statusLabels.get(state) || state)}</b>${when}</summary><div class="rd-history-body">${binding(i)}<p class="rd-copy">${h(result)}，不能重复提交。</p>${x.answer ? `<p class="rd-quote">${h(x.answer)}</p>` : ''}</div></details>${state === 'rejected' && x.kind === 'approval' && !i.paused ? `<p class="rd-copy">退回后旧审批作废。修订出新版本后重新申请，再由你决定。</p>${action(i,'rerequest','修订并重新申请（模拟）','primary')}` : ''}${priorRequests(i)}</div>`;
}
function interactionBox(i) {
  if (!i?.interaction) return empty('当前没有需要你处理的请求。');
  const x = i.interaction, state = stateOf(i), pending = state === 'pending', stale = state === 'stale';
  const kind = gateLabels.get(x.gate) || '人工介入';
  if (!pending && !stale) return handledLine(i,kind,state);
  let body;
  if (stale) body = `<p class="ix-banner warn">旧请求已作废，不能批准或重用。需要针对最新版本重新申请；不会自动通过。</p>${i.paused ? '' : `<div class="ix-actions">${action(i,'rerequest','针对 '+i.version+' 重新申请','primary')}</div>`}`;
  else if (i.paused) body = '<p class="ix-banner gray">任务已暂停。请先在详情继续任务，再处理请求。</p>';
  else body = inputFor(i);
  const staleDemo = pending && !i.paused && x.kind === 'approval' ? (x.gate === 'push' ? `<details class="rd-demo"><summary>试试失效分支</summary><p>模拟分支头变化，不改动仓库。原审批将立即作废。</p>${action(i,'invalidate','模拟头提交变更')}</details>` : `<details class="rd-demo"><summary>试试规格变更</summary><p>模拟规格出新版本。原计划审批将立即作废。</p>${action(i,'invalidate','模拟规格版本变更')}</details>`) : '';
  return `<section class="ix rd-ix ${pending ? 'pending' : ''}" aria-label="${h(kind)}"><header class="ix-h"><span class="kind">${h(kind)}</span><span class="rd-ix-id">${h(i.id)}</span><span class="wait">${h(statusLabels.get(state) || state)}${h(round(x))}${pending && Number.isFinite(x.wait) ? ' · '+h(x.wait)+' 分钟' : ''}</span></header><div class="ix-b">${binding(i)}${body}${staleDemo}${priorRequests(i)}</div></section>`;
}
TF.interactionBox = interactionBox;
function reportError(f, message, control) {
  const note = f.querySelector('.rd-error'); note.hidden = false; note.textContent = message;
  if (control) { control.setAttribute('aria-invalid','true'); control.focus(); }
}
document.addEventListener('change', event => {
  const r = event.target.closest('[data-rd-form] input[name="scope"]'); if (!r) return;
  const wrap = r.form.querySelector('[data-rd-custom]'), custom = r.form.elements.custom;
  wrap.hidden = custom.disabled = r.value !== String(choices.length);
  if (!wrap.hidden) custom.focus();
});
document.addEventListener('submit', event => {
  const f = event.target.closest('[data-rd-form]'); if (!f) return;
  event.preventDefault(); const i = TF.get(f.dataset.rdId), x = i?.interaction, verb = f.dataset.rdForm;
  if (!x || x.bound !== f.dataset.rdBound) { TF.render(); TF.toast('请求已替换，请检查最新的版本与目标。'); return; }
  f.querySelectorAll('[aria-invalid]').forEach(el => el.removeAttribute('aria-invalid'));
  let value = '';
  if (verb === 'reject') {
    const t = f.elements.reason; value = t.value.trim(); if (!value) return reportError(f,'请先填写拒绝意见。',t);
  } else if (verb === 'answer' && x.kind === 'question') {
    const texts = questions.map((q,n) => f.elements['q'+n]); const blank = texts.find(t => !t.value.trim());
    if (blank) return reportError(f,'两项问题都需要答复。',blank);
    value = texts.map((t,n) => questions[n]+' '+t.value.trim()).join('\n');
  } else if (verb === 'answer' && x.kind === 'decision') {
    const selected = f.querySelector('[name="scope"]:checked'); if (!selected) return reportError(f,'请选择导出范围。',f.querySelector('input'));
    value = choices[Number(selected.value)] || f.elements.custom.value.trim();
    if (!value) return reportError(f,'请填写自定义导出范围。',f.elements.custom);
  }
  const result = TF.decide(i.id,verb,value);
  if (result.ok) { x.decidedAt = new Date().toISOString(); TF.render(); }
  TF.toast(result.message);
  if (!result.ok && f.isConnected) reportError(f,result.message);
});
const interactionActions = {
  reject(i) {
    if (!i.interaction || stateOf(i) !== 'pending' || i.paused || i.interaction.kind !== 'approval') return;
    TF.dialog('拒绝'+(gateLabels.get(i.interaction.gate) || '审批'), form(i,'reject',binding(i)+field('拒绝意见（必填）','<textarea name="reason" rows="3" required autofocus></textarea>')+'<div class="ix-actions">'+submitButton('确认拒绝')+'<button type="button" class="btn sm" data-close>取消</button></div>'));
  },
  invalidate(i) {
    const x = i.interaction; if (!x || x.kind !== 'approval' || stateOf(i) !== 'pending' || i.paused) return;
    const push = x.gate === 'push', m = /^spec@(\d+)$/.exec(i.version);
    i.version = push ? (i.version === 'f91d24e' ? 'f91d24f' : 'f91d24e') : 'spec@' + (m ? Number(m[1]) + 1 : 2); x.status = 'stale'; i.stage = '审批已失效';
    i.history.push((push ? '模拟头提交变更：' : '模拟规格变更：')+x.bound+' → '+i.version+'；原'+(push ? '推送' : '计划')+'审批作废。'); TF.render(); TF.toast(push ? '旧审批已作废；未执行推送。' : '旧计划审批已作废；需针对新版本重新申请。');
  },
  rerequest(i) {
    const result = TF.reRequest(i.id); TF.toast(result.message);
  }
};
const recordActions = {};
document.addEventListener('click', event => {
  const b = event.target.closest('[data-rd-action]'); if (!b) return;
  const i = TF.get(b.dataset.rdId); if (!i) return;
  const key = b.dataset.rdAction; (interactionActions[key] || recordActions[key])?.(i,b);
});
const order = 'demo/order-service', refund = 'demo/refund-web', report = 'demo/trade-report';
const samples = new Map(Object.entries({
  'REQ-12345': {
    goal:'让用户在确认退款前看清本次最多可退的金额。', context:'退款确认页只展示原订单金额；发生过部分退款时，两者并不相同。',
    scope:'订单金额计算、退款确认页；不调整到账流程。', accept:'可退额为零时不能提交；存在历史退款时显示余额。', risk:'以服务端校验为准，不能依赖页面金额控制退款。', repos:[order,refund],
    oldScope:'仅在退款确认页展示订单原始金额。', oldAccept:'订单支持退款时，能看到一个金额。',
    steps:['从订单服务取得剩余可退额','在退款确认页展示余额','覆盖部分退款与零余额'], session:'分析 · 已生成两版规格', event:'规格 v2 加入历史退款情形，已申请此版本的计划审批。'
  },
  'REQ-12288': {
    goal:'让客服从订单列表直接找到指定退款状态的订单。', context:'客服现在要逐条打开订单，才能判断该笔退款是否完成。', scope:'订单查询与列表筛选器。', accept:'切换筛选后，列表结果与所选状态一致。', repos:[order,refund],
    steps:['梳理退款状态枚举','为订单查询增加状态参数','接入列表筛选器','联调分页与筛选','完成回归验收'], session:'实施 · 3 个拆解项已完成', event:'列表筛选器已接入，剩余分页联调与回归。'
  },
  'BUG-778': {
    goal:'在退款订单翻页后保留用户选择的状态筛选。', context:'第一页按“退款中”筛选，点击下一页后会重新显示全部订单。', scope:'退款前端的分页参数；不改变订单服务接口。', accept:'翻页后筛选项与请求条件都保持不变。', repos:[refund],
    steps:['修复分页请求的筛选参数','覆盖带条件翻页的回归用例'], session:'验证 · 分页回归已通过', event:'回归通过，等待批准推送指定提交。',
    change:{repo:refund,file:'src/orders/pagination.ts',base:'302eed1',head:'a1b2c3d',summary:'翻页时沿用退款状态', before:'loadOrders({ page: next });', after:'loadOrders({ ...filters, page: next });'},
    check:{result:'通过',label:'带退款筛选从第 1 页切到第 2 页',detail:'两次查询的退款状态均为“退款中”；页码从 1 变为 2。',ref:'a1b2c3d'}
  },
  'FS-204': {
    goal:'让值班同事能根据同一张清单判断灰度是否可以结束。', context:'清单还缺覆盖范围和结束观察的条件。', scope:'整理验收清单，不发布、不操作灰度。', accept:'覆盖对象与退出条件均可检查。',
    steps:['确认覆盖对象与退出条件','整理成可逐项勾选的清单'], session:'分析 · 等待两项补充', event:'已提出两个阻断性问题；需要答全才继续分析。'
  },
  'REQ-12310': {
    goal:'让财务知道导出的交易明细对应哪个范围。', context:'列表有筛选条件，导出是否应沿用这些条件尚未确定。', scope:'交易报表导出；不改变对账规则。', accept:'导出范围与已确认的方案一致。', repos:[report],
    steps:['确定可导出范围','编写导出验收条件'], session:'分析 · 等待选择范围', event:'已提交导出范围选项，等待人工选择。'
  },
  'OPS-62': {
    goal:'区分重试请求中的服务耗时与等待时间。', context:'重复请求的总耗时出现波动，需要判断是处理变慢还是在等待重试。', scope:'比较演示样本中两次请求的时间线；只读，不改代码。', accept:'结论能对应同一请求的两段耗时。',
    steps:['对齐原始请求与重试样本','拆分处理耗时和重试等待'], session:'报告 · 诊断与证据已整理', event:'报告归档，排查结束；未创建缺陷。',
    diagnosis:'耗时峰值主要来自重试前的等待，而非第二次处理变慢。', evidence:'样本 A：首次处理 86 ms；样本 B：重试等待 500 ms、实际处理 84 ms。', advice:'分别观测重试等待和服务处理耗时，再判断是否需要调整退避时间。'
  },
  'OPS-53': {
    goal:'核对归档导出前后的记录数。', context:'核对需要原始清单与导出清单两个口径一致的样本。', scope:'只读比对归档清单。', accept:'两个快照可按同一范围计数。',
    steps:['确认归档统计口径','比对相同范围的两个快照'], session:'分析 · 缺少导出快照，已停止', event:'未取得可对照的快照，未生成诊断结论。'
  },
  'BUG-791': {
    goal:'让对账导出的列与所选报表字段一致。', context:'导出中出现多余空列；提交变化后需重新审核。', scope:'交易报表的列映射。', accept:'无多余列，且金额和日期列保留。', repos:[report],
    steps:['修正导出字段映射','核验最新提交的列顺序'], session:'审阅 · 旧审批已作废', event:'分支头已经变化，旧 SHA 对应的审批失效。',
    change:{repo:report,file:'src/export/columns.ts',base:'b32e79a',head:'ce9110d',summary:'忽略未选择的导出字段',before:'return fields.map(toColumn);',after:'return fields.filter(isSelected).map(toColumn);'}
  }
}));
const pins = new Map();
const backNames = new Map([['board','任务看板'], ['flow','需求流程'], ['inbox','待我处理']]);
let back = backNames.has(location.hash.slice(1)) ? location.hash.slice(1) : 'board';
window.addEventListener('hashchange', e => { const old = e.oldURL?.split('#')[1]; if (backNames.has(old)) back = old; }, true);
const terminal = i => ['已完成','已失败','已取消'].includes(i.stage);
const codeType = i => i.type === '需求' || i.type === '缺陷';
const textList = a => Array.isArray(a) ? a.filter(Boolean).join('、') : a || '';
const dl = rows => `<dl class="rd-kv">${rows.filter(([,v]) => v !== '' && v != null).map(([k,v]) => pair(k,v)).join('')}</dl>`;
const sec = (title, body, note = '', open = false) => `<details class="rd-sec"${open ? ' open' : ''}><summary><span>${h(title)}</span><small>${h(note)}</small></summary><div class="rd-sec-b">${body}</div></details>`;
function stages(i) {
  const plain = i.type === '普通', trouble = i.type === '排查', bug = i.type === '缺陷';
  const seq = plain ? ['排程','执行','结束'] : trouble ? ['排程',...(i.req ? ['准备'] : []),'排查','报告','结束'] : ['排程',...(codeType(i) ? ['准备'] : []),'分析',...(!bug && i.planApproval !== false ? ['计划审批'] : []),'实施',...(codeType(i) ? ['验证','交付'] : []),'报告','结束'];
  const st = i.stage;
  const phase = terminal(i) ? (st === '已失败' ? (trouble ? '排查' : plain ? '执行' : '分析') : '结束') : /推送|交付|失效/.test(st) || (st === '待修订' && i.interaction?.gate === 'push') ? '交付' : /计划审批/.test(st) ? '计划审批' : /实施|执行中/.test(st) ? (plain ? '执行' : '实施') : /验证/.test(st) ? '验证' : /报告/.test(st) ? '报告' : /分析|待补|待选|待修订/.test(st) ? (trouble ? '排查' : '分析') : '排程';
  const pos = Math.max(0,seq.indexOf(phase));
  return `<ol class="stepper rd-steps" aria-label="阶段轨迹">${seq.map((s,n) => `<li class="st ${n < pos ? 'past' : n === pos ? 'cur '+(st === '已失败' ? 'red' : st === '已完成' ? 'green' : i.interaction?.status === 'pending' || st.includes('失效') ? 'amber' : '') : ''}"${n === pos ? ' aria-current="step"' : ''}><span class="n" aria-hidden="true">${n < pos ? '✓' : n + 1}</span><span class="l">${h(s)}</span></li>`).join('')}</ol>`;
}
function specBody(i,d,n) {
  const old = n === 1 && !!d.oldScope;
  const picker = d.oldScope ? `<div class="seg sm" role="group" aria-label="查看规格版本">${[1,2].map(v=>`<button type="button" class="${v === n ? 'on' : ''}" aria-pressed="${v === n}" data-rd-action="spec" data-rd-id="${h(i.id)}" data-rd-v="${v}">v${v}</button>`).join('')}</div>` : '';
  const note = old ? '历史快照 · 不用于审批' : d.oldScope ? '当前版本 · 新增部分退款与零余额场景' : '当前版本';
  return `<div class="rd-specbar">${code('spec@'+n)}${picker}<small>${note}</small></div><p class="oneliner">${h(old ? '让用户在确认退款时看到订单金额。' : d.goal)}</p>${dl([['现状',d.context],['范围',old ? d.oldScope : d.scope],['验收',old ? d.oldAccept : d.accept],['风险',d.risk]])}`;
}
function specBlock(i,d) {
  if (!d) return i.type === '普通' ? '' : sec('规格与拆解',empty('尚无规格版本、拆解项或进度；需要先完成分析。'),'尚未生成',true);
  const num = pins.get(i.id) || (d.oldScope ? 2 : 1);
  return sec('规格与概述',`<div data-rd-spec>${specBody(i,d,num)}</div>`,'工作项规格',true);
}
function progress(i,d) {
  if (!d) return '';
  const pct = i.total ? Math.round(100*i.done/i.total) : 0;
  const rows = d.steps.map((t,n) => `<li><code>B${n+1}</code><div><strong>${h(t)}</strong><small>${n ? '依赖 B'+n : '起始项 · 无依赖'}</small></div>${badge(n < i.done ? '已完成' : '待完成',n < i.done ? 'ok' : '')}</li>`).join('');
  return sec('拆解与进度',`<div class="rd-progress"><progress max="100" value="${h(pct)}" aria-label="已完成拆解进度"></progress><b>${h(pct)}%</b></div><ol class="rd-breakdown" aria-label="按执行顺序排列">${rows}</ol>`,i.done+' / '+i.total+' 项',true);
}
function inputs(i) {
  const tags = Array.isArray(i.tags) ? i.tags.map(t => t.hint ? t.name+'：'+t.hint : t.name).join('\n') : i.tag;
  const body = dl([['标题',i.title],['描述',i.description],['执行提示',i.prompt],['解析原文',i.parseInput],['标签与提示',tags],['附件名',textList(i.attachments)],['来源引用',i.sourceRef],['计划开始',i.plannedStart],['截止时间',i.deadline]]);
  return sec('任务内容',body,'原始输入',true);
}
function evidence(i,d) {
  if (i.type === '普通') return '';
  const c = d?.change, v = d?.check;
  const changes = c ? `<div class="rd-evidence"><div class="rd-split"><strong>${h(c.summary)}</strong>${action(i,'diff','查看 diff')}</div><div class="rd-file">${code(c.repo)} · ${code(c.file)}</div><small>${h(c.base)} → ${h(c.head)} · 1 个文件，+1 / −1</small></div>` : empty(i.type === '排查' || i.type === '通用' ? '此任务不产生代码变更。' : '暂无变更集或 diff。');
  const checked = v ? `<div class="rd-evidence"><div class="rd-split"><strong>${h(v.label)}</strong>${badge(v.result,'ok')}</div><small>验证对象 ${code(v.ref)}${v.ref !== i.version ? ' · 不是当前头提交' : ''}</small>${action(i,'verify','查看验证记录')}</div>` : empty('暂无验证记录，不代表已通过。');
  return sec('变更与 diff',changes,c ? '1 个变更集 · 模拟' : '无变更',!!c)+sec('验证',checked,v ? '1 条记录 · 模拟' : '未记录',!!v);
}
function outcome(i,d) {
  if (d?.diagnosis && i.stage === '已完成') return sec('诊断结果',`<div class="rd-diagnosis"><p class="oneliner">${h(d.diagnosis)}</p>${dl([['现象','重试后总耗时增大。'],['证据',d.evidence],['根因','退避等待计入了端到端耗时。'],['建议',d.advice]])}${action(i,'evidence','查看证据摘录')}</div>`,'只读排查 · 模拟',true);
  const title = i.type === '缺陷' ? '修复结果' : i.type === '需求' ? '需求结果' : i.type === '排查' ? '诊断结果' : '执行结果';
  let reason = '尚未执行，没有结果或产物。';
  if (d) reason = i.stage === '已失败' ? '排查中止：缺少可比对的快照，没有最终诊断。' : i.interaction?.gate === 'push' ? '尚未完成交付，没有最终修复报告。审批或验证通过不等于代码已推送。' : '尚未进入报告阶段，没有最终结果。';
  return sec(title,empty(reason),i.stage === '已失败' ? '未生成报告' : '未生成',true);
}
const delLabels = {commit:'本地提交',push:'推送',mr:'合并请求',partition:'建测试分区',deploy:'部署测试',update:'更新测试分区'};
function workspace(i,d) {
  const ref = i.type === '需求' ? '' : i.req, group = i.type === '需求' ? i.id : i.req, same = group ? TF.items.filter(j=>j.id !== i.id && (j.req === group || j.id === group)) : [];
  const derived = codeType(i), apps = textList(i.apps) || textList(d?.repos);
  const refs = same.length ? `<div class="rd-related"><small>同一需求</small>${same.map(j=>nav('item/'+encodeURIComponent(j.id),j.id+' · '+j.title)).join('')}</div>` : '';
  const meta = dl([['任务编号',derived ? taskNumber(i) : ''],['关联需求',i.type === '需求' ? '' : ref || '未关联'],['应用 / 仓库',apps || '未指定'],['工作区设置',i.workspace],['目标目录',workdir(i)],['目标分支',branch(i)]]);
  const hint = derived ? (i.type === '缺陷' ? '缺陷按自己的缺陷编号命名目录与分支；关联需求只提供基线线索。路径是预览，没有访问磁盘。' : '目录与分支按需求编号生成，为规划目标，未在本机创建或切换。') : i.type === '排查' ? '只读排查，不建分支。' : '不因创建工作项自动准备仓库。';
  return sec('关联项目与工作区',meta+refs+`<p class="rd-hint">${hint}</p>`,derived ? taskNumber(i) : ref || '未关联',true);
}
function delivery(i,d) {
  const x = i.interaction, v = x?.gate === 'push' ? {pending:'等待批准；未推送',approved:'已批准，待执行；尚未推送',stale:'旧审批已作废；禁止推送',rejected:'已拒绝；不得推送'}[stateOf(i)] : '';
  const defaults = codeType(i) ? {commit:'自动',push:'需审批',mr:'关',partition:'关',deploy:'关',update:'关'} : {};
  const modes = i.delivery || defaults;
  const rows = Object.entries(delLabels).filter(([key]) => Object.hasOwn(modes,key)).map(([key,label])=>[label,modes[key]]);
  const note = v || (rows.length ? '策略仅为预览，尚未执行外部交付。' : '此类型默认不交付代码。');
  return sec('交付',`<div class="rd-callout">${h(note)}</div>${dl(rows)}${v ? dl([['推送目标',target(i)],['审批绑定',x.bound]]) : ''}<p class="rd-hint">${rows.length ? 'GitLab 未连接；分区和部署没有可调用的 CI/CD 脚本。' : '没有推送、部署或外部回写记录。'}</p>`,'模拟 · 无外部调用',!!v);
}
function settings(i,d) {
  const t = i.schedule, hand = i.handoff;
  const sched = t ? [t.mode,t.mode==='cron' ? t.cron : t.at,t.limit ? '上限 '+t.limit+' 次' : '',t.timezone].filter(Boolean).join(' · ') : i.type === '普通' ? '未启用定时运行' : '由任务流排程';
  const body = dl([['负责人',i.assignee],['排程时间',i.plannedAt ? TF.timeLabel(i)+'（'+TF.clock.zone+'）' : TF.timeLabel(i)],['定时方式',sched],['计划开始',i.plannedStart],['截止时间',i.deadline],['计划审批',i.type === '普通' ? '' : typeof i.planApproval === 'boolean' ? (i.planApproval ? '开启' : '关闭') : (i.type === '需求' || i.type === '通用' ? '开启' : '关闭')],['输出规范',i.outputProfile || (d ? 'default' : '')],['Agent 预设',i.agentPreset],['权限设置',i.permissions],['模型',i.model],['思考档位',i.effort],['运行方式',i.runMode || (d ? '同一演示会话继续' : '')],['冻结快照',hand ? (hand.freeze ? '开启' : '关闭') : ''],['交接引用',hand?.reference]]);
  return sec('执行设置',body,'配置预览');
}
function activity(i,d) {
  const runs = d?.session ? `<div class="rd-split"><div><strong>${h(d.session)}</strong><small class="rd-block">会话记录 · 演示快照</small></div>${action(i,'session','查看模拟会话')}</div>` : empty('尚未运行，没有执行记录或会话。');
  const history = [...(i.history || [])].reverse().map(t=>['本轮操作',t]);
  if (d?.event) history.push(['示例起点',d.event]);
  const events = history.length ? `<ol class="rd-events">${history.map(([l,t])=>`<li><small>${h(l)}</small><span>${h(t)}</span></li>`).join('')}</ol>` : empty('还没有处理事件。');
  return sec('执行记录',runs,d?.session ? '1 条示例' : '0 条',!!d?.session)+sec('事件时间线',events,history.length+' 条',true);
}
Object.assign(recordActions,{
  pause(i) {
    if (terminal(i)) return;
    i.paused = !i.paused;
    const msg = i.paused ? '已暂停；保留当前阶段与待处理请求。' : '已继续；回到暂停前的阶段。';
    i.history.push(msg); TF.render(); TF.toast(msg);
  },
  spec(i,b) {
    const d = samples.get(i.id), n = Number(b.dataset.rdV), panel = b.closest('[data-rd-spec]');
    if (!panel || !d?.oldScope || (n!==1 && n!==2)) return;
    pins.set(i.id,n); panel.innerHTML = specBody(i,d,n); panel.querySelector('[aria-pressed="true"]').focus();
  },
  diff(i) {
    const c = samples.get(i.id)?.change; if (!c) return;
    TF.dialog('变更 diff · 模拟',`<div class="rd-art"><p>${code(c.repo+' / '+c.file)}</p>${dl([['基准提交',c.base],['变更提交',c.head],['目标分支',branch(i)]])}<pre class="rd-patch"><span>− ${h(c.before)}</span><ins>+ ${h(c.after)}</ins></pre><small>内置 patch 摘录，不打开文件。</small></div>`);
  },
  verify(i) {
    const v = samples.get(i.id)?.check; if (!v) return;
    TF.dialog('验证记录 · 模拟',`<div class="rd-art">${badge(v.result,'ok')}<p>${h(v.label)}</p>${dl([['绑定提交',v.ref],['观察结果',v.detail]])}<small>只展示离线样例，未运行测试。</small></div>`);
  },
  evidence(i) {
    const d = samples.get(i.id); if (!d?.evidence) return;
    TF.dialog('诊断证据 · 模拟摘录',`<div class="rd-art">${dl([['观察对象','同一操作的首次请求和重试请求。'],['时间线',d.evidence],['结论限制','仅描述这两次样本；未读取真实日志。']])}</div>`);
  },
  session(i) {
    const d = samples.get(i.id); if (!d?.session) return;
    TF.dialog('执行会话 · 模拟',`<div class="rd-art"><p class="rd-hint">离线会话摘录，不会启动或连接 DSH 会话。</p>${dl([['工作项',i.id],['执行快照',d.session],['任务目标',d.goal],['记录',d.event]])}</div>`);
  }
});
function recordView(key) {
  const i = TF.get(key), home = nav(back,'← 返回'+backNames.get(back));
  if (!i) return `<article class="page-pad rd"><h1>找不到这个工作项</h1><p>编号不存在，或刷新后临时任务已清除。</p>${home}</article>`;
  const d = samples.get(i.id), stageTone = i.paused || i.interaction?.status === 'pending' ? 'wait' : i.stage === '已完成' ? 'ok' : /失败|失效/.test(i.stage) ? 'err' : '';
  const title = `<header class="rd-header"><div class="rd-crumb">${home}<span>/</span><span>任务详情</span></div><div class="rd-split rd-heading"><div><div class="rd-ident">${code(i.id)}${badge(i.type)}${badge(i.paused ? '已暂停' : i.stage,stageTone)}</div><h1>${h(i.title)}</h1></div>${terminal(i) ? '' : action(i,'pause',i.paused ? '继续任务' : '暂停任务')}</div><div class="rd-meta"><span>来源 <b>${h(i.source)}</b></span><span>负责人 <b>${h(i.assignee || '未指定')}</b></span><span>排程 <b>${h(TF.timeLabel(i))}</b></span>${i.tag ? `<span>标签 <b>${h(i.tag)}</b></span>` : ''}${i.paused ? `<span>暂停前阶段 <b>${h(i.stage)}</b></span>` : ''}</div>${stages(i)}</header>`;
  const left = (d ? '' : inputs(i))+specBlock(i,d)+progress(i,d)+evidence(i,d)+outcome(i,d);
  const right = workspace(i,d)+delivery(i,d)+settings(i,d)+activity(i,d);
  return `<article class="rd" data-rd-page="${h(i.id)}">${title}<div class="rd-grid"><section class="rd-bench" aria-label="人工介入"><h2 class="rd-label">待我处理</h2>${interactionBox(i)}</section><section class="rd-doc" aria-label="结构化记录"><h2 class="rd-label">结构化记录</h2>${left}</section><aside class="rd-aside" aria-label="运行信息"><h2 class="rd-label">运行信息</h2>${right}</aside></div></article>`;
}
TF.views.item = recordView;
})();