'use strict';
const $ = id => document.getElementById(id);
const page = $('page'), modal = $('modal');
const groups = {all:'全部|All',speech:'语音与翻译|Speech & translation',agents:'推理与编程|Reasoning & code',web:'搜索与操作|Search & actions',image:'图像处理|Imaging',tools:'其他工具|Other tools'};
const screens = {catalog:['模型目录|Catalog','layout-grid'], queue:['下载队列|Downloads','arrow-down-to-line'],
  local:['本机模型|Local models','boxes'], roles:['工位配置|Assignments','sliders-horizontal'], cleanup:['清理建议|Cleanup review','list-checks']};
const tiers = {core:['推荐|Recommended','mint'],extra:['可选|Optional','blue'],heavy:['高占用|Heavy','amber'],gated:['需授权|Gated','amber']};
const roles = {stream:'流式语音识别|Streaming ASR',fasttext:'实时字幕翻译|Live translation',text:'高质量翻译|Translation',
  route:'任务决策|Task routing',rerank:'搜索精排|Reranking',research:'深度研究|Research',browser:'网页操作|Browser agent',
  read:'英文语音合成|English TTS',upscale:'图片超分|Upscaling',lightweb:'轻量网页操作|Light browser',code:'编程 Agent|Coding agent',live:'同声传译|Interpreting'};
const notes = {
  asr:'用于中英文流式识别。当前包为 Transformers 权重，不包含重复的 NeMo 和 GGUF 版本。|Streaming Mandarin and English recognition. Transformers weights only, without duplicate NeMo or GGUF formats.',
  translate4:'社区量化，包含视觉投影组件。适合测试字幕翻译和图片翻译，需要配合流式语音识别。|Community quantization with a vision projector. Pair with streaming ASR for captions.',
  translate12:'文字翻译与图片翻译。先用 Windows 本地文字识别提取原文，校对后由 12B 翻译。|Text translation and image translation with editable local Windows OCR before 12B inference.',
  decision:'专用分类与路由模型，需匹配 NVFP4 推理引擎和决策接口，不适合作为常驻聊天模型。|Specialized routing and classification. Requires a compatible NVFP4 runtime and decision adapter.',
  rank:'按查询重新排列候选文本，不替代 Granite 向量库。仅限非商业用途。|Reorders passages by query relevance without replacing Granite. Non-commercial only.',
  research:'基于输入的资料分析问题，不自动联网。|Analyzes the supplied sources offline.',
  web4:'基于网页截图生成浏览器操作。仅下载模型，不启动浏览器自动化。|Generates actions from browser screenshots. This download does not enable automation.',
  web2:'2B 轻量版本，与 4B 可独立下载。仍需要浏览器适配。|Compact alternative to 4B. Requires a browser integration.',
  drama:'社区剪枝蒸馏版，针对英语和日语。包含 audio.cpp 补丁，下载后需另行编译，不覆盖 Fish 音色。|Community model for English and Japanese. Requires a patched audio.cpp build. Existing Fish voices stay intact.',
  flash:'用于快速预览和批量超分。包含 2B 权重与 VAE，保留原有的高质量 4B 模型。|Quick previews and batch upscaling. Includes the 2B weights and VAE. Preserves the original 4B model.',
  cascade:'社区混合量化。单权重超过 16 GiB，需要内存卸载和新版 llama.cpp，建议独占测试。|Community mixed quantization. Exceeds 16 GiB. Requires CPU offload and recent llama.cpp.',
  livoice:'中英日韩流式同传，显存紧张。先在模型页完成授权，再用本机 Hugging Face CLI 登录。网页不收集密钥。|Streaming interpretation in four languages. High VRAM demand. Request access on the model page and sign in via the local Hugging Face CLI.'
};
const statuses = {new:'未下载|New',queued:'排队中|Queued',checking:'校验中|Verifying',loading:'下载中|Downloading',
  failed:'下载失败|Failed',ready:'已校验|Verified',retry:'正在重试|Retrying',paused:'已暂停|Paused',pausing:'暂停中|Pausing',verify:'待校验|Unverified'};
