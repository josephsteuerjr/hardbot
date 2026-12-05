// Manager window after the review of 05.12.2026, in the real built page (out/ui/index.html),
// real Chromium and real key presses; the bridge is synthetic, nothing leaves the machine.
// Enter on «Отмена» cancels; search, filters and view switches are not «an unsaved form»;
// the 45 s reload of «Активность» keeps the search field; a late answer of «Команда» does not
// replace a newer screen; a revoked entry takes the side panel and the snapshot viewer away.
const { app, BrowserWindow } = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const lab = path.resolve(process.env.HARD_QA_ROOT || path.join(__dirname, '../out'), 'manager-review-' + Date.now());
fs.mkdirSync(lab, { recursive: true });
// HARD_REVIEW_UI is another built page (out/ui of an unmodified copy) to see the «before» behaviour.
const page = process.env.HARD_REVIEW_UI || path.join(__dirname, '../out/ui');
app.setPath('userData', path.join(lab, 'profile'));
app.disableHardwareAcceleration();
app.on('window-all-closed', () => {});
const nap = ms => new Promise(resolve => setTimeout(resolve, ms));

app.whenReady().then(async () => {
  let w, js, until;
  const open = async () => {
    w = new BrowserWindow({ width: 1380, height: 880, show: false, webPreferences: { preload: path.join(__dirname, 'test-manager-review-preload.cjs'),
      contextIsolation: false, sandbox: false, backgroundThrottling: false, offscreen: true } });
    w.webContents.on('console-message', event => { if (/\berror\b/i.test(String(event.level)) && !/favicon/i.test(String(event.message))) console.log('  page: ' + String(event.message).slice(0, 200)); });
    js = code => w.webContents.executeJavaScript(code).catch(error => { console.error(code); throw error; });
    until = async code => { for (let i = 0; i < 240; i++) { if (await js(code)) return; await nap(50); }
      throw new Error('UI condition timed out: ' + code + ' ' + await js('JSON.stringify(window.__review && window.__review.errors)')); };
    await w.loadFile(path.join(page, 'index.html'));
    await until('!!document.querySelector("[data-go=crm]")');
    // The window reopens the section it was left on: every case starts from the landing page.
    await js('document.querySelector("[data-go=crm]").click()');
    await until('!!document.querySelector("[data-crm-search]")');
  };
  const close = () => { if (w && !w.isDestroyed()) w.destroy(); };
  // A real key press: keyDown, the character (Enter gives keypress, and a button is clicked by
  // keypress), keyUp.
  const key = (keyCode, modifiers = []) => {
    w.webContents.sendInputEvent({ type: 'keyDown', keyCode, modifiers });
    if (keyCode === 'Enter') w.webContents.sendInputEvent({ type: 'char', keyCode: '\r', modifiers });
    w.webContents.sendInputEvent({ type: 'keyUp', keyCode, modifiers });
  };
  const type = async text => { w.webContents.insertText(text); await nap(200); };
  const section = async id => { await js(`document.querySelector('[data-go=${id}]').click()`); await until(`!!document.querySelector('#rail [data-go=${id}][aria-current]')`); };
  const cases = {
    // Search and filters of the CRM board are a view, not a form to save.
    async 'board search and filters are not an unsaved form'() {
      await until('!!document.querySelector("[data-crm-case]")');
      await js('document.querySelector("[data-crm-search]").focus()');
      await type('петров');
      assert.equal(await js('document.querySelector("[data-crm-search]").value'), 'петров');
      assert.equal(await js('document.querySelector("[data-crm-count]").textContent'), '0 из 1 дел', 'the board did not follow the search');
      await js('(()=>{const s=document.querySelector("[data-crm-filter=employee]");s.value="Сотрудник Петров";s.dispatchEvent(new Event("change",{bubbles:true}));return "set"})()');
      await nap(150);
      console.log('  after search and a filter of the board: unsaved forms = ' + await js('document.querySelectorAll(\'[data-hard-dirty="1"]\').length'));
      assert.equal(await js('document.querySelectorAll(\'[data-hard-dirty="1"]\').length'), 0, 'search and filters of the board were counted as an unsaved form');
      const marked = await js(`(()=>{
        document.body.insertAdjacentHTML('beforeend','<div class="dayplayer" id="probe-dayplayer"><input type="range" id="probe-range"><select class="input" id="probe-speed"><option value="60">×60</option><option value="120">×120</option></select></div><input class="input" type="search" id="account-search"><select class="input" id="recovery-language"><option value="ru">RU</option></select><div class="mcrm-scope" id="probe-scope"><input class="input" id="probe-scope-search"></div><input class="input" id="probe-form">');
        const out={};
        for(const id of ['probe-range','probe-speed','account-search','recovery-language','probe-scope-search','probe-form']){const el=document.getElementById(id);el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));out[id]=el.dataset.hardDirty==='1';}
        for(const id of ['probe-dayplayer','account-search','recovery-language','probe-scope','probe-form'])document.getElementById(id).remove();
        return JSON.stringify(out);})()`);
      console.log('  day player, profile search, language, board scope, a real form -> ' + marked);
      assert.deepEqual(JSON.parse(marked), { 'probe-range': false, 'probe-speed': false, 'account-search': false, 'recovery-language': false, 'probe-scope-search': false, 'probe-form': true },
        'only a real form (the last one) is an unsaved form');
    },
    // The quiet 45 s reload must not pull the search field of «Активность» out from under the fingers.
    async 'the 45 s reload of «Активность» keeps the search field'() {
      await section('activity');
      await until('!!document.querySelector("#act-q") && document.querySelectorAll("#feed .ev").length===2');
      await js('document.querySelector("#act-q").focus()');
      await type('иванов');
      await js('document.querySelector("#act-q").setSelectionRange(2,2);"set"');
      const answers = await js('window.__review.requests.filter(r=>r.path==="/api/manager/activity").length');
      await js('window.__review.tick45000()');
      await until(`window.__review.requests.filter(r=>r.path==="/api/manager/activity").length>${answers} && document.querySelectorAll("#feed .ev").length===3`);
      await nap(200);
      console.log('  after the reload: focused=' + await js('document.activeElement && document.activeElement.id') + ' value=' + JSON.stringify(await js('document.querySelector("#act-q").value')) +
        ' caret=' + await js('document.querySelector("#act-q").selectionStart'));
      assert.equal(await js('document.activeElement && document.activeElement.id'), 'act-q', 'the reload took the focus out of the search field');
      assert.equal(await js('document.querySelector("#act-q").value'), 'иванов');
      assert.equal(await js('document.querySelector("#act-q").selectionStart'), 2, 'the reload moved the caret');
      await type('XY');
      assert.equal(await js('document.querySelector("#act-q").value'), 'ивXYанов', 'typing does not continue where it was');
    },
    // A late answer for another period must not replace the screen built by the later choice.
    async 'a late answer of «Команда» does not replace the newer screen'() {
      await section('team');
      await until('!!document.querySelector("#view-inner [data-preset=\\"7d\\"]")');
      await js('document.querySelector("#view-inner [data-preset=\\"7d\\"]").click()');
      await until('window.__review.lateWaiting===true');
      await js('document.querySelector("#view-inner [data-preset=\\"30d\\"]").click()');
      await until('document.querySelector("#view-inner [data-preset=\\"30d\\"]").getAttribute("aria-pressed")==="true" && document.querySelector(".kpis .kpi b").textContent==="33"');
      await js('window.__review.releaseLate()');
      await until('window.__review.lateWaiting===false'); await nap(500);
      console.log('  «30 дней» chosen, then the late answer for «7 дней» arrived: visits on screen = ' + await js('document.querySelector(".kpis .kpi b").textContent') + ' (33 is the later choice)');
      assert.equal(await js('document.querySelector(".kpis .kpi b").textContent'), '33', 'a late answer for another period replaced the newer screen');
      assert.equal(await js('document.querySelector("#view-inner [data-preset=\\"30d\\"]").getAttribute("aria-pressed")'), 'true', 'the late answer moved the choice back');
    },
    // Enter confirms only while the focus is not on the cancelling button.
    async 'Enter on «Отмена» cancels, Enter on the confirming button confirms'() {
      await section('device');
      await until('!!document.querySelector("[data-logout]")');
      await js('document.querySelector("[data-logout]").click()');
      await until('!!document.querySelector("#ask [data-no]")');
      assert.equal(await js('document.activeElement.hasAttribute("data-yes")'), true, 'the question opens on its confirming button');
      key('Tab', ['shift']);
      await until('document.activeElement.hasAttribute("data-no")');
      key('Enter'); await nap(300);
      console.log('  Enter on «Отмена»: question open=' + await js('!!document.querySelector("#ask")') + ' exits=' + await js('window.__review.logout'));
      assert.equal(await js('!!document.querySelector("#ask")'), false, 'Enter on «Отмена» left the question open');
      assert.equal(await js('window.__review.logout'), 0, 'Enter on «Отмена» confirmed the exit');
      assert.equal(await js('!!document.querySelector("[data-go=crm]")'), true, 'the working screen closed by «Отмена»');
      await js('document.querySelector("[data-logout]").click()');
      await until('!!document.querySelector("#ask [data-yes]")');
      key('Enter'); await nap(300);
      assert.equal(await js('window.__review.logout'), 1, 'Enter on the confirming button must confirm');
      await until('!!document.querySelector("#manager-go")');
    },
    async 'a revoked entry takes the open side panel away'() {
      await section('workspace');
      await until('!!document.querySelector("#crm-table tbody tr")');
      await js('document.querySelector("#crm-table tbody tr").dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}))');
      await until('document.getElementById("app").classList.contains("with-panel") && !!document.querySelector("#panel-inner .crm-detail-numbers")');
      await js('window.__review.revoked()');
      await until('!!document.querySelector("#manager-go")');
      console.log('  after the revocation: panel shown=' + await js('document.getElementById("app").classList.contains("with-panel")') +
        ' panel contents left=' + await js('document.getElementById("panel-inner").childElementCount + document.getElementById("panel-title").textContent.length'));
      assert.equal(await js('document.getElementById("app").classList.contains("with-panel")'), false, 'the side panel stayed over the revoked screen');
      assert.equal(await js('document.getElementById("panel-inner").childElementCount + document.getElementById("panel-title").textContent.length'), 0, 'data of the closed entry stayed in the panel');
      assert.match(await js('document.querySelector("#manager-error").textContent'), /отозван/i);
    },
    async 'a revoked entry takes the snapshot viewer away'() {
      await until('!!document.querySelector("[data-crm-case]")');
      await js('document.querySelector("[data-crm-case]").click()');
      await until('!!document.querySelector("[data-case-tab=evidence]")');
      await js('document.querySelector("[data-case-tab=evidence]").click()');
      await until('!!document.querySelector("[data-crm-receipt]")');
      await js('document.querySelector("[data-crm-receipt]").click()');
      await until('!!document.querySelector("#lightbox img")');
      await js('window.__review.revoked()');
      await until('!!document.querySelector("#manager-go")');
      console.log('  after the revocation: snapshot viewer on screen=' + await js('!!document.querySelector("#lightbox")'));
      assert.equal(await js('!!document.querySelector("#lightbox")'), false, 'the snapshot viewer stayed over the revoked screen');
      assert.equal(await js('document.getElementById("app").classList.contains("bare")'), true);
    },
  };
  const results = {};
  for (const [name, run] of Object.entries(cases)) {
    try {
      await open();
      await run();
      assert.deepEqual(await js('window.__review.errors'), [], 'page errors');
      console.log('PASS ' + name); results[name] = true;
    } catch (error) { console.log('FAIL ' + name + ': ' + String(error.message).split('\n')[0]); results[name] = false; }
    finally { close(); }
  }
  const failed = Object.values(results).filter(ok => !ok).length;
  fs.writeFileSync(path.join(lab, 'RESULTS.json'), JSON.stringify({ realPage: true, realKeys: true, page, results }, null, 2));
  console.log(`${failed ? 'FAILED' : 'Manager UI review passed'}: ${Object.keys(results).length - failed}/${Object.keys(results).length} against ${page}`);
  app.exit(failed ? 1 : 0);
}).catch(error => { console.error(error); app.exit(1); });
