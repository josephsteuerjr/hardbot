// Execute production auth and team approval handlers, using synthetic accounts.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'../../server/miniapp/index.html'),'utf8');
function source(name){
  const start=html.search(new RegExp(`^(?:async )?function ${name}\\(`,'m'));
  assert(start>=0,name); const end=html.indexOf('\n}',start);assert(end>start);return html.slice(start,end+2);
}
function page(role){
  const data=new Map(),elements=new Map(['app','loginuser','loginpass','loginerr','loginbtn','team-entry-pending','team-entry-list','team-registration','team-entry-state'].map(k=>[k,{value:'',style:{},innerHTML:'',textContent:''}]));
  const requests=[];let geoCalls=0;
  const ctx={navigator:{geolocation:{getCurrentPosition(){geoCalls++;throw Error('GPS must never be requested');},watchPosition(){geoCalls++;throw Error('GPS must never be watched');}}},
    localStorage:{getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)},
    saveProfileValue:(k,v)=>data.set(k,v),
    $:k=>elements.get(k),esc:s=>String(s||''),AUTH_INPUT_CSS:'',STATE:{},LOGIN_GPS:null,AUTH_TAB:'login',AUTH_EXPIRED:false,AUTH_BUSY:false,AUTH_USER:'',AUTH_REGISTER_EMAIL:'',gateAllowed:true,
    hideBottomNav(){},L:()=>({pendingtitle:'Ожидает',pendingwhy:'Ожидает'}),
    deviceProfile:async()=>({fp:'synthetic-phone',label:'Synthetic iPhone'}),
    fetch:async(url,init)=>{const body=JSON.parse(init.body);requests.push({url,body});
      if(url.endsWith('/api/account/register_gate'))return {ok:true,json:async()=>({ok:true,allowed:ctx.gateAllowed})};
      if(url.endsWith('/api/account/register'))return {ok:true,json:async()=>({ok:true,pending:true,request_id:'synthetic-request'})};
      return {ok:true,json:async()=>({action:role==='agent'?'ok_pending':'ok',role,token:'synthetic',must_change_password:false})};},
    stampTokenUrl(){},toast(){},boot(){},confirm:()=>true,dgConfirmAccountDevice:async()=>true,DG:{},dgTop:()=>'',dgLoad:async()=>{},dgWhen:()=>'сейчас',uuid:()=> 'synthetic-operation',
  };
  vm.createContext(ctx);
  vm.runInContext(['authErr','authBusy','accountLogin','renderAppAuthGone','accountRegistrationGate','accountRegister','renderPending','dgAccountEntries','accountSearchText','accountEntryStatus','dgEntryRows','dgNeedsApproval','dgAccountEntriesDraw','dgRegistrationDraw','dgRegistrationAction','dgRegistrationApprove','dgUnlockAccount','dgApproveAccountDevice'].map(source).join('\n'),ctx);
  return {ctx,data,elements,requests,geoCalls:()=>geoCalls,run:c=>vm.runInContext(c,ctx)};
}
(async()=>{
  for(const role of ['agent','manager','security','full']){
    const p=page(role);p.elements.get('loginuser').value='synthetic';p.elements.get('loginpass').value='Password123';
    await p.run('accountLogin()');assert.equal(p.requests.length,1);assert.equal(p.geoCalls(),0);
    assert.equal(p.requests[0].body.gps,undefined);assert.equal(p.data.get('account_role_sqlite_20261203'),role);
  }
  const denied=page('agent');denied.ctx.AUTH_TAB='register';denied.ctx.gateAllowed=false;
  denied.elements.set('loginemail',{value:'outside@rim-borso.ru',style:{}});denied.elements.set('loginbtn',{disabled:false,textContent:'Продолжить'});
  await denied.run('accountRegistrationGate()');
  assert.equal(denied.ctx.AUTH_REGISTER_EMAIL,'');assert.equal(denied.elements.get('loginerr').textContent,'');
  assert.equal(denied.elements.get('loginbtn').textContent,'Продолжить');
  const accepted=page('agent');accepted.ctx.AUTH_TAB='register';accepted.elements.set('loginemail',{value:'new@rim-borso.ru',style:{}});
  accepted.elements.set('loginbtn',{disabled:false,textContent:'Продолжить'});
  await accepted.run('accountRegistrationGate()');assert.equal(accepted.ctx.AUTH_REGISTER_EMAIL,'new@rim-borso.ru');
  assert.match(accepted.elements.get('app').innerHTML,/Заявка на регистрацию/);
  accepted.elements.set('loginpass2',{value:'Password123'});accepted.elements.get('loginuser').value='new-user';accepted.elements.get('loginpass').value='Password123';
  await accepted.run('accountRegister()');
  const submitted=accepted.requests.at(-1);assert.equal(submitted.url,'/api/account/register');
  assert.equal(submitted.body.email,'new@rim-borso.ru');assert.equal(submitted.body.employee,undefined);
  assert.equal(accepted.data.get('app_token_sqlite_20261203'),undefined);
  const p=page('manager');p.run('renderPending("Synthetic Employee","account")');
  assert.match(p.elements.get('app').innerHTML,/Вход команды/);assert.doesNotMatch(p.elements.get('app').innerHTML,/GPS|requestGpsException|геолокац/);
  p.data.set('account_role_sqlite_20261203','manager');p.run('renderPending("Synthetic Leader","account")');
  assert.match(p.elements.get('app').innerHTML,/администратор/);assert.match(p.elements.get('app').innerHTML,/Профили и устройства/);
  const b={innerHTML:''};p.ctx.box=b;
  p.run('dgAccountEntries({entered:[{employee:"Synthetic Employee",can_approve:true,devices:[{id:7,kind:"phone",status:"pending",label:"Synthetic phone"}]}]},box)');
  assert.match(p.elements.get('team-entry-pending').innerHTML,/Подтвердить/);assert.doesNotMatch(b.innerHTML,/prompt|причин|срок/);
  const calls=[];p.ctx.api=async(url,init)=>{calls.push({url,body:JSON.parse(init.body)});return {ok:true};};
  p.ctx.button={disabled:false,isConnected:true};
  await p.run('dgApproveAccountDevice(0,0,button)');
  assert.equal(calls.length,1);assert.equal(calls[0].url,'/api/manager/account_approve');
  assert.deepEqual(calls[0].body,{device_id:7,observed_pc:false});
  p.ctx.uiErrors=[];p.ctx.toast=x=>p.ctx.uiErrors.push(String(x));
  p.ctx.DG.registration={requests:[{id:'request-1',username:'new-user',email:'new@rim-borso.ru',device_kind:'phone'}]};
  p.elements.set('registration-person-0',{value:'Synthetic Employee'});p.ctx.button={disabled:false,isConnected:true};
  await p.run('dgRegistrationApprove(0,button)');
  assert.deepEqual(p.ctx.uiErrors,[]);assert.equal(calls.length,2);
  assert.equal(calls[1].url,'/api/manager/registration');assert.equal(calls[1].body.employee,'Synthetic Employee');
  assert.equal(calls[1].body.role,undefined);assert.equal(calls[1].body.observed_pc,false);
  Object.assign(p.ctx.DG.accountEntries[0],{username:'locked',account_id:91,can_unlock:true});
  await p.run('dgUnlockAccount(0)');assert.equal(calls[2].url,'/api/manager/account_unlock');
  assert.equal(calls[2].body.account_id,91);assert.match(calls[2].body.operation_id,/^entry-unlock-/);
  assert(!/authGpsHTML\(\)|onclick="authGpsRetry\(\)"/.test(html));
  console.log('PWA: all roles log in without GPS; team phone approval needs one confirmation PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