const errors = {network:'网络异常，已保留进度|Network interrupted. Progress saved.', access:'访问受限，请查看模型页授权并在本机登录 Hugging Face|Access denied. Check the license and local Hugging Face sign-in.',
  disk:'空间不足，需保留 10 GiB 空间|Insufficient space. Keep 10 GiB free.', hash:'校验失败，异常分片已隔离，可重新下载|Invalid hash. Partial file quarantined. Retry to download again.',
  io:'文件写入失败，请检查磁盘和权限|Disk operation failed. Check free space and permissions.',
  range:'服务器或代理未正确响应续传，请更换网络后重试|Resume not accepted. Check the connection or proxy.',
  size:'文件大小不匹配，请重试|File size mismatch. Retry.', conflict:'已有同名文件冲突，未覆盖，请检查目录|File conflict. Check the directory. Nothing overwritten.',
  session:'会话已失效，请刷新页面|Session expired. Reload this page.', store:'无法读取终端配置|Local store unavailable.',
  redirect:'来源不在允许的下载域名中|Download domain not allowed.', changed:'配置已变更，请重新检查|Assignments changed. Refresh first.',
  upstream:'来源文件暂不可用，请查看模型仓库|Pinned file unavailable. Check the upstream repository.', profile:'本地模型不可用，请检查模型文件和档案|Local profile unavailable. Check the files and settings.'};
const brand = {openai:'openai',NVIDIA:'nvidia',Google:'google','Jina AI':'jina',Ai2:'ai2','Fish Audio':'fish',Kandinsky:'kandinsky',Tencent:'tencent',
  bonsai:'prism',muse15:'meta',granite:'ibm',whisper:'openai',cohere2:'cohere',fish:'fish',zonos:'zyphra',atd:'fish',deformer:'meta',image:'kandinsky',video:'kandinsky',seamless:'meta',gemma:'google',jina2:'jina'};
