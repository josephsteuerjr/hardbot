// Real disposable setup/removal, real IPC and Windows encryption. QA app ids
// must be built with HARD_SETUP_QA_BUILD=1; no installed product is replaced.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),crypto=require('node:crypto'),assert=require('node:assert/strict');
const {spawn,spawnSync}=require('node:child_process');
const root=path.resolve(__dirname,'../..'),desk=path.join(root,'hard-desk'),base=path.join(root,'_local/installer-custom-2026-10-13/flow-qa');fs.mkdirSync(base,{recursive:true});const lab=fs.mkdtempSync(path.join(base,'run-'));
const sourceRoot=fs.mkdtempSync(path.join(os.homedir(),'Downloads','Софт — QA перенос '));
const source=path.join(sourceRoot,'data'),target=path.join(lab,'папка с пробелами','program'),data=path.join(lab,'new-data');fs.mkdirSync(source);fs.mkdirSync(data,{recursive:true});
const env={...process.env,HARD_SETUP_QA_DATA:data,HARD_SETUP_QA_RECOVERY:path.join(lab,'recovery'),HARD_USER_DATA:data};delete env.ELECTRON_RUN_AS_NODE;
const version=JSON.parse(fs.readFileSync(path.join(desk,'package.json'),'utf8')).version;
const outer=path.join(desk,`setup-qa/soft/soft-${version}-setup.exe`);
const frontend=path.join(desk,'setup-build/qa-soft/outer/win-unpacked/hard-setup-soft.exe');
const processes=[];let socket=null;const cleanupRegistrations=[];
const pause=ms=>new Promise(r=>setTimeout(r,ms));
function run(exe,args,extra={},timeout=120000){const r=spawnSync(exe,args,{env:{...env,...extra},windowsHide:true,encoding:'utf8',timeout});if(r.error)throw r.error;assert.equal(r.status,0,(r.stderr||'').slice(-500));return r;}
function fixture(dir,make,noToken=false){run(process.execPath,[path.join(desk,'tools/run-electron-test.cjs'),path.join(desk,'tools/test-install-data.cjs')],{HARD_INSTALL_QA_DATA:dir,HARD_INSTALL_QA_MAKE:make?'1':'0',HARD_INSTALL_QA_FIELD_ONLY:'1',HARD_INSTALL_QA_NO_TOKEN:noToken?'1':'0'},30000);}
function hashes(dir){return Object.fromEntries(fs.readdirSync(dir).filter(n=>n.endsWith('.key')||n.endsWith('.bin')).map(n=>[n,crypto.createHash('sha256').update(fs.readFileSync(path.join(dir,n))).digest('hex')]));}
function launch(exe,args,extra={}){const p=spawn(exe,args,{env:{...env,...extra},windowsHide:false,stdio:'ignore'});processes.push(p);return p;}
async function cdp(port){
 let page;
 for(let n=0;n<200;n++){try{const all=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();page=all.find(x=>x.type==='page'&&x.url.endsWith('/setup/index.html'));if(page)break;}catch{}await pause(100);}
 assert.ok(page,'Wizard renderer did not start');
 const ws=new WebSocket(page.webSocketDebuggerUrl);socket=ws;await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
 let next=0;const waiting=new Map();ws.addEventListener('message',e=>{const d=JSON.parse(String(e.data));if(waiting.has(d.id)){const [resolve,reject]=waiting.get(d.id);waiting.delete(d.id);d.error?reject(new Error(d.error.message)):resolve(d.result);}});
 async function command(method,params={}){const id=++next;return new Promise((resolve,reject)=>{const timer=setTimeout(()=>{waiting.delete(id);reject(new Error('QA command timed out: '+method));},120000);waiting.set(id,[v=>{clearTimeout(timer);resolve(v);},e=>{clearTimeout(timer);reject(e);}]);ws.send(JSON.stringify({id,method,params}));});}
 const api={async evaluate(expression){const r=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw new Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result?.value;},async screenshot(name){const r=await command('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(lab,name),Buffer.from(r.data,'base64'));},close(){ws.close();socket=null;}};
 for(let i=0;i<100;i++){if(await api.evaluate('typeof window.setup === "object" && document.readyState === "complete" && window.setup.state().then(s=>s.visible)'))return api;await pause(100);}
 throw new Error('Wizard did not become visible on Windows');
}
async function closed(p){for(let i=0;i<200&&p.exitCode===null;i++)await pause(100);assert.equal(p.exitCode,0,'Wizard did not exit cleanly');}
async function quitApp(port,p){
 const pages=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();
 const ws=new WebSocket(pages[0].webSocketDebuggerUrl);
 await new Promise((r,j)=>{ws.addEventListener('open',r,{once:true});ws.addEventListener('error',j,{once:true});});
 const response=new Promise((r,j)=>ws.addEventListener('message',e=>{const d=JSON.parse(String(e.data));if(d.id===1){if(d.error||d.result?.exceptionDetails)j(new Error(JSON.stringify(d)));else r(d);}}));
 ws.send(JSON.stringify({id:1,method:'Runtime.evaluate',params:{expression:'(()=>{const app=process.getBuiltinModule("module").createRequire(process.resourcesPath+"/app.asar/package.json")("electron").app;setTimeout(()=>app.quit(),100);return true})()'}}));
 await response;
 // Node's inspector keeps the process alive while a debugger is connected.
 ws.close();await closed(p);await pause(500);
}
(async()=>{
 const asar=require('@electron/asar');const packaged=path.join(desk,'setup-build/qa-soft/outer/win-unpacked/resources/app.asar');
 const keys=JSON.parse(asar.extractFile(packaged,'out/setup-registry.json'));
 // Python computes the independent uuid5 oracle, including the QA suffix.
 const oracle=run('python',['-c',"import uuid;print(uuid.uuid5(uuid.UUID('50e065bc-3134-11e6-9bab-38c9862bdaf3'),'ru.rimborso.hard.soft_setupqa'))"]).stdout.trim();assert.equal(keys.soft,oracle);
 const formerId='ru.rimborso.crm.pilot',staleId='ru.rimborso.rehearsal.hard';
 const formerKey=run('python',['-c',`import uuid;print(uuid.uuid5(uuid.UUID('50e065bc-3134-11e6-9bab-38c9862bdaf3'),'${formerId}'))`]).stdout.trim();
 const staleKey=run('python',['-c',`import uuid;print(uuid.uuid5(uuid.UUID('50e065bc-3134-11e6-9bab-38c9862bdaf3'),'${staleId}'))`]).stdout.trim();
 const formerRoot=path.join(lab,'former-crm'),formerProfile=path.join(lab,'former-profile');fs.mkdirSync(formerRoot);fs.mkdirSync(formerProfile);
 fs.writeFileSync(path.join(formerRoot,'hard-crm.exe'),'synthetic old program');fs.writeFileSync(path.join(formerProfile,'calls-pending.bin'),'synthetic preserved queue');
 const formerSource=path.join(lab,'FormerUninstaller.cs'),formerBinary=path.join(lab,'former-uninstaller.exe');
 fs.writeFileSync(formerSource,`using System;using System.IO;using Microsoft.Win32;class FormerUninstaller{static int Main(string[] args){string root="";foreach(string a in args)if(a.StartsWith("_?="))root=a.Substring(3);if(root.Length==0)return 2;File.Delete(Path.Combine(root,"hard-crm.exe"));using(var hive=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry64)){hive.DeleteSubKeyTree("Software\\\\${formerKey}",false);hive.DeleteSubKeyTree("Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Uninstall\\\\${formerKey}",false);}File.WriteAllText(Path.Combine(root,"former-uninstalled.marker"),"ok");return 0;}}`);
 run(path.join(process.env.WINDIR,'Microsoft.NET/Framework64/v4.0.30319/csc.exe'),['/nologo','/target:winexe','/platform:x64','/out:'+formerBinary,formerSource]);
 fs.copyFileSync(formerBinary,path.join(formerRoot,'Uninstall hard-crm.exe'));
 const regAdd=(key,name,value)=>run('reg',['add','HKCU\\'+key,'/v',name,'/t','REG_SZ','/d',value,'/f']);
 for(const key of [formerKey,staleKey])for(const prefix of ['Software\\','Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\'])cleanupRegistrations.push(prefix+key);
 for(const key of [formerKey,staleKey])for(const prefix of ['Software\\','Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\'])assert.notEqual(spawnSync('reg',['query','HKCU\\'+prefix+key],{windowsHide:true}).status,0,'real registration collision');
 regAdd('Software\\'+formerKey,'InstallLocation',formerRoot);regAdd('Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\'+formerKey,'InstallLocation',formerRoot);
 regAdd('Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\'+staleKey,'DisplayName','Synthetic stale CRM');
 fs.writeFileSync(path.join(source,'settings.json'),JSON.stringify({fieldServer:'https://synthetic.invalid',fieldDevice:{id:101,telegram_id:101,employee:'Synthetic employee'},theme:'light'}));fixture(source,true);const protectedSource=hashes(source);
 console.log('QA: real encrypted source created.');
 let wizard=launch(frontend,['/D='+target,'--remote-debugging-port=23471']);let remote=await cdp(23471);
 const state=await remote.evaluate('window.setup.state()');assert.equal(path.resolve(state.target),target);assert.equal(state.current,false);assert.ok(state.candidates.some(x=>x.source===source));
 await remote.evaluate("document.querySelector('#next').click();true");await remote.screenshot('profile-choice.png');
 const applied=await remote.evaluate('window.setup.apply('+JSON.stringify(source)+')');assert.equal(applied.ok,true,applied.message);assert.ok(fs.existsSync(path.join(target,'hard-soft.exe')));assert.deepEqual(hashes(source),protectedSource);assert.deepEqual(hashes(data),protectedSource);fixture(data,false);
 assert.ok(applied.removedFormer.includes(formerId)&&applied.removedFormer.includes(staleId));assert.equal(fs.existsSync(path.join(formerRoot,'hard-crm.exe')),false);
 assert.equal(fs.readFileSync(path.join(formerRoot,'former-uninstalled.marker'),'utf8'),'ok');assert.equal(fs.readFileSync(path.join(formerProfile,'calls-pending.bin'),'utf8'),'synthetic preserved queue');
 for(const key of cleanupRegistrations)assert.notEqual(spawnSync('reg',['query','HKCU\\'+key],{windowsHide:true}).status,0,'former registration left: '+key);
 console.log('QA: former CRM and stale registration removed; separate profile preserved.');
 console.log('QA: selected source installed and decrypted.');
 await remote.evaluate('setTimeout(()=>window.setup.finish(false),100);true');remote.close();await closed(wizard);
 const executable=path.join(target,'hard-soft.exe');let before=hashes(data);
 const testActive=process.env.HARD_SETUP_QA_SKIP_ACTIVE!=='1';
 if(testActive){const active=launch(executable,['--tray','--inspect=23473']);await pause(3500);assert.equal(active.exitCode,null);
 let running=spawnSync(path.join(target,'resources/process-check.exe'),[target,'hard-soft.exe'],{windowsHide:true,timeout:10000});assert.equal(running.status,2);
 // The wizard closes the running application itself before the transaction,
 // as the update started from the red button needs, and keeps the work.
 const closedSilently=spawnSync(frontend,['/S','/D='+target],{env,windowsHide:true,timeout:120000});assert.equal(closedSilently.status,0,(closedSilently.stderr||'').slice(-500));
 for(let i=0;i<100&&active.exitCode===null;i++)await pause(100);assert.notEqual(active.exitCode,null,'the running application was left open');
 assert.ok(fs.existsSync(executable));assert.deepEqual(hashes(data),before);
 }
 // Verify the actual public SFX argument pass-through, including unquoted /D.
 run(outer,['/S','/D='+target],{},180000);assert.ok(fs.existsSync(executable));assert.deepEqual(hashes(data),before);fixture(data,false);
 console.log('QA: actual SFX silent reinstall passed; active-app test '+(testActive?'included.':'separate.'));
 const recoveryBefore=hashes(data),workBefore=Object.fromEntries(Object.entries(recoveryBefore).filter(([name])=>name==='calls-pending.bin'||name.startsWith('draft-')));
 wizard=launch(frontend,['/D='+target,'--remote-debugging-port=23474']);remote=await cdp(23474);
 assert.equal(await remote.evaluate('window.setup.state().then(s=>s.canRecover)'),true);
 await remote.evaluate("document.querySelector('#recover').click();true");await remote.screenshot('recovery-confirm.png');
 const recovered=await remote.evaluate('window.setup.recover()');assert.equal(recovered.ok,true,recovered.message);assert.ok(recovered.backup);
 assert.ok(fs.existsSync(executable));assert.equal(fs.existsSync(path.join(data,'field.key')),false);
 const resetSettings=JSON.parse(fs.readFileSync(path.join(data,'settings.json'),'utf8'));
 assert.equal(resetSettings.fieldDevice.telegram_id,101);assert.equal(resetSettings.fieldDevice.username,undefined);assert.equal(resetSettings.fieldDevice.loginChannel,undefined);
 const afterRecovery=hashes(data),workAfter=Object.fromEntries(Object.entries(afterRecovery).filter(([name])=>name==='calls-pending.bin'||name.startsWith('draft-')));
 assert.deepEqual(workAfter,workBefore);assert.ok(fs.existsSync(path.join(recovered.backup,'receipt.json')));
 assert.equal(crypto.createHash('sha256').update(fs.readFileSync(path.join(recovered.backup,'profile','field.key'))).digest('hex'),recoveryBefore['field.key']);
 assert.equal(fs.existsSync(path.join(data,'cache')),false);fixture(data,false,true);before=afterRecovery;
 await remote.evaluate('setTimeout(()=>window.setup.finish(false),100);true');remote.close();await closed(wizard);
 console.log('QA: recovery reset the login, reinstalled the product and preserved work plus a verified backup.');
 wizard=launch(executable,['--hard-uninstall','--remote-debugging-port=23472']);remote=await cdp(23472);
 const removing=await remote.evaluate('window.setup.state()');assert.equal(removing.removing,true);assert.equal(path.resolve(removing.target),target);await remote.screenshot('uninstall.png');
 const removed=await remote.evaluate('window.setup.apply("")');assert.equal(removed.ok,true,removed.message);assert.equal(fs.existsSync(executable),false);assert.deepEqual(hashes(data),before);fixture(data,false,true);
 await remote.evaluate('setTimeout(()=>window.setup.finish(false),100);true');remote.close();
 fs.writeFileSync(path.join(lab,'RESULTS.json'),JSON.stringify({qaProductId:true,realIpc:true,folderWithSpaces:true,selectedProfileImported:true,realDpapi:true,sourceUnchanged:true,activeAppClosedByWizard:testActive?'passed':'separately tested',silentSfxReinstall:true,recoveryResetAndReinstall:true,recoveryBackupVerified:true,customUninstall:true,keysQueueDraftPreserved:true,formerCrmRemoved:true,staleFormerRegistrationRemoved:true,formerProfilePreserved:true},null,2));
 fs.copyFileSync(path.join(lab,'RESULTS.json'),path.join(base,'RESULTS.json'));fs.writeFileSync(path.join(base,'LATEST.json'),JSON.stringify({lab}));
 console.log('Real custom installer QA passed: source migration, DPAPI, spaced path, SFX silent reinstall and custom removal with preserved work.');
})().catch(error=>{console.error(error.message);process.exitCode=1;}).finally(async()=>{
 socket?.close();for(const p of processes)if(p.exitCode===null)spawnSync('taskkill.exe',['/PID',String(p.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'});
 const un=path.join(target,'Uninstall hard-soft.exe');if(fs.existsSync(un))spawnSync(un,['/S','/currentuser'],{env,windowsHide:true,timeout:30000});
 for(const key of cleanupRegistrations)spawnSync('reg',['delete','HKCU\\'+key,'/f'],{windowsHide:true,stdio:'ignore'});
 assert.equal(path.dirname(sourceRoot),path.join(os.homedir(),'Downloads'));assert.ok(path.basename(sourceRoot).startsWith('Софт — QA перенос '));fs.rmSync(sourceRoot,{recursive:true,force:true});
});
