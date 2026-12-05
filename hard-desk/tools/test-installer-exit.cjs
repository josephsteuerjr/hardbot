// The installer's exit request against the real main process, with the page made
// unresponsive on purpose. One unanswered question must not leave the watcher locked,
// a cancelled request must not quit the program once the page finally answers, no answer
// is not a clean form, and an open form still keeps the program running.
// Isolated lab only: profile, shared/ and the request folder (LOCALAPPDATA is redirected
// before the application is loaded; nothing reaches the owner's %LOCALAPPDATA%\Hard).
// Needs `node build.mjs` first: the window takes out/ui and out/preload.js.
const { app, BrowserWindow } = require('electron');
const { buildSync } = require('esbuild');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const lab = path.resolve(process.env.HARD_QA_ROOT || path.join(__dirname, '../out'), 'installer-exit-' + Date.now());
const data = path.join(lab, 'data'), local = path.join(lab, 'local');
fs.mkdirSync(data, { recursive: true }); fs.mkdirSync(local, { recursive: true });
process.env.HARD_USER_DATA = data;       // profile and shared/ of the test
process.env.LOCALAPPDATA = local;        // the installer request folder of the test
process.env.NODE_PATH = path.join(__dirname, '../node_modules');
require('node:module').Module._initPaths();
process.argv.push('--tray');             // the window opens only on our "second instance"
BrowserWindow.prototype.show = function () {}; // never show a QA window over the user's session
app.disableHardwareAcceleration();
// No icon in the user's notification area either: the tray is replaced, the window is not.
try { Object.defineProperty(require('electron'), 'Tray', { configurable: true, writable: true, value: class { setToolTip() {} on() {} } }); } catch { /* a short-lived tray icon */ }

const requestFile = path.join(local, 'Hard', 'installer-requests',
  crypto.createHash('sha256').update(process.execPath.toLowerCase()).digest('hex') + '.request');
fs.mkdirSync(path.dirname(requestFile), { recursive: true });
const ask = () => fs.writeFileSync(requestFile, 'synthetic-installer');  // what the installer's helper writes
const withdraw = () => fs.rmSync(requestFile, { force: true });           // …and removes when it stops waiting
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let quits = 0;
// A real quit ends the process and the installer's helper then removes its request;
// the test keeps the process alive to observe it, so it removes the request itself.
app.quit = () => { quits++; withdraw(); };

// The application registers its scheme while loading, i.e. before app is ready.
// HARD_MAIN_SOURCE is another main.ts (an unmodified copy) to see the «before» behaviour.
buildSync({ entryPoints: [process.env.HARD_MAIN_SOURCE || path.join(__dirname, '../src/main/main.ts')], outfile: path.join(lab, 'main.js'),
  bundle: true, platform: 'node', format: 'cjs', target: 'node22', external: ['electron', 'electron-updater', 'original-fs'],
  define: { __HARD_PRODUCT__: JSON.stringify('manager'), __HARD_TRANSITION_ORIGIN__: '""', __HARD_TRANSITION_PUBLIC_KEY__: '""' } });
fs.cpSync(path.join(__dirname, '../out/ui'), path.join(lab, 'ui'), { recursive: true });
fs.copyFileSync(path.join(__dirname, '../out/preload.js'), path.join(lab, 'preload.js'));
fs.cpSync(path.join(__dirname, '../icons'), path.join(lab, 'icons'), { recursive: true });
require(path.join(lab, 'main.js'));

app.whenReady().then(async () => {
  let w;
  try {
    await sleep(500);                       // start(): protocol, IPC, tray, the installer watcher
    app.emit('second-instance', {}, []);    // open the window without --tray
    await sleep(300);
    w = BrowserWindow.getAllWindows()[0];
    assert.ok(w, 'the application opened its window');
    const js = code => w.webContents.executeJavaScript(code);
    for (let i = 0; i < 100 && !(await js('!!document.querySelector("#manager-go")').catch(() => false)); i++) await sleep(100);
    assert.equal(await js('!!document.querySelector("#manager-go")'), true, 'the entry screen did not open');
    const hang = ms => js(`setTimeout(() => { const end = Date.now() + ${ms}; while (Date.now() < end) {} }, 0)`); // arms a busy page

    // 1. The installer asks while the page is busy, then gives up and withdraws the request.
    //    A late answer to that withdrawn question must not close the program.
    await hang(5000);
    await sleep(300); ask();
    await sleep(900); withdraw();
    await sleep(5200);
    assert.equal(quits, 0, 'a cancelled request quit the program once the page answered');
    // 2. The installer is told to retry («Повторить») with the page responsive again.
    ask();
    for (let i = 0; i < 20 && quits < 1; i++) await sleep(150);
    assert.equal(quits, 1, 'the request after a hung page was ignored: nothing to close, the program must leave');
    withdraw();
    // 3. An open form is the only reason to keep running; the watcher is free for the next try.
    quits = 0;
    await js('document.querySelector("#manager-login").dataset.hardDirty = "1"');
    ask();
    await sleep(2000);
    assert.equal(quits, 0, 'an open form was not kept');
    await js('delete document.querySelector("#manager-login").dataset.hardDirty');
    for (let i = 0; i < 20 && quits < 1; i++) await sleep(150);
    assert.equal(quits, 1, 'the watcher stayed busy after "form open": the closed form did not let the program leave');
    withdraw();
    // 4. No answer within the limit is not a clean form. The same request is asked again
    //    once the page responds, without another request from the installer.
    quits = 0;
    await hang(4500);
    await sleep(300); ask();
    await sleep(3200);
    assert.equal(quits, 0, 'an unanswered page was taken for a clean form');
    for (let i = 0; i < 30 && quits < 1; i++) await sleep(150);
    assert.equal(quits, 1, 'the request was not asked again after the page started answering');
    withdraw();
    assert.ok(fs.existsSync(path.join(data, 'pult.log')), 'the application did not run on the test profile');
    fs.writeFileSync(path.join(lab, 'RESULTS.json'), JSON.stringify({ realMainProcess: true, hungPage: true, cancelledRequestQuitsLate: false,
      retryAfterHangAnswered: true, openFormKeepsRunning: true, watcherNotLeftBusy: true, unansweredIsNotClean: true }, null, 2));
    console.log('Installer exit: hung page, cancelled request, retry, open form and unanswered page passed against the real main process.');
    app.exit(0);
  } catch (error) { console.error(error); fs.writeFileSync(path.join(lab, 'ERROR.txt'), String(error.stack)); app.exit(1); }
  finally { if (w && !w.isDestroyed()) w.destroy(); }
}).catch(error => { console.error(error); app.exit(1); });
