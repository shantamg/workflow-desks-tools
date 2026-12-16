







(function(){'use strict';
var D=document,W=window,B=D.body;
D.documentElement.classList.add('js');
var dlg=D.getElementById('fsheet'),sheet=null,mounted=null,opener=null,openerKey=null;
var SHEET=/^(item|ask|note|handup|agent)=/;
function store(k,v){try{if(v===undefined)return sessionStorage.getItem(k);sessionStorage.setItem(k,v)}catch(_){return null}}
function hashKey(){var h=(location.hash||'').slice(1);if(!SHEET.test(h))return null;var i=h.indexOf('=');
  try{return h.slice(0,i+1)+decodeURIComponent(h.slice(i+1))}catch(_){return null}}
function keyHash(key){var i=key.indexOf('=');return'#'+key.slice(0,i+1)+encodeURIComponent(key.slice(i+1))}
function keyUrl(key){var i=key.indexOf('='),k=key.slice(0,i),v=encodeURIComponent(key.slice(i+1));
  return k==='ask'?'/item/'+v:'/flow?'+k+'='+v}
function fragUrl(key){var u=keyUrl(key);return u+(u.indexOf('?')<0?'?':'&')+'frag=1'}
function depth(){return(history.state&&history.state.fs)||0}
var GONE='<article class="sheet"><h2 id="sheet-h">Not here any more</h2><p class="snote">It was answered, finished or closed since this page was drawn.</p></article>';

function dirty(){if(!dlg)return false;var xs=dlg.querySelectorAll('.fs-body textarea,.fs-body input[type=file]');
  for(var i=0;i<xs.length;i++){var x=xs[i];if(x.type==='file'?x.files&&x.files.length:x.value)return true}
  return!!dlg.querySelector('.fs-body form.sending')}



















var tickets={};
function latest(view){var n=(tickets[view]||0)+1;tickets[view]=n;return function(){return tickets[view]===n}}
function drafts(root){var out=[],xs=root.querySelectorAll('textarea[id],input[type=file][id]');
  for(var i=0;i<xs.length;i++){var x=xs[i];if(x.type==='file'?x.files&&x.files.length:x.value&&(x.dataset?.reminderText===undefined||x.value!==x.defaultValue))out.push(x)}return out}
function putBack(root,kept){for(var i=0;i<kept.length;i++){var x=kept[i],nw=root.querySelector('#'+x.id);if(!nw||nw.tagName!==x.tagName)continue;
  if(x.type==='file')nw.parentNode.replaceChild(x,nw);else nw.value=x.value}}

function layer(){var a=D.activeElement,d=a&&a.closest&&a.closest('dialog[open]');if(d)return d;
  var ds=D.querySelectorAll('dialog[open]');return ds.length?ds[ds.length-1]:B}
function put(o,at,node){var nodes=node instanceof Array?node:[node],region=at.into||at.over,
  kept=region?drafts(region):[],box,y=o.keepScroll&&at.into?at.into.scrollTop:0;
  if(o.takeDrafts)kept=kept.concat(o.takeDrafts());
  if(o.keepDrafts&&kept.length&&node.querySelector('[data-ask-closed]')){


    var draft=D.createElement('div');
    draft.textContent='Unsent draft';
    kept.forEach(function(x){draft.appendChild(x)});
    node.appendChild(draft);
    function clearDraft(){if(!drafts(draft).length)draft.remove()}
    draft.addEventListener('input',clearDraft);draft.addEventListener('change',clearDraft);
    kept=[]}
  if(at.into){box=at.into;box.textContent='';
    if(o.unwrap)while(node.firstChild)box.appendChild(node.firstChild);else for(var i=0;i<nodes.length;i++)box.appendChild(nodes[i]);
    if(o.keepScroll)box.scrollTop=y}
  else at.over.replaceWith.apply(at.over,nodes)
  var roots=at.into?[box]:nodes.filter(function(n){return n.querySelector});
  if(kept.length)roots.forEach(function(r){putBack(r,kept)});
  var f=typeof o.focus==='function'?o.focus():o.focus;
  if(f&&f.focus&&!roots.some(function(r){return r.contains(D.activeElement)}))f.focus()}
function fetched(o,signal){return fetch(o.url,{credentials:'same-origin',cache:'no-store',signal:signal}).then(function(r){
  if(r.status===404&&typeof o.gone==='string')return{text:o.gone};
  if(!r.ok&&!(r.status===404&&o.gone===true))throw r.status;
  return r.text().then(function(t){return{text:t}})})}
function place(o){var at=typeof o.at==='function'?o.at():o.at;return at&&D.contains(at.into||at.over)?at:null}
function swap(o){var mine=latest(o.view),first=place(o);
  if(o.clear&&first&&first.into)first.into.textContent='';
  var c=o.timeout&&W.AbortController?new AbortController():null,tm=0;
  var asked;try{asked=Promise.resolve(o.get?o.get(o.url):fetched(o,c&&c.signal))}catch(e){asked=Promise.reject(e)}  // asked now
  if(o.timeout)asked=Promise.race([asked,new Promise(function(_,no){tm=setTimeout(function(){if(c)c.abort();no('timeout')},o.timeout)})]);
  return asked.then(function(res){if(tm)clearTimeout(tm);
    if(!mine()||res.same||(o.ok&&o.ok(res.text)===false))return null;
    var at=place(o);if(!at)return null;
    var doc=new DOMParser().parseFromString(res.text,'text/html'),node=o.pick(doc,res.text);if(!node)throw 'empty';
    put(o,at,node);if(o.done)o.done(node,doc);return node
  }).catch(function(e){if(tm)clearTimeout(tm);if(!mine())return null;if(o.fail){o.fail(e);return null}throw e})}
W.HQSwap=swap;W.HQLayer=layer;
function sheetEvent(name,key){var ev;try{ev=new CustomEvent(name,{detail:{key:key}})}catch(_){ev=D.createEvent('Event');ev.initEvent(name,true,true)}
  D.dispatchEvent(ev)}
function article(doc){return doc.querySelector('article.sheet')}


var waitFor={sheet:0,page:0},retryFor={},forceFor={};
var parked=Object.create(null);
function takeDrafts(key){var kept=parked[key]||[];delete parked[key];return kept}
function redraw(key,force,askPage){
  var view=key?'sheet':'page',box=key?dlg.querySelector('.fs-body'):D.querySelector(askPage?'.sheetpage[data-ask-item]':'.sheetpage');
  if(!box||typeof fetch!=='function')return;
  var clear=key&&mounted!==key;
  if(clear){
    var kept=mounted?drafts(box):[];
    if(kept.length)parked[mounted]=kept;
    mounted=key;waitFor[view]=0;forceFor[view]=false}
  force=force||forceFor[view];
  if(key&&!clear&&!force&&dirty()&&!key.startsWith('ask='))return;
  forceFor[view]=force;
  clearTimeout(retryFor[view]);
  var ref=key||(box.dataset&&box.dataset.askItem?'ask='+box.dataset.askItem:null);
  var url=ref?fragUrl(ref):location.pathname+location.search+(location.search?'&':'?')+'frag=1';
  return swap({view:view,url:url,gone:!key||key.startsWith('ask=')?true:GONE,pick:article,
    at:{into:box},clear:clear,keepScroll:!clear,keepDrafts:true,timeout:10000,
    takeDrafts:key&&function(){return takeDrafts(key)},
    ok:function(text){return !key||sheet===key&&(force||!dirty()||text.indexOf('<p class="snote" data-ask-closed>')!==-1)},
    focus:key&&function(){return dlg.contains(D.activeElement)?null:dlg.querySelector('.fs-close')},
    done:function(){waitFor[view]=0;forceFor[view]=false;
      if(key){var y=store(FSY());if(y){store(FSY(),'');box.scrollTop=+y}}sheetEvent('hq:sheet',key)},
    fail:function(){if(key&&sheet!==key)return;
      waitFor[view]=Math.min(waitFor[view]?waitFor[view]*2:5000,60000);
      retryFor[view]=setTimeout(function(){redraw(key,force,askPage)},waitFor[view])}})}

function FSY(){return'hq-fsy:'+location.pathname+location.search+location.hash}
function showSheet(key){var was=sheet;sheet=key;dlg.querySelector('.fs-back').hidden=depth()<2;


  if(was===null&&!opener&&!openerKey)openerKey=key;
  if(!dlg.open){if(dlg.showModal)dlg.showModal();else dlg.setAttribute('open','')}
  redraw(key,true)}
function hideSheet(){if(sheet===null)return;var was=sheet;sheet=null;latest('sheet');clearTimeout(retryFor.sheet);forceFor.sheet=false;
  if(dlg.open){if(dlg.close)dlg.close();else dlg.removeAttribute('open')}
  var o=opener&&D.contains(opener)?opener:null;  // the page may have been redrawn under the dialog: the same link in the new one
  if(!o&&openerKey){var all=D.querySelectorAll('main a[data-sheet]');for(var i=0;i<all.length;i++)if(all[i].getAttribute('data-sheet')===openerKey){o=all[i];break}}
  opener=null;openerKey=null;if(!o||!o.focus){fresh(was);sheetEvent('hq:sheet-close',was);return}
  for(var p=o.parentNode;p&&p!==D;p=p.parentNode)if(p.tagName==='DETAILS'&&!p.open)p.open=true;  // folded: unfold to it
  o.focus();fresh(was);sheetEvent('hq:sheet-close',was)}

function fresh(key){var s=D.getElementById('search-sheet'),q=D.getElementById('sq');if(s&&s.open&&q&&q.value.trim())run(q.value,true,key)}
function syncSheet(){if(!dlg)return;var key=hashKey();
  if(!key)hideSheet();else if(key!==sheet)showSheet(key);else dlg.querySelector('.fs-back').hidden=depth()<2}
function closeSheet(){var n=depth();if(n>0)history.go(-n);else{history.replaceState(history.state,'',location.pathname+location.search);hideSheet()}}
function open(key,a,replace){if(!dlg||!(W.history&&history.pushState)){location.href=keyUrl(key);return}
  if(sheet===null){opener=a||D.activeElement;openerKey=key}

  if(key!==sheet){if(replace)history.replaceState({fs:depth()},'',keyHash(key));else history.pushState({fs:depth()+1},'',keyHash(key))}
  showSheet(key)}
if(dlg){dlg.addEventListener('cancel',function(ev){ev.preventDefault();closeSheet()});  // Escape
  dlg.addEventListener('close',function(){if(sheet!==null)closeSheet()})}  // closed by the browser itself: the address follows
W.HQSheet={open:open,close:closeSheet,
  refill:function(force){if(dlg&&sheet!==null)return redraw(sheet,force)},
  page:function(askOnly){return redraw(null,true,askOnly)},
  hasParkedDrafts:function(){return Object.keys(parked).length!==0},
  current:function(){return sheet}};

var actOpener=null;
function act(id,from){var d=D.getElementById(id);if(!d)return;if(d.open)return;
  actOpener=from||D.activeElement;if(d.showModal)d.showModal();else d.setAttribute('open','');
  var f=d.querySelector(id==='search-sheet'?'#sq':'textarea,button');if(f&&f.focus)f.focus();
  if(id==='search-sheet'){var q=D.getElementById('sq');if(q&&q.value)run(q.value,true)}}
function unact(d){if(d.open){if(d.close)d.close();else d.removeAttribute('open')}}
Array.prototype.forEach.call(D.querySelectorAll('dialog.asheet'),function(d){
  d.addEventListener('close',function(){var o=actOpener;actOpener=null;if(o&&o.focus&&D.contains(o)&&!(dlg&&dlg.open))o.focus()})});
if(/^#(note|chat|search)-sheet$/.test(location.hash)){var first=location.hash.slice(1);
  history.replaceState(history.state,'',location.pathname+location.search);act(first)}

D.addEventListener('click',function(ev){
  if(ev.defaultPrevented||ev.button||ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey)return;
  var t=ev.target;if(!t||!t.closest)return;
  var o=t.closest('a[data-open]');
  if(o){ev.preventDefault();act(o.getAttribute('data-open'),o);return}
  var a=t.closest('a[data-sheet]');


  if(a&&dlg){ev.preventDefault();open(a.getAttribute('data-sheet'),a);return}
  if(dlg&&(t===dlg||t.closest('#fsheet .fs-close'))){ev.preventDefault();closeSheet();return}
  if(dlg&&t.closest('#fsheet .fs-back')){history.back();return}


  var bk=t.closest('a[data-back]');
  if(bk&&D.referrer&&history.length>1){try{var r=new URL(D.referrer),h=new URL(bk.href,location.href);
    if(r.origin===location.origin&&(bk.getAttribute('data-back')==='any'||r.pathname===h.pathname&&r.search===h.search)){ev.preventDefault();history.back();return}}catch(_){}}
  var ad=t.closest('dialog');
  if(ad&&ad.classList.contains('asheet')&&(t===ad||t.closest('[data-close]'))){ev.preventDefault();unact(ad);return}
});
D.addEventListener('keydown',function(ev){var t=ev.target,typing=t&&/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)||t&&t.isContentEditable;
  if((ev.key==='/'&&!typing&&!ev.metaKey&&!ev.ctrlKey)||((ev.metaKey||ev.ctrlKey)&&(ev.key==='k'||ev.key==='K'))){
    if(dlg&&dlg.open)return;ev.preventDefault();act('search-sheet')}});
W.addEventListener('popstate',syncSheet);
W.addEventListener('hashchange',syncSheet);

var timer=0,shownQ=null;
var SEARCH_FAILED='<p class="sempty">Search did not answer. Try again.</p>';

function run(q,now,back){clearTimeout(timer);store('hq-sq',q);latest('search');
  timer=setTimeout(function(){var out=D.getElementById('sout');if(!out)return;
    if(!q.trim()){latest('search');out.textContent='';shownQ='';return}  // cleared: a query still on its way is dropped


    if(!now&&q===shownQ&&out.firstChild){latest('search');return}
    swap({view:'search',url:'/search?frag=1&q='+encodeURIComponent(q),pick:function(doc){return doc.querySelector('.sresults')},
      at:{into:out},done:function(){shownQ=q},
      focus:back&&function(){var rs=out.querySelectorAll('a[data-sheet]');for(var i=0;i<rs.length;i++)if(rs[i].getAttribute('data-sheet')===back)return rs[i];return null},

      fail:function(){shownQ=null;swap({view:'search',get:function(){return Promise.resolve({text:SEARCH_FAILED})},
        pick:function(doc){return doc.querySelector('.sempty')},at:{into:out}})}})},now?0:180)}
var sq=D.getElementById('sq');
if(sq){var was=store('hq-sq');if(was&&!sq.value)sq.value=was;
  sq.addEventListener('input',function(){run(sq.value,false)});
  sq.form.addEventListener('submit',function(ev){ev.preventDefault();run(sq.value,true)})}

var PKEY='hq-place:'+location.pathname+location.search;
function savePlace(){store(PKEY,String(W.scrollY||0))}
D.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('nav.tabs a');if(a){savePlace();store('hq-tabbed','1')}},true);
W.addEventListener('pagehide',function(){savePlace();if(dlg&&sheet!==null)store(FSY(),String(dlg.querySelector('.fs-body').scrollTop||0))});
if(store('hq-tabbed')==='1'){store('hq-tabbed','0');var y=parseInt(store(PKEY)||'0',10);
  if(y>0&&!location.hash)W.requestAnimationFrame(function(){W.scrollTo(0,y)})}

syncSheet();
})();
