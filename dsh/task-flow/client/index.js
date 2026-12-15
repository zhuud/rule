window.__ModuleLoader__.load({
  id: '@local/dsh-task-flow',
  factory(require) {
    const { Fragment, createElement: h, useCallback, useEffect, useMemo, useRef, useState } = require('react');
    const PANEL_ID = 'task-flow';
    const API = '/api/task-flow/v1';
    const LANES = [
      ['planning', '待规划', ['draft', 'queued']],
      ['pending', '待办', ['needs_input', 'awaiting_approval', 'blocked', 'paused']],
      ['running', '进行中', ['running', 'stopping']],
      ['done', '已完成', ['done']],
      ['failed', '已失败', ['failed', 'cancelled']],
    ];
    const STATE_LABEL = { draft: '草稿', queued: '已排队', running: '运行中', stopping: '停止中', needs_input: '待补充', awaiting_approval: '待审批', blocked: '受阻', paused: '已暂停', done: '完成', failed: '失败', cancelled: '已取消' };
    const EXEC_LABEL = { pending: '待领取', running: '运行中', stopping: '停止中', succeeded: '成功', failed: '失败', cancelled: '已取消', superseded: '已作废' };
    const TRIGGER_LABEL = { manual: '手动', schedule: '定时', continue: '续跑', stage: '阶段推进', resume: '决定后恢复' };
    const INTAKE_LABEL = { intake: '待分诊' };
    const FLOW_TYPES = [['', '普通任务'], ['requirement', '需求'], ['bug', '缺陷'], ['troubleshoot', '排查'], ['general', '通用']];
    const STAGE_LABEL = { discover: '项目发现', prepare: '准备', analyze: '分析拆解', diagnose: '复现与根因', implement: '实施', fix: '修复', investigate: '只读取证', verify: '验证', deliver: '交付', result: '结果', report: '诊断报告', triage: '分诊' };
    const CHILD_LABEL = { running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消', unknown: '状态未知' };
    const KIND_LABEL = { question: '问题', decision: '选择', approval: '审批' };
    const REASON_LABEL = { 'turn-timeout': '回合超时，已取消回合', 'cancelled-by-user': '本人取消', 'daily-token-budget': '超出每日 token 预算', 'workspace-required': '未填写工作区', 'needs-reconcile': '待人工核对', missed: '错过的 cron 已跳过', 'outside-catch-up-window': '超出补跑窗口，待确认', 'permission-confirmation-required': '权限高于基线，待本人确认', 'execution-active': '已有活动尝试，跳过本次' };
    const PERMISSION_LABEL = { 'read-only': '只读', 'workspace-write': '工作区可写', 'danger-full-access': '完全访问' };
    const RANK = ['read-only', 'workspace-write', 'danger-full-access'];

    const CSS = `
.tf {
  --tf-bg: var(--dsw-alias-bg-base, var(--dsh-color-bg, #fff));
  --tf-surface: var(--dsw-alias-bg-layer-2, var(--dsh-color-surface-2, #f6f7f9));
  --tf-text: var(--dsw-alias-label-primary, var(--dsh-color-text, #17191e));
  --tf-muted: var(--dsw-alias-label-secondary, #59616e);
  --tf-border: var(--dsw-alias-border-l2, var(--dsh-color-border, #dedfe3));
  --tf-divider: var(--dsw-alias-border-l1, #eceef1);
  --tf-hover: var(--dsw-alias-interactive-bg-hover, #f0f1f4);
  --tf-accent: var(--dsw-alias-state-business-primary, #316cdd);
  --tf-warn: var(--dsw-alias-state-warn-primary, #a85d09);
  --tf-success: var(--dsw-alias-state-success-primary, #18794e);
  --tf-danger: var(--dsw-alias-state-error-primary, #c23535);
  display: flex; flex-direction: column; gap: 12px;
  height: 100%; min-width: 0; box-sizing: border-box; padding: 12px 16px;
  overflow: auto; background: var(--tf-bg); color: var(--tf-text); font-size: 13px; line-height: 1.45;
}
.tf-toolbar, .tf-tools, .tf-top, .tf-footer { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tf-toolbar { justify-content: space-between; }
.tf-tools { max-width: 100%; flex-wrap: nowrap; }
.tf h2 { margin: 0; font-size: 16px; font-weight: 650; }
.tf-top { margin-bottom: 12px; }
.tf-sp { flex: 1; }
.tf-muted { color: var(--tf-muted); }
.tf-bad, .tf-danger, .tf-err { color: var(--tf-danger); }
.tf-btn, .tf-input {
  box-sizing: border-box; min-height: 32px; border: 1px solid var(--tf-border); border-radius: 8px;
  background: var(--tf-bg); color: inherit; font: inherit;
}
.tf-btn { padding: 4px 10px; cursor: pointer; white-space: nowrap; }
.tf-btn:not(:disabled):hover { background: var(--tf-hover); }
.tf-btn:disabled { opacity: .5; cursor: not-allowed; }
.tf-btn.tf-danger:is([data-act=archive], [data-act=confirm-archive]) { color: var(--tf-danger); }
.tf-primary, .tf-primary:not(:disabled):hover { background: var(--tf-text); border-color: transparent; color: var(--tf-bg); font-weight: 600; }
.tf-primary:not(:disabled):hover { opacity: .86; }
.tf-input { padding: 4px 8px; width: 100%; }
.tf-search { width: min(240px, 100%); flex: 1 1 160px; min-width: 0; }
.tf :is(button, input, select, textarea, [tabindex]):focus-visible { outline: 2px solid var(--tf-accent); outline-offset: var(--tf-focus-offset, 2px); }
.tf-cols { flex: 1 1 auto; display: grid; grid-template-columns: repeat(5, minmax(210px, 1fr)); gap: 12px; min-height: 200px; overflow: auto; }
.tf-lane {
  --lane-tone: var(--dsw-alias-label-tertiary, #7e8793);
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--tf-surface); border: 1px solid var(--tf-divider); border-radius: 12px;
}
.tf-lane[data-lane=pending] { --lane-tone: var(--tf-accent); }
.tf-lane[data-lane=running] { --lane-tone: var(--tf-warn); }
.tf-lane[data-lane=done] { --lane-tone: var(--tf-success); }
.tf-lane[data-lane=failed] { --lane-tone: var(--tf-danger); }
.tf-lane h3 { display: flex; align-items: center; gap: 8px; min-height: 42px; margin: 0; padding: 0 12px; font-size: 13px; font-weight: 650; }
.tf-dot { flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--lane-tone); }
.tf-count { margin-inline-start: auto; min-width: 22px; border-radius: 16px; background: var(--tf-hover); color: var(--tf-muted); font-size: 11px; text-align: center; font-variant-numeric: tabular-nums; }
.tf-cards { display: flex; flex-direction: column; gap: 8px; min-height: 0; padding: 2px 10px 10px; overflow-y: auto; }
.tf-card {
  --tf-focus-offset: -2px;
  display: grid; flex: none; gap: 6px; width: 100%; min-width: 0; box-sizing: border-box;
  border: 1px solid var(--tf-border); border-radius: 10px; padding: 10px;
  background: var(--tf-bg); color: inherit; text-align: start; font: inherit; overflow-wrap: anywhere; cursor: pointer;
}
.tf-card[data-active=true] { border-color: color-mix(in srgb, var(--lane-tone) 65%, var(--tf-border)); }
.tf-card:hover { border-color: var(--lane-tone); }
.tf-card-title { font-weight: 650; }
.tf-card-desc, .tf-card-meta { color: var(--tf-muted); font-size: 12px; }
.tf-card-desc { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.tf-card-meta { display: flex; align-items: baseline; gap: 4px 8px; flex-wrap: wrap; }
.tf-empty { margin: 0; padding: 12px 8px; border: 1px dashed var(--tf-border); border-radius: 8px; color: var(--tf-muted); text-align: center; font-size: 12px; }
.tf-tag { display: inline-block; border-radius: 10px; padding: 1px 7px; font-size: 11px; background: var(--tf-hover); }
.tf-tag[data-tone=wait], .tf-note { background: color-mix(in srgb, var(--tf-warn) 12%, var(--tf-bg)); }
.tf-tag[data-tone=bad] { background: color-mix(in srgb, var(--tf-danger) 12%, var(--tf-bg)); }
.tf-tag[data-tone=run] { background: color-mix(in srgb, var(--tf-accent) 12%, var(--tf-bg)); }
.tf-modal { position: fixed; inset: 0; background: rgba(0, 0, 0, .35); display: flex; justify-content: flex-end; z-index: 50; }
.tf-sheet { width: min(560px, 100%); height: 100%; overflow: auto; background: var(--tf-bg); color: var(--tf-text); padding: 18px 20px; box-sizing: border-box; }
.tf-field { display: block; margin: 8px 0; }
.tf-field > span { display: block; margin-bottom: 3px; font-weight: 500; }
.tf-field small { display: block; color: var(--tf-muted); margin-top: 2px; }
.tf-two { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.tf-sec { border-top: 1px solid var(--tf-divider); margin-top: 12px; padding-top: 6px; }
.tf-sec > b { display: block; margin: 4px 0; }
.tf-note { border-radius: 6px; padding: 6px 8px; margin: 6px 0; }
.tf-err { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.tf-hist { border: 1px solid var(--tf-border); border-radius: 8px; padding: 6px 8px; margin: 6px 0; }
.tf-sheet { overflow-wrap: anywhere; }
.tf-pre { white-space: pre-wrap; font: inherit; margin: 4px 0; max-height: 160px; overflow: auto; }
.tf-modal + .tf-modal { z-index: 60; }
.tf-stage > summary, .tf-dispatch > summary { cursor: pointer; }
.tf-stage > summary { font-weight: 650; }
.tf-stage > summary .tf-tag { margin-inline-start: 8px; font-weight: 400; }
.tf-stage h3 { margin: 8px 0 4px; font-size: 13px; }
.tf-stage ul { margin: 4px 0; padding-inline-start: 20px; }
.tf-dispatch { margin-top: 4px; }
.tf-hist[data-focused=true] { border-color: var(--tf-warn); }
.tf-inbox { display: flex; flex-direction: column; gap: 12px; }
.tf-inbox-empty { padding: 18px 14px; color: var(--tf-muted); font-size: 12px; text-align: center; }
.tf-source { padding: 10px 0; border-top: 1px solid var(--tf-divider); display: grid; gap: 4px; font-size: 12px; }
.tf-source .tf-top { margin-bottom: 0; }
.tf-inbox-row { padding: 8px 4px; color: var(--tf-muted); font-size: 12px; }
.tf-inbox-row + .tf-inbox-row { border-top: 1px solid var(--tf-divider); }
.tf-q { display: flex; flex-direction: column; padding: 0 0 10px; border: 0; border-radius: var(--dsw-radius-xl, 14px); background: var(--dsw-specific-input-major, var(--tf-bg)); box-shadow: var(--dsw-elevation-panel, 0 1px 2px rgba(16, 24, 40, .06), 0 8px 24px rgba(16, 24, 40, .08)); color: var(--dsw-alias-label-primary, var(--tf-text)); overflow: hidden; }
.tf-q[data-focused=true] { outline: 1px solid var(--tf-warn); outline-offset: -1px; }
.tf-q-head { padding: 16px 16px 0 20px; }
.tf-q-eyebrow { margin-bottom: 4px; color: var(--dsw-alias-label-tertiary, var(--tf-muted)); font-size: 12px; line-height: 16px; }
.tf-q-title { margin: 0; font-size: 16px; line-height: 22px; font-weight: 500; overflow-wrap: anywhere; }
.tf-q-title[data-clamped=true] { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; }
.tf-q-toggle { margin-top: 2px; padding: 0; border: 0; background: none; color: var(--tf-accent); font: inherit; font-size: 12px; cursor: pointer; }
.tf-q-context { margin-top: 6px; }
.tf-q-task { padding: 0; border: 0; background: none; color: var(--dsw-alias-label-secondary, var(--tf-muted)); font: inherit; font-size: 13px; line-height: 20px; text-align: start; cursor: pointer; overflow-wrap: anywhere; }
.tf-q-task:hover { color: var(--tf-accent); }
.tf-q-body { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; padding: 0 12px; }
.tf-q-options { display: flex; flex-direction: column; gap: 1px; }
.tf-q-option { display: flex; align-items: flex-start; gap: 8px; width: 100%; min-height: 40px; padding: 8px 12px 8px 8px; border: 1px solid transparent; border-radius: var(--dsw-radius-md, 8px); background: transparent; color: inherit; font: inherit; text-align: start; cursor: pointer; transition: background-color 120ms ease, border-color 120ms ease; }
.tf-q-option:hover:not(:disabled) { background: var(--dsw-alias-interactive-bg-hover, var(--tf-hover)); border-color: var(--dsw-alias-border-l2, var(--tf-border)); }
.tf-q-option:disabled { cursor: default; opacity: .6; }
.tf-q-num { display: grid; place-items: center; flex: 0 0 20px; width: 20px; height: 20px; margin-top: 2px; border-radius: var(--dsw-radius-xs, 4px); background: var(--dsw-alias-bg-overlay, var(--tf-hover)); color: var(--dsw-alias-label-secondary, var(--tf-muted)); font-size: 12px; font-weight: 500; line-height: 18px; }
.tf-q-copy { display: flex; flex: 1; flex-direction: column; gap: 2px; min-width: 0; }
.tf-q-line { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 6px; }
.tf-q-optionLabel { font-size: 14px; line-height: 24px; font-weight: 500; overflow-wrap: anywhere; }
.tf-q-badge { padding: 0 4px; border-radius: var(--dsw-radius-xs, 4px); background: var(--dsw-specific-sidebar-nav-item-active-accent, color-mix(in srgb, var(--tf-accent) 14%, var(--tf-bg))); color: var(--dsw-alias-button-info-fill, var(--tf-accent)); font-size: 11px; line-height: 18px; font-weight: 600; }
.tf-q-desc { color: var(--dsw-alias-label-tertiary, var(--tf-muted)); font-size: 13px; line-height: 20px; overflow-wrap: anywhere; }
.tf-q-custom { display: flex; padding: 8px 12px 8px 8px; border: 1px solid transparent; border-radius: var(--dsw-radius-md, 8px); transition: background-color 120ms ease, border-color 120ms ease; }
.tf-q-custom:hover, .tf-q-custom:focus-within { background: var(--dsw-alias-interactive-bg-hover, var(--tf-hover)); border-color: var(--dsw-alias-border-l2, var(--tf-border)); }
.tf-q-custom .tf-input { min-height: 48px; padding: 0; border: 0; background: transparent; font-size: 14px; line-height: 24px; }
.tf-q-custom .tf-input:focus-visible { outline: none; }
.tf-q-foot { display: flex; align-items: center; gap: 12px; padding: 8px 20px 0; }
.tf-btn[data-pending=true] { border-color: var(--tf-warn); }
.tf-btn[data-act=show-archived][aria-pressed=true] { border-color: var(--tf-accent); }
.tf-hist pre { white-space: pre-wrap; margin: 4px 0 0; font: inherit; color: var(--tf-muted); max-height: 160px; overflow: auto; }
.tf-footer { justify-content: space-between; padding-top: 8px; border-top: 1px solid var(--tf-divider); color: var(--tf-muted); font-size: 12px; }
.tf-archive-notice { display: flex; align-items: center; justify-content: space-between; gap: 8px; overflow-wrap: anywhere; }
.tf-archived-list { flex: 1 1 auto; min-height: 200px; overflow: auto; }
.tf-archived-list ul { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.tf-archived-list li { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.tf-btn.tf-archived-item { flex: 1; min-width: 0; white-space: normal; text-align: start; overflow-wrap: anywhere; }
.tf-archived-item time { display: block; }
.tf-health { display: inline-flex; align-items: center; gap: 6px; min-width: 0; overflow-wrap: anywhere; }
.tf-health .tf-dot { background: var(--tf-muted); }
.tf-health[data-db=true] .tf-dot { background: var(--tf-success); }
.tf-health[data-db=false] .tf-dot { background: var(--tf-danger); }
.tf-settings { display: flex; gap: 8px 12px; align-items: center; flex-wrap: wrap; }
.tf-settings .tf-input { min-height: 28px; }
@media (max-width: 600px) {
  .tf { gap: 10px; padding: 10px 12px; }
  .tf-tools { width: 100%; }
  .tf-two { grid-template-columns: 1fr; }
}
`;

    function ensureStyle() {
      let style = document.getElementById('tf-style');
      if (!style) {
        style = document.createElement('style');
        style.id = 'tf-style';
        document.head.appendChild(style);
      }
      if (style.textContent !== CSS) style.textContent = CSS;
    }

    async function api(path, { body, key } = {}) {
      const res = await fetch(API + path, {
        method: body === undefined ? 'GET' : 'POST',
        credentials: 'same-origin',
        headers: { 'content-type': 'application/json', ...(key ? { 'idempotency-key': key } : {}) },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        const error = new Error(describeError(json, res.status));
        error.body = json;
        error.status = res.status;
        throw error;
      }
      return json;
    }

    function describeError(json, status) {
      const map = { 'version-conflict': '卡片已被修改，请刷新后重试', 'permission-confirmation-required': '权限「' + (PERMISSION_LABEL[json.permission] ?? json.permission) + '」高于基线「' + (PERMISSION_LABEL[json.baseline] ?? json.baseline) + '」，需本人确认', 'execution-active': '任务正在运行，请先取消执行', 'item-archived': '任务已归档，请先恢复', 'no-session-to-continue': '尚无可续跑的会话', 'schedule-invalid': '排程无效：' + (json.message ?? json.field ?? ''), 'plain-invalid': '执行设置无效：' + (json.message ?? json.field ?? ''), 'attachments-unavailable': json.reason, 'schema-invalid': '内容不合法：' + (json.message ?? ''), 'interaction-expired': '请求已过期，已重新生成，请在待我处理中重新决定', 'interaction-closed': '该请求已有决定或已作废', 'spec-version-changed': '规格版本已变化，旧请求作废', 'authorization-revoked': '配置已撤权，动作被阻止', 'interaction-open': '还有待处理的问题或审批', 'stop-execution-first': '请先停止进行中的执行', 'flow-exists': '该卡片已有任务流，不能再设定类型', 'flow-conversion-not-allowed': '卡片已有会话或非失败执行，不能转为任务流', 'item-locked-by-execution': '任务正在运行，请先取消执行再修改' };
      return map[json.error] ?? (json.error ? json.error + (json.reason ? '：' + json.reason : '') : 'HTTP ' + status);
    }

    const newKey = () => 'ui-' + (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random());
    const fmt = (iso, zone) => iso ? new Date(iso).toLocaleString('zh-CN', { timeZone: zone, hour12: false }) : '—';
    const waitedLabel = (iso) => {
      const minutes = Math.floor((Date.now() - Date.parse(iso)) / 60000);
      if (!Number.isFinite(minutes) || minutes < 0) return '';
      if (minutes < 60) return '已等 ' + minutes + ' 分钟';
      const rest = minutes % 60;
      return '已等 ' + Math.floor(minutes / 60) + ' 小时' + (rest ? ' ' + rest + ' 分' : '');
    };

    const optionLabel = (label) => {
      const mark = /\s*(?:\((?:recommended|推荐)\)|（(?:recommended|推荐)）)\s*$/i.exec(label ?? '');
      return mark ? { text: label.slice(0, mark.index), recommended: true } : { text: label, recommended: false };
    };

    function zonedToIso(local, timeZone) {
      const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(local ?? '');
      if (!m) return null;
      const naive = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
      let guess = naive;
      const f = new Intl.DateTimeFormat('en-US', { timeZone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' });
      for (let i = 0; i < 3; i += 1) {
        const p = Object.fromEntries(f.formatToParts(guess).filter((x) => x.type !== 'literal').map((x) => [x.type, +x.value]));
        guess = naive - (Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - guess);
      }
      return new Date(guess).toISOString();
    }

    function isoToZoned(iso, timeZone) {
      const date = new Date(iso ?? '');
      if (Number.isNaN(date.getTime())) return '';
      try {
        const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
          .formatToParts(date).filter((x) => x.type !== 'literal').map((x) => [x.type, x.value]));
        return p.year + '-' + p.month + '-' + p.day + 'T' + p.hour + ':' + p.minute;
      } catch { return ''; }
    }

    function listOf(value) {
      if (Array.isArray(value)) return value;
      return value?.items ?? value?.presets ?? [];
    }

    function modelOptions(catalog) {
      const groups = catalog?.groups ?? [];
      if (groups.length === 0 && catalog?.default?.model) {
        const d = catalog.default;
        return [{ value: d.provider + '/' + d.model, label: d.provider + ' / ' + d.model + '（宿主默认）', efforts: [] }];
      }
      return groups.flatMap((g) => (g.models ?? []).map((m) => ({ value: g.id + '/' + m.id, label: (g.name ?? g.id) + ' / ' + (m.name ?? m.id), efforts: (m.reasoning?.efforts ?? []).map((e) => typeof e === 'string' ? e : e.id ?? e.name).filter(Boolean) })));
    }

    function Icon() {
      return h('svg', { viewBox: '0 0 24 24', width: 16, height: 16, fill: 'none', stroke: 'currentColor', strokeWidth: 2 },
        h('rect', { x: 3, y: 4, width: 5, height: 16, rx: 1 }), h('rect', { x: 10, y: 4, width: 5, height: 10, rx: 1 }), h('rect', { x: 17, y: 4, width: 4, height: 6, rx: 1 }));
    }

    const Field = ({ label, hint, children }) => h('label', { className: 'tf-field' }, h('span', null, label), children, hint ? h('small', null, hint) : null);
    const Select = ({ value, onChange, options, name }) => h('select', { className: 'tf-input', name, value: value ?? '', onChange: (e) => onChange(e.target.value) },
      options.map(([v, l]) => h('option', { key: v, value: v }, l)));

    function scheduleLabel(plain, zone) {
      const s = plain?.schedule;
      if (!s || s.kind === 'manual') return '手动';
      if (s.kind === 'once') return '单次 ' + fmt(s.runAt, s.timezone);
      return 'cron ' + s.cron + (s.maxRuns ? ' · ' + s.firedCount + '/' + s.maxRuns + ' 次' : '');
    }

    const SOURCE_LABEL = { manual: '本地任务', pm: 'PM', lark: '飞书' };

    function Card({ item, plain, onOpen, zone }) {
      const active = item.runState === 'running' || item.runState === 'stopping';
      const waiting = item.runState === 'running' && plain?.waiting === 'approval';
      const state = waiting ? '等待审批' : STATE_LABEL[item.runState] ?? item.runState;
      const tone = waiting ? 'wait' : active ? 'run' : ['failed', 'cancelled', 'blocked'].includes(item.runState) ? 'bad' : item.runState === 'awaiting_approval' ? 'wait' : undefined;
      const source = plain ? scheduleLabel(plain, zone) : SOURCE_LABEL[item.source?.kind] ?? item.source?.kind;
      return h('button', { className: 'tf-card', type: 'button', 'data-item': item.id, 'data-active': active, onClick: () => onOpen(item.id) },
        h('strong', { className: 'tf-card-title' }, item.title),
        item.description ? h('span', { className: 'tf-card-desc' }, item.description) : null,
        h('span', { className: 'tf-card-meta' },
          item.runState !== 'done' ? h('span', { className: 'tf-tag', 'data-tone': tone }, state) : null,
          source ? h('span', null, source) : null,
          item.meta?.taskNumber ? h('span', null, item.meta.taskNumber) : null),
        plain?.schedule?.nextRunAt ? h('span', { className: 'tf-card-meta' }, '下次 ' + fmt(plain.schedule.nextRunAt, zone)) : null);
    }

    function Compose({ config, onClose, onCreated }) {
      const settings = config?.settings ?? {};
      const caps = config?.capabilities ?? {};
      const zone = settings.timezone ?? 'Asia/Shanghai';
      const [form, setForm] = useState({ title: '', description: '', prompt: '', workspacePath: '', agentPreset: '', permission: '', model: '', reasoningEffort: '', reuseSession: 'true', scheduleKind: 'manual', runAt: '', cron: '0 9 * * 1-5', maxRuns: '', timezone: zone, turnTimeoutMin: '30', confirmPermission: false, flowType: '', taskNumber: '', plannedStart: '' });
      const [attachments, setAttachments] = useState([]);
      const [error, setError] = useState('');
      const [busy, setBusy] = useState(false);
      const set = (name) => (value) => setForm((f) => ({ ...f, [name]: value }));
      const models = useMemo(() => modelOptions(caps.models?.value), [caps.models]);
      const presets = listOf(caps.presets?.value).filter((p) => !p.broken);
      const efforts = models.find((m) => m.value === form.model)?.efforts ?? [];
      const above = form.permission && RANK.indexOf(form.permission) > RANK.indexOf(settings.permissionBaseline ?? 'workspace-write');
      const attachCap = caps.attachments ?? { available: false, reason: '未知' };

      async function upload(files) {
        setError('');
        for (const file of files) {
          try {
            const res = await fetch(API + '/attachments?name=' + encodeURIComponent(file.name), { method: 'POST', credentials: 'same-origin', headers: { 'content-type': file.type || 'application/octet-stream' }, body: file });
            const json = await res.json();
            if (!res.ok) throw new Error(describeError(json, res.status));
            setAttachments((list) => [...list, json.attachment].slice(0, 8));
          } catch (e) { setError(String(e.message ?? e)); }
        }
      }

      async function submit(event) {
        event.preventDefault();
        setError('');
        if (!form.title.trim()) return setError('标题必填');
        if (!form.workspacePath.trim().startsWith('/')) return setError('工作区需填写绝对路径');
        let schedule = { kind: 'manual' };
        if (form.scheduleKind === 'once') {
          const runAt = zonedToIso(form.runAt, form.timezone);
          if (!runAt) return setError('请选择运行时间');
          schedule = { kind: 'once', runAt, timezone: form.timezone };
        } else if (form.scheduleKind === 'cron') {
          schedule = { kind: 'cron', cron: form.cron, timezone: form.timezone, ...(form.maxRuns ? { maxRuns: Number(form.maxRuns) } : {}) };
        }
        if (above && !form.confirmPermission) return setError('所选权限高于基线，请勾选确认');
        setBusy(true);
        if (form.flowType) {
          const plannedStartAt = form.plannedStart ? zonedToIso(form.plannedStart, form.timezone) : null;
          const meta = { ...(form.taskNumber.trim() ? { taskNumber: form.taskNumber.trim() } : {}), ...(plannedStartAt ? { plannedStartAt } : {}) };
          try {
            const created = await api('/action', { body: {
              action: 'create',
              item: { title: form.title.trim(), description: form.description, prompt: form.prompt || undefined, source: { kind: 'manual' }, meta },
              flow: { type: form.flowType },
              plain: { workspacePath: form.workspacePath.trim(), agentPreset: form.agentPreset || null, permission: form.permission || null, model: form.model || null, reasoningEffort: form.reasoningEffort || null, confirmPermission: Boolean(above && form.confirmPermission) },
            } });
            onCreated(created.item.id);
          } catch (e) { setError(e.message); } finally { setBusy(false); }
          return;
        }
        try {
          const created = await api('/action', { body: {
            action: 'create',
            item: { type: 'task', title: form.title.trim(), description: form.description, prompt: form.prompt || undefined, source: { kind: 'manual' }, meta: {} },
            plain: {
              workspacePath: form.workspacePath.trim(), agentPreset: form.agentPreset || null, permission: form.permission || null, model: form.model || null,
              reasoningEffort: form.reasoningEffort || null, reuseSession: form.reuseSession === 'true', attachments, schedule,
              turnTimeoutSec: Math.round(Number(form.turnTimeoutMin || 30) * 60), confirmPermission: Boolean(above && form.confirmPermission),
            },
          } });
          onCreated(created.item.id);
        } catch (e) { setError(e.message); } finally { setBusy(false); }
      }

      return h('div', { className: 'tf-modal', onClick: (e) => { if (e.target === e.currentTarget) onClose(); } },
        h('form', { className: 'tf-sheet', onSubmit: submit, 'data-form': 'compose', noValidate: true },
          h('div', { className: 'tf-top' }, h('h2', null, form.flowType ? '新建流程任务' : '新建普通任务'), h('span', { className: 'tf-sp' }), h('button', { type: 'button', className: 'tf-btn', onClick: onClose }, '取消')),
          h('div', { className: 'tf-sec' }, h('b', null, '任务流'),
            h('div', { className: 'tf-two' },
              h(Field, { label: '类型', hint: '需求/缺陷/排查/通用按类型策略分阶段执行' }, h(Select, { name: 'flowType', value: form.flowType, onChange: set('flowType'), options: FLOW_TYPES })),
              form.flowType ? h(Field, { label: '业务编号' }, h('input', { className: 'tf-input', name: 'taskNumber', value: form.taskNumber, onChange: (e) => set('taskNumber')(e.target.value) })) : null),
            form.flowType ? h(Field, { label: '计划开始', hint: '需求/通用到点开始；留空则手动启动；缺陷与排查立即开始' }, h('input', { className: 'tf-input', type: 'datetime-local', name: 'plannedStart', value: form.plannedStart, onChange: (e) => set('plannedStart')(e.target.value) })) : null),
          h('div', { className: 'tf-sec' }, h('b', null, '任务内容'),
            h(Field, { label: '标题 *' }, h('input', { className: 'tf-input', name: 'title', value: form.title, onChange: (e) => set('title')(e.target.value), placeholder: '这个任务要做什么？' })),
            h(Field, { label: '描述' }, h('textarea', { className: 'tf-input', name: 'description', rows: 2, value: form.description, onChange: (e) => set('description')(e.target.value) })),
            h(Field, { label: '执行 Prompt', hint: '留空时使用标题' }, h('textarea', { className: 'tf-input', name: 'prompt', rows: 3, value: form.prompt, onChange: (e) => set('prompt')(e.target.value) }))),
          h('div', { className: 'tf-sec' }, h('b', null, '附件'),
            attachCap.available
              ? h('div', null, h('input', { type: 'file', multiple: true, name: 'attachments', onChange: (e) => upload([...e.target.files]) }),
                h('div', null, attachments.map((a, i) => h('span', { key: a.attachmentId, className: 'tf-tag' }, a.name, ' ', h('a', { href: '#', onClick: (e) => { e.preventDefault(); setAttachments((l) => l.filter((_, j) => j !== i)); } }, '×')))),
                h('small', { className: 'tf-muted' }, '最多 8 个；图片随 Prompt 发送，文件以只读路径交给会话。'))
              : h('div', { className: 'tf-note', 'data-attachments': 'unavailable' }, '附件不可用：', attachCap.reason)),
          h('div', { className: 'tf-sec' }, h('b', null, '执行设置'),
            h(Field, { label: '工作区 *', hint: '本机绝对路径；宿主注册为 DSH 工作区' }, h('input', { className: 'tf-input', name: 'workspacePath', value: form.workspacePath, onChange: (e) => set('workspacePath')(e.target.value), placeholder: '/Users/me/project' })),
            h('div', { className: 'tf-two' },
              h(Field, { label: 'Agent 预设', hint: caps.presets?.available === false ? '预设列表不可用：' + caps.presets.reason : null }, h(Select, { name: 'agentPreset', value: form.agentPreset, onChange: set('agentPreset'), options: [['', '跟随工作区'], ...presets.map((p) => [p.id, p.name ?? p.id])] })),
              h(Field, { label: '权限' }, h(Select, { name: 'permission', value: form.permission, onChange: set('permission'), options: [['', '会话默认'], ...RANK.map((p) => [p, PERMISSION_LABEL[p]])] }))),
            above ? h('label', { className: 'tf-note', style: { display: 'block' } }, h('input', { type: 'checkbox', name: 'confirmPermission', checked: form.confirmPermission, onChange: (e) => set('confirmPermission')(e.target.checked) }),
              ' 我确认授予「' + PERMISSION_LABEL[form.permission] + '」（高于基线「' + PERMISSION_LABEL[settings.permissionBaseline ?? 'workspace-write'] + '」）。执行会话可读本人凭据，见 PLAN §4.5。') : null,
            h('div', { className: 'tf-two' },
              h(Field, { label: '模型', hint: caps.models?.available === false ? '模型目录不可用：' + caps.models.reason : null }, h(Select, { name: 'model', value: form.model, onChange: (v) => setForm((f) => ({ ...f, model: v, reasoningEffort: '' })), options: [['', '跟随预设'], ...models.map((m) => [m.value, m.label])] })),
              h(Field, { label: '思考档位' }, h(Select, { name: 'reasoningEffort', value: form.reasoningEffort, onChange: set('reasoningEffort'), options: [['', '模型默认'], ...efforts.map((e) => [e, e])] }))),
            h('div', { className: 'tf-two' },
              h(Field, { label: '会话' }, h(Select, { name: 'reuseSession', value: form.reuseSession, onChange: set('reuseSession'), options: [['true', '在同一对话继续'], ['false', '每次开启新对话']] })),
              h(Field, { label: '单回合超时（分钟）' }, h('input', { className: 'tf-input', type: 'number', min: 1, name: 'turnTimeoutMin', value: form.turnTimeoutMin, onChange: (e) => set('turnTimeoutMin')(e.target.value) })))),
          h('div', { className: 'tf-sec' }, h('b', null, '定时运行'),
            h('div', { className: 'tf-two' },
              h(Field, { label: '运行计划' }, h(Select, { name: 'scheduleKind', value: form.scheduleKind, onChange: set('scheduleKind'), options: [['manual', '不启用（手动）'], ['once', '单次'], ['cron', 'cron']] })),
              form.scheduleKind !== 'manual' ? h(Field, { label: '时区' }, h('input', { className: 'tf-input', name: 'timezone', value: form.timezone, onChange: (e) => set('timezone')(e.target.value) })) : h('span')),
            form.scheduleKind === 'once' ? h(Field, { label: '运行时间 *', hint: '按 ' + form.timezone + ' 解释' }, h('input', { className: 'tf-input', type: 'datetime-local', name: 'runAt', value: form.runAt, onChange: (e) => set('runAt')(e.target.value) })) : null,
            form.scheduleKind === 'cron' ? h('div', { className: 'tf-two' },
              h(Field, { label: 'cron 表达式 *', hint: '五段：分 时 日 月 周；错过的时刻会跳过' }, h('input', { className: 'tf-input', name: 'cron', value: form.cron, onChange: (e) => set('cron')(e.target.value) })),
              h(Field, { label: '次数上限', hint: '留空不限' }, h('input', { className: 'tf-input', type: 'number', min: 1, name: 'maxRuns', value: form.maxRuns, onChange: (e) => set('maxRuns')(e.target.value) }))) : null),
          error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
          h('div', { className: 'tf-top', style: { marginTop: 12 } }, h('span', { className: 'tf-sp' }), h('button', { className: 'tf-btn tf-primary', type: 'submit', disabled: busy }, busy ? '创建中…' : '创建任务'))));
    }

    function cleanupCount(repos, field) {
      if (!repos.length || repos.some((repo) => repo[field] == null)) return '未知';
      return repos.reduce((total, repo) => total + repo[field], 0);
    }

    function ArchiveConfirm({ item, blocked, onCancel, onArchived, onRefresh }) {
      const [preview, setPreview] = useState(null);
      const [previewError, setPreviewError] = useState('');
      const [removeWorkspace, setRemoveWorkspace] = useState(false);
      const [archiveSessions, setArchiveSessions] = useState(false);
      const [busy, setBusy] = useState(false);
      const [error, setError] = useState('');
      const { id, version } = item;
      useEffect(() => {
        let current = true;
        api('/items/' + id + '/cleanup').then((result) => {
          if (current) setPreview(result);
        }, (e) => { if (current) setPreviewError(e.message); });
        return () => { current = false; };
      }, [id]);
      const loading = !preview && !previewError;
      const workspace = preview?.workspace?.state !== 'removed' ? preview?.workspace : null;
      const sessions = preview?.sessions.length ?? 0;
      const archive = async () => {
        if (busy || blocked || loading) return;
        const cleanup = {};
        if (workspace && removeWorkspace) cleanup.workspace = true;
        if (sessions && archiveSessions) cleanup.session = true;
        setBusy(true);
        setError('');
        try {
          const result = await api('/action', { body: {
            action: 'archive', itemId: id, expectedVersion: version,
            ...(Object.keys(cleanup).length ? { cleanup } : {}),
          } });
          onArchived(id, result.cleanup);
        } catch (e) {
          setError(e.message);
          if (e.status === 409) onRefresh();
        } finally { setBusy(false); }
      };
      return h('div', { className: 'tf-hist', role: 'group', 'aria-label': '确认删除任务', 'data-archive-confirm': true },
        h('div', null, '任务会从看板和待我处理移除，可随时恢复'),
        loading ? h('div', { className: 'tf-muted', role: 'status' }, '正在读取…') : null,
        previewError ? h('div', { className: 'tf-err', role: 'alert' }, '无法读取清理信息：' + previewError) : null,
        preview?.workspace?.state === 'removed' ? h('div', { className: 'tf-muted' }, '工作区已清理') : null,
        workspace ? h('label', { className: 'tf-field' },
          h('span', null, h('input', { type: 'checkbox', name: 'cleanup-workspace', checked: removeWorkspace, disabled: busy, onChange: (e) => setRemoveWorkspace(e.target.checked) }), ' 同时删除本地工作区'),
          h('small', null, workspace.path),
          h('small', null, '未提交改动 ' + cleanupCount(workspace.repos, 'dirty') + ' 处 · 本地未推送提交 ' + cleanupCount(workspace.repos, 'unpushed') + ' 个')) : null,
        sessions ? h('label', { className: 'tf-field' },
          h('input', { type: 'checkbox', name: 'cleanup-session', checked: archiveSessions, disabled: busy, onChange: (e) => setArchiveSessions(e.target.checked) }),
          ' 同时在桌面归档 ' + sessions + ' 个托管会话（可恢复）') : null,
        error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
        h('div', { className: 'tf-top' },
          h('button', { className: 'tf-btn', type: 'button', disabled: busy, onClick: onCancel }, '取消'),
          h('button', { className: 'tf-btn tf-danger', type: 'button', 'data-act': 'confirm-archive', disabled: busy || blocked || loading, onClick: archive },
            busy ? '正在删除…' : '确认删除')));
    }

    function RestoreButton({ item, onRestored, onRefresh }) {
      const [busy, setBusy] = useState(false);
      const [error, setError] = useState('');
      const restore = async () => {
        setBusy(true);
        setError('');
        try {
          await api('/action', { body: { action: 'restore', itemId: item.id, expectedVersion: item.version } });
          onRestored();
        } catch (e) {
          setError(e.message);
          if (e.status === 409) onRefresh();
        } finally { setBusy(false); }
      };
      return h('div', null,
        h('button', { className: 'tf-btn', type: 'button', 'data-act': 'restore', disabled: busy, onClick: restore }, busy ? '正在恢复…' : '恢复'),
        error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null);
    }

    const EDIT_FLOW_TYPES = [['', '不设为任务流'], ...FLOW_TYPES.slice(1)];
    const shortId = (value) => typeof value === 'string' && value.length > 12 ? value.slice(0, 8) + '…' : value;
    const shortLink = (value) => typeof value === 'string' && value.length > 64 ? value.slice(0, 61) + '…' : value;

    function EditConfig({ item, plain, history, flow, config, onClose, onSaved, onStale }) {
      const settings = config?.settings ?? {};
      const caps = config?.capabilities ?? {};
      const zone = settings.timezone ?? 'Asia/Shanghai';
      const schedule = plain?.schedule ?? null;
      const eligible = !flow && history.executions.every((e) => e.status === 'failed' && !e.sessionId);
      const initialTimeoutMin = String(Math.round((plain?.turnTimeoutSec ?? 1800) / 60));
      const [form, setForm] = useState({
        title: item.title ?? '', description: item.description ?? '', prompt: item.prompt ?? '',
        workspacePath: plain?.workspacePath ?? '', agentPreset: plain?.agentPreset ?? '', permission: plain?.permission ?? '',
        model: plain?.model ?? '', reasoningEffort: plain?.reasoningEffort ?? '', reuseSession: plain?.reuseSession === false ? 'false' : 'true',
        turnTimeoutMin: initialTimeoutMin,
        scheduleKind: schedule?.kind === 'once' || schedule?.kind === 'cron' ? schedule.kind : 'manual',
        runAt: schedule?.kind === 'once' ? isoToZoned(schedule.runAt, schedule.timezone ?? zone) : '',
        cron: schedule?.cron ?? '0 9 * * 1-5', maxRuns: schedule?.maxRuns ? String(schedule.maxRuns) : '', timezone: schedule?.timezone ?? zone,
        confirmPermission: !!plain?.permission && plain.permissionConfirmed === plain.permission,
        flowType: '', taskNumber: item.meta?.taskNumber ?? '', plannedStart: item.meta?.plannedStartAt ? isoToZoned(item.meta.plannedStartAt, zone) : '',
      });
      const [attachments, setAttachments] = useState(() => plain?.attachments ?? []);
      const [error, setError] = useState('');
      const [busy, setBusy] = useState(false);
      const versionRef = useRef(item.version);
      useEffect(() => { if (item.version > versionRef.current) versionRef.current = item.version; }, [item.version]);
      const set = (name) => (value) => setForm((f) => ({ ...f, [name]: value }));
      const models = useMemo(() => modelOptions(caps.models?.value), [caps.models]);
      const presets = listOf(caps.presets?.value).filter((p) => !p.broken);
      const efforts = models.find((m) => m.value === form.model)?.efforts ?? [];
      const above = form.permission && RANK.indexOf(form.permission) > RANK.indexOf(settings.permissionBaseline ?? 'workspace-write');
      const attachCap = caps.attachments ?? { available: false, reason: '未知' };
      const flowLabel = flow ? (FLOW_TYPES.find(([value]) => value === flow.type)?.[1] ?? INTAKE_LABEL[flow.type] ?? flow.type) : '';

      async function upload(files) {
        setError('');
        for (const file of files) {
          try {
            const res = await fetch(API + '/attachments?name=' + encodeURIComponent(file.name), { method: 'POST', credentials: 'same-origin', headers: { 'content-type': file.type || 'application/octet-stream' }, body: file });
            const json = await res.json();
            if (!res.ok) throw new Error(describeError(json, res.status));
            setAttachments((list) => [...list, json.attachment].slice(0, 8));
          } catch (e) { setError(String(e.message ?? e)); }
        }
      }

      async function submit(event) {
        event.preventDefault();
        setError('');
        if (!form.title.trim()) return setError('标题必填');
        if (!form.workspacePath.trim().startsWith('/')) return setError('工作区需填写绝对路径');
        let nextSchedule = { kind: 'manual' };
        if (!flow) {
          if (form.scheduleKind === 'once') {
            const runAt = zonedToIso(form.runAt, form.timezone);
            if (!runAt) return setError('请选择运行时间');
            nextSchedule = { kind: 'once', runAt, timezone: form.timezone };
          } else if (form.scheduleKind === 'cron') {
            nextSchedule = { kind: 'cron', cron: form.cron, timezone: form.timezone, ...(form.maxRuns ? { maxRuns: Number(form.maxRuns) } : {}) };
          }
        }
        if (above && !form.confirmPermission) return setError('所选权限高于基线，请勾选确认');
        const minutes = Number(form.turnTimeoutMin);
        if (!Number.isFinite(minutes) || minutes <= 0) return setError('单回合超时需为正数分钟');
        const patch = {};
        if (form.title.trim() !== (item.title ?? '')) patch.title = form.title.trim();
        if (form.description !== (item.description ?? '')) patch.description = form.description;
        if (form.prompt !== (item.prompt ?? '')) patch.prompt = form.prompt;
        if (eligible) {
          const meta = { ...(item.meta ?? {}) };
          const taskNumber = form.taskNumber.trim();
          if (taskNumber) meta.taskNumber = taskNumber; else delete meta.taskNumber;
          const plannedStartAt = form.plannedStart ? zonedToIso(form.plannedStart, form.timezone) : null;
          if (plannedStartAt) meta.plannedStartAt = plannedStartAt; else delete meta.plannedStartAt;
          if (JSON.stringify(meta) !== JSON.stringify(item.meta ?? {})) patch.meta = meta;
        }
        const turnTimeoutSec = form.turnTimeoutMin === initialTimeoutMin && Number.isInteger(plain?.turnTimeoutSec) ? plain.turnTimeoutSec : Math.round(minutes * 60);
        setBusy(true);
        try {
          let version = versionRef.current;
          if (Object.keys(patch).length > 0) {
            const edited = await api('/action', { body: { action: 'edit', itemId: item.id, expectedVersion: version, patch } });
            version = versionRef.current = edited.item.version;
          }
          const configured = await api('/action', { body: { action: 'editPlain', itemId: item.id, expectedVersion: version, plain: {
            workspacePath: form.workspacePath.trim(), agentPreset: form.agentPreset || null, permission: form.permission || null, model: form.model || null,
            reasoningEffort: form.reasoningEffort || null, reuseSession: form.reuseSession === 'true', attachments, turnTimeoutSec,
            confirmPermission: Boolean(above && form.confirmPermission), ...(flow ? {} : { schedule: nextSchedule }),
          } } });
          version = versionRef.current = configured.item.version;
          if (eligible && form.flowType) {
            const converted = await api('/action', { body: { action: 'configureFlow', itemId: item.id, expectedVersion: version, flow: { type: form.flowType } } });
            versionRef.current = converted.item.version;
          }
          onSaved();
        } catch (e) {
          setError(e.message);
          if (e.status === 409) onStale();
        } finally { setBusy(false); }
      }

      return h('div', { className: 'tf-modal', onClick: (e) => { if (e.target === e.currentTarget && !busy) onClose(); } },
        h('form', { className: 'tf-sheet', onSubmit: submit, 'data-form': 'edit-config', noValidate: true },
          h('div', { className: 'tf-top' }, h('h2', null, '编辑配置'), h('span', { className: 'tf-sp' }), h('button', { type: 'button', className: 'tf-btn', disabled: busy, onClick: onClose }, '取消')),
          h('div', { className: 'tf-sec' }, h('b', null, '任务流'),
            flow ? h('div', { className: 'tf-muted', 'data-flow-type': flow.type }, '类型 ', flowLabel, '（已有任务流，不能更改）')
              : eligible ? h('div', null,
                h('div', { className: 'tf-two' },
                  h(Field, { label: '类型', hint: '需求/通用按计划开始时间启动；缺陷与排查保存后立即进入第一阶段' }, h(Select, { name: 'flowType', value: form.flowType, onChange: set('flowType'), options: EDIT_FLOW_TYPES })),
                  form.flowType ? h(Field, { label: '业务编号' }, h('input', { className: 'tf-input', name: 'taskNumber', value: form.taskNumber, onChange: (e) => set('taskNumber')(e.target.value) })) : h('span')),
                form.flowType ? h(Field, { label: '计划开始', hint: '需求/通用到点开始；留空则手动启动；缺陷与排查立即开始' }, h('input', { className: 'tf-input', type: 'datetime-local', name: 'plannedStart', value: form.plannedStart, onChange: (e) => set('plannedStart')(e.target.value) })) : null)
                : h('div', { className: 'tf-muted', 'data-flow-ineligible': true }, '卡片已有会话或非失败执行，不能转为任务流')),
          h('div', { className: 'tf-sec' }, h('b', null, '任务内容'),
            h(Field, { label: '标题 *' }, h('input', { className: 'tf-input', name: 'title', value: form.title, onChange: (e) => set('title')(e.target.value), placeholder: '这个任务要做什么？' })),
            h(Field, { label: '描述' }, h('textarea', { className: 'tf-input', name: 'description', rows: 2, value: form.description, onChange: (e) => set('description')(e.target.value) })),
            h(Field, { label: '执行 Prompt', hint: '留空时使用标题' }, h('textarea', { className: 'tf-input', name: 'prompt', rows: 3, value: form.prompt, onChange: (e) => set('prompt')(e.target.value) }))),
          h('div', { className: 'tf-sec' }, h('b', null, '附件'),
            attachCap.available
              ? h('div', null, h('input', { type: 'file', multiple: true, name: 'attachments', onChange: (e) => upload([...e.target.files]) }),
                h('div', null, attachments.map((a, i) => h('span', { key: a.attachmentId, className: 'tf-tag' }, a.name, ' ', h('a', { href: '#', onClick: (e) => { e.preventDefault(); setAttachments((l) => l.filter((_, j) => j !== i)); } }, '×')))),
                h('small', { className: 'tf-muted' }, '最多 8 个；图片随 Prompt 发送，文件以只读路径交给会话。'))
              : h('div', { className: 'tf-note', 'data-attachments': 'unavailable' }, '附件不可用：', attachCap.reason)),
          h('div', { className: 'tf-sec' }, h('b', null, '执行设置'),
            h(Field, { label: '工作区 *', hint: '本机绝对路径；宿主注册为 DSH 工作区' }, h('input', { className: 'tf-input', name: 'workspacePath', value: form.workspacePath, onChange: (e) => set('workspacePath')(e.target.value), placeholder: '/Users/me/project' })),
            h('div', { className: 'tf-two' },
              h(Field, { label: 'Agent 预设', hint: caps.presets?.available === false ? '预设列表不可用：' + caps.presets.reason : null }, h(Select, { name: 'agentPreset', value: form.agentPreset, onChange: set('agentPreset'), options: [['', '跟随工作区'], ...presets.map((p) => [p.id, p.name ?? p.id])] })),
              h(Field, { label: '权限' }, h(Select, { name: 'permission', value: form.permission, onChange: set('permission'), options: [['', '会话默认'], ...RANK.map((p) => [p, PERMISSION_LABEL[p]])] }))),
            above ? h('label', { className: 'tf-note', style: { display: 'block' } }, h('input', { type: 'checkbox', name: 'confirmPermission', checked: form.confirmPermission, onChange: (e) => set('confirmPermission')(e.target.checked) }),
              ' 我确认授予「' + PERMISSION_LABEL[form.permission] + '」（高于基线「' + PERMISSION_LABEL[settings.permissionBaseline ?? 'workspace-write'] + '」）。执行会话可读本人凭据，见 PLAN §4.5。') : null,
            h('div', { className: 'tf-two' },
              h(Field, { label: '模型', hint: caps.models?.available === false ? '模型目录不可用：' + caps.models.reason : null }, h(Select, { name: 'model', value: form.model, onChange: (v) => setForm((f) => ({ ...f, model: v, reasoningEffort: '' })), options: [['', '跟随预设'], ...models.map((m) => [m.value, m.label])] })),
              h(Field, { label: '思考档位' }, h(Select, { name: 'reasoningEffort', value: form.reasoningEffort, onChange: set('reasoningEffort'), options: [['', '模型默认'], ...efforts.map((e) => [e, e])] }))),
            h('div', { className: 'tf-two' },
              h(Field, { label: '会话' }, h(Select, { name: 'reuseSession', value: form.reuseSession, onChange: set('reuseSession'), options: [['true', '在同一对话继续'], ['false', '每次开启新对话']] })),
              h(Field, { label: '单回合超时（分钟）' }, h('input', { className: 'tf-input', type: 'number', min: 1, name: 'turnTimeoutMin', value: form.turnTimeoutMin, onChange: (e) => set('turnTimeoutMin')(e.target.value) })))),
          h('div', { className: 'tf-sec' }, h('b', null, '定时运行'),
            flow ? h('div', { className: 'tf-muted', 'data-schedule': 'flow' }, '任务流按计划开始时间运行，不单独设置定时。')
              : h('div', null,
                h('div', { className: 'tf-two' },
                  h(Field, { label: '运行计划' }, h(Select, { name: 'scheduleKind', value: form.scheduleKind, onChange: set('scheduleKind'), options: [['manual', '不启用（手动）'], ['once', '单次'], ['cron', 'cron']] })),
                  form.scheduleKind !== 'manual' ? h(Field, { label: '时区' }, h('input', { className: 'tf-input', name: 'timezone', value: form.timezone, onChange: (e) => set('timezone')(e.target.value) })) : h('span')),
                form.scheduleKind === 'once' ? h(Field, { label: '运行时间 *', hint: '按 ' + form.timezone + ' 解释' }, h('input', { className: 'tf-input', type: 'datetime-local', name: 'runAt', value: form.runAt, onChange: (e) => set('runAt')(e.target.value) })) : null,
                form.scheduleKind === 'cron' ? h('div', { className: 'tf-two' },
                  h(Field, { label: 'cron 表达式 *', hint: '五段：分 时 日 月 周；错过的时刻会跳过' }, h('input', { className: 'tf-input', name: 'cron', value: form.cron, onChange: (e) => set('cron')(e.target.value) })),
                  h(Field, { label: '次数上限', hint: '留空不限' }, h('input', { className: 'tf-input', type: 'number', min: 1, name: 'maxRuns', value: form.maxRuns, onChange: (e) => set('maxRuns')(e.target.value) }))) : null)),
          error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
          h('div', { className: 'tf-top', style: { marginTop: 12 } }, h('span', { className: 'tf-sp' }),
            h('button', { type: 'button', className: 'tf-btn', disabled: busy, onClick: onClose }, '取消'),
            h('button', { type: 'submit', className: 'tf-btn tf-primary', disabled: busy, 'data-act': 'save-config' }, busy ? '保存中…' : '保存'))));
    }

    function Detail({ id, zone, interactionId, onClose, onChanged, onArchived, config }) {
      const [data, setData] = useState(null);
      const [workspace, setWorkspace] = useState(null);
      const [workspaceError, setWorkspaceError] = useState('');
      const [error, setError] = useState('');
      const [text, setText] = useState('');
      const [confirmArchive, setConfirmArchive] = useState(false);
      const [editing, setEditing] = useState(false);
      const load = useCallback(() => api('/items/' + id).then(setData, (e) => setError(e.message)), [id]);
      useEffect(() => { load(); const t = setInterval(load, 3000); return () => clearInterval(t); }, [load]);
      const workspaceVersion = data?.flow?.steps.includes('prepare') ? data.item.version : null;
      useEffect(() => {
        if (workspaceVersion == null) return;
        let current = true;
        api('/workspaces/' + id).then((result) => {
          if (current) { setWorkspace(result.workspace); setWorkspaceError(''); }
        }, (e) => { if (current) setWorkspaceError(e.message); });
        return () => { current = false; };
      }, [id, workspaceVersion]);
      if (!data) return h('div', { className: 'tf-modal' }, h('div', { className: 'tf-sheet' }, error || '加载中…'));
      const { item, plain, history, flow } = data;
      const archived = !!item.archivedAt;
      const archiveBlocked = history.executions.some((execution) => ['pending', 'running', 'stopping'].includes(execution.status));
      const active = ['queued', 'running', 'stopping'].includes(item.runState);
      const waiting = waitLabel[item.runState];
      const noWorkspace = !flow && !plain?.workspacePath;
      const act = async (body, key) => {
        setError('');
        try { await api('/action', { body: { ...body, itemId: id, expectedVersion: item.version }, key }); setText(''); await load(); onChanged(); } catch (e) { setError(e.message); }
      };
      const needsConfirm = plain?.permission && plain.permissionConfirmed !== plain.permission && error.includes('需本人确认');
      return h(Fragment, null,
        h('div', { className: 'tf-modal', onClick: (e) => { if (e.target === e.currentTarget) onClose(); } },
        h('div', { className: 'tf-sheet', 'data-detail': id, 'data-archived': archived },
          h('div', { className: 'tf-top' }, h('h2', null, item.title), h('span', { className: 'tf-sp' }), h('button', { className: 'tf-btn', onClick: onClose }, '关闭')),
          h('div', null, h('span', { className: 'tf-tag' }, STATE_LABEL[item.runState]), ' v' + item.version, plain ? ' · ' + scheduleLabel(plain, zone) : ''),
          h('div', { className: 'tf-sec', 'data-detail-info': true }, h('b', null, '任务信息'),
            h('div', { className: item.description ? 'tf-pre' : 'tf-muted', 'data-description': item.description ? 'text' : 'empty' }, item.description || '（无描述）'),
            h('div', { className: 'tf-muted', 'data-source': item.source?.kind ?? '' }, '来源 ', SOURCE_LABEL[item.source?.kind] ?? item.source?.kind ?? '—',
              item.source?.url ? h('a', { href: item.source.url, target: '_blank', rel: 'noreferrer' }, ' 打开链接') : null,
              item.source?.externalId ? ' · ' + shortId(item.source.externalId) : null),
            item.meta?.taskNumber ? h('div', { className: 'tf-muted' }, '业务编号 ', item.meta.taskNumber) : null,
            item.meta?.plannedStartAt ? h('div', { className: 'tf-muted' }, '计划开始 ', fmt(item.meta.plannedStartAt, zone)) : null,
            item.meta?.dueAt ? h('div', { className: 'tf-muted' }, '截止 ', fmt(item.meta.dueAt, zone)) : null,
            item.meta?.links?.length ? h('div', { className: 'tf-muted' }, '链接 ', item.meta.links.map((link, i) => h('a', { key: i, href: link, target: '_blank', rel: 'noreferrer', style: { marginInlineEnd: 8 } }, shortLink(link)))) : null),
          archived ? h('div', { className: 'tf-muted' }, '已归档 · ', h('time', { dateTime: item.archivedAt }, fmt(item.archivedAt, zone))) : null,
          !archived && plain?.schedule?.nextRunAt ? h('div', { className: 'tf-muted' }, '下次运行：' + fmt(plain.schedule.nextRunAt, plain.schedule.timezone) + '（' + plain.schedule.timezone + '）') : null,
          item.prompt ? h('pre', { style: { whiteSpace: 'pre-wrap', font: 'inherit' } }, item.prompt) : null,
          plain ? h('div', { className: 'tf-muted', 'data-plain': 'configured' }, '工作区 ', plain.workspacePath ?? '—', ' · 权限 ', PERMISSION_LABEL[plain.permission] ?? '默认', ' · 模型 ', plain.model ?? '跟随预设', ' · ', plain.reuseSession ? '同一对话续跑' : '每次新对话', ' · 超时 ', Math.round((plain.turnTimeoutSec ?? 1800) / 60), ' 分钟', plain.sessionId ? ' · 会话 ' + plain.sessionId : '')
            : h('div', { className: 'tf-note', 'data-plain': 'missing' }, '未配置执行设置'),
          h('div', { className: 'tf-top', style: { marginTop: 10 } },
            archived ? h(RestoreButton, { item, onRestored: () => { onClose(); onChanged(); }, onRefresh: load }) : [
              h('button', { key: 'edit', className: 'tf-btn', type: 'button', 'data-act': 'edit-config', disabled: active, onClick: () => setEditing(true) }, '编辑配置'),
              h('button', { key: 'run', className: 'tf-btn tf-primary', disabled: active || !!waiting || noWorkspace, 'data-act': 'run', onClick: () => act({ action: 'run' }, newKey()) },
                flow && item.runState === 'failed' ? '重试当前阶段' : !flow && item.runState === 'done' ? '重新运行' : '立即运行'),
              h('button', { key: 'cancel', className: 'tf-btn tf-danger', disabled: !active, 'data-act': 'cancel', onClick: () => act({ action: 'cancel' }) }, '取消执行'),
              needsConfirm || item.runState === 'blocked' && plain?.permission && plain.permissionConfirmed !== plain.permission
                ? h('button', { key: 'permission', className: 'tf-btn', 'data-act': 'confirm', onClick: () => act({ action: 'editPlain', plain: { confirmPermission: true } }) }, '确认权限「' + PERMISSION_LABEL[plain.permission] + '」') : null,
              h('button', { key: 'archive', className: 'tf-btn tf-danger', type: 'button', 'data-act': 'archive', disabled: archiveBlocked || confirmArchive,
                'aria-describedby': archiveBlocked ? 'tf-archive-blocked' : undefined, onClick: () => setConfirmArchive(true) }, '删除')]),
          !archived && archiveBlocked ? h('div', { className: 'tf-muted', id: 'tf-archive-blocked' }, '先取消执行再删除') : null,
          !archived && active ? h('div', { className: 'tf-muted', 'data-edit-blocked': true }, '先取消执行再修改') : null,
          !archived && noWorkspace ? h('div', { className: 'tf-muted', 'data-run-blocked': 'workspace-required' }, '未填写工作区：请先在「编辑配置」里填写工作区，再运行') : null,
          !archived && confirmArchive ? h(ArchiveConfirm, { item, blocked: archiveBlocked, onCancel: () => setConfirmArchive(false), onArchived, onRefresh: load }) : null,
          !archived && waiting ? h('div', { className: 'tf-muted', 'data-run-wait': item.runState }, waiting + '后继续') : null,
          !archived && plain?.sessionId ? h('div', { className: 'tf-sec' }, h('b', null, '续跑（发到会话 ' + plain.sessionId + '）'),
            h('textarea', { className: 'tf-input', rows: 2, name: 'continue', value: text, onChange: (e) => setText(e.target.value), placeholder: '给同一会话的下一条指令' }),
            h('button', { className: 'tf-btn', style: { marginTop: 6 }, disabled: active || !text.trim(), 'data-act': 'continue', onClick: () => act({ action: 'continue', prompt: text }, newKey()) }, '发送续跑')) : null,
          error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
          flow ? h(FlowSection, { flow, item, history, workspace, workspaceError, zone, interactionId, onDone: async () => { await load(); onChanged(); } }) :
            h('div', { className: 'tf-sec' }, h('b', null, '执行记录（' + history.executions.length + '）'),
              history.executions.length === 0 ? h('div', { className: 'tf-muted' }, '尚未执行') : null,
              history.executions.map((execution, i) => h(Execution, { key: execution.id, execution, zone, itemId: id, showDispatches: i < 2 })),
              h('b', null, '事件'), history.events.slice(0, 20).map((event, i) => h(EventLine, { key: i, event, zone }))))),
        editing ? h(EditConfig, { item, plain, history, flow, config, onClose: () => setEditing(false), onSaved: async () => { setEditing(false); await load(); onChanged(); }, onStale: load }) : null);
    }

    function EventLine({ event, zone }) {
      const p = event.payload ?? {};
      return h('div', { className: 'tf-muted' }, fmt(event.at, zone), ' · ', event.kind,
        p.reason ? ' · ' + (REASON_LABEL[p.reason] ?? p.reason) : '', p.target ? ' · ' + p.target : '',
        p.specVersion ? ' · 规格 v' + p.specVersion : '', p.round ? ' · 第 ' + p.round + ' 轮' : '', p.error ? ' · ' + p.error : '');
    }

    function Execution({ execution: e, zone, itemId, showDispatches }) {
      return h('div', { className: 'tf-hist', 'data-execution': e.id },
        h('div', null, '尝试 #' + e.attemptNo + ' ', h('span', { className: 'tf-tag', 'data-tone': e.status === 'failed' ? 'bad' : e.status === 'running' ? 'run' : '' }, EXEC_LABEL[e.status] ?? e.status),
          e.waiting === 'approval' ? h('span', { className: 'tf-tag', 'data-tone': 'wait' }, '等待审批（在 DSH 会话中处理）') : null,
          ' ' + (TRIGGER_LABEL[e.trigger] ?? e.trigger), e.dueAt ? ' · 到点 ' + fmt(e.dueAt, zone) : '', ' · 开始 ' + fmt(e.startedAt, zone),
          e.endedAt ? ' · 结束 ' + fmt(e.endedAt, zone) : '', ' · ' + e.tokens + ' tokens'),
        e.sessionId ? h('div', { className: 'tf-muted' }, '会话 ' + e.sessionId) : null,
        e.report?.reason && e.report.reason !== 'completed' ? h('div', { className: e.status === 'succeeded' ? 'tf-muted' : 'tf-bad' }, REASON_LABEL[e.report.reason] ?? e.report.reason, e.report.detail ? '：' + e.report.detail : '') : null,
        e.report?.text ? h('pre', null, e.report.text) : null,
        itemId ? h(Dispatches, { itemId, execution: e, zone, initiallyOpen: showDispatches }) : null);
    }

    function Dispatches({ itemId, execution, zone, initiallyOpen }) {
      const [expanded, setExpanded] = useState(initiallyOpen);
      const [activity, setActivity] = useState(null);
      const [failed, setFailed] = useState(false);
      const running = ['pending', 'running', 'stopping'].includes(execution.status);
      useEffect(() => {
        if (!expanded) return;
        let current = true;
        let loading = false;
        const load = async () => {
          if (loading) return;
          loading = true;
          try {
            const result = await api('/items/' + itemId + '/activity?executionId=' + encodeURIComponent(execution.id));
            if (!current) return;
            if (result.executionId !== execution.id || typeof result.observable !== 'boolean' || !Array.isArray(result.dispatches)) throw new Error('invalid activity response');
            setActivity(result);
            setFailed(false);
          } catch {
            if (current) setFailed(true);
          } finally { loading = false; }
        };
        load();
        const timer = running ? setInterval(load, 3000) : null;
        return () => { current = false; if (timer) clearInterval(timer); };
      }, [expanded, itemId, execution.id, running]);
      return h('details', { className: 'tf-dispatch', open: expanded, onToggle: (e) => setExpanded(e.currentTarget.open) },
        h('summary', null, '派发与子任务', activity?.observable && !failed ? '（' + activity.dispatches.length + '）' : ''),
        failed ? h('div', { className: 'tf-muted' }, '派发记录读取失败，可折叠后重新打开。') :
          !activity ? h('div', { className: 'tf-muted' }, '正在读取派发…') :
            !activity.observable ? h('div', { className: 'tf-muted' }, running ? '派发记录暂不可用' : '历史派发记录不可用') :
              activity.dispatches.length === 0 ? h('div', { className: 'tf-muted' }, '未观察到子任务派发') :
                h('ul', null, activity.dispatches.map((child) => h('li', { key: child.id, 'data-child-state': child.state },
                  h('div', null, child.name, ' · ', CHILD_LABEL[child.state] ?? CHILD_LABEL.unknown),
                  child.startedAt || child.settledAt ? h('div', { className: 'tf-muted' }, child.startedAt ? '派发 ' + fmt(child.startedAt, zone) : '', child.settledAt ? ' · 结束 ' + fmt(child.settledAt, zone) : '') : null,
                  child.result ? h('pre', null, child.result) : child.state === 'running' ? null : h('div', { className: 'tf-muted' }, '未保留子任务结果')))));
    }

    function QuestionTitle({ text }) {
      const ref = useRef(null);
      const [expanded, setExpanded] = useState(false);
      const [clipped, setClipped] = useState(false);
      useEffect(() => {
        const node = ref.current;
        if (node) setClipped(node.scrollHeight > node.clientHeight + 1);
      }, [text, expanded]);
      return h('div', null,
        h('p', { ref, className: 'tf-q-title', 'data-clamped': !expanded }, text),
        clipped || expanded ? h('button', { type: 'button', className: 'tf-q-toggle', onClick: () => setExpanded((value) => !value) }, expanded ? '收起' : '展开') : null);
    }

    const isPlanApproval = (entry) => entry.kind === 'approval' && entry.action === 'plan';

    function Decide({ entry, version, onDone, zone, focused, spec, onReview, meta, context }) {
      const element = useRef(null);
      useEffect(() => {
        if (!focused) return;
        element.current?.focus();
      }, [focused]);
      const [text, setText] = useState('');
      const [error, setError] = useState('');
      const [busy, setBusy] = useState(false);
      const send = async (extra) => {
        setError('');
        setBusy(true);
        try {
          await api('/action', { body: { action: 'decide', interactionId: entry.id, expectedVersion: version, ...extra } });
          setText('');
        } catch (e) { setError(e.message); }
        finally { setBusy(false); onDone(); }
      };
      const plan = isPlanApproval(entry);
      const card = { className: 'tf-q', 'data-interaction': entry.id, 'data-focused': !!focused, ref: element, tabIndex: -1 };
      const head = h('div', { className: 'tf-q-head' },
        h('div', { className: 'tf-q-eyebrow' }, [meta, KIND_LABEL[entry.kind], entry.specVersion && '规格 v' + entry.specVersion, entry.expiresAt && '有效至 ' + fmt(entry.expiresAt, zone)].filter(Boolean).join(' · ')),
        h(QuestionTitle, { text: entry.question }),
        context ? h('div', { className: 'tf-q-context' }, context) : null);
      if (plan && onReview) return h('div', card, head,
        h('div', { className: 'tf-q-foot' }, h('span', { className: 'tf-sp' }),
          h('button', { className: 'tf-btn', type: 'button', 'data-act': 'review-plan', onClick: onReview }, '查看规格并审批')));
      const placeholder = entry.kind === 'question' ? '补充事实' : '审批意见（退回时必填）';
      return h('div', card, head,
        h('div', { className: 'tf-q-body' },
          entry.action || entry.sha ? h('div', { className: 'tf-q-desc' }, [entry.action, entry.target, entry.sha && 'SHA ' + entry.sha].filter(Boolean).join(' · ')) : null,
          spec ? h(SpecOutput, { spec }) : plan ? h('div', { className: 'tf-err' }, '未找到此请求对应的规格版本，请刷新后重试。') : null,
          entry.kind === 'decision'
            ? h('div', { className: 'tf-q-options' }, entry.options.map((o, i) => {
              const { text: label, recommended } = optionLabel(o.label);
              return h('button', { key: o.id, type: 'button', className: 'tf-q-option', disabled: busy, onClick: () => send({ optionId: o.id }) },
                h('span', { className: 'tf-q-num' }, i + 1),
                h('span', { className: 'tf-q-copy' },
                  h('span', { className: 'tf-q-line' }, h('span', { className: 'tf-q-optionLabel' }, label), recommended ? h('span', { className: 'tf-q-badge' }, '推荐') : null),
                  o.basis ? h('span', { className: 'tf-q-desc' }, o.basis) : null));
            }))
            : h('div', { className: 'tf-q-custom' }, h('textarea', { className: 'tf-input', rows: 2, value: text, 'aria-label': placeholder, placeholder, onChange: (e) => setText(e.target.value) }))),
        entry.kind === 'decision' ? null : h('div', { className: 'tf-q-foot' }, h('span', { className: 'tf-sp' }),
          entry.kind === 'question' ? h('button', { className: 'tf-btn tf-primary', disabled: busy || !text.trim(), onClick: () => send({ text }) }, '答复') : null,
          entry.kind === 'approval' ? h('button', { className: 'tf-btn tf-primary', 'data-act': 'approve', disabled: busy || (plan && !spec), onClick: () => send({ decision: 'approve', comment: text }) }, '批准') : null,
          entry.kind === 'approval' ? h('button', { className: 'tf-btn tf-danger', 'data-act': 'reject', disabled: busy || !text.trim(), onClick: () => send({ decision: 'reject', comment: text }) }, '退回') : null),
        error ? h('div', { className: 'tf-q-foot tf-err' }, error) : null);
    }

    const waitLabel = { needs_input: '等待补充', awaiting_approval: '等待审批' };
    const stageLabel = (stage) => STAGE_LABEL[stage] ?? stage ?? '阶段未记录';
    const reportLabel = { spec: '规格报告', progress: '进度报告', result: '结果报告' };
    const specStages = ['analyze', 'diagnose'];

    function eventStage(event, attempts, interactions, reports, specStage) {
      const p = event.payload ?? {};
      if (p.stage) return p.stage;
      if (attempts.has(p.executionId)) return attempts.get(p.executionId);
      if (reports.has(p.reportId)) return reports.get(p.reportId);
      if (interactions.has(p.interactionId)) return interactions.get(p.interactionId);
      if (event.kind.startsWith('spec.')) return specStage;
      if (event.kind.startsWith('workspace.')) return 'prepare';
      if (event.kind.startsWith('verify.')) return 'verify';
      if (event.kind.startsWith('delivery.')) return 'deliver';
      return null;
    }

    function FlowSection({ flow, item, history, workspace, workspaceError, zone, interactionId, onDone }) {
      const attemptStages = new Map(history.executions.map((e) => [e.id, e.stage]));
      const interactionStages = new Map(flow.interactions.map((entry) => [entry.id, entry.resumeStage]));
      const reportStages = new Map((flow.reports ?? []).map((r) => [r.id, r.stage ?? attemptStages.get(r.executionId)]));
      const specStage = flow.steps.find((stage) => specStages.includes(stage));
      const stages = new Map(flow.steps.map((stage) => [stage, { attempts: [], reports: [], events: [], interactions: [] }]));
      const unassigned = { attempts: [], reports: [], events: [], interactions: [] };
      for (const execution of history.executions) (stages.get(execution.stage) ?? unassigned).attempts.push(execution);
      for (const entry of flow.interactions) (stages.get(entry.resumeStage) ?? unassigned).interactions.push(entry);
      for (const report of flow.reports ?? []) (stages.get(reportStages.get(report.id)) ?? unassigned).reports.push(report);
      for (const event of history.events) {
        const stage = eventStage(event, attemptStages, interactionStages, reportStages, specStage);
        (stages.get(stage) ?? unassigned).events.push(event);
      }
      return h('div', { className: 'tf-sec', 'data-flow': flow.type },
        h('b', null, '任务流 · ' + (FLOW_TYPES.find(([v]) => v === flow.type)?.[1] ?? INTAKE_LABEL[flow.type] ?? flow.type)),
        flow.blockReason ? h('div', { className: 'tf-note' }, '原因：' + describeError({ error: flow.blockReason }, '')) : null,
        [...stages].map(([stage, records]) => h(StageDetail, {
          key: stage, stage, records, item, zone, interactionId, onDone,
          specs: stage === specStage ? flow.specs : [], approvedSpecVersion: flow.approvedSpecVersion,
          delivery: flow.delivery, workspace, workspaceError,
        })),
        Object.values(unassigned).some((entries) => entries.length) ? h(StageDetail, { records: unassigned, item, zone, interactionId, onDone, specs: [] }) : null,
        flow.delivery && !stages.has('deliver') ? h(DeliverySection, { delivery: flow.delivery, item, onDone }) : null);
    }

    function StageDetail({ stage, records, item, zone, interactionId, onDone, specs, approvedSpecVersion, delivery, workspace, workspaceError }) {
      const current = !!stage && stage === item.stage;
      const focused = !item.archivedAt && !!interactionId && records.interactions.some((entry) => entry.id === interactionId && entry.status === 'open');
      const [expanded, setExpanded] = useState(current || focused);
      useEffect(() => { if (current || focused) setExpanded(true); }, [current, focused]);
      const { attempts, reports, events, interactions } = records;
      const prepared = stage === 'prepare' ? workspace ?? events.find((ev) => ev.kind === 'workspace.ready')?.payload : null;
      const discovered = stage === 'discover' ? (workspace?.repos ?? []).filter((repo) => repo.evidence?.kind === 'discovered') : [];
      const workspaceIssue = stage === 'prepare' ? events.find((ev) => ev.kind === 'workspace.needs_input')?.payload?.detail : null;
      const checks = stage === 'verify' ? delivery?.runs ?? [] : [];
      const shipments = stage === 'deliver' && (delivery?.deliveries?.length || delivery?.notifications?.length);
      const result = stage === 'result' || stage === 'report' ? item.result : null;
      const latest = attempts[0];
      const open = item.archivedAt ? [] : interactions.filter((entry) => entry.status === 'open');
      const pendingSpecVersions = new Set(open.filter(isPlanApproval).map((entry) => entry.specVersion));
      const visited = !!(reports.length || specs.length || prepared || discovered.length || workspaceIssue || checks.length || shipments || result || events.length || interactions.length);
      const label = current ? waitLabel[item.runState] ?? STATE_LABEL[item.runState] : latest ? '最近尝试' + (EXEC_LABEL[latest.status] ?? latest.status) :
        events.some((ev) => ev.kind === 'stage.skipped') && !prepared && !discovered.length ? '已跳过' : visited ? '有记录' : '暂无记录';
      const tone = current && waitLabel[item.runState] ? 'wait' : (current ? item.runState : latest?.status) === 'failed' ? 'bad' : current ? 'run' : undefined;
      const hasOutput = !!(reports.length || specs.length || prepared || discovered.length || workspaceIssue || checks.length || shipments || result);
      return h('details', { className: 'tf-hist tf-stage', 'data-stage': stage ?? 'unassigned', open: expanded, onToggle: (e) => setExpanded(e.currentTarget.open) },
        h('summary', null, stageLabel(stage), h('span', { className: 'tf-tag', 'data-tone': tone }, label), current ? h('span', { className: 'tf-muted' }, ' · 当前阶段') : null),
        expanded ? h('div', null,
          open.map((entry) => h(Decide, {
            key: entry.id, entry, version: item.version, onDone, zone, focused: interactionId === entry.id,
            spec: isPlanApproval(entry) ? specs.find((spec) => spec.version === entry.specVersion) : undefined,
          })),
          h('h3', null, '发生了什么'),
          attempts.map((execution, i) => h(Execution, { key: execution.id, execution, zone, itemId: item.id, showDispatches: i < 2 })),
          events.map((event, i) => h(EventLine, { key: i, event, zone })),
          interactions.filter((entry) => item.archivedAt || entry.status !== 'open').map((entry) => h('div', { key: entry.id, className: 'tf-muted' },
            KIND_LABEL[entry.kind] + ' · ' + entry.question + ' · ' + (entry.status === 'open' ? '未处理' : entry.status), entry.decidedAt ? ' · ' + fmt(entry.decidedAt, zone) : '')),
          !attempts.length && !events.length && !interactions.length ? h('div', { className: 'tf-muted' }, '暂无执行或事件记录') : null,
          h('h3', null, '产出'),
          !hasOutput ? h('div', { className: 'tf-muted' }, '尚未记录阶段产出') : null,
          reports.map((report) => h(ReportOutput, { key: report.id, report, zone })),
          specs.map((spec) => pendingSpecVersions.has(spec.version)
            ? h('div', { key: spec.version, className: 'tf-muted' }, '规格 v' + spec.version + ' · 详见上方审批')
            : h(SpecOutput, { key: spec.version, spec, approved: spec.version === approvedSpecVersion })),
          discovered.map((repo) => h('div', { key: repo.repo, className: 'tf-hist' },
            h('div', null, '发现仓库 ' + (repo.projectPath ?? repo.repo)),
            h('div', { className: 'tf-muted' }, (repo.evidence.dirs ?? []).join(' · ')),
            (repo.evidence.hits ?? []).map((hit, i) => h('div', { key: i, className: 'tf-muted' },
              hit.kind === 'branch' ? '分支 ' + hit.ref : [hit.sha, hit.subject].filter(Boolean).join(' · '))))),
          prepared?.state === 'removed' ? h('div', null, '工作区已清理') : prepared ? h('div', null, [prepared.path, prepared.state].filter(Boolean).join(' · '), (prepared.repos ?? []).map((repo) => h('div', { key: repo.repo, className: 'tf-muted' },
            [repo.projectPath ?? repo.repo, repo.branch, repo.baseSha && '基线 ' + repo.baseSha, repo.head && 'HEAD ' + repo.head, repo.state].filter(Boolean).join(' · ')))) : null,
          workspaceIssue ? h('pre', null, JSON.stringify(workspaceIssue, null, 2)) : null,
          workspaceError && (stage === 'prepare' || stage === 'discover') ? h('div', { className: 'tf-muted' }, '工作区详情读取失败：' + workspaceError) : null,
          checks.map((run) => h(VerifyOutput, { key: run.id, run, zone })),
          stage === 'deliver' && delivery ? h(DeliverySection, { delivery, item, onDone }) : null,
          result ? h(ResultOutput, { result }) : null) : null);
    }

    function ResultOutput({ result }) {
      const data = result.data == null ? '' : JSON.stringify(result.data, null, 2);
      return h('div', null, result.oneLiner ? h('div', null, result.oneLiner) : null, result.overview ? h('pre', null, result.overview) : null,
        data ? h('pre', null, data.length > 12000 ? data.slice(0, 12000) + '\n…（预览已截断）' : data) : null);
    }

    function ReportOutput({ report, zone }) {
      const payload = report.payload ?? {};
      const version = payload.specVersion ?? report.specVersion;
      return h('div', { className: 'tf-hist', 'data-report': report.id },
        h('div', { className: 'tf-muted' }, reportLabel[report.kind] ?? report.kind, ' · ' + fmt(report.at, zone),
          version ? ' · 规格 v' + version : '', report.turn ? ' · 回合 ' + report.turn : ''),
        payload.text ? h('pre', null, payload.text) : null,
        report.kind === 'result' ? h(ResultOutput, { result: payload }) : null);
    }

    function SpecOutput({ spec, approved }) {
      return h('div', { className: 'tf-hist', 'data-spec-version': spec.version },
        h('div', null, '规格 v' + spec.version + ' · ' + spec.status + (approved ? ' · 当前获批' : '')),
        h('div', null, spec.oneLiner), spec.overview ? h('pre', null, spec.overview) : null,
        (spec.breakdown ?? []).map((entry) => h('div', { key: entry.id, className: 'tf-muted' },
          entry.id + ' ' + entry.content + (entry.repo ? ' [' + entry.repo + ']' : '') + (entry.dependsOn?.length ? ' ← ' + entry.dependsOn.join(', ') : ''),
          entry.acceptance ? ' · 验收：' + entry.acceptance : '')),
        spec.reviewComment ? h('div', { className: 'tf-muted' }, '评审意见：' + spec.reviewComment) : null);
    }

    function VerifyOutput({ run, zone }) {
      return h('div', { className: 'tf-hist' },
        h('div', null, '验证第 ' + run.round + ' 轮 · ' + run.status, run.specVersion ? ' · 规格 v' + run.specVersion : '', ' · ' + fmt(run.at, zone)),
        (run.checks ?? []).map((c, i) => h('div', { key: i, className: 'tf-muted' },
          c.repo + ' · ' + c.command + ' → ' + (c.timedOut ? '超时' : c.exitCode ?? '未记录退出码'),
          c.log ? h('div', null, '日志 ' + c.log.path + '（' + c.log.bytes + ' B）') : null,
          c.tail ? h('pre', null, c.tail) : null)),
        (run.changes ?? []).map((c) => h('div', { key: c.repo, className: 'tf-muted' },
          c.repo + ' · ' + c.files.length + ' 个变更', c.head ? ' · HEAD ' + c.head : '', c.treeDigest ? ' · 树摘要 ' + c.treeDigest : '',
          c.files.length ? h('pre', null, c.files.join('\n')) : null)));
    }

    function DeliverySection({ delivery, item, onDone }) {
      const [takeover, setTakeover] = useState(null);
      const [error, setError] = useState('');
      const act = (action) => api('/action', { body: { action, itemId: item.id } }).then((r) => { if (r.repos) setTakeover(r.repos); onDone?.(); }, (e) => {
        setError(e.message);
        if (e.body?.takeover) setTakeover(e.body.takeover.repos);
      });
      return h('div', { className: 'tf-hist', 'data-delivery': true },
        delivery.deliveries.map((d) => h('div', { key: d.id, 'data-delivery-status': d.status },
          d.action + ' → ' + d.target + ' · ' + d.status, d.attempts != null ? ' · 尝试 ' + d.attempts + ' 次' : '',
          d.receipt ? h('pre', null, JSON.stringify(d.receipt, null, 2)) : null,
          d.error ? h('div', { className: 'tf-err' }, [d.error.code, d.error.message].filter(Boolean).join(' · ')) : null)),
        delivery.notifications.map((n) => h('div', { key: n.id, className: n.status === 'failed' ? 'tf-err' : 'tf-muted' }, '飞书通知 · ' + n.status + (n.error ? ' · ' + n.error : ''))),
        !item.archivedAt ? h('div', { className: 'tf-top' },
          delivery.deliveries.some((d) => d.status === 'unknown') ? h('button', { className: 'tf-btn', 'data-act': 'reconcile', onClick: () => act('reconcile') }, '核对结果') : null,
          h('button', { className: 'tf-btn', 'data-act': 'takeover', onClick: () => act('takeover') }, '人工接管'),
          h('button', { className: 'tf-btn', 'data-act': 'push', onClick: () => act('push') }, '推送')) : null,
        takeover ? takeover.map((t) => h('pre', { key: t.repo }, t.repo + ' · ' + t.branch + '\n' + t.commits.map((c) => c.sha.slice(0, 12) + ' ' + c.subject).join('\n') + '\n' + (t.pushCommand ?? '（无本地分支）'))) : null,
        error ? h('div', { className: 'tf-err' }, error) : null);
    }

    const inboxLimit = 100;
    const inboxCount = (data) => !data ? '—' : data.open.length === inboxLimit ? '≥' + inboxLimit : String(data.open.length);

    function Inbox({ data, error, zone, onRefresh, onClose, onOpen }) {
      return h('div', { className: 'tf-modal', onClick: (e) => { if (e.target === e.currentTarget) onClose(); } },
        h('div', { className: 'tf-sheet', 'data-inbox': true },
          h('div', { className: 'tf-top' }, h('h2', null, '待我处理（' + inboxCount(data) + '）'), h('span', { className: 'tf-sp' }),
            h('button', { className: 'tf-btn', onClick: onRefresh }, '刷新'), h('button', { className: 'tf-btn', onClick: onClose }, '关闭')),
          error ? h('div', { className: 'tf-err', role: 'alert' }, '待办更新失败：' + error) : null,
          !data ? (error ? null : h('div', { className: 'tf-inbox-empty' }, '加载中…'))
            : data.open.length === 0 ? h('div', { className: 'tf-inbox-empty' }, '暂无待处理')
              : h('div', { className: 'tf-inbox' }, data.open.map((entry) => h(Decide, {
                key: entry.id, entry, version: entry.item.version, onDone: onRefresh, zone,
                meta: [stageLabel(entry.resumeStage ?? entry.item.stage), waitedLabel(entry.createdAt)].filter(Boolean).join(' · '),
                context: h('button', { type: 'button', className: 'tf-q-task', onClick: () => onOpen(entry.item.id, entry.id) }, entry.item.title),
                onReview: () => onOpen(entry.item.id, entry.id),
              }))),
          data?.history?.length ? h('div', { className: 'tf-sec' }, h('b', null, '历史'),
            h('div', { className: 'tf-inbox-history' }, data.history.slice(0, 20).map((entry) => h('div', { key: entry.id, className: 'tf-inbox-row' },
              entry.item.title + ' · ' + KIND_LABEL[entry.kind] + ' · ' + entry.status)))) : null));
    }

    function Settings({ config, onSaved }) {
      const s = config.settings;
      const [budget, setBudget] = useState(String(s.dailyTokenBudget));
      const save = (patch) => api('/action', { body: { action: 'settings', patch } }).then(onSaved, (e) => alert(e.message));
      return h('div', { className: 'tf-settings' },
        h('label', null, h('input', { type: 'checkbox', checked: s.paused, onChange: (e) => save({ paused: e.target.checked }) }), ' 暂停领取'),
        h('span', null, '每日 token 预算 '), h('input', { className: 'tf-input', style: { width: 110 }, type: 'number', 'aria-label': '每日 token 预算', min: 0, value: budget, onChange: (e) => setBudget(e.target.value), onBlur: () => save({ dailyTokenBudget: Number(budget) || 0 }) }),
        h('span', { className: 'tf-muted' }, '今日已用 ' + config.usage.used + (s.dailyTokenBudget ? ' / ' + s.dailyTokenBudget : '（不限）')),
        h('span', { className: 'tf-muted' }, '时区 ' + s.timezone + ' · 并发 ' + s.concurrency + ' · 权限基线 ' + PERMISSION_LABEL[s.permissionBaseline]),
        config.capabilities.executor?.available === false ? h('span', { className: 'tf-bad' }, config.capabilities.executor.reason) : null);
    }

    const SOURCE_KIND_LABEL = { lark: '飞书', pm: 'PM' };

    function SourceRow({ source, zone, onChanged }) {
      const [busy, setBusy] = useState('');
      const [result, setResult] = useState('');
      const [failure, setFailure] = useState('');
      const run = async () => {
        setBusy('run'); setResult(''); setFailure('');
        try {
          const r = await api('/sources/' + encodeURIComponent(source.id) + '/run', { body: {} });
          if (r.ok) setResult('看到 ' + r.seen + ' 条，新建 ' + (r.created?.length ?? 0) + ' 张');
          else setFailure(r.error?.message ?? r.stateLabel ?? r.status);
        } catch (e) {
          setFailure(e.status === 409 && e.body?.status === 'busy' ? '正在拉取，请稍候' : e.message);
        } finally { setBusy(''); onChanged(); }
      };
      const resume = async () => {
        setBusy('resume'); setResult(''); setFailure('');
        try { await api('/sources/' + encodeURIComponent(source.id) + '/resume', { body: {} }); setResult('已恢复，可重新拉取'); }
        catch (e) { setFailure(e.status === 409 ? '当前状态无需恢复，请刷新后重试' : e.message); }
        finally { setBusy(''); onChanged(); }
      };
      const stuck = source.state === 'auth_required' || source.state === 'failed';
      return h('div', { className: 'tf-source', 'data-source': source.id },
        h('div', { className: 'tf-top' },
          h('b', null, source.name), h('span', { className: 'tf-muted' }, SOURCE_KIND_LABEL[source.kind] ?? source.kind),
          h('span', { className: 'tf-tag', 'data-tone': stuck ? 'wait' : undefined, 'data-source-state': source.state }, source.stateLabel ?? source.state),
          h('span', { className: 'tf-sp' }),
          stuck ? h('button', { className: 'tf-btn', type: 'button', disabled: !!busy, 'data-act': 'source-resume', onClick: resume }, busy === 'resume' ? '恢复中…' : '恢复') : null,
          h('button', { className: 'tf-btn tf-primary', type: 'button', disabled: !!busy || source.state === 'running', 'data-act': 'source-run', onClick: run }, busy === 'run' || source.state === 'running' ? '拉取中…' : '立即拉取')),
        stuck && source.stateDetail?.message ? h('div', { className: 'tf-bad' }, source.stateDetail.message) : null,
        h('div', { className: 'tf-muted' }, '上次拉取 ' + fmt(source.lastRunAt, zone) + ' · 上次成功 ' + fmt(source.lastSuccessAt, zone)),
        result ? h('div', { className: 'tf-note', role: 'status' }, result) : null,
        failure ? h('div', { className: 'tf-err', role: 'alert' }, failure) : null);
    }

    function AddLarkSource({ onAdded }) {
      const [name, setName] = useState('飞书任务');
      const [error, setError] = useState('');
      const [saving, setSaving] = useState(false);
      const submit = async (event) => {
        event.preventDefault();
        if (!name.trim()) return setError('请填写来源名称');
        setSaving(true); setError('');
        try { await api('/sources', { body: { kind: 'lark', name: name.trim() } }); onAdded(); }
        catch (e) { setError(e.status === 409 ? '同名来源已存在' : e.status === 400 ? '名称不合法（1–80 个字、数字、空格或 ._-）' : e.message); }
        finally { setSaving(false); }
      };
      return h('form', { className: 'tf-sec', onSubmit: submit, 'data-source-add': true }, h('b', null, '添加飞书来源'),
        h(Field, { label: '名称', hint: '拉取本人未完成的飞书任务；需先运行 lark-cli auth login' },
          h('input', { className: 'tf-input', name: 'source-name', value: name, onChange: (e) => setName(e.target.value) })),
        error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
        h('button', { className: 'tf-btn tf-primary', type: 'submit', disabled: saving }, saving ? '添加中…' : '添加'));
    }

    function Sources({ sources, error, zone, onRefresh, onPulled, onClose }) {
      const hasLark = sources?.some((s) => s.kind === 'lark');
      const changed = () => { onRefresh(); onPulled(); };
      return h('div', { className: 'tf-modal', onClick: (e) => { if (e.target === e.currentTarget) onClose(); } },
        h('div', { className: 'tf-sheet', 'data-sources': true },
          h('div', { className: 'tf-top' }, h('h2', null, '来源（' + (sources?.length ?? '—') + '）'), h('span', { className: 'tf-sp' }),
            h('button', { className: 'tf-btn', type: 'button', onClick: onRefresh }, '刷新'), h('button', { className: 'tf-btn', type: 'button', onClick: onClose }, '关闭')),
          error ? h('div', { className: 'tf-err', role: 'alert' }, '来源读取失败：' + error) : null,
          !sources ? (error ? null : h('div', { className: 'tf-inbox-empty' }, '加载中…'))
            : sources.length === 0 ? h('div', { className: 'tf-inbox-empty' }, '尚未添加来源')
              : sources.map((source) => h(SourceRow, { key: source.id, source, zone, onChanged: changed })),
          !sources ? null : hasLark ? h('p', { className: 'tf-muted' }, '已有飞书来源；同一账号只需一个，重复添加会导入重复卡片。')
            : h(AddLarkSource, { onAdded: onRefresh })));
    }

    const itemLimit = 100;

    function ArchivedList({ items, error, query, zone, onOpen, onChanged }) {
      const visible = items?.filter((item) => !query || item.title.includes(query));
      return h('section', { className: 'tf-archived-list', 'aria-label': '已归档任务', 'data-archived-list': true },
        error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
        visible?.length ? h('ul', null, visible.map((item) => h('li', { key: item.id, 'data-archived-item': item.id },
          h('button', { className: 'tf-btn tf-archived-item', type: 'button', onClick: () => onOpen(item.id) },
            h('strong', null, item.title), h('time', { className: 'tf-muted', dateTime: item.archivedAt }, fmt(item.archivedAt, zone))),
          h(RestoreButton, { item, onRestored: onChanged, onRefresh: onChanged })))) :
          !error ? h('p', { className: 'tf-empty' }, !visible ? '正在读取…' : query ? '没有匹配任务' : '暂无归档任务') : null);
    }

    function cleanupFailure(cleanup) {
      const details = [];
      const { workspace, session } = cleanup ?? {};
      if (workspace?.ok === false) details.push('工作区：' + (workspace.reason || '清理失败'));
      if (session?.ok === false) details.push('托管会话：' + (session.failed?.map((entry) => entry.reason).filter(Boolean).join('；') || '归档失败'));
      return details.join(' · ');
    }

    function Panel() {
      const [health, setHealth] = useState(null);
      const [config, setConfig] = useState(null);
      const [board, setBoard] = useState({ items: [], plain: {} });
      const [archivedItems, setArchivedItems] = useState(null);
      const [archivedError, setArchivedError] = useState('');
      const [showArchived, setShowArchived] = useState(false);
      const [cleanupNotice, setCleanupNotice] = useState('');
      const boardRevision = useRef(0);
      const [error, setError] = useState('');
      const [query, setQuery] = useState('');
      const [compose, setCompose] = useState(false);
      const [open, setOpen] = useState(null);
      const [inbox, setInbox] = useState(false);
      const [pending, setPending] = useState(null);
      const [pendingError, setPendingError] = useState('');
      const inboxRevision = useRef(0);
      const [sources, setSources] = useState(null);
      const [sourcesError, setSourcesError] = useState('');
      const [showSources, setShowSources] = useState(false);
      const refreshSources = useCallback(() => api('/sources').then((r) => { setSources(r.sources); setSourcesError(''); }, (e) => setSourcesError(e.message)), []);
      useEffect(() => { refreshSources(); }, [refreshSources]);
      useEffect(ensureStyle, []);
      const refreshInbox = useCallback(async () => {
        const revision = ++inboxRevision.current;
        try {
          const data = await api('/inbox?limit=' + inboxLimit);
          if (revision !== inboxRevision.current) return;
          setPending(data);
          setPendingError('');
        } catch (e) { if (revision === inboxRevision.current) setPendingError(e.message); }
      }, []);
      useEffect(() => {
        refreshInbox();
        const timer = setInterval(refreshInbox, 5000);
        return () => { clearInterval(timer); inboxRevision.current++; };
      }, [refreshInbox]);
      const refresh = useCallback(async () => {
        const revision = ++boardRevision.current;
        const itemQuery = '/items?limit=' + itemLimit;
        try {
          const [hres, cfg, items, archived] = await Promise.all([
            api('/health'), api('/config').catch((e) => ({ error: e.message })),
            api(itemQuery).catch((e) => ({ error: e.message, items: [], plain: {} })),
            api(itemQuery + '&archived=1').catch((e) => ({ error: e.message })),
          ]);
          if (revision !== boardRevision.current) return;
          setHealth(hres);
          if (!cfg.error) setConfig(cfg);
          setBoard(items);
          setError(cfg.error || items.error || '');
          if (!archived.error) setArchivedItems(archived.items);
          setArchivedError(archived.error || '');
        } catch (e) { if (revision === boardRevision.current) setError(e.message); }
      }, []);
      useEffect(() => {
        refresh();
        const timer = setInterval(refresh, 5000);
        return () => { clearInterval(timer); boardRevision.current++; };
      }, [refresh]);
      const zone = config?.settings?.timezone ?? 'Asia/Shanghai';
      const items = (board.items ?? []).filter((item) => !query || item.title.includes(query));
      const healthLabel = !health ? (error ? '连接失败' : '正在连接…') : health.db?.ok
        ? ['PostgreSQL', health.db.version?.split(' ')[0]].filter(Boolean).join(' ') + (health.dispatcher?.active ? ' · 调度已连接' : ' · 调度未连接')
        : '数据库不可用' + (health.db?.error ? ' · ' + health.db.error : '');
      const refreshAll = () => { refresh(); refreshInbox(); };
      const afterArchive = (id, cleanup) => {
        const failure = cleanupFailure(cleanup);
        if (failure) setCleanupNotice('任务已归档，但清理未完成：' + failure);
        setOpen((current) => current?.id === id ? null : current);
        refreshAll();
      };
      const archivedCount = !archivedItems ? '—' : archivedItems.length >= itemLimit ? '≥' + itemLimit : String(archivedItems.length);
      const openDetail = (id, interactionId) => { setInbox(false); setOpen({ id, interactionId }); };
      const emptyLabel = query ? '没有匹配任务' : '暂无任务';
      return h('div', { className: 'tf', 'data-dsh-plugin': 'task-flow' },
        h('header', { className: 'tf-toolbar' },
          h('h2', null, 'Task Flow'),
          h('div', { className: 'tf-tools' },
            h('input', { className: 'tf-input tf-search', type: 'search', 'aria-label': '搜索任务标题', placeholder: '搜索任务…', value: query, onChange: (e) => setQuery(e.target.value) }),
            h('button', { className: 'tf-btn', type: 'button', onClick: refreshAll }, '刷新'),
            h('button', { className: 'tf-btn', type: 'button', 'data-act': 'inbox', 'data-pending': !!pending?.open.length, onClick: () => { setInbox(true); refreshInbox(); } }, h('span', { 'aria-live': 'polite' }, '待我处理（' + inboxCount(pending) + '）' + (pendingError ? ' · 更新失败' : ''))),
            h('button', { className: 'tf-btn tf-primary', type: 'button', disabled: !config, 'data-act': 'new', onClick: () => setCompose(true) }, '＋ 新建任务'))),
        error ? h('div', { className: 'tf-err', role: 'alert' }, error) : null,
        cleanupNotice ? h('div', { className: 'tf-note tf-archive-notice', 'data-cleanup-notice': true },
          h('span', { role: 'alert' }, cleanupNotice),
          h('button', { className: 'tf-btn', type: 'button', onClick: () => setCleanupNotice('') }, '关闭提示')) : null,
        showArchived ? h(ArchivedList, { items: archivedItems, error: archivedError, query, zone, onOpen: openDetail, onChanged: refreshAll }) :
        h('section', { className: 'tf-cols', 'aria-label': '任务看板', tabIndex: 0 }, LANES.map(([key, label, states]) => {
          const group = items.filter((item) => states.includes(item.runState));
          return h('section', { key, className: 'tf-lane', 'data-lane': key, 'aria-label': label },
            h('h3', null, h('span', { className: 'tf-dot', 'aria-hidden': true }), label, h('span', { className: 'tf-count' }, group.length)),
            h('div', { className: 'tf-cards' }, group.length
              ? group.map((item) => h(Card, { key: item.id, item, plain: board.plain?.[item.id], zone, onOpen: openDetail }))
              : health?.db?.ok && !error ? h('p', { className: 'tf-empty' }, emptyLabel) : null));
        })),
        h('footer', { className: 'tf-footer' },
          h('span', { className: 'tf-health', role: 'status', 'data-db': health ? String(!!health.db?.ok) : undefined },
            h('span', { className: 'tf-dot', 'aria-hidden': true }), healthLabel),
          h('button', { className: 'tf-btn', type: 'button', 'data-act': 'show-archived', 'aria-pressed': showArchived,
            onClick: () => setShowArchived(!showArchived) }, '已归档（' + archivedCount + '）'),
          h('button', { className: 'tf-btn', type: 'button', 'data-act': 'sources', onClick: () => { setShowSources(true); refreshSources(); } }, '来源（' + (sources ? sources.length : '—') + '）' + (sources?.some((s) => s.state === 'auth_required' || s.state === 'failed') ? ' · 需处理' : '')),
          config ? h(Settings, { config, onSaved: refresh }) : null),
        compose ? h(Compose, { config, onClose: () => setCompose(false), onCreated: (id) => { setCompose(false); refreshAll(); openDetail(id); } }) : null,
        showSources ? h(Sources, { sources, error: sourcesError, zone, onRefresh: refreshSources, onPulled: refreshAll, onClose: () => setShowSources(false) }) : null,
        inbox ? h(Inbox, { data: pending, error: pendingError, zone, onRefresh: refreshAll, onClose: () => setInbox(false), onOpen: openDetail }) : null,
        open ? h(Detail, {
          key: open.id, ...open, zone, config, onChanged: refreshAll, onArchived: afterArchive,
          onClose: () => setOpen((current) => current?.id === open.id ? null : current),
        }) : null);
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        const slots = ctx.slots;
        slots.inject('sidebar.panellist', () => slots.register({ name: 'sidebar.panellist', id: PANEL_ID, order: 35, label: () => 'Task Flow' }, Icon));
        slots.inject('main', () => slots.register({ name: 'main', key: PANEL_ID }, Panel));
      },
    };
  },
});