let lang, token, catalog=[], view='catalog', group='all', filter='', state, local, gpu, messageTimer, pollTimer, busy=false, connected=true, stopped=false;
const chosen = new Set();
const t = text => text.split('|')[lang==='zh-CN'?0:1] || text.split('|')[0];
const esc = text => String(text??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const fmt = n => n>=2**30 ? (n/2**30).toFixed(2)+' GiB' : n>=2**20 ? (n/2**20).toFixed(1)+' MiB' : Math.ceil(n/1024)+' KiB';
const gb = n => (n/2**30).toFixed(1)+' GiB';
const icon = name => `<i data-lucide="${name}" aria-hidden="true"></i>`;
const draw = () => lucide.createIcons();
const button = (act,ic,label,style='',compact=false,disabled=false) => `<button class="${style} ${compact?'icon':''}" data-do="${act}" title="${t(label)}" aria-label="${t(label)}" ${disabled?'disabled':''}>${ic?icon(ic):''}${compact?'':t(label)}</button>`;
const tag = (label,style='',ic='') => `<span class="tag ${style}">${ic?icon(ic):''}${t(label)}</span>`;
const job = m => state.jobs[m.key];
const active = j => ['queued','checking','loading','retry','pausing'].includes(j.state);
const canStart = m => !active(job(m)) && job(m).state!=='ready';
const remaining = m => job(m).total-job(m).done;
const pending = () => catalog.filter(m=>job(m).state!=='new');
const selected = () => catalog.filter(m=>chosen.has(m.key)&&canStart(m));
const src = m => 'https://huggingface.co/'+m.repo;
const link = (url,label) => `<a target="_blank" rel="noopener noreferrer" href="${esc(url)}">${icon('external-link')}${t(label)}</a>`;
const spinner = () => `<div class="empty">${icon('loader')}${t('读取本机清单…|Reading local inventory…')}</div>`;
function identity(m,small,click=false) {
  const logo=brand[m.org]||brand[m.key];
  const label=click?`<button class="name" data-do="detail:${m.key}">${esc(m.name)}</button>`:`<b class="name">${esc(m.name)}</b>`;
  return `<div class="model"><div class="brandpic ${logo?'':'fallback'}">${logo?`<img src="/static/brands/${logo}.png" alt="">`:icon('box')}</div><div>${label}<span class="sub">${esc(small)}</span></div></div>`;
}
function notice(str) {
  clearTimeout(messageTimer); $('message').textContent=str;$('message').hidden=false;
  messageTimer=setTimeout(()=>$('message').hidden=true,4200);
}
async function api(path,data) {
  const config={headers:{'X-Jui-Center':'1'}};
  if(data){config.method='POST';config.body=JSON.stringify(data);config.headers['Content-Type']='application/json';config.headers['X-Jui-Session']=token}
  const res=await fetch('/api/'+path,config);
  const value=await res.json();
  if(!res.ok) throw new Error(t(value.error==='busy'?'有下载任务正在排队或执行，请先暂停|Pause active downloads before closing.':errors[value.error]||'操作未完成，请刷新重试|Request failed. Refresh and retry.'));
  return value;
}
function navigation() {
  document.documentElement.lang=lang;
  document.title=t(screens[view][0])+' · JuiAI';
  const amounts={catalog:catalog.length,queue:pending().filter(m=>job(m).state!=='ready').length,local:local?.items.filter(x=>x.detected).length,cleanup:local?.items.filter(x=>['soulx','jina2'].includes(x.key)&&x.detected).length};
  $('nav').innerHTML=Object.entries(screens).map(([key,[name,ic]])=>
    (key==='catalog'?`<small>${t('模型中心|Model center')}</small>`:key==='roles'?`<small>${t('管理|Manage')}</small>`:'')+
    `<button data-do="view:${key}" class="${view===key?'selected':''}">${icon(ic)}${t(name)}${amounts[key]?`<span class="count">${amounts[key]}</span>`:''}</button>`).join('');
  $('top').innerHTML=`<div class="row">${icon('panels-top-left')}${t('模型中心|Model center')}<span class="crumb">${icon('chevron-right')}</span><span class="trail">${t(screens[view][0])}</span></div><div class="row"><span class="status ${connected?'':'error'}">${connected?t('本地已连接|Local online'):t('已断开|Offline')}</span><span class="sep"></span>${button('refresh','refresh-cw','刷新|Refresh','ghost',true)}${button('lang','languages','EN|中文','ghost')}${button('stop','power','关闭模型中心|Stop model center','ghost',true)}</div>`;
}
function devices() {
  const metric=(ic,head,n,d,caption,style)=>`<div class="metric"><div class="row">${icon(ic)}${head}</div><progress value="${n}" max="${d}" class="${style}"></progress><div>${caption}</div></div>`;
  $('resources').innerHTML=(gpu?metric('cpu',t('GPU 0 · 专用显存|GPU 0 · VRAM'),gpu[0]-gpu[1],gpu[0],gb((gpu[0]-gpu[1])*2**20)+' / '+gb(gpu[0]*2**20),'gpu'):'')+
    metric('hard-drive',t('D 盘 · 模型存储|Drive D · Storage'),state.capacity-state.free,state.capacity,t('剩余 |Available ')+gb(state.free),state.free<50*2**30?'low':'');
}
function title(sub,actions=''){
  return `<div class="between title"><div><h1>${t(screens[view][0])}</h1><p>${sub}</p></div><div class="actions" id="main-actions">${actions}</div></div>`;
}
function buttons(){
  const n=selected().length, visible=catalog.filter(x=>match(x)&&canStart(x)).length;
  return button('core','list-checks','选中推荐|Select recommended')+
    button('batch','download',n?`下载所选 (${n})|Download (${n})`:(group==='all'&&!filter?'下载全部|Download all':'下载当前列表|Download listed'),'primary',false,!n&&!visible);
}
const integrated = m => local?.items.some(item=>item.key===m.key && item.detected);
function status(m){
  const j=job(m);
  if(j.state==='ready' && integrated(m)) return tag('已接入终端|In Terminal','mint');
  if(j.state==='loading'||j.state==='checking'){
    const pct=Math.floor(j.done/j.total*100);
    return `<div class="inline">${j.state==='checking'?t(statuses.checking):pct+'%'}<progress value="${j.done}" max="${j.total}"></progress></div>`;
  }
  if(j.state!=='new')return tag(statuses[j.state],({ready:'mint',failed:'bad',paused:'amber'})[j.state]||'blue');
  return tag(...tiers[m.tier],m.tier==='core'?'sparkles':m.tier==='gated'?'lock-keyhole':'');
}
function controls(m){
  const j=job(m), [action,ic,label]=active(j)?['pause','pause','暂停下载|Pause']:j.state==='ready'?['path','folder-open','复制保存路径|Copy folder path']:
    ({paused:['resume','play','继续下载|Resume'],failed:['resume','rotate-cw','重试|Retry'],verify:['resume','shield-check','校验|Verify']})[j.state]||['start','download','下载|Download'];
  return `<div class="row right">${button(action+':'+m.key,ic,label,'get',true,j.state==='pausing')}${button('detail:'+m.key,'chevron-right','模型详情|Details','ghost',true)}</div>`;
}
const match=m=>(group==='all'||m.group===group)&&[m.name,m.org,m.variant,m.role&&t(roles[m.role]),t(groups[m.group])].join(' ').toLowerCase().includes(filter.toLowerCase());
function table(){
  const list=catalog.filter(match), actionable=list.filter(canStart);
  const n=actionable.filter(m=>chosen.has(m.key)).length;
  $('results').innerHTML=`<div class="table"><div class="tr th"><label class="check"><input type="checkbox" id="all" aria-label="${t('全选当前列表|Select visible')}" ${actionable.length&&n===actionable.length?'checked':''} ${actionable.length?'':'disabled'}></label>
    <span>${t('模型名称|Model')} (${list.length})</span><span>${t('用途|Task')}</span><span>${t('下载大小|Size')}</span><span>${t('状态|Status')}</span><span class="end">${t('操作|Actions')}</span></div>${list.map(m=>`<div class="tr ${chosen.has(m.key)?'chosen':''}" data-row="${m.key}"><label class="check"><input type="checkbox" data-select="${m.key}" aria-label="${esc(m.name)}" ${canStart(m)?'':'disabled'} ${chosen.has(m.key)?'checked':''}></label>${identity(m,m.org+' · '+m.variant,true)}<span class="role">${t(roles[m.role])}</span><span class="num">${fmt(job(m).total)}</span><div>${status(m)}</div>${controls(m)}</div>`).join('')}${list.length?'':empty('没有匹配的模型|No matching models')}</div>`;
  $('all').indeterminate=n>0&&n<actionable.length;
  $('main-actions').innerHTML=buttons();
}
function tools(){
  return `<div class="between tools"><div class="tabs">${Object.keys(groups).filter(k=>k!=='tools'||view==='local').map(k=>button('tab:'+k,'',groups[k],group===k?'active':'')).join('')}</div><label class="search">${icon('search')}<input id="q" autocomplete="off" type="search" value="${esc(filter)}" placeholder="${t('搜索模型或开发者|Find a model or lab')}" aria-label="${t('搜索|Search')}"></label></div></div><div id="results"></div>`;
}
function empty(text){return `<div class="empty">${icon('inbox')}${t(text)}</div>`}
function queuePage(){
  const order=m=>active(job(m))?job(m).position:job(m).state==='ready'?200:100;
  const list=pending().sort((a,b)=>order(a)-order(b));
  page.innerHTML=title(t('串行下载 · 断点续传 · 文件校验|Sequential transfers · Resumable · Verified files'),
    (list.some(m=>active(job(m)))?button('hold','pause','全部暂停|Pause all'):'')+(list.some(canStart)?button('continue','play','继续全部|Resume all','primary'):''))
   +`<div class="table">${list.map(m=>{
     const j=job(m), pct=(100*j.done/j.total).toFixed(1);
     return `<div class="job"><div class="between">${identity(m,j.file||m.variant,true)}<div class="row">${tag(statuses[j.state],j.state==='failed'?'bad':j.state==='ready'?'mint':'blue')}${controls(m)}</div></div><progress max="${j.total}" value="${j.done}"></progress><div class="between muted"><span>${fmt(j.done)} / ${fmt(j.total)} · ${pct}%</span><span>${j.speed?fmt(j.speed)+'/s · '+Math.max(0,Math.ceil(remaining(m)/j.speed))+' s':j.position?'#'+j.position:''}</span></div>${j.error?`<div class="error">${t(errors[j.error]||'请重试|Please retry')}</div>`:''}${j.state==='ready'?`<span class="sub">${t(integrated(m)?'已接入终端 · 本地运行|Terminal · Local Studio':'权重就绪 · 尚未接入推理|Weights verified · Runtime integration pending')}</span>`:''}</div>`;
   }).join('')||empty('暂无下载任务|No downloads')+`<div class="empty">${button('view:catalog','layout-grid','浏览模型|Browse models')}</div>`}</div>`;
}
function localTable(){
  const all=local.items.filter(x=>x.detected).concat(catalog.filter(m=>job(m).state==='ready'&&!integrated(m)).map(m=>({...m,size:job(m).total,fresh:true})));
  const defaultIds={bonsai:'main',firered:'asr',cohere2:'asr',fish:'tts',muse15:'vision'};
  $('results').innerHTML=`<div class="table">${all.filter(match).map(m=>{
    const isDefault=defaultIds[m.key]&&local.bindings[defaultIds[m.key]]?.startsWith(m.name.split(' ')[0]);
    return `<div class="block between">${identity(m,t(groups[m.group])+' · '+(m.size?fmt(m.size):'—'))}
    <div class="actions">${m.fresh?tag('待接入|Files only','blue'):['jina2','soulx'].includes(m.key)?tag('旧测试|Legacy test','amber'):isDefault?tag('已绑定|Assigned','mint'):tag('已检测|Detected')}
    ${button('path:'+m.key,'copy','复制路径|Copy path','ghost',true)}</div></div>`;
  }).join('')||empty('没有匹配的模型|No matches')}</div>`;
}
function rolePage(){
  const b=local.bindings;
  const rows=[['speech','cohere2','Cohere Transcribe 2.0','语音识别|Speech recognition',b.asr],
    ['muse','muse15','Muse Glimmer 1.5','代码、推理复核、视觉|Code, reasoning and vision',['code','reasoning','vision'].map(k=>b[k]||t(k==='vision'?'未绑定|Unset':'继承主脑|Main')).join(' / ')]];
  page.innerHTML=title(t('全局默认 · 仅影响新任务，保留工作区和 Agent 单独绑定|Global defaults · New tasks only. Workspace and agent overrides are preserved.'))+
    `<div class="table"><div class="block"><div class="line">${tag('当前主脑|Main','mint')}${esc(b.main)}<span class="sep"></span>${tag('语音输出|Voice','blue')}${esc(b.tts)}</div></div>
    ${rows.map(([id,key,name,role,now])=>`<div class="block between"><div>${identity({key,name},t(role))}<div class="sub">${t('当前：|Current: ')}${esc(now)}</div></div>
      ${local.presets[id]==='active'?tag('已启用|Active','mint'):local.presets[id]==='undo'?button('preset:'+id,'undo-2','恢复原配置|Restore previous'):button('preset:'+id,'arrow-right-left','切换到此模型|Switch model','',false,!local.items.find(x=>x.key===key)?.detected)}</div>`).join('')}</div>
    <h2 class="headline">OpenAI API</h2><div class="table">${local.cloud.map(m=>`<div class="block between">${identity({...m,key:'openai'},m.id)}<div class="actions">${tag(!m.present?'未添加|Not added':m.enabled?'已添加|Added':'已禁用|Disabled',m.enabled?'mint':'amber') }${button('copy:'+m.id,'copy','复制模型 ID|Copy model ID','ghost',true)}</div></div>`).join('')}</div>
    <p class="muted">${t('档案沿用现有连接，未测试账号权限。调用云端 API 可能产生费用。|Existing connection. Access has not been tested. Cloud calls may incur charges.')}</p>`;
}
function cleanup(){
  const suggestions=[
    ['soulx','旧数字人测速项目，当前 3D 页面使用 ARDY、LAM 和 StreamTalk。删除会影响旧 FlashHead 试验。|Old avatar trial. Current stage uses ARDY, LAM and StreamTalk. Removing it breaks the legacy FlashHead test.'],
    ['jina2','用于旧检索对比。当前记忆和搜索排序使用 IBM Granite，移除后不能复跑 v2 基准。|Used by old retrieval tests. Current ranking uses IBM Granite. Removal breaks v2 comparisons.'],
    ['qwen38','智能调度仍可能用它写代码。先切换到 Muse 并验证 OpenCode，确认不需要专用版本再考虑。|Smart routing may use it for code. Try Muse in OpenCode and verify first. Keep it if you need this variant.']];
  const rows=suggestions.map(([id,note])=>[local.items.find(x=>x.key===id),note]).filter(([i])=>i?.detected);
  const bytes=rows.reduce((sum,[i])=>sum+(i.key==='qwen38'?0:i.size),0);
  page.innerHTML=title(t('仅供手动复核 · 不含删除功能|Manual review only · No files are removed'))+
   `<div class="table"><div class="block between"><b>${t('旧测试目录合计|Legacy test folders')}</b><b>${gb(bytes)}</b></div>
    ${rows.map(([m,note])=>`<div class="block"><div class="between">${identity(m,fmt(m.size))}${m.key==='qwen38'?tag(local.qwen_bound?'正在绑定|Assigned':'建议暂留|Keep for now','amber'):tag('可复核|Review','blue')}</div>
     <p>${t(note)}</p><div class="between"><span class="path">${esc(m.path)}</span>${button('path:'+m.key,'copy','复制路径|Copy path','ghost',true)}</div></div>`).join('')}</div>
     <p class="muted">${t('目录大小不含虚拟环境和缓存。Bonsai、语音素材、记忆库及共享运行环境不在清理范围。|Sizes exclude virtual environments and caches. Bonsai, voice references, memories and shared runtimes are excluded.')}</p>`;
}
function render(){
  navigation();devices();
  if(view==='catalog'){
    page.innerHTML=title(t('可下载 |Available: ')+catalog.length+t(' 个模型  ·  | models  ·  ')+gb(catalog.reduce((n,m)=>n+remaining(m),0))+t(' 待下载| remaining'))+tools();
    table();
  }else if(view==='queue')queuePage();
  else if(!local)page.innerHTML=spinner();
  else if(view==='local'){
    page.innerHTML=title(t('本机文件检测 · 不代表已完成推理测试|Local file checks · Not inference tests'))+tools();
    localTable();
  }else if(view==='roles')rolePage();
  else cleanup();
  draw();
}
function dialog(title,body,actions){
  modal.innerHTML=`<div class="block between"><h2>${title}</h2>${button('close','x','关闭|Close','ghost',true)}</div><div class="block">${body}</div><div class="block actions right">${actions}</div>`;
  if(!modal.open)modal.showModal();modal.scrollTop=0;draw();
}
function detail(m) {
  const j=job(m);
  dialog(esc(m.name),`<div class="between">${identity(m,m.org+' · '+m.variant)}${status(m)}</div><p>${t(notes[m.key])}</p>
    <dl><dt>${t('来源|Source')}</dt><dd>${esc(m.repo)}</dd><dt>${t('固定版本|Revision')}</dt><dd>${m.rev.slice(0,12)}</dd>
    <dt>${t('许可|License')}</dt><dd>${m.license==='other'?t('见模型仓库|See model card'):esc(m.license)}</dd><dt>${t('保存位置|Folder')}</dt><dd class="path">${esc(m.path)}</dd></dl>
    <details><summary>${t('文件清单|Files')} (${m.files.length}) · ${fmt(j.total)}</summary>${m.files.map(f=>`<div class="between file"><span title="${f.hash}">${esc(f.name)}</span><span class="num">${fmt(f.size)}</span></div>`).join('')}</details>
    <p>${t('仅下载并校验文件。推理环境和工位适配需另行完成。|Downloads and verifies files only. Runtime integration is separate.')}</p>`,
  link(src(m),'模型仓库|Repository')+button('path:'+m.key,'copy','复制路径|Copy path','ghost',true)+(canStart(m)?button('start:'+m.key,'download',j.state==='new'?'下载|Download':'继续并校验|Resume & verify','primary'):''));
}
let confirmIds=[];
function confirmDownload(list){
  if(!list.length)return;
  confirmIds=list.map(m=>m.key);
  const bytes=list.reduce((v,m)=>v+remaining(m),0);
  const free=state.free-bytes-catalog.filter(m=>active(job(m))).reduce((v,m)=>v+remaining(m),0);
  dialog(t('确认下载|Confirm downloads'),list.map(m=>`<div class="between file"><span>${esc(m.name)} · <a class="ghost" href="${src(m)}" target="_blank" rel="noreferrer">${esc(m.license)} ${icon('external-link')}</a></span><span class="num">${fmt(remaining(m))}</span></div>`).join('')+
    `<dl><dt>${t('本次下载|Download')}</dt><dd>${list.length} · ${fmt(bytes)}</dd><dt>${t('预计剩余|Free afterwards')}</dt><dd>${gb(free)}</dd><dt>${t('保存位置|Location')}</dt><dd class="path">${esc(window.modelRoot)}</dd></dl>
    <p>${t('模型仅下载到独立目录，不覆盖原模型，不自动安装或运行。请先确认各模型的许可条件。|Separate folders. No existing models are replaced or executed. Check the licenses before downloading.')}</p>`+
    (list.some(m=>m.tier==='gated')?`<p class="warn">${t(notes.livoice)}</p>`:'')+(free<state.reserve?`<p class="warn">${t(errors.disk)}</p>`:''),
    button('close','','取消|Cancel','ghost')+button('confirm','download','加入下载队列|Add to queue','primary',false,free<state.reserve));
}
function results(){
  if(view==='catalog')table();else if(view==='local')localTable();
  draw();
}
document.addEventListener('input',event=>{
  if(event.target.id==='q'){ filter=event.target.value.trim(); results(); }
});
document.addEventListener('change',event=>{
  const input=event.target;
  if(input.id!=='all'&&!input.dataset.select)return;
  const ids=input.id==='all'?catalog.filter(m=>match(m)&&canStart(m)).map(m=>m.key):[input.dataset.select];
  for(const key of ids)input.checked?chosen.add(key):chosen.delete(key);
  results();
  if(input.id==='all')$('all').focus({preventScroll:true});
  else document.querySelector('[data-select="'+input.dataset.select+'"]').focus({preventScroll:true});
});
async function act(op,keys){
  const snap=await api('download/'+op,{keys});
  state=snap;
  keys.forEach(k=>chosen.delete(k));
  if(modal.open)modal.close();
  if(op==='start'){view='queue';group='all';filter='';window.scrollTo(0,0)}
  render();
}
async function action(key,arg){
  const m=catalog.find(x=>x.key===arg);
  switch(key){
    case 'stop':
      dialog(t('关闭模型中心？|Stop model center?'),t('仅关闭本地下载服务，不影响 JuiAI Terminal。可从模型资源页重新启动。|Only the download service will stop. Reopen it from Model resources.'),
        button('close','','取消|Cancel','ghost')+button('stopnow','power','确认关闭|Stop service'));break;
    case 'stopnow':
      await api('stop',{});stopped=true;modal.close();clearTimeout(pollTimer);
      document.body.innerHTML=empty('模型中心已关闭。可从 JuiAI Terminal 的模型资源页重新打开。|Model center stopped. Reopen it from Model resources in JuiAI Terminal.');
      break;
    case 'view':
      view=arg;filter='';group='all';window.scrollTo(0,0);render();
      if(['roles','cleanup','local'].includes(view)){local=await api('local');if(view===arg&&document.activeElement.id!=='q')render()}
      break;
    case 'lang':lang=lang==='zh-CN'?'en-US':'zh-CN';localStorage.setItem('ui',lang);render();break;
    case 'refresh':
      local=await api('local?refresh=true');
      state=await api('download/scan',{keys:catalog.map(x=>x.key)});render();notice(t('已重新检查本机文件|Local files checked'));break;
    case 'tab':group=arg;render();break;
    case 'core':
      chosen.clear();catalog.filter(x=>x.tier==='core'&&canStart(x)).forEach(x=>chosen.add(x.key));group='all';filter='';render();break;
    case 'batch':confirmDownload(selected().length?selected():catalog.filter(x=>match(x)&&canStart(x)));break;
    case 'start':confirmDownload([m]);break;
    case 'resume':await act('start',[arg]);break;
    case 'continue':confirmDownload(pending().filter(canStart));break;
    case 'hold':await act('pause',pending().filter(x=>active(job(x))).map(x=>x.key));break;
    case 'confirm':await act('start',confirmIds);break;
    case 'pause':await act('pause',[arg]);break;
    case 'detail':detail(m);break;
    case 'close':modal.close();break;
    case 'copy':case 'path':
      await navigator.clipboard.writeText(key==='copy'?arg:(m||local.items.find(x=>x.key===arg)).path);
      notice(t('已复制|Copied'));break;
    case 'preset':
      local=await api('preset/'+arg+'/'+local.presets[arg],{});
      render();notice(t('已保存，Terminal 刷新后可见|Saved. Refresh Terminal to see changes.'));break;
  }
}
document.addEventListener('click',async event=>{
  const target=event.target.closest('[data-do]');
  if(!target||busy)return;
  busy=true;
  try{await action(...target.dataset.do.split(':'))}
  catch(e){if(modal.open)modal.close();notice(e.message)}
  finally{busy=false}
});
async function poll(){
  if(stopped)return;
  if(!busy&&!document.hidden){
    try{
      const next=await api('status');
      if(!busy){
        const changed=!connected||JSON.stringify(next.jobs)!==JSON.stringify(state.jobs);
        connected=true;state=next;
        if(changed){
          for(const key of chosen)if(!canStart({key}))chosen.delete(key);
          if(document.activeElement.id!=='q')render();else results();
        }
      }
    }catch{connected=false;navigation();draw()}
  }
  clearTimeout(pollTimer);
  pollTimer=setTimeout(poll,catalog.some(x=>active(job(x)))?950:5500);
}
async function hardware(){
  if(document.hidden||stopped)return;
  try{gpu=await api('gpu');if(!stopped){devices();draw()}}catch{}
}
async function init(){
  const data=await api('catalog');
  lang=localStorage.getItem('ui')||data.lang;
  catalog=data.models;token=data.session;window.modelRoot=data.root;
  state=await api('status');
  render();
  hardware();
  setInterval(hardware,15000);
  pollTimer=setTimeout(poll,1000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){clearTimeout(pollTimer);poll();hardware()}});
  local=await api('local');
  navigation();if(!['catalog','queue'].includes(view))render();else draw();
}
init().catch(e=>notice(e.message));
