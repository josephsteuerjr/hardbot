// Registration is optional: the established device-entry screen survives old servers and read-only roles.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'../../server/miniapp/index.html'),'utf8');
function source(name){const start=html.search(new RegExp(`^(?:async )?function ${name}\\(`,'m'));assert(start>=0,name);const end=html.indexOf('\n}',start);assert(end>start);return html.slice(start,end+2);}
(async()=>{
  for(const status of [403,404]){
    let rendered=null;
    const body={innerHTML:''};
    const ctx={DG:{view:'account_entries',seq:0,last:0},STATE:{},$:{dgbody:body},
      resetScroll(){},api:async url=>{if(url==='/api/manager/entered')return {entered:[{employee:'Existing Employee',devices:[]}],summary:{}};throw Error(String(status));},
      dgRender:j=>{rendered=j;},dgFail:e=>{throw e;}};
    ctx.$=id=>id==='dgbody'?body:null;vm.createContext(ctx);vm.runInContext(source('dgLoad'),ctx);
    await vm.runInContext('dgLoad()',ctx);
    assert.equal(rendered.entered[0].employee,'Existing Employee');assert.equal(rendered.registration.unavailable,true);
  }
  const host={innerHTML:''},ctx={DG:{registration:{unavailable:true}},$:{ 'team-registration':host },
    esc:String,AUTH_INPUT_CSS:'',dgWhen:String};ctx.$=id=>id==='team-registration'?host:null;
  vm.createContext(ctx);vm.runInContext(source('dgRegistrationDraw'),ctx);vm.runInContext('dgRegistrationDraw()',ctx);
  assert.match(host.innerHTML,/Заявки устройств показаны ниже/);
  console.log('Registration optional checks passed for 403/404 and the preserved device-entry screen.');
})().catch(e=>{console.error(e);process.exitCode=1;});
