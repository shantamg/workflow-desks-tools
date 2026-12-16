

const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
let focused,click,pop;
const button={focus(){focused='toolbar'}};
const search={id:'search-sheet',open:true,close(){this.open=false}};
const row={getAttribute:()=> 'ask=0123456789abcdef',focus(){focused='result'}};
const body={};
const dlg={open:false,showModal(){this.open=true},close(){this.open=false},
 querySelector:s=>s==='.fs-body'?body:{},addEventListener(){}};
const location={hash:'',pathname:'/',search:''};
const history={state:null,pushState(s,_,hash){this.state=s;location.hash=hash},
 go(){this.state=null;location.hash='';pop()}};
const window={history,addEventListener(n,f){if(n==='popstate')pop=f}};
const document={body:{},documentElement:{classList:{add(){}}},getElementById:id=>id==='fsheet'?dlg:null,
 querySelector:s=>s==='[data-open="search-sheet"]'?button:null,querySelectorAll:()=>[],
 contains:()=>true,dispatchEvent(){},addEventListener(n,f,capture){if(n==='click'&&!capture)click=f}};
vm.runInNewContext(fs.readFileSync(process.argv[2],'utf8'),{window,document,location,history,CustomEvent:class{},setTimeout:()=>1,clearTimeout(){},fetch:()=>new Promise(()=>{})});
click({target:{closest:s=>s==='a[data-sheet]'?row:s==='dialog.asheet'?search:null},preventDefault(){}});
assert(dlg.open);
window.HQSheet.close();
console.log({focused,searchStillOpen:search.open});assert(search.open,'search stays open under the item');
assert.equal(focused,'result','Phase 1 specifies focus returns to the opening row');
