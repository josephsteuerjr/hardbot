// 06.12.2026, the owner's complaint: the registry screen warned about different office corrections of one
// call but gave no way to resolve them. The real renderer of the Analyst registry, real Chromium, real
// clicks; the python side is scripted: a preview answers with a conflict until the request carries the choice.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
const D=path.resolve(__dirname,'..'),LAB=path.resolve(process.env.HARD_REGISTRY_CONFLICT_QA||path.join(D,'out/registry-conflict-qa'));
if(!process.versions.electron){
 fs.mkdirSync(LAB,{recursive:true});
 require(path.join(D,'node_modules/esbuild')).buildSync({stdin:{contents:`import {registry} from './ui/analyst/registry';import {mountShell,bare,setSections,go} from './ui/kit/shell';mountShell('Test');bare(false);setSections([registry]);go('registry');`,resolveDir:D,loader:'ts'},bundle:true,format:'iife',outfile:path.join(LAB,'test.js')});
 const html=fs.readFileSync(path.join(D,'out/ui/index.html'),'utf8').replace('src="app.js"','src="test.js"').replace('href="app.css"',`href="${require('node:url').pathToFileURL(path.join(D,'out/ui/app.css')).href}"`);
 fs.writeFileSync(path.join(LAB,'index.html'),html);
 const env={...process.env,HARD_REGISTRY_CONFLICT_QA:LAB};delete env.ELECTRON_RUN_AS_NODE;
 const r=spawnSync(path.join(D,'node_modules/electron/dist/electron.exe'),[__filename],{env,windowsHide:true,stdio:'inherit'});
 if(r.error)throw r.error;process.exitCode=r.status||0;
}else{
 const {app,BrowserWindow}=require('electron');app.setPath('userData',path.join(LAB,'profile-'+Date.now()));app.disableHardwareAcceleration();
 app.whenReady().then(async()=>{let w;try{
  w=new BrowserWindow({show:false,width:1350,height:1000,webPreferences:{preload:path.join(__dirname,'test-registry-conflict-preload.cjs'),contextIsolation:false,sandbox:false,offscreen:true,backgroundThrottling:false}});
  const js=c=>w.webContents.executeJavaScript(c),nap=ms=>new Promise(r=>setTimeout(r,ms));
  const until=async code=>{for(let i=0;i<160;i++){if(await js(code))return;await nap(50)}throw Error('Timeout: '+code+' '+await js('JSON.stringify(window.__errors)'))};
  const idle=()=>until('!document.querySelector("[data-pick]").disabled');
  const choices=path=>js(`(window.__requests.filter(r=>r.path===${JSON.stringify(path)}).at(-1)||{}).body?.office_choices`);
  await w.loadFile(path.join(LAB,'index.html'));await until('!!document.querySelector("[data-pick]")');
  await js('document.querySelector("[data-pick]").click()');await until('!!document.querySelector("[data-opt=comments]")');await idle();
  // 1. The preview comes back with a conflict: the screen explains and offers the values, nothing can be written yet.
  await js('document.querySelector("[data-preview]").click()');
  await until('document.querySelectorAll("[data-oc]").length===2');await idle();
  assert.match(await js('document.querySelector(".section-title").textContent'),/Разные правки одного звонка — решите, что записать \(1\)/);
  assert.deepEqual(await js('[...document.querySelectorAll("[data-oc]")].map(x=>x.dataset.ocW)'),['K-1','K-2']);
  assert.equal(await js('document.querySelector("[data-apply]").disabled'),true,'Nothing is written while the conflict is unresolved');
  assert.match(await js('document.querySelector(".section").textContent'),/Осталось решить: 1/);
  // 2. A new preview without a choice carries no choice and gets the same conflict.
  await js('document.querySelector("[data-preview]").click()');await until('document.querySelectorAll("[data-oc]").length===2');await idle();
  assert.deepEqual(await choices('/reg/preview'),[]);
  // 3. The choice is picked with a real click; it survives the redraw and unlocks the next preview.
  await js('document.querySelector(\'[data-oc][data-oc-w="K-2"]\').click()');
  await until('document.querySelector(\'[data-oc][data-oc-w="K-2"]\').checked===true');
  assert.match(await js('document.querySelector(".section").textContent'),/Все споры решены\./);
  assert.equal(await js('document.querySelector("[data-apply]").disabled'),true,'The choice needs a new preview before writing');
  // 4. The preview carries the chosen value and passes; writing carries the same value.
  await js('document.querySelector("[data-preview]").click()');
  await until('document.querySelectorAll("[data-oc]").length===0 && !document.querySelector("[data-apply]").disabled');
  assert.deepEqual(await choices('/reg/preview'),[{call:JSON.stringify(['Synthetic employee','2026-12-05 10:00',['synthetic-person']]),field:'status',winner:'K-2'}]);
  await js('document.querySelector("[data-apply]").click()');
  await until('window.__requests.some(r=>r.path==="/reg/apply")');await idle();
  await until('/Синтетических строк записано/.test(document.body.textContent)');
  assert.deepEqual(await choices('/reg/apply'),[{call:JSON.stringify(['Synthetic employee','2026-12-05 10:00',['synthetic-person']]),field:'status',winner:'K-2'}],'The choice made for the preview must reach the writing');
  assert.deepEqual(await js('window.__errors'),[]);
  fs.writeFileSync(path.join(LAB,'conflict.png'),(await w.webContents.capturePage()).toPNG());
  console.log('Registry conflict: the screen offers the values, the choice travels to preview and to writing PASS');app.exit(0);
 }catch(e){console.error(e);app.exit(1)}finally{w?.destroy()}});
}
