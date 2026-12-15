(function () {
  'use strict';
  const TF = window.TF, e = TF.esc, cfg = TF.demoConfig;
  const tabs={sources:'数据源',types:'任务类型',repos:'仓库映射',outputs:'输出规范',notices:'通知与审批',system:'系统状态'};
  const descriptions={sources:'选择新建表单里可用的来源。入口开关不是连接开关。',types:'按类型准备工作区、审批门和交付默认值；单个任务仍可覆盖。',repos:'应用名对应仓库路径，供新建任务时选择。下列均为样例，不解析远端。',outputs:'查看结果摘要的字段与呈现方式。仅预览，不生成文件或回写。',notices:'分别预览文本提醒和卡片交互；审批与对外动作始终分开。',system:'了解原型与真实能力的边界。这里不探测服务、身份、令牌或网络。'};
  const btn=(act,label,key='')=>'<button type="button" class="st-button" data-st="'+e(act)+'" data-key="'+e(key)+'">'+e(label)+'</button>';
  const nav=(path,label,cl='st-button')=>'<button type="button" class="'+cl+'" data-nav="'+e(path)+'">'+e(label)+'</button>';
  const badge=(label,tone='neutral')=>'<span class="st-badge st-'+tone+'">'+e(label)+'</span>';
  const option=(v,now)=>'<option'+(v===now?' selected':'')+'>'+e(v)+'</option>';
  const label=(name,input)=>'<label class="st-field"><span>'+e(name)+'</span>'+input+'</label>';
  const checked=(x)=>x?' checked':'';
  const head=(kicker,title,desc,action)=>'<header class="st-head"><div><p class="st-eyebrow">任务流工作区 <i>/</i> '+e(kicker)+'</p><h1>'+e(title)+'</h1><p>'+e(desc)+'</p></div>'+action+'</header>';
  const entry=(mark,title,desc,meta,action='')=>'<div class="st-entry"><span class="st-mark" aria-hidden="true">'+e(mark)+'</span><div class="st-info"><h3>'+e(title)+'</h3><p>'+e(desc)+'</p><div class="st-meta">'+meta+'</div></div>'+action+'</div>';
  const callout=(title,text)=>'<aside class="st-call"><b>'+e(title)+'</b><p>'+e(text)+'</p></aside>';
  const details=(title,body)=>'<details class="st-details"><summary>'+e(title)+'</summary><div>'+body+'</div></details>';
  const opened=(kind,name,on)=>'<button type="button" role="switch" aria-checked="'+on+'" aria-label="'+e(name)+'" data-st="'+kind+'" data-key="'+e(name)+'" class="st-switch"><i></i><span>'+(on?'已开启':'已关闭')+'</span></button>';
  function sources(){
    const records=[['手','手工','直接录入标题、执行 Prompt 和类型。不依赖任何外部来源。',badge('本地可用','local')+badge('固定入口')],['P','PM','仅决定新建表单是否列出 PM 示例。拉取需单独 PM 身份与业务授权；当前未连接。',badge('入口可配置','local')+badge('已有脚本 · 待联调','wait')],['飞','飞书','手工录入飞书任务引用，或预览文本与卡片。没有拉取真实任务。',badge('入口可配置','local')+badge('未接入 · 仅模拟')]];
    return '<div class="st-sheet">'+records.map(([m,t,desc,meta])=>entry(m,t,desc,meta,t==='手工'?'':opened('source',t,cfg.sources[t]))).join('')+'</div>'+details('PM 和身份验证：哪些能力尚未验证？','<p><b>sy-sso</b> 只提供身份状态检查及本人交互登录，不等于 PM 已授权。原型不读取身份状态。</p><p><b>sy-pm</b> 已有 CLI 入口；帮助可用不代表业务拉取、身份或权限已通过联调。上线前用获授权的测试环境重测。</p><p><b>PM 回写</b>：done / blocked / comment 明确不支持。只显示本地结果，不回写，也不转调其他业务命令。</p>');
  }
  const typeMeta={普通:['简','直接执行','仅权限确认门；沿用普通任务定时运行。'],需求:['需','分析 → 计划 → 实施 → 验证 → 交付','必填需求 ID；按计划准备独立工作区。'],缺陷:['缺','复现 → 根因 → 修复 → 验证','必填缺陷与关联需求 ID；复用对应需求工作区。'],排查:['查','只读分析 → 报告','可选关联需求，不提交也不推送。'],通用:['通','分析 → 计划 → 实施 → 报告','无需代码工作区，按计划处理。']};
  function typeList(){return '<div class="st-sheet">'+Object.entries(typeMeta).map(([t,[m,stages,desc]])=>{
    const p=cfg.types[t], code=['需求','缺陷'].includes(t);
    return entry(m,t+'任务',stages+'。'+desc,badge(t==='普通'?'普通任务':p.planApproval?'计划需审批':'不需计划审批')+(code?badge('推送：'+p.push,'local'):''),t==='普通'?'':btn('type','配置',t));
  }).join('')+'</div>'+callout('只影响新建任务','保存的默认值立即体现在本次演示的新建表单；不会改写已建工作项或磁盘配置。');}
  function repoList(){return '<div class="st-sheet">'+cfg.repos.map((r,i)=>entry('库',r.app,r.repo,badge('示例映射','local')+badge('未连接'),btn('repo','编辑',String(i)))).join('')+'</div>'+callout('GitLab：已有脚本，插件待联调','gitlab/bin/gitlab 支持仓库解析、clone、push 和 mr-create；不代表企业 SSH / API 或插件已通过验证。此页不会执行脚本。');}
  function outputs(){return '<div class="st-sheet">'+entry('规','默认输出规范','需求、缺陷、排查、通用使用同一份起始规范。',badge('默认 · default','local')+badge('只读示例'))+'</div><div class="st-example"><p class="st-eyebrow">输出示例 / 退款筛选</p><h3>已补齐切换分页时的筛选条件</h3><dl><dt>一句话结果</dt><dd>退款状态在翻页后保持不变。</dd><dt>结果概述</dt><dd>保留当前条件并重置页码，补充空结果提示。</dd><dt>结构化数据</dt><dd>变更、验证、风险和需要跟进的事项。</dd><dt>文件产物</dt><dd><code>artifacts/result.md</code>（示意路径，未写入）</dd></dl></div>'+callout('回写目标有独立能力边界','飞书仅预览；PM 不支持 done / blocked / comment。本地完成与外部已更新不是同一件事。');}
  function noticeList(){return '<div class="st-sheet">'+entry('文','P1 文本提醒','只显示标题、阶段、摘要与插件入口；处理在插件内完成。',badge('通知偏好 · 模拟','local'),opened('notice','P1 文本提醒',cfg.notices.text))+entry('卡','P2 互动卡片','预演补充、选择、批准或拒绝；没有真实发送或回调。',badge('回调未接入'),opened('notice','P2 互动卡片',cfg.notices.card))+entry('审','审批门禁','计划需绑定内容版本；推送需绑定提交 SHA。操作者不符、版本变化或请求失效时不能放行。',badge('不可放宽'),nav('inbox','查看待我处理'))+'</div><div class="st-next">'+nav('messages','查看飞书消息预览 →')+'</div>';}
  function system(){const rows=[['库','PostgreSQL','架构使用 PostgreSQL 存结构化状态。这里展示样例数据，未连接或探测数据库。','未连接 · 示意'],['件','文件产物','示例含计划、验证与结果；没有读写工作区文件。','仅展示路径'],['锁','引擎、锁与排程','原型没有运行引擎、定时器或数据库锁；工作项只存在本页内存。','未启动'],['箱','消息发件箱','发送队列与重试是设计项，当前不发送、不重试。','未接入'],['G','GitLab','脚本已实现解析、clone、push、mr-create；插件未联调，不检测 SSH 或登录状态。','已有脚本 · 待联调'],['P','PM / sy-sso','PM 有拉取入口，需本人另行授权并联调；SSO status / login 只表明身份。PM 不支持 done / blocked / comment 回写。','已有脚本 · 待联调'],['C','CI/CD','建测试分区、部署测试、更新分区均无脚本；新建表单中的开关置灰。','未接入'],['飞','飞书','P1 文本、P2 互动卡片均为离线示例，不查身份、权限或回调。','未接入']];return '<div class="st-sheet">'+rows.map(([m,t,desc,state])=>entry(m,t,desc,badge(state,state.startsWith('已有')?'wait':'neutral'))).join('')+'</div>';}
  const layouts={sources,types:typeList,repos:repoList,outputs,notices:noticeList,system};
  TF.views.settings=key=>{const k=Object.hasOwn(tabs,key)?key:'sources';return '<section class="st-page">'+head('配置','设置与接入','查看能力状态，调整本次演示的录入与审批默认值。','<button class="st-button st-dark" type="button" data-new>＋ 新建任务</button>')+'<nav class="st-tabs" aria-label="设置区块">'+Object.entries(tabs).map(([id,name],i)=>'<button type="button" data-nav="settings/'+id+'"'+(id===k?' aria-current="page"':'')+'><span>'+String(i+1).padStart(2,'0')+'</span> '+name+'</button>').join('')+'</nav><section class="st-pane"><div class="st-panehead"><div><h2>'+tabs[k]+'</h2><p>'+descriptions[k]+'</p></div>'+badge('演示内存','local')+'</div>'+layouts[k]()+'</section></section>';};

  function editForm(kind,key){const r=kind==='repo'?cfg.repos[Number(key)]:cfg.types[key];if(!r)return;
    let inner;if(kind==='type'){
      const code=['需求','缺陷'].includes(key);
      inner='<p>'+e(typeMeta[key][2])+' 保存后对新建的'+e(key)+'任务生效。</p>'+label('计划门禁','<span class="st-check"><input name="plan" type="checkbox"'+checked(r.planApproval)+'>需要计划审批</span>')+(code?['commit','push'].map(n=>label(n==='commit'?'本地提交':'推送','<select name="'+n+'">'+['关','需审批','自动'].map(v=>option(v,r[n])).join('')+'</select>')).join(''):'<p>此类型默认不做代码交付。</p>');
    } else inner='<p>只改变当前演示的映射。仓库路径不会被打开或解析。</p>'+label('应用名称','<input name="app" value="'+e(r.app)+'" maxlength="64">')+label('仓库路径','<input name="repo" value="'+e(r.repo)+'" placeholder="demo/order-service">');
    TF.dialog(kind==='repo'?'编辑示例映射':'配置'+key+'类型','<form id="st-config" class="st-form" novalidate data-kind="'+e(kind)+'" data-key="'+e(key)+'">'+inner+'<p role="alert" class="st-error"></p><footer><button class="st-button" type="button" data-close>取消</button><button class="st-button st-dark" type="submit">保存到演示</button></footer></form>');
  }
  const selected=(f,n)=>f.elements.namedItem(n).value.trim();
  function refresh(action,key,msg){TF.render();const focus=Array.from(document.querySelectorAll('[data-st]')).find(b=>b.dataset.st===action&&b.dataset.key===key);focus?.focus({preventScroll:true});TF.toast(msg);}
  function saveConfig(f){const {kind,key}=f.dataset;if(kind==='type'){const r=cfg.types[key];r.planApproval=f.elements.plan.checked;if(f.elements.commit){r.commit=selected(f,'commit');r.push=selected(f,'push');}}
    else {const app=selected(f,'app'),repo=selected(f,'repo');let msg='',name='app';if(!app)msg='请填写应用名称。';else if(cfg.repos.some((r,i)=>String(i)!==key&&r.app===app))msg='该应用名已映射到其他仓库。';else if(!/^[a-zA-Z0-9_.-]+(?:\/[a-zA-Z0-9_.-]+)+$/.test(repo)||repo.split('/').some(p=>p==='.'||p==='..')){msg='请填写 group/repository 形式的示例路径，不包含域名、凭据或相对目录。';name='repo';}if(msg){f.querySelector('[role="alert"]').textContent=msg;f.elements.namedItem(name).focus();return;}cfg.repos[Number(key)]={app,repo};}
    refresh(kind,key,'已保存到本次演示，未写入配置文件。');
  }
  let channel='text', cardKind='approval';
  const samples={approval:{label:'审批',id:'REQ-12345',title:'订单退款前展示可退金额',stage:'待计划审批',ref:'spec@2',question:'请核对退款金额的展示方案。是否批准这版计划？'},question:{label:'补充',id:'FS-204',title:'准备灰度验收清单',stage:'待补充',ref:'spec@1',question:'灰度验收需要覆盖哪些岗位？'},decision:{label:'选择',id:'REQ-12310',title:'选择交易报表的导出范围',stage:'待选择',ref:'spec@1',question:'请选择本轮需要导出的交易范围。'}};
  const replies={},notes={};
  function messageCard(s){const done=replies[cardKind];let choices='';
    if(!done){const actions=cardKind==='approval'?[['approve','批准示例'],['reject','拒绝示例']]:cardKind==='question'?[['answer','提交示例答复']]:[['range1','仅当前筛选'],['range2','全部可见记录']];
      choices=(cardKind!=='decision'?label(cardKind==='question'?'补充说明':'意见（拒绝时必填）','<textarea id="st-reply" rows="2" placeholder="只在此示例中使用">'+e(notes[cardKind]||'')+'</textarea>'):'')+'<div class="st-cardacts">'+actions.map(([a,l])=>btn('reply',l,a)).join('')+'</div><span class="st-error" role="alert" data-reply-error></span>';
    }else choices='<p class="st-result" role="status">模拟结果：'+e(done)+'</p>'+btn('reset','重新体验');
    return '<article class="lcard st-card"><header>待我'+e(s.label)+' <span>'+e(s.ref)+'</span></header><div><b>'+e(s.title)+'</b><small>'+e(s.id)+' · '+e(s.stage)+'</small><p>'+e(s.question)+'</p>'+choices+'</div></article>';
  }
  TF.views.messages=()=>{const isText=channel==='text',s=isText?samples.approval:samples[cardKind];const pnl= isText?'<div class="st-bubble"><strong>'+e(s.title)+'</strong><p>'+e(s.id)+' · '+e(s.stage)+'</p><p>已整理退款前可退金额的展示方案，等待你核对。请在工作台查看计划并处理。</p>'+nav('item/'+s.id,'在原型中查看任务 →','st-textlink')+'</div>':messageCard(s);
    return '<section class="st-page st-messages">'+head('通信','飞书消息预览','浏览接收者会看到的两种样例；这里不会发送消息，也不会更新真实审批。',nav('settings/notices','通知设置'))+'<div class="st-channel" aria-label="消息阶段">'+[['text','P1 · 文本提醒'],['card','P2 · 互动卡片']].map(([k,l])=>'<button type="button" data-st="channel" data-key="'+k+'" aria-pressed="'+(channel===k)+'">'+l+'</button>').join('')+'</div><div class="st-messagegrid"><section class="lark st-lark"><header class="lark-h"><span class="st-avatar">流</span><div><b>任务流助手</b><small>飞书对话样例 · 工作区内预览</small></div>'+badge('模拟','local')+'</header><div class="st-tray">'+(isText?'':'<div class="st-variants" aria-label="卡片类型">'+Object.entries(samples).map(([k,x])=>'<button type="button" data-st="variant" data-key="'+k+'" aria-pressed="'+(cardKind===k)+'">'+x.label+'</button>').join('')+'</div>')+'<div class="st-byline">任务流助手 <span>机器人示例</span></div>'+pnl+'</div></section><aside class="st-messageinfo"><p class="st-eyebrow">阅读提示</p><h2>'+(isText?'通知在飞书，处理在工作台':'先看内容，再模拟反馈')+'</h2><p>'+(isText?'P1 只展示标题、阶段与摘要。预览中的入口会打开本地任务详情，不访问飞书。':'P2 可预览补充、选择和审批。此处操作只更新这张示例卡，不改变看板，也不向飞书回调。')+'</p><dl><dt>通知偏好</dt><dd>'+(cfg.notices[isText?'text':'card']?'已开启示例偏好':'已关闭示例偏好')+'</dd><dt>真实发送</dt><dd>未接入</dd><dt>使用数据</dt><dd>固定演示样例</dd></dl>'+nav('inbox','打开工作台待办')+'</aside></div></section>';};
  document.addEventListener('input',ev=>{if(ev.target.id==='st-reply'){notes[cardKind]=ev.target.value;const er=document.querySelector('[data-reply-error]');if(er)er.textContent='';}});
  document.addEventListener('click',ev=>{const b=ev.target.closest('[data-st]');if(!b)return;const {st:a,key:k}=b.dataset;
    if(a==='source'){if(k==='手工'||!Object.hasOwn(cfg.sources,k))return;cfg.sources[k]=!cfg.sources[k];refresh(a,k,'已调整表单入口；未发起连接或授权。');}
    if(a==='notice'){const n=k==='P1 文本提醒'?'text':'card';cfg.notices[n]=!cfg.notices[n];refresh(a,k,'示例通知偏好已调整；没有发送消息。');}
    if(a==='type'||a==='repo')editForm(a,k);
    if(a==='channel'&&['text','card'].includes(k)){channel=k;refresh(a,k,'已切换消息示例。');}
    if(a==='variant'&&Object.hasOwn(samples,k)){cardKind=k;refresh(a,k,'已切换卡片示例。');}
    if(a==='reply'){if(replies[cardKind])return;const n=(notes[cardKind]||'').trim();if((k==='reject'||k==='answer')&&!n){document.querySelector('[data-reply-error]').textContent=k==='reject'?'拒绝示例需填写意见。':'请填写补充说明。';document.querySelector('#st-reply').focus();return;}
      const result={approve:'已批准',reject:'已拒绝',answer:'已记录答复',range1:'仅当前筛选',range2:'全部可见记录'}[k];if(!result)return;replies[cardKind]=result+(n?' · '+n:'');TF.render();document.querySelector('[data-st="reset"]')?.focus({preventScroll:true});TF.toast('仅更新示例卡片，未发送或回写。');}
    if(a==='reset'){delete notes[cardKind];delete replies[cardKind];TF.render();document.querySelector('#st-reply, [data-st="reply"]')?.focus({preventScroll:true});}
  });
  document.addEventListener('submit',ev=>{if(ev.target.id==='st-config'){ev.preventDefault();saveConfig(ev.target);}});
})();
