// Real native grant_required flow and explicit workspace selection; synthetic only.
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const {app,BrowserWindow,net,dialog}=require('electron');
const qa=process.env.HARD_CRM_QA_ROOT;assert(qa,'Explicit fresh QA root required');
const desk=path.resolve(__dirname,'..'),employee='33333333-3333-4333-8333-333333333333',credential='synthetic-manager-credential-for-grant-login-0123456789';
fs.mkdirSync(qa,{recursive:true});
process.env.HARD_USER_DATA=path.join(qa,'profile');process.env.HARD_CRM_SOURCE=path.dirname(desk);process.env.LOCALAPPDATA=path.join(qa,'local-app-data');
const profile=path.join(process.env.LOCALAPPDATA,'Hard','manager','data');fs.mkdirSync(profile,{recursive:true});
const protect=value=>execFileSync(path.join(desk,'installer/bin/process-check.exe'),['seal'],{input:Buffer.from(value),windowsHide:true});
fs.writeFileSync(path.join(profile,'settings.json'),JSON.stringify({server:'https://hard.rimborso.ru:8080'}));
fs.writeFileSync(path.join(profile,'device.key'),protect(credential));
app.getVersion=()=>JSON.parse(fs.readFileSync(path.join(desk,'package.json'))).version;
const grants=[
  {grant_id:'grant-a',actor_uid:303,role:'manager',territory:'self',capabilities:['call','note'],is_default:false},
  {grant_id:'grant-b',actor_uid:303,role:'manager',territory:'team',capabilities:['call','note'],is_default:false},
  {grant_id:'grant-analyst',actor_uid:303,role:'analyst',territory:'all',capabilities:['analytics','exchange'],is_default:false},
  {grant_id:'grant-employee',actor_uid:303,role:'employee',territory:'self',capabilities:['call','visit'],is_default:false},
];
const titles={portfolio:'Портфель',team:'Команда',cabinet:'Мои показатели',connection:'Подключение',
  exchange:'Обмен',statistics:'Показатели',field:'Маршрут',registry:'Реестр'};
