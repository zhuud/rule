(() => {
'use strict';
const initial = [
 ['REQ-12345','订单退款前展示可退金额','需求','PM','待计划审批','周宁','10:30','订单','REQ-12345',0,3,'approval','plan','spec@2','spec@2'],
 ['REQ-12288','订单列表支持按退款状态筛选','需求','PM','实施中','周宁','09:00','订单','REQ-12288',3,5],
 ['BUG-778','退款筛选切换分页后条件丢失','缺陷','PM','待推送审批','林澈','11:40','订单','REQ-12288',2,2,'approval','push','a1b2c3d','a1b2c3d'],
 ['FS-204','准备灰度验收清单','通用','飞书','待补充','林澈','14:00','验收','',0,2,'question','context','spec@1','spec@1'],
 ['REQ-12310','选择交易报表的导出范围','需求','PM','待选择','周宁','15:00','报表','REQ-12310',0,2,'decision','scope','spec@1','spec@1'],
 ['OPS-62','查明重试请求引发的耗时波动','排查','手工','已完成','陈黎','08:40','稳定性','',2,2],
 ['LOCAL-8','整理本周发布记录','普通','手工','待规划','周宁','+1 00:30','文档','',0,0],
 ['OPS-53','核对归档导出的记录数','排查','手工','已失败','陈黎','-1 17:00','报表','',1,2],
 ['BUG-791','修复对账导出中的空列','缺陷','PM','审批已失效','林澈','-1 23:00','报表','REQ-12310',1,2,'approval','push','b32e79a','ce9110d','+0 10:00']
];
const zones=['Asia/Shanghai','UTC','America/Los_Angeles'];
const clock={zone:zones[0],now:()=>Date.now()};
const fmtCache=new Map();
function partsOf(ms,zone){let f=fmtCache.get(zone);if(!f){f=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});fmtCache.set(zone,f);}const p=Object.fromEntries(f.formatToParts(new Date(ms)).map(x=>[x.type,x.value]));return {day:p.year+'-'+p.month+'-'+p.day,hm:p.hour+':'+p.minute,utc:Date.UTC(+p.year,p.month-1,+p.day,+p.hour,+p.minute,+p.second)};}
function shiftDay(day,n){const [y,m,d]=day.split('-').map(Number);return new Date(Date.UTC(y,m-1,d+n)).toISOString().slice(0,10);}
function zonedToISO(local,zone=clock.zone){const m=/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})$/.exec(String(local||''));if(!m)return '';const wall=Date.UTC(+m[1],m[2]-1,+m[3],+m[4],+m[5]);let ms=wall;for(let k=0;k<3;k++)ms=wall-(partsOf(ms,zone).utc-ms);return new Date(ms).toISOString();}
function dayOf(iso,zone=clock.zone){return iso?partsOf(Date.parse(iso),zone).day:'';}
function today(zone=clock.zone){return partsOf(clock.now(),zone).day;}
function timeLabel(i,zone=clock.zone){const at=i?.plannedAt;if(!at)return '未排程';const p=partsOf(Date.parse(at),zone),t=today(zone);return p.day===t?p.hm:p.day===shiftDay(t,-1)?'昨天 '+p.hm:p.day===shiftDay(t,1)?'明天 '+p.hm:p.day.slice(5)+' '+p.hm;}
const seedAt=spec=>{if(!spec)return '';const m=/^(?:([+-]\d+) )?(\d{2}:\d{2})$/.exec(spec);return m?zonedToISO(shiftDay(today(),Number(m[1]||0))+'T'+m[2]):'';};
const items=initial.map(([id,title,type,source,stage,assignee,time,tag,req,done,total,kind,gate,bound,current,deadline],n)=>({id,taskNumber:id,title,type,source,stage,assignee,plannedAt:seedAt(time),deadlineAt:seedAt(deadline),tag,req,done,total,paused:false,version:current||'spec@1',interaction:kind?{kind,gate,bound,status:bound!==current?'stale':'pending',wait:140-n*7,round:1}:null,requests:[],history:[]}));
const views={},esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const get=id=>items.find(i=>i.id===id);
const pending=()=>items.filter(i=>i.interaction?.status==='pending');
const stageCol=i=>i.stage==='已完成'?'已完成':i.stage==='已失败'?'已失败':i.stage==='待规划'||i.stage==='已排程'?'待规划':i.paused||i.interaction?.status==='pending'||/失效|阻塞|澄清|等待|待补/.test(i.stage)?'待办':'进行中';
function go(path){ if(location.hash.slice(1)===path) render(); else location.hash=path; }
function toast(text){const el=document.querySelector('#notice');el.textContent=text;el.hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>el.hidden=true,3500);}
function close(){const d=document.querySelector('#dialog');if(d.open)d.close();}
function dialog(title,html){close();const d=document.querySelector('#dialog');document.querySelector('#dialog-title').textContent=title;document.querySelector('#dialog-body').innerHTML=html;d.showModal();return d;}
function render(){const [page='board',raw='']=(location.hash.slice(1)||'board').split('/');let key;try{key=decodeURIComponent(raw)}catch{key=''};close();const main=document.querySelector('#main');if(!main)return; const fn=views[page];main.innerHTML=fn?fn(key):'<section class="page-pad"><h1>找不到这个页面</h1><a href="#board">返回看板</a></section>';main.scrollTop=0;document.querySelectorAll('[data-home]').forEach(b=>b.setAttribute('aria-current',b.dataset.home===page?'page':'false'));const c=document.querySelector('#pending-count');if(c)c.textContent=String(pending().length);document.title=({board:'看板',flow:'需求流程',inbox:'待我处理',item:get(key)?.title,settings:'设置',messages:'飞书消息预览'}[page]||'任务流')+' · 任务流原型';}
function decide(id,verb,value=''){const i=get(id),x=i?.interaction;if(!x||x.status!=='pending')return {ok:false,message:'这条请求已处理或已失效。'};if(i.paused)return {ok:false,message:'任务已暂停，继续任务后再处理。'};if(x.bound!==i.version){x.status='stale';i.stage='审批已失效';render();return {ok:false,message:'版本已变化，旧请求已作废。'};}const allowed=x.kind==='approval'?['approve','reject']:['answer'];if(!allowed.includes(verb)||verb!=='approve'&&!String(value).trim())return {ok:false,message:'请填写答复或拒绝原因。'};x.status=verb==='reject'?'rejected':verb==='approve'?'approved':'answered';x.answer=String(value);i.stage=verb==='reject'?'待修订':x.gate==='push'?'交付待执行':x.gate==='plan'?'实施中':'分析中';i.history.push(verb==='reject'?'已退回：'+x.answer:verb==='approve'?'已批准 '+x.bound+'；未调用任何外部系统':'已提交答复：'+x.answer);render();return {ok:true,message:i.history.at(-1)};}
function nextVersion(i){const m=/^spec@(\d+)$/.exec(i.version);if(m)return 'spec@'+(Number(m[1])+1);let sha;do sha=Math.floor(Math.random()*0xfffffff).toString(16).padStart(7,'0');while(sha===i.version);return sha;}
function reRequest(id){const i=get(id),x=i?.interaction;if(!x||x.kind!=='approval')return {ok:false,message:'只有审批可以重新申请。'};if(i.paused)return {ok:false,message:'任务已暂停，继续任务后再处理。'};const stale=x.status==='stale'||x.status==='pending'&&x.bound!==i.version;if(!stale&&x.status!=='rejected')return {ok:false,message:'当前请求仍有效，无需重新申请。'};if(x.status==='rejected'){const old=i.version;i.version=nextVersion(i);i.history.push('按退回意见修订：'+old+' → '+i.version+'（模拟）。');}else if(x.status==='pending')x.status='stale';i.requests.push({...x});i.interaction={kind:x.kind,gate:x.gate,bound:i.version,status:'pending',wait:0,round:(x.round||1)+1};i.stage=x.gate==='push'?'待推送审批':'待计划审批';i.history.push('第 '+i.interaction.round+' 轮申请：绑定 '+i.version+'，旧请求（'+x.bound+'）不可再批准。');render();return {ok:true,message:'已针对 '+i.version+' 发起新申请，等待你的决定。'};}
function add(fields){let n=items.length+1;while(get('LOCAL-'+n))n++;const id=String(fields.id||'LOCAL-'+n).trim();if(!/^[A-Za-z0-9_-]{1,64}$/.test(id)||get(id))return {ok:false,message:'编号格式不正确或已存在。'};const i={id,taskNumber:id,title:'',type:'普通',source:'手工',stage:'待规划',assignee:'我',plannedAt:'',deadlineAt:'',tag:'',req:'',done:0,total:0,paused:false,version:'spec@1',interaction:null,requests:[],history:[],...fields,id};items.unshift(i);close();go('item/'+encodeURIComponent(id));return {ok:true,id};}
window.TF={items,views,get,esc,go,toast,render,dialog,close,decide,reRequest,add,pending,stageCol,clock,zones,zonedToISO,dayOf,today,shiftDay,timeLabel};
window.addEventListener('hashchange',render);document.addEventListener('DOMContentLoaded',render);document.addEventListener('click',e=>{const b=e.target.closest('[data-nav],[data-new],[data-close]');if(!b)return;if(b.hasAttribute('data-close'))close();else if(b.hasAttribute('data-new'))window.TF.openCreate?.();else if(b.dataset.nav)go(b.dataset.nav);});
})();