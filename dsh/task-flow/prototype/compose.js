(function () {
  'use strict';
  const TF = window.TF, esc = TF.esc;
  const types = ['普通', '需求', '缺陷', '排查', '通用'];
  const flags = {commit:'本地提交', push:'推送', mr:'建 MR', partition:'建测试分区', deploy:'部署测试', update:'更新测试分区'};
  const modes = ['关', '需审批', '自动'];
  const conf = TF.demoConfig = {
    sources:{'手工':true, 'PM':true, '飞书':true},
    types:Object.fromEntries(types.map(t => [t, {planApproval:['需求','通用'].includes(t), commit:['需求','缺陷'].includes(t)?'自动':'关', push:['需求','缺陷'].includes(t)?'需审批':'关'}])),
    repos:[{app:'订单服务',repo:'demo/order-service'},{app:'退款前端',repo:'demo/refund-web'},{app:'交易报表',repo:'demo/trade-report'}],
    notices:{text:true, card:false}
  };
  const get = (form, name) => form.elements.namedItem(name);
  const val = (form, name) => get(form,name).value.trim();
  const txt = (form,sel,value) => { form.querySelector(sel).textContent = value; };
  const options = (list, value) => list.map(x => '<option'+(x===value?' selected':'')+'>'+esc(x)+'</option>').join('');
  const input = (name, placeholder='', attrs='') => '<input class="input" name="'+name+'" placeholder="'+esc(placeholder)+'" '+attrs+'>';
  const select = (name, list, value) => '<select class="select" name="'+name+'">'+options(list,value)+'</select>';
  const area = (name, placeholder, rows=2) => '<textarea class="input cf-area" name="'+name+'" rows="'+rows+'" placeholder="'+esc(placeholder)+'"></textarea>';
  const field = (label, control, hint='') => '<label class="cf-field"><span>'+label+'</span>'+control+(hint?'<small>'+hint+'</small>':'')+'</label>';
  const note = s => '<p class="cf-note">'+s+'</p>';
  const section = (id, label, summary, body, open=false) => '<details class="cf-section" data-sec="'+id+'"'+(open?' open':'')+'><summary><strong>'+label+'</strong><small data-summary="'+id+'">'+summary+'</small></summary><div class="cf-body">'+body+'</div></details>';
  const two = (a,b) => '<div class="cf-two">'+a+b+'</div>';
  const toggle = (name,label) => '<label class="cf-check"><input type="checkbox" name="'+name+'">'+label+'</label>';
  const button = (action,label,cl='') => '<button type="button" class="cf-btn '+cl+'" data-cf="'+action+'">'+label+'</button>';
  const required = ' <span class="cf-req">*</span>';
  const tagRow = () => '<div class="cf-tagrow">'+field('标签名称',input('tagName','如：订单'))+field('执行提示',input('tagHint','供执行 Prompt 参考'))+button('drop-tag','移除','cf-link')+'</div>';

  function flowBlock() {
    const appChecks = conf.repos.map(r=>'<label class="cf-check"><input type="checkbox" name="apps" value="'+esc(r.app)+'">'+esc(r.app)+'</label>').join('');
    const rules = Object.entries(flags).map(([k,n]) => '<label class="cf-rule"><span>'+n+(k==='mr'?'<small>脚本已实现 · 插件待联调</small>':['partition','deploy','update'].includes(k)?'<small>CI/CD 未接入</small>':'')+'</span>'+select(k,modes,'关')+'</label>').join('');
    return field('任务类型', '<select class="select" name="type"><option value="普通">不使用任务流（普通）</option>'+options(types.slice(1))+'</select>')+
      '<fieldset data-group="business" class="cf-sub" disabled hidden><legend>工作项信息</legend>'+field('来源',select('source',Object.keys(conf.sources).filter(k=>conf.sources[k]),'手工'))+
      '<div data-slot="sourceRef" hidden>'+field('来源链接或引用（可选）',input('sourceRef','仅记录引用，不会打开或导入远端内容'))+'</div>'+
      '<div data-slot="requirement">'+field('需求 ID'+required,input('requirementId','如：REQ-12001','maxlength="64"'), '1–64 位英文字母、数字、下划线或短横线。')+'</div>'+
      '<div data-slot="bug">'+field('缺陷 ID'+required,input('bugId','如：BUG-12001','maxlength="64"'))+'</div>'+
      '<div data-slot="related">'+field('<span data-label="related">关联需求 ID</span>',input('relatedId','如：REQ-12001','maxlength="64"'))+'</div>'+
      '<div class="cf-field"><span>涉及应用</span><div class="cf-checks">'+appChecks+'</div><small>可多选；留空表示分析后再由你确认。</small></div>'+
      two(field('计划开始',input('plannedStart','','type="datetime-local"'),'<span data-zone-hint>按显示时区 '+esc(TF.clock.zone)+' 解释</span>'),field('截止时间',input('deadline','','type="datetime-local"')))+
      two(field('负责人',input('assignee','如：周宁','value="我"')),'<div class="cf-field"><span>计划门禁</span>'+toggle('planApproval','需要计划审批')+'</div>')+
      '<details class="cf-inner"><summary>交付策略 <small>6 项 · 点击查看</small></summary>'+note('这些策略仅用于演示，不执行提交、推送、部署或回写。')+'<div class="cf-rules">'+rules+'</div>'+note('固定约束：不推 master、main、release*，不强推、不删远端分支；部署仅限白名单测试环境。')+'</details>'+
      field('输出规范',select('outputProfile',['跟随类型（默认规范）','默认规范']), '生成结果摘要、变更说明与验证记录的示例，不写入文件。')+'</fieldset>';
  }

  function formHTML() {
    const parse = field('粘贴任务文本',area('parseInput','粘贴一段说明，或使用本地示例。不会调用模型。',3))+'<div class="cf-actions">'+button('example','使用示例')+button('parse','预览解析（模拟）')+'</div><div class="cf-preview" data-parse hidden></div>';
    const content = field('标题'+required,input('taskTitle','这个任务要做什么？','aria-required="true"'))+field('描述',area('description','补充背景、目标和验收条件'))+field('执行 Prompt',area('prompt','给执行会话的指令（可选）'));
    const attach = note('仅预览文件名，最多 8 个；不选择、读取或上传文件。')+'<div class="cf-actions cf-attach">'+field('附件名称',input('attachment','如：验收说明.md'))+button('attach','添加预览')+'</div><div class="cf-files" data-files></div>';
    const exec = two(field('工作区',input('workspace','工作区名称或示例路径')),field('Agent 预设',select('agentPreset',['跟随工作区','开发','只读分析','通用执行'])))+two(field('权限',select('permissions',['每次确认','只读'])),field('模型',select('model',['跟随预设','示例模型 A','示例模型 B'])))+field('思考档位',select('effort',['跟随预设','低','中','高']));
    const timed = '<p class="cf-banner" data-business-schedule hidden>由任务流排程：在「任务流」里填写计划开始与截止；不会启动定时器。</p><fieldset class="cf-naked" data-group="timer">'+field('运行计划',select('timerMode',['不启用','单次','cron']))+'<div data-slot="once" hidden>'+field('运行时间'+required,input('runAt','','type="datetime-local"'))+'</div><div data-slot="cron" hidden>'+field('cron 表达式'+required,input('cron','0 9 * * 1-5'), '五段：分、时、日、月、周。')+'</div><div data-slot="timerOpts" hidden>'+two(field('次数上限',input('runLimit','','type="number" min="1" step="1" value="1"')),field('时区',select('timezone',['Asia/Shanghai','UTC'])))+'</div></fieldset>';
    return '<form id="tf-compose" novalidate><p class="cf-kicker"><i></i>离线草稿<span>保存到本次演示，不会执行任务</span></p>'+section('parse','AI 解析','从文本预览',parse)+section('content','任务内容','标题必填',content,true)+section('flow','任务流','不使用任务流 · 普通',flowBlock())+section('tags','标签','可添加执行提示','<div data-tags>'+tagRow()+'</div>'+button('add-tag','＋ 添加标签')+note('最多 8 个标签；执行提示与标签一起保存在工作项中。'))+section('files','附件','仅预览',attach)+section('exec','执行设置','跟随工作区',exec)+section('run','运行方式','在同一对话继续',field('会话',select('runMode',['在同一对话继续','每次开启新对话'])))+section('handoff','交接与续跑','未启用',toggle('freeze','冻结快照（模拟）')+field('交接包引用',input('handoffRef','可选；不读取引用路径')))+section('timer','定时运行','不启用',timed)+'<footer class="cf-footer"><span class="cf-status" data-status role="alert"></span><button type="button" class="cf-btn" data-close>取消</button><button class="cf-btn cf-primary" type="submit">创建任务</button></footer></form>';
  }

  let files = [], preview = null, typeDrafts = {};
  const settingNames = ['workspace','agentPreset','permissions','planApproval',...Object.keys(flags)];
  function stash(f,t) {
    typeDrafts[t]=Object.fromEntries(settingNames.map(n=>[n,n==='planApproval'?get(f,n).checked:get(f,n).value]));
  }
  function applyType(f) {
    const t=val(f,'type'), flow=t!=='普通', code=['需求','缺陷'].includes(t), ordinaryExec=typeDrafts['普通'];
    const defaults={workspace:ordinaryExec?.workspace||'', agentPreset:code?'开发':t==='排查'?'只读分析':t==='通用'?'通用执行':'跟随工作区', permissions:t==='排查'?'只读':'每次确认', ...Object.fromEntries(Object.keys(flags).map(k=>[k,'关'])), ...conf.types[t]};
    const values=typeDrafts[t] || defaults;
    for(const n of settingNames) {const el=get(f,n); if(n==='planApproval') el.checked=values[n]; else el.value=values[n];}
    f.dataset.type=t;
    for(const [sel,off] of [['business',!flow],['timer',flow]]) {const g=f.querySelector('[data-group="'+sel+'"]');g.hidden=off;g.disabled=off;}
    f.querySelector('[data-business-schedule]').hidden=!flow;
    f.querySelector('[data-label="related"]').innerHTML='关联需求 ID（可选）';
    for(const k of Object.keys(flags)) get(f,k).disabled=!code||!['commit','push'].includes(k);
    get(f,'permissions').disabled=t==='排查';
    for (const [slot,on] of [['requirement',t==='需求'],['bug',t==='缺陷'],['related',t!=='需求']]) show(f,slot,on);
    for (const [n,on] of [['requirementId',t==='需求'],['bugId',t==='缺陷'],['relatedId',false]]) get(f,n).setAttribute('aria-required',String(on));
    update(f);
  }
  function show(f,slot,on) {
    const area=f.querySelector('[data-slot="'+slot+'"]');area.hidden=!on;
    for (const el of area.querySelectorAll('input,select')) el.disabled=!on;
  }
  function update(f) {
    const t=val(f,'type'), mode=val(f,'timerMode'), flow=t!=='普通';
    show(f,'sourceRef',flow&&val(f,'source')!=='手工');show(f,'once',!flow&&mode==='单次');show(f,'cron',!flow&&mode==='cron');show(f,'timerOpts',!flow&&mode!=='不启用');
    const sum=(id,s)=>txt(f,'[data-summary="'+id+'"]',s);
    const id=t==='需求'?val(f,'requirementId'):t==='缺陷'?val(f,'bugId'):'';
    sum('flow',flow?[t,id,get(f,'planApproval').checked?'计划需审批':'无需计划审批'].filter(Boolean).join(' · '):'不使用任务流 · 普通');
    sum('timer',flow?'由任务流排程':mode);sum('run',val(f,'runMode'));sum('exec',val(f,'agentPreset')+' · '+val(f,'permissions'));
    sum('handoff',get(f,'freeze').checked?'冻结快照（模拟）':val(f,'handoffRef')?'已填交接包引用':'未启用');
    const tags=f.querySelectorAll('[name="tagName"]');sum('tags',Array.from(tags).some(e=>e.value.trim())?Array.from(tags).filter(e=>e.value.trim()).length+' 个标签':'可添加执行提示');sum('files',files.length?files.length+' 个预览':'仅预览');
  }
  function error(f,fieldName,message) {
    const el=typeof fieldName==='string'?get(f,fieldName):fieldName;
    for(let p=el.parentElement;p&&p!==f;p=p.parentElement) if(p.tagName==='DETAILS')p.open=true;
    el.setAttribute('aria-invalid','true');el.setAttribute('aria-describedby','cf-error');
    const status=f.querySelector('[data-status]');status.id='cf-error';status.textContent=message;
    el.focus();el.scrollIntoView({block:'nearest'});return false;
  }
  function clearError(f) {
    for(const el of f.querySelectorAll('[aria-invalid]')) {el.removeAttribute('aria-invalid');el.removeAttribute('aria-describedby');}
    txt(f,'[data-status]','');
  }
  function addFile(f) {
    const name=val(f,'attachment');if(!name)return error(f,'attachment','请先填写要预览的文件名。');
    if(files.length>=8)return error(f,'attachment','最多预览 8 个附件。');
    files.push(name);get(f,'attachment').value='';renderFiles(f);return true;
  }
  function renderFiles(f) {
    f.querySelector('[data-files]').innerHTML=files.map((name,i)=>'<span class="cf-file">'+esc(name)+'<button type="button" data-remove-file="'+i+'" aria-label="移除 '+esc(name)+'">×</button></span>').join('');update(f);
  }
  function parse(f) {
    const raw=val(f,'parseInput');if(!raw)return error(f,'parseInput','请粘贴文本或先使用示例。');
    const lines=raw.split(/\r?\n/).map(s=>s.trim()).filter(Boolean), find = key=>lines.find(s=>s.startsWith(key+'：')||s.startsWith(key+':'))?.slice(key.length+1).trim();
    const typeName=find('类型')||find('任务类型'), apps=(find('应用')||find('涉及应用')||'').split(/[,，、]/).map(v=>v.trim()).filter(Boolean);
    preview={title:find('标题')||lines[0],description:find('描述')||lines.slice(1).join('\n'),prompt:find('执行 Prompt')||find('Prompt')||'',type:types.includes(typeName)?typeName:'',source:find('来源')||'',requirementId:find('需求 ID')||find('需求ID')||'',bugId:find('缺陷 ID')||find('缺陷ID')||'',relatedId:find('关联需求 ID')||find('关联需求ID')||'',apps};
    const rows=[['标题',preview.title],['描述',preview.description],['执行 Prompt',preview.prompt],...Object.entries({类型:preview.type,来源:preview.source,'需求 ID':preview.requirementId,'缺陷 ID':preview.bugId,'关联需求 ID':preview.relatedId,涉及应用:apps.join('、')}).filter(([,v])=>v)];
    const area=f.querySelector('[data-parse]');area.hidden=false;area.innerHTML='<b>解析预览 · 模拟</b><dl>'+rows.map(([k,v])=>'<dt>'+k+'</dt><dd>'+esc(v||'未提取')+'</dd>').join('')+'</dl>'+button('apply','填入空白字段');
  }
  function submit(f) {
    clearError(f);const title=val(f,'taskTitle'),type=val(f,'type'),flow=type!=='普通',demand=type==='需求',bug=type==='缺陷';
    if(!title)return error(f,'taskTitle','请填写任务标题。');
    const idName=demand?'requirementId':bug?'bugId':null,id=idName?val(f,idName):'',req=demand?id:flow?val(f,'relatedId'):'';
    if(idName&&!id)return error(f,idName,'请填写'+(bug?'缺陷':'需求')+' ID。');
    if(id&&!/^[A-Za-z0-9_-]{1,64}$/.test(id))return error(f,idName,'编号须为 1–64 位英文字母、数字、下划线或短横线。');
    if(req&&!/^[A-Za-z0-9_-]{1,64}$/.test(req))return error(f,'relatedId','关联需求编号格式不正确。');
    if(bug&&req&&id===req)return error(f,'relatedId','关联需求 ID 不能与缺陷 ID 相同。');
    const plannedStart=flow?val(f,'plannedStart'):'',deadline=flow?val(f,'deadline'):'';
    if(plannedStart&&deadline&&deadline<plannedStart)return error(f,'deadline','截止时间不能早于计划开始。');
    const tags=[];for(const row of f.querySelectorAll('.cf-tagrow')){const el=row.querySelector('[name="tagName"]'),name=el.value.trim(),hint=row.querySelector('[name="tagHint"]').value.trim();if(!name&&hint)return error(f,el,'请为这条执行提示填写标签名称。');if(name)tags.push({name,hint});}
    let schedule=null;
    if(!flow&&val(f,'timerMode')!=='不启用'){
      const mode=val(f,'timerMode'),at=val(f,'runAt'),cron=val(f,'cron'),limit=Number(val(f,'runLimit'));
      if(mode==='单次'&&!at)return error(f,'runAt','请选择单次运行时间。');
      if(mode==='cron'&&!validCron(cron))return error(f,'cron','请填写有效的五段 cron，如 0 9 * * 1-5。');
      if(!Number.isSafeInteger(limit)||limit<1)return error(f,'runLimit','次数上限须为正整数。');
      schedule={mode,at:mode==='单次'?at:'',cron:mode==='cron'?cron:'',limit,timezone:val(f,'timezone')};
    }
    if(val(f,'attachment')&&!addFile(f))return;
    const data={id:id||undefined,title,type,source:flow?val(f,'source'):'手工',req,assignee:flow?(val(f,'assignee')||'我'):'我',plannedAt:TF.zonedToISO(plannedStart||schedule?.at||'',schedule?.timezone||TF.clock.zone),deadlineAt:TF.zonedToISO(deadline),tag:tags.map(t=>t.name).join('、'),stage:'待规划',description:val(f,'description'),prompt:val(f,'prompt'),parseInput:val(f,'parseInput'),tags,attachments:files.slice(),sourceRef:flow&&val(f,'source')!=='手工'?val(f,'sourceRef'):'',apps:flow?Array.from(f.querySelectorAll('[name="apps"]:checked'),e=>e.value):[],plannedStart,deadline,planApproval:flow&&get(f,'planApproval').checked,delivery:flow?Object.fromEntries(Object.keys(flags).map(k=>[k,val(f,k)])):{},outputProfile:flow?val(f,'outputProfile'):'',runMode:val(f,'runMode'),handoff:{freeze:get(f,'freeze').checked,reference:val(f,'handoffRef')},schedule};
    for(const n of ['workspace','agentPreset','permissions','model','effort']) data[n]=val(f,n);
    const r=TF.add(data);if(!r.ok)return error(f,idName||'taskTitle',r.message);TF.toast('已创建演示任务 '+r.id+'，未启动执行或同步。');
  }
  function validCron(expr) {
    const parts=expr.split(/\s+/), bounds=[[0,59],[0,23],[1,31],[1,12],[0,7]];
    return parts.length===5&&parts.every((part,i)=>part.split(',').every(p=>{
      const m=/^(\*|\d+)(?:-(\d+))?(?:\/(\d+))?$/.exec(p);if(!m)return false;
      const [lo,hi]=bounds[i],start=m[1]==='*'?lo:Number(m[1]),end=m[2]===undefined?start:Number(m[2]);
      return !(m[1]==='*'&&m[2])&&start>=lo&&end>=start&&end<=hi&&(!m[3]||Number(m[3])>0);
    }));
  }
  TF.openCreate=()=>{files=[];preview=null;typeDrafts={};const dlg=TF.dialog('新建任务',formHTML()),f=dlg.querySelector('form');applyType(f);get(f,'taskTitle').focus();};
  document.addEventListener('submit',e=>{if(e.target.id!=='tf-compose')return;e.preventDefault();submit(e.target);});
  document.addEventListener('input',e=>{const f=e.target.closest('#tf-compose');if(!f)return;clearError(f);if(e.target.name==='parseInput'){preview=null;f.querySelector('[data-parse]').hidden=true;}if(e.target.tagName!=='SELECT')update(f);});
  document.addEventListener('change',e=>{const f=e.target.closest('#tf-compose');if(!f)return;clearError(f);if(e.target.name==='type'){f.dataset.typeEdited='true';stash(f,f.dataset.type);applyType(f);}else {if(e.target.name==='source')f.dataset.sourceEdited='true';if(e.target.name==='apps')f.dataset.appsEdited='true';update(f);}});
  document.addEventListener('click',e=>{
    const b=e.target.closest('[data-cf],[data-remove-file]'),f=b?.closest('#tf-compose');if(!f)return;clearError(f);
    if(b.hasAttribute('data-remove-file')){files.splice(Number(b.dataset.removeFile),1);renderFiles(f);return;}
    if(b.dataset.cf==='example'){if(val(f,'parseInput')){parse(f);return;}get(f,'parseInput').value='标题：退款前展示可退金额\n描述：让客服在确认退款前看到可退额度。\n执行 Prompt：梳理展示逻辑、异常边界和验收条件。\n类型：需求\n需求 ID：REQ-24017\n来源：手工\n应用：订单服务';parse(f);}
    if(b.dataset.cf==='parse')parse(f);
    if(b.dataset.cf==='apply'&&preview){
      for(const [k,n] of [['title','taskTitle'],['description','description'],['prompt','prompt']]) if(!val(f,n))get(f,n).value=preview[k];
      if(preview.type&&preview.type!=='普通'&&val(f,'type')==='普通'&&!f.dataset.typeEdited){stash(f,'普通');get(f,'type').value=preview.type;applyType(f);}
      const t=val(f,'type');if(t!=='普通'&&(!preview.type||preview.type===t)){
        if(!f.dataset.sourceEdited&&val(f,'source')==='手工'&&Object.hasOwn(conf.sources,preview.source)&&conf.sources[preview.source])get(f,'source').value=preview.source;
        const ids=t==='需求'?['requirementId']:t==='缺陷'?['bugId','relatedId']:['relatedId'];for(const n of ids)if(!val(f,n))get(f,n).value=preview[n];
        if(!f.dataset.appsEdited)for(const app of f.querySelectorAll('[name="apps"]'))if(preview.apps.includes(app.value))app.checked=true;f.querySelector('[data-sec="flow"]').open=true;
      }
      update(f);f.querySelector('[data-sec="content"]').open=true;txt(f,'[data-status]','已填入空白字段，原有输入未替换。');
    }
    if(b.dataset.cf==='add-tag'){const list=f.querySelector('[data-tags]');if(list.children.length>=8){txt(f,'[data-status]','最多添加 8 个标签。');return;}list.insertAdjacentHTML('beforeend',tagRow());list.lastElementChild.querySelector('input').focus();}
    if(b.dataset.cf==='drop-tag'){b.closest('.cf-tagrow').remove();update(f);}
    if(b.dataset.cf==='attach')addFile(f);
  });
})();