const menu = ids => ({schema_version:1, defaultModule:'portfolio', tree:ids.map(id=>({id,title:titles[id],children:[]}))});
let selected='',offline=false,unknownWorkspace=true,finishOldRequest;
const realFetch=net.fetch.bind(net);
net.fetch=async(url,init={})=>{
  if(String(url).startsWith('https:')){
    assert(String(url).startsWith('https://hard.rimborso.ru/crm-pilot/'));
    const route=new URL(url).pathname;
    if(route.endsWith('/auth/exchange')){
      const grant=init.headers['X-CRM-Grant'];
      if(!grant)return new Response(JSON.stringify({error:'grant_required',text:'Выберите полномочие.',details:{grants}}),{status:409,headers:{'X-CRM-Namespace':'crm-shared-pilot-v1'}});
      selected=grant;
      return new Response(JSON.stringify({ok:true,token:'crm1.'+'C'.repeat(180),employee_uuid:employee,actor_uid:303,expires_at:Math.floor(Date.now()/1000)+1800,name:'Synthetic manager',access_model:2,policy_revision:4,grant_id:grant,grants}),{headers:{'X-CRM-Namespace':'crm-shared-pilot-v1'}});
    }
    if(offline)throw Error('Synthetic offline');
    if(route.endsWith('/context')){
      const grant=grants.find(item=>item.grant_id===selected);
      const ids=grant.role==='analyst'?['registry','exchange','statistics','team','connection']:
        grant.role==='employee'?['portfolio','cabinet','field','connection']:
        selected==='grant-a'&&unknownWorkspace?['future-module']:['portfolio','team','connection'];
      return Response.json({
        employee_uuid:employee,actor_uid:303,team_id:'demo-team',role:grant.role,capabilities:grant.capabilities,
        owner:false,account_bound:true,access_model:2,policy_revision:4,grant_id:selected,grants,fields:[],dropdowns:{},cohorts:[],
        distribution:{enabled:false},
        workspace:menu(['portfolio','team','cabinet','registry','field','exchange','statistics','connection']),
        active_workspace:menu(ids),
      });
    }
    if(route.endsWith('/cabinet')){
      await new Promise(resolve=>{finishOldRequest=resolve;});
      return Response.json({error:'manager_required'},{status:403});
    }
    if(route.endsWith('/anchor'))return Response.json({anchor_id:crypto.randomUUID(),installation_id:'synthetic-installation',server_at:new Date().toISOString()});
    if(route.endsWith('/portfolio'))return Response.json({people:[],total_people:0,total_contracts:0,truncated:false});
    if(route.endsWith('/command'))return Response.json({operation_id:JSON.parse(init.body).operation_id,status:'accepted',event_id:crypto.randomUUID(),grant_id:selected});
    if(route.endsWith('/changes'))return Response.json({cursor:{assignments:0,facts:0},dirty:false});
    return Response.json({error:'unexpected',text:'Unexpected synthetic route'},{status:503});
  }
  return realFetch(url,init);
};
dialog.showErrorBox=(title,message)=>{fs.writeFileSync(path.join(qa,'ERROR.txt'),title+'\n'+message);app.exit(1);};
require(path.join(desk,'out/main.js'));
const nap=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(fn,label){for(let i=0;i<400;i++){if(await fn())return;await nap(100);}throw Error('Timeout: '+label);}
(async()=>{let win;try{
  await app.whenReady();
  await until(async()=>{win=BrowserWindow.getAllWindows().find(w=>w.webContents.getURL()==='hard://app/index.html');return win&&await win.webContents.executeJavaScript('!!window.crm').catch(()=>false);},'window');
  const js=code=>win.webContents.executeJavaScript(code,true);
  await until(()=>js('!!document.querySelector("#existing-manager-connect")'),'saved login');
  await js('document.querySelector("#existing-manager-connect").click()');
  await until(()=>js('document.querySelectorAll("#grant-choice option").length===4'),'grant candidates');
  await js('document.querySelector("#grant-choice").value="grant-b";document.querySelector("#grant-connect").click()');
  await until(()=>js('window.crm.state().then(s=>s.context?.grant_id==="grant-b")'),'selected context');
  await until(()=>js('!!document.querySelector("nav [data-section=team]")'),'active workspace menu');
  assert.equal(await js('!!document.querySelector("nav [data-section=cabinet]")'),false,
               'A section from a different authority must stay out of the current menu');
  const state=await js('window.crm.state()');
  assert(state.owner.includes('303')&&state.owner.includes('grant-b'));
  await js('window.crm.connect({action:"offline",value:true})');offline=true;
  const operation_id=crypto.randomUUID();
  const result=await js('window.crm.command('+JSON.stringify({schema_version:1,operation_id,kind:'note',contract_ids:['44444444-4444-4444-8444-444444444444'],payload:{text:'Grant-bound pending'},base_revisions:{}})+')');
  assert(result.ok,result.text);
  const entries=(await js('window.crm.queue()')).data.entries;
  assert.equal(entries[0].grant_id,'grant-b');assert.equal(entries[0].actor_uid,303);assert.equal(entries[0].state,'pending');
  offline=false;
  await js('window.crm.connect({action:"offline",value:false})');
  const stale = js('window.crm.api("GET","cabinet")');
  await until(()=>finishOldRequest,'in-flight request from the first grant');
  await js('document.querySelector("nav [data-section=connection]").click()');
  await until(()=>js('!!document.querySelector("#grant-choice")'),'connected grant picker');
  await js('document.querySelector("#grant-choice").value="grant-a";document.querySelector("#grant-connect").click()');
  await until(()=>js('window.crm.state().then(s=>s.context?.grant_id==="grant-a")'),'second grant');
  await until(()=>js('!!document.querySelector("#connection-continue")'),'safe connection page');
  assert.deepEqual(await js('[...document.querySelectorAll("nav [data-section]")].map(b=>b.dataset.section)'),
                   ['connection'],'An unknown workspace can only offer recovery');
  finishOldRequest();
  assert.equal((await stale).status,409,'A late denial belongs to the first grant');
  assert.equal((await js('window.crm.state()')).context?.grant_id,'grant-a',
               'A late denial must not clear the new workspace');
  assert.deepEqual((await js('window.crm.queue()')).data.entries,[],'The other grant owns the pending command');
  unknownWorkspace=false;
  await js('document.querySelector("#connection-refresh").click()');
  await until(()=>js('!!document.querySelector("nav [data-section=team]")'),
              'manual retry uses the fresh server manifest');
  async function switchTo(grant, visible){
    await js('document.querySelector("#workspace-switch").click()');
    await until(()=>js('!!document.querySelector("#grant-choice")'),'workspace switch');
    await js('document.querySelector("#grant-choice").value='+JSON.stringify(grant)+';document.querySelector("#grant-connect").click()');
    await until(()=>js('window.crm.state().then(s=>s.context?.grant_id==='+JSON.stringify(grant)+' )'),'confirmed '+grant);
    await until(()=>js('!!document.querySelector("nav [data-section='+visible+']")'),'selected role menu');
    return await js('[...document.querySelectorAll("nav [data-section]")].map(b=>b.dataset.section)');
  }
  assert.deepEqual(await switchTo('grant-analyst','statistics'),['registry','exchange','statistics','team','connection']);
  assert.deepEqual(await switchTo('grant-employee','field'),['portfolio','cabinet','field','connection']);
  assert.deepEqual(await switchTo('grant-b','team'),['portfolio','team','connection']);
  win.setContentSize(980,700);
  win.webContents.setZoomFactor(1.25);
  const hasRecovery=await js(`(()=>{
    const bounds=document.querySelector('#recovery-navigation button').getBoundingClientRect();
    return bounds.width>0&&bounds.top>=0&&bounds.bottom<=innerHeight;
  })()`);
  assert(hasRecovery,'Connection remains available at 125%');
  fs.writeFileSync(path.join(qa,'RESULT.json'),JSON.stringify({passed:true,grant_required:true,explicit_choice:true,grant_binding:true,owner_isolated:true,roles:['analyst','employee','manager'],classicChrome:true},null,2));
  app.quit();
}catch(error){fs.writeFileSync(path.join(qa,'FAIL.txt'),String(error.stack||error));console.error(error);app.exit(1);}})();
