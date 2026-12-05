// Analyst window after the review of 05.12.2026, in the real built page (out/ui/index.html?mode=analyst),
// real Chromium; the python side and the server behind the bridge are synthetic, nothing leaves
// the machine. A job refused before it starts shows its own reason; a lost answer is still recovered
// by id; the owner row is read-only and refusals come in the server's words; a failed second pick
// removes the old preview; the roster apply carries the base of its preview; the pulse starts after
// a successful entry and only once; a revoked entry takes the side panel and the viewer away.
const { app, BrowserWindow } = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const lab = path.resolve(process.env.HARD_QA_ROOT || path.join(__dirname, '../out'), 'analyst-review-' + Date.now());
fs.mkdirSync(lab, { recursive: true });
// HARD_REVIEW_UI is another built page (out/ui of an unmodified copy) to see the «before» behaviour.
const page = process.env.HARD_REVIEW_UI || path.join(__dirname, '../out/ui');
app.setPath('userData', path.join(lab, 'profile'));
app.disableHardwareAcceleration();
app.on('window-all-closed', () => {});
const nap = ms => new Promise(resolve => setTimeout(resolve, ms));

app.whenReady().then(async () => {
  let w, js, until;
  const open = async (bound = false) => {
    w = new BrowserWindow({ width: 1380, height: 880, show: false, webPreferences: { preload: path.join(__dirname, 'test-analyst-review-preload.cjs'),
      contextIsolation: false, sandbox: false, backgroundThrottling: false, offscreen: true } });
    w.webContents.on('console-message', event => { if (/\berror\b/i.test(String(event.level)) && !/favicon/i.test(String(event.message))) console.log('  page: ' + String(event.message).slice(0, 200)); });
    js = code => w.webContents.executeJavaScript(code).catch(error => { console.error(code); throw error; });
    until = async code => { for (let i = 0; i < 240; i++) { if (await js(code)) return; await nap(50); }
      throw new Error('UI condition timed out: ' + code + ' ' + await js('JSON.stringify(window.__review && window.__review.errors)')); };
    await w.loadFile(path.join(page, 'index.html'), { query: { mode: 'analyst', review: bound ? 'bound' : '' } });
    await until('!!document.querySelector("[data-go=conn]")');
  };
  const close = () => { if (w && !w.isDestroyed()) w.destroy(); };
  const section = async id => { await js(`document.querySelector('#rail [data-go=${id}]').click()`); await until(`!!document.querySelector('#rail [data-go=${id}][aria-current]')`); };
  const cap = () => js('document.querySelector("#imp-cap").textContent');
  const toast = () => js('document.getElementById("toast").textContent');
  // The next /job answer: the python side ends the job and returns a result of the stand.
  const ends = result => js(`(()=>{window.__review.jobs.push({ok:true,data:{state:"done",log:["Готово"],result:window.__review.${result},error:null}});return 1})()`);
  const cases = {
    async 'a job refused before it starts shows its reason at once'() {
      await section('registry');
      await until('!!document.querySelector("[data-pick]")');
      await js('window.__review.pickAnswer = { ok: false, error: "Дождитесь завершения текущей операции.", not_started: true }');
      await js('document.querySelector("[data-pick]").click()');
      await nap(1800); // the old polling of /job (700 ms) had every chance to answer
      console.log('  registry pick refused before the start: ' + JSON.stringify(await cap()) + ' · /job asked ' +
        await js('window.__review.requests.filter(r=>r.path==="/job").length') + ' time(s)');
      assert.match(await cap(), /Дождитесь завершения текущей операции\./, 'the real reason was replaced by the polling answer');
      assert.equal(await js('window.__review.requests.filter(r=>r.path==="/job").length'), 0, 'the window went looking for a job that was never started');
    },
    async 'a lost answer without not_started is still recovered by id'() {
      await section('registry');
      await until('!!document.querySelector("[data-pick]")');
      await js('window.__review.pickAnswer = { ok: false, error: "Ответ на операцию потерян. Она могла выполниться; проверьте результат перед повтором." }');
      await js('(()=>{window.__review.jobs.push({ok:true,data:{state:"running",log:["Читаю…"],result:null,error:null}});window.__review.jobs.push({ok:true,data:{state:"done",log:["Готово"],result:window.__review.book,error:null}});return 1})()');
      await js('document.querySelector("[data-pick]").click()');
      await until('!!document.querySelector("[data-opt=comments]")');
      assert.equal(await js('window.__review.requests.filter(r=>r.path==="/job").length'), 2, 'the lost answer is recovered through /job');
      assert.equal(await cap(), 'Synthetic registry');
    },
    async '«Руководители»: the owner row is read-only, an account row carries the hint, refusals come in the server\'s words'() {
      await section('mgrs');
      await until('!!document.querySelector("#mgr-table tbody tr[data-key=\\"101\\"]")');
      assert.match(await js('document.querySelector("#mgr-table tbody tr[data-key=\\"101\\"]").textContent'), /Первичный профиль владельца/, 'the owner row is not marked in the table');
      assert.equal(await js('/Первичный профиль владельца/.test(document.querySelector("#mgr-table tbody tr[data-key=\\"103\\"]").textContent)'), false);
      await js('document.querySelector("#mgr-table tbody tr[data-key=\\"101\\"]").click()');
      await until('document.getElementById("app").classList.contains("with-panel") && !!document.querySelector("#panel-inner [data-save]")');
      assert.equal(await js('!!document.querySelector("#panel-inner #mg-name")'), false, 'the owner row still offers to edit the name');
      assert.equal(await js('!!document.querySelector("#panel-inner [name=mg-role]")'), false, 'the owner row still offers to change the role');
      assert.equal(await js('!!document.querySelector("#panel-inner [data-del]")'), false, 'the owner row still offers «Удалить»');
      await js('document.querySelector("#panel-inner [data-save]").click()');
      await until('document.querySelector("#panel-inner [data-mgr-error]").textContent.length > 5');
      console.log('  saving the owner row: panel text=' + JSON.stringify(await js('document.querySelector("#panel-inner [data-mgr-error]").textContent')) + ' · toast=' + JSON.stringify(await toast()));
      assert.equal(await js('document.querySelector("#panel-inner [data-mgr-error]").textContent'), 'Первичный профиль владельца не редактируется.');
      assert.equal(await js('document.getElementById("app").classList.contains("with-panel")'), true, 'the panel closed as if the row were saved');
      assert.equal(await toast(), 'Первичный профиль владельца не редактируется.');
      await js('document.querySelector("#mgr-table tbody tr[data-key=\\"102\\"]").click()');
      await until('!!document.querySelector("#panel-inner #mg-name") && document.querySelector("#panel-inner").textContent.includes("synthetic.leader")');
      assert.match(await js('document.querySelector("#panel-inner").textContent'), /Имя и роль применяются и к аккаунту synthetic\.leader/, 'no hint about the account');
      assert.equal(await js('!!document.querySelector("#panel-inner [data-del]")'), true);
      await js('document.querySelector("#panel-inner [data-del]").click()');
      await until('!!document.querySelector("#ask [data-yes]")');
      await js('document.querySelector("#ask [data-yes]").click()');
      await until('document.querySelector("#panel-inner [data-mgr-error]").textContent.length > 5');
      console.log('  deleting a manager with an account: panel text=' + JSON.stringify(await js('document.querySelector("#panel-inner [data-mgr-error]").textContent')) + ' · toast=' + JSON.stringify(await toast()));
      assert.match(await js('document.querySelector("#panel-inner [data-mgr-error]").textContent'), /есть аккаунт/, 'the server\'s reason is not shown');
      assert.equal(await js('document.getElementById("app").classList.contains("with-panel")'), true, 'the panel closed as if the manager were deleted');
      assert.notEqual(await toast(), 'Удалён');
    },
    async 'a failed second registry pick removes the preview of the first'() {
      await section('registry');
      await until('!!document.querySelector("[data-pick]")');
      await ends('book');
      await js('document.querySelector("[data-pick]").click()');
      await until('!!document.querySelector("[data-preview]") && !document.querySelector("[data-pick]").disabled');
      await ends('preview');
      await js('document.querySelector("[data-preview]").click()');
      await until('!!document.querySelector("[data-apply]") && !document.querySelector("[data-apply]").disabled');
      assert.equal(await js('document.querySelector("#view-inner").textContent.includes("Синтетическая заметка предпросмотра")'), true);
      await js('window.__review.pickAnswer = { ok: false, error: "Книга повреждена: лист не читается.", not_started: true }; document.querySelector("[data-pick]").click()');
      await until('document.querySelector("#imp-cap").textContent.includes("Книга повреждена")');
      await nap(400);
      console.log('  after the failed second pick: apply button on screen=' + await js('!!document.querySelector("[data-apply]")') +
        ' · old preview on screen=' + await js('document.querySelector("#view-inner").textContent.includes("Синтетическая заметка предпросмотра")'));
      assert.equal(await js('!!document.querySelector("[data-apply]")'), false, 'the preview of the previous book stayed ready to apply');
      assert.equal(await js('document.querySelector("#view-inner").textContent.includes("Синтетическая заметка предпросмотра")'), false);
    },
    async 'the roster apply carries the base of its preview; a changed roster is refused in the server\'s words'() {
      await section('accounts');
      await until('!!document.querySelector("[data-roster-preview]")');
      const fill = () => js('(()=>{const q=s=>document.querySelector(s);q("[data-employee]").value="Синтетиков С.С.";q("[data-office]").value="Северный офис";q("[data-roster-manager]").value="101";return 1})()');
      const confirm = async () => { await js('document.querySelector("[data-roster-preview]").click()'); await until('!!document.querySelector("#ask [data-yes]")'); await js('document.querySelector("#ask [data-yes]").click()'); };
      // The roster changed since the preview: the server refuses, its words go to the toast.
      await js('window.__review.expectedBase = "another-base"');
      await fill(); await confirm();
      await until('document.getElementById("toast").textContent.includes("Справочник изменился")');
      console.log('  roster changed since the preview: toast=' + JSON.stringify(await toast()));
      assert.match(await toast(), /Справочник изменился с момента предпросмотра/);
      await js('window.__review.expectedBase = "synthetic-base"');
      await fill(); await confirm();
      await until('window.__review.adminCalls.filter(c=>c.body && c.body.apply===true).length===2');
      const apply = JSON.parse(await js('JSON.stringify(window.__review.adminCalls.filter(c=>c.body && c.body.apply===true).pop().body)'));
      console.log('  roster apply sent: expected_sha256=' + JSON.stringify(apply.expected_sha256) + ' base_sha256=' + JSON.stringify(apply.base_sha256));
      assert.equal(apply.expected_sha256, 'synthetic-preview');
      assert.equal(apply.base_sha256, 'synthetic-base', 'the state of the roster at preview time was not sent');
      await until('document.getElementById("toast").textContent==="Справочник обновлён."');
    },
    async 'the pulse of a pult bound at start starts once'() {
      await until('window.__review.pulseStarts>0');
      await js('document.querySelector("#rail [data-go=conn]").click()'); await nap(600); // the section is drawn again: still one pulse
      console.log('  pult bound at start, section redrawn: pulse started ' + await js('window.__review.pulseStarts') + ' time(s)');
      assert.equal(await js('window.__review.pulseStarts'), 1);
    },
    async 'the pulse starts after the entry that binds the computer, and only once'() {
      await until('!!document.querySelector("#owner-signin")');
      assert.equal(await js('window.__review.pulseStarts'), 0, 'an unbound pult has no pulse yet');
      await js('(()=>{document.querySelector("#owner-login").value="synthetic.owner";document.querySelector("#owner-password").value="Synthetic456!";document.querySelector("#owner-signin").click();return 1})()');
      await until('window.__review.pulseStarts>0');
      await nap(600);
      console.log('  after the entry that binds the computer: pulse started ' + await js('window.__review.pulseStarts') + ' time(s), beats=' + await js('window.__review.beats'));
      assert.equal(await js('window.__review.pulseStarts'), 1, 'the pulse did not start exactly once');
      assert.ok(await js('window.__review.beats') >= 1, 'the pulse never asked the server');
    },
    async 'a revoked entry takes the side panel and the snapshot viewer away'() {
      await section('control');
      await until('!!document.querySelector("#risk-tbl tbody tr[data-key]")');
      await js('document.querySelector("#risk-tbl tbody tr[data-key]").click()');
      await until('!!document.querySelector("#view-inner .ev[data-rep]")');
      await js('document.querySelector("#view-inner .ev[data-rep]").click()');
      await until('document.getElementById("app").classList.contains("with-panel") && !!document.querySelector("#panel-inner #ph img")');
      await js('document.querySelector("#panel-inner #ph img").click()');
      await until('!!document.querySelector("#lightbox img")');
      await js('window.__review.revoked()');
      await until('!!document.querySelector("#rail [data-go=conn][aria-current]")');
      console.log('  after the revocation: viewer on screen=' + await js('!!document.querySelector("#lightbox")') + ' · panel shown=' +
        await js('document.getElementById("app").classList.contains("with-panel")') + ' · panel contents left=' +
        await js('document.getElementById("panel-inner").childElementCount + document.getElementById("panel-title").textContent.length'));
      assert.equal(await js('!!document.querySelector("#lightbox")'), false, 'the snapshot viewer stayed over the revoked screen');
      assert.equal(await js('document.getElementById("app").classList.contains("with-panel")'), false, 'the side panel stayed over the revoked screen');
      assert.equal(await js('document.getElementById("panel-inner").childElementCount + document.getElementById("panel-title").textContent.length'), 0, 'data of the closed entry stayed in the panel');
      assert.match(await toast(), /отозван/i);
    },
  };
  const results = {};
  for (const [name, run] of Object.entries(cases)) {
    try {
      await open(name === 'the pulse of a pult bound at start starts once');
      await run();
      assert.deepEqual(await js('window.__review.errors'), [], 'page errors');
      console.log('PASS ' + name); results[name] = true;
    } catch (error) { console.log('FAIL ' + name + ': ' + String(error.message).split('\n')[0]); results[name] = false; }
    finally { close(); }
  }
  const failed = Object.values(results).filter(ok => !ok).length;
  fs.writeFileSync(path.join(lab, 'RESULTS.json'), JSON.stringify({ realPage: true, page, results }, null, 2));
  console.log(`${failed ? 'FAILED' : 'Analyst UI review passed'}: ${Object.keys(results).length - failed}/${Object.keys(results).length} against ${page}`);
  app.exit(failed ? 1 : 0);
}).catch(error => { console.error(error); app.exit(1); });
