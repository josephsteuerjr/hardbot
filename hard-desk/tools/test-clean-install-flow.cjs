const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {spawn,spawnSync}=require('node:child_process');
const desk=path.resolve(__dirname,'..'),root=path.resolve(desk,'..'),base=path.join(root,'_local/clean-installer-20261208');fs.mkdirSync(base,{recursive:true});
const lab=fs.mkdtempSync(path.join(base,'qa-')),programs=path.join(lab,'Programs'),data=path.join(lab,'Data'),links=path.join(lab,'Shortcuts'),receipts=path.join(lab,'Receipts');
for(const folder of [programs,data,links,receipts])fs.mkdirSync(folder,{recursive:true});
const version=JSON.parse(fs.readFileSync(path.join(desk,'package.json'),'utf8')).version;
const frontend=path.join(desk,'clean-installer/qa/win-unpacked/hard-clean-install.exe');
const helper=path.join(desk,'clean-installer/qa/win-unpacked/resources/process-check.exe');
const env={...process.env,HARD_CLEAN_QA_BUILD:'1',HARD_CLEAN_QA_PROGRAMS:programs,HARD_CLEAN_QA_DATA:data,HARD_CLEAN_QA_SHORTCUTS:links,HARD_CLEAN_QA_RECEIPTS:receipts,HARD_SETUP_QA_DATA:path.join(data,'wizard-profile'),HARD_USER_DATA:path.join(data,'running-profile')};delete env.ELECTRON_RUN_AS_NODE;
const processes=[];let socket=null;
const pause=ms=>new Promise(r=>setTimeout(r,ms));
function run(exe,args,timeout=180000){const r=spawnSync(exe,args,{env,windowsHide:true,encoding:'utf8',timeout});if(r.error)throw r.error;assert.equal(r.status,0,(r.stderr||'').slice(-600));return r;}
function launch(exe,args){const p=spawn(exe,args,{env,windowsHide:false,stdio:'ignore'});processes.push(p);return p;}
async function cdp(port){
 let page;
 for(let n=0;n<200;n++){try{const all=await(await fetch('http://127.0.0.1:'+port+'/json/list')).json();page=all.find(x=>x.type==='page'&&x.url.endsWith('/index.html'));if(page)break;}catch{}await pause(100);}
 assert.ok(page,'clean installer window did not start');
 const ws=new WebSocket(page.webSocketDebuggerUrl);socket=ws;await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
 let next=0;const waiting=new Map();ws.addEventListener('message',e=>{const d=JSON.parse(String(e.data));if(waiting.has(d.id)){const [resolve,reject]=waiting.get(d.id);waiting.delete(d.id);d.error?reject(new Error(d.error.message)):resolve(d.result);}});
 async function command(method,params={}){const id=++next;return new Promise((resolve,reject)=>{const timer=setTimeout(()=>{waiting.delete(id);reject(new Error('CDP timeout '+method));},120000);waiting.set(id,[v=>{clearTimeout(timer);resolve(v);},e=>{clearTimeout(timer);reject(e);}]);ws.send(JSON.stringify({id,method,params}));});}
 return {async evaluate(expression){const r=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw new Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result?.value;},async screenshot(file){const r=await command('Page.captureScreenshot',{format:'png'});fs.writeFileSync(file,Buffer.from(r.data,'base64'));},close(){ws.close();socket=null;}};
}
function regKey(appId){const bytes=crypto.createHash('sha1').update(Buffer.from('50e065bc313411e69bab38c9862bdaf3','hex')).update(appId).digest().subarray(0,16);bytes[6]=(bytes[6]&15)|80;bytes[8]=(bytes[8]&63)|128;const s=bytes.toString('hex');return [s.slice(0,8),s.slice(8,12),s.slice(12,16),s.slice(16,20),s.slice(20)].join('-');}
function fileVersion(file){const r=spawnSync(helper,['version',file],{windowsHide:true,encoding:'utf8'});assert.equal(r.status,0);return JSON.parse(r.stdout).file_version;}
(async()=>{
 const fakeSource=path.join(lab,'OldProgram.cs'),fakeBinary=path.join(lab,'old-program.exe');
 fs.writeFileSync(fakeSource,'using System;using System.IO;using System.Diagnostics;using System.Threading;class OldProgram{static int Main(){if(Path.GetFileName(Process.GetCurrentProcess().MainModule.FileName).StartsWith("Uninstall"))return 0;while(true)Thread.Sleep(1000);}}');
 run(path.join(process.env.WINDIR,'Microsoft.NET/Framework64/v4.0.30319/csc.exe'),['/nologo','/target:winexe','/out:'+fakeBinary,fakeSource]);
 for(const id of ['soft','manager']){
  const root=path.join(programs,'hard-'+id);fs.mkdirSync(root,{recursive:true});
  fs.copyFileSync(fakeBinary,path.join(root,'hard-'+id+'.exe'));fs.copyFileSync(fakeBinary,path.join(root,'Uninstall hard-'+id+'.exe'));
  fs.writeFileSync(path.join(root,'old-only.bin'),'old program marker');
  const key=regKey('ru.rimborso.hard.'+id+'_setupqa');
  for(const prefix of ['Software\\','Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\']){
   run('reg',['add','HKCU\\'+prefix+key,'/v','InstallLocation','/t','REG_SZ','/d',root,'/f']);
  }
 }
 fs.writeFileSync(path.join(data,'calls-pending.bin'),'synthetic queue must be deleted');fs.writeFileSync(path.join(data,'draft.bin'),'synthetic draft must be deleted');
 const oldLink=path.join(links,'Old Soft.lnk');
 const ps=`$s=(New-Object -ComObject WScript.Shell).CreateShortcut(${JSON.stringify(oldLink)});$s.TargetPath=${JSON.stringify(path.join(programs,'hard-soft','hard-soft.exe'))};$s.Save()`;
 run('powershell.exe',['-NoProfile','-Command',ps]);
 const old=launch(path.join(programs,'hard-soft','hard-soft.exe'),['--tray']);await pause(3500);assert.equal(old.exitCode,null);
 let remote,wizard=launch(frontend,['--remote-debugging-port=23500']);remote=await cdp(23500);
 const state=await remote.evaluate('window.clean.state()');assert.ok(state.detected.includes('soft')&&state.detected.includes('manager'),JSON.stringify(state));
 await remote.screenshot(path.join(lab,'clean-confirm.png'));
 await remote.evaluate("document.querySelector('#confirm').click();document.querySelector('#start').click();true");
 let final;
 for(let i=0;i<240;i++){final=await remote.evaluate('window.clean.state()');if(final.completed)break;if(final.error)throw new Error(final.error);await pause(1000);}
 assert.equal(final.completed,true,JSON.stringify(final));await remote.screenshot(path.join(lab,'clean-done.png'));
 for(const id of ['soft','manager'])assert.ok([version,version+'.0'].includes(fileVersion(path.join(programs,'hard-'+id,'hard-'+id+'.exe'))));
 assert.equal(fs.existsSync(path.join(data,'calls-pending.bin')),false);assert.equal(fs.existsSync(path.join(data,'draft.bin')),false);
 for(const id of ['soft','manager'])assert.equal(fs.existsSync(path.join(programs,'hard-'+id,'old-only.bin')),false);
 assert.equal(fs.existsSync(oldLink),false);
 for(const id of ['ru.rimborso.hard.soft_setupqa','ru.rimborso.hard.manager_setupqa']){
  const key='Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\'+regKey(id);
  const current=run('reg',['query','HKCU\\'+key,'/v','DisplayVersion']);assert.ok(current.stdout.includes(version));
 }
 const receipt=JSON.parse(fs.readFileSync(final.receipt,'utf8'));assert.deepEqual(receipt.installed,['soft','manager']);assert.ok(receipt.unregistered.includes('ru.rimborso.hard.soft')&&receipt.unregistered.includes('ru.rimborso.hard.manager'));assert.equal(receipt.data_removed,true);assert.equal(receipt.backups_created,false);
 for(let i=0;i<100&&old.exitCode===null;i++)await pause(100);assert.notEqual(old.exitCode,null,'old process was left running');
 const result={tripleInstaller:true,oldProgramsRemoved:true,oldProcessClosed:true,allDataDeleted:true,noBackups:true,oldShortcutsRemoved:true,softAndManagerInstalled:true,verifiedVersion:version,receipt:final.receipt,passed:true};
 fs.writeFileSync(path.join(lab,'RESULTS.json'),JSON.stringify(result,null,2));fs.writeFileSync(path.join(base,'RESULTS.json'),JSON.stringify(result,null,2));
 console.log(JSON.stringify(result));
 await remote.evaluate("window.clean.window('close');true");remote.close();
})().catch(error=>{console.error(error.stack||error);process.exitCode=1;}).finally(async()=>{
 socket?.close();for(const p of processes)if(p.exitCode===null)spawnSync('taskkill.exe',['/PID',String(p.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'});
 for(const id of ['soft','manager']){const un=path.join(programs,'hard-'+id,'Uninstall hard-'+id+'.exe');if(fs.existsSync(un))spawnSync(un,['/S','/currentuser'],{env,windowsHide:true,timeout:30000});}
});
