// 06.12.2026, the owner's complaint: books open in Excel during enrichment were never retried. The real
// renderer of the Analyst «Обогащение книг», real Chromium, real clicks; the python side is scripted.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),{spawnSync}=require('node:child_process');
const D=path.resolve(__dirname,'..'),LAB=path.resolve(process.env.HARD_REGISTRY_WAITS_QA||path.join(D,'out/registry-waits-qa'));
if(!process.versions.electron){
 fs.mkdirSync(LAB,{recursive:true});
 require(path.join(D,'node_modules/esbuild')).buildSync({stdin:{contents:`import {registry} from './ui/analyst/registry';import {mountShell,bare,setSections,go} from './ui/kit/shell';mountShell('Test');bare(false);setSections([registry]);go('registry');`,resolveDir:D,loader:'ts'},bundle:true,format:'iife',outfile:path.join(LAB,'test.js')});
 const html=fs.readFileSync(path.join(D,'out/ui/index.html'),'utf8').replace('src="app.js"','src="test.js"').replace('href="app.css"',`href="${require('node:url').pathToFileURL(path.join(D,'out/ui/app.css')).href}"`);
 fs.writeFileSync(path.join(LAB,'index.html'),html);
 const env={...process.env,HARD_REGISTRY_WAITS_QA:LAB};delete env.ELECTRON_RUN_AS_NODE;
 const r=spawnSync(path.join(D,'node_modules/electron/dist/electron.exe'),[__filename],{env,windowsHide:true,stdio:'inherit'});
 if(r.error)throw r.error;process.exitCode=r.status||0;
}else{
 const {app,BrowserWindow}=require('electron');app.setPath('userData',path.join(LAB,'profile-'+Date.now()));app.disableHardwareAcceleration();
 app.whenReady().then(async()=>{let w;try{
  w=new BrowserWindow({show:false,width:1350,height:1000,webPreferences:{preload:path.join(__dirname,'test-registry-waits-preload.cjs'),contextIsolation:false,sandbox:false,offscreen:true,backgroundThrottling:false}});
  const js=c=>w.webContents.executeJavaScript(c),nap=ms=>new Promise(r=>setTimeout(r,ms));
  const until=async code=>{for(let i=0;i<160;i++){if(await js(code))return;await nap(50)}throw Error('Timeout: '+code+' '+await js('JSON.stringify(window.__errors)'))};
  const body=()=>js('document.body.textContent'),lostBlock=()=>js('document.querySelector("[data-wlost]")?.textContent||""');
  const openTab=async()=>{await js('document.querySelector("[data-tab=enrich]").click()')};
  await w.loadFile(path.join(LAB,'index.html'));await until('!!document.querySelector("[data-tab=enrich]")');
  await openTab();await until('document.querySelectorAll("[data-wforget]").length===2');
  // 1. Two books wait: the one still open in Excel can only be dropped, the free one can be written now.
  assert.match(await body(),/Ждут закрытия Excel — 2/);
  assert.equal(await js('document.querySelector(\'[data-wnow="7"]\').disabled'),true,'An open book cannot be written now');
  assert.equal(await js('document.querySelector(\'[data-wnow="8"]\').disabled'),false);
  assert.match(await body(),/открыта у SYNTHETIC-OWNER — ждёт · попыток: 3/);
  assert.match(await body(),/свободна — сейчас допишется · попыток: 1/);
  // 2. «Дописать сейчас» asks the python side to write the free book at once; the list shrinks.
  await js('document.querySelector(\'[data-wnow="8"]\').click()');
  await until('document.querySelectorAll("[data-wforget]").length===1 && !document.querySelector(\'[data-wnow="8"]\')');
  assert.deepEqual(await js('window.__requests.filter(r=>r.path==="/enr/wait-now").map(r=>r.body)'),[{id:8}]);
  // 3. «Не записывать» asks first; «Отмена» sends nothing, the confirmation removes the book.
  await js('document.querySelector(\'[data-wforget="7"]\').click()');await until('!!document.querySelector("#ask [data-yes]")');
  assert.match(await js('document.querySelector("#ask").textContent'),/Не записывать эту книгу\?/);
  await js('document.querySelector("#ask [data-no]").click()');
  assert.equal(await js('window.__requests.some(r=>r.path==="/enr/wait-forget")'),false);
  await js('document.querySelector(\'[data-wforget="7"]\').click()');await until('!!document.querySelector("#ask [data-yes]")');
  await js('document.querySelector("#ask [data-yes]").click()');
  await until('!document.querySelector("[data-wforget]") && !/Ждут закрытия Excel/.test(document.body.textContent)');
  assert.deepEqual(await js('window.__requests.filter(r=>r.path==="/enr/wait-forget").map(r=>r.body)'),[{id:7}]);
  // 4. A book that left the list without being written stays on screen with its reason; a book that
  //    was written without its delivery ledger asks to resend it — not a new run.
  assert.match(await lostBlock(),/Не записано — 1 · реестр доставки не отправлен — 1/);
  assert.match(await lostBlock(),/Эта книга выбыла из листа ожидания и не была дописана\. Запишите её новым прогоном\./);
  assert.match(await lostBlock(),/Эта книга дописана, но реестр доставленного на сервер не ушёл — отправьте его кнопкой\./);
  assert.match(await lostBlock(),/Synthetic lost\.xlsb[\s\S]*Лист ожидания переполнен: книга не была записана/);
  assert.deepEqual(await js('[...document.querySelectorAll("[data-wreplay]")].map(b=>b.dataset.wreplay)'),['11']);
  assert.match(await js('document.querySelector(\'[data-wreplay="11"]\').closest(".list-row").textContent'),/Synthetic unsent\.xlsb[\s\S]*Сервер недоступен/);
  await js('document.querySelector(\'[data-wreplay="11"]\').click()');
  await until('!document.querySelector(\'[data-wreplay="11"]\') && !/реестр доставки не отправлен/.test(document.body.textContent)');
  const replay=await js('window.__requests.filter(r=>r.path==="/enr/replay").map(r=>r.body)');
  assert.equal(replay.length,1,'One resend request');assert.equal(replay[0].id,11);assert.match(String(replay[0].request_id),/^[0-9a-f-]{36}$/);
  assert.match(await body(),/Реестр доставленного отправлен: записано 3/);
  assert.match(await lostBlock(),/Не записано — 1/);
  // 5. A free book whose last attempt failed waits for its turn: the screen says why and how long.
  await js('window.__addWait({id:9,employee:\'Synthetic employee\',file:\'Synthetic employee (3).xlsb\',busy:false,owner:\'\',attempts:2,retry_in:120,last_reason:\'Попытка дописать не состоялась: Сервер недоступен\'})');
  await openTab();
  await until('!!document.querySelector(\'[data-wnow="9"]\')');
  assert.match(await body(),/свободна — попробует через 2 мин · попыток: 2/);
  assert.match(await body(),/Последняя попытка: Попытка дописать не состоялась: Сервер недоступен/);
  assert.equal(await js('document.querySelector(\'[data-wnow="9"]\').disabled'),false,'The operator may still write it now');
  // 6. «Больше не показывать» clears the «not written» block; the waiting list stays.
  await js('document.querySelector("[data-wlosthide]").click()');
  await until('!document.querySelector("[data-wlost]")');
  assert.deepEqual(await js('window.__requests.filter(r=>r.path==="/enr/lost-forget").map(r=>r.body)'),[{}]);
  assert.equal(await js('!!document.querySelector(\'[data-wnow="9"]\')'),true);
  assert.deepEqual(await js('window.__errors'),[]);
  console.log('Enrichment waiting list: open and free books, «write now», «do not write» with a confirmation, a book without its delivery ledger (resend), next attempt in words, «do not show again» PASS');app.exit(0);
 }catch(e){console.error(e);app.exit(1)}finally{w?.destroy()}});
}
