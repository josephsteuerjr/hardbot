import { app, BrowserWindow, dialog, ipcMain, shell } from "electron";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { tmpdir } from "node:os";
import { execFile, execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { FIXED_PRODUCT } from "../main/product";
import { discoverProfiles, hasProfile, jsonFile, profilesAt, type OldProfile } from "../main/profile-discovery";
import { importData } from "../main/migration";
import { prepareBackup } from "./recovery";
import { pathToFileURL } from "node:url";
// Electron presents app.asar as a virtual directory. Copy its physical bytes
// through original-fs when preparing the independent removal runtime.
const rawFs = require("original-fs") as typeof import("node:fs");

let win: BrowserWindow | null = null, busy = false, completed = false, removing = false;
let target = "", candidates: OldProfile[] = [], profile = "", preview = false, automaticUpdate = false, lastBackup = "";
let removedFormer: string[] = [];
const product = FIXED_PRODUCT!;
const helper = () => join(process.resourcesPath, "process-check.exe");
const exeName = () => "hard-" + product.id + ".exe";
// The wizard window is grouped under its own identity, so the taskbar shows
// the product icon instead of the default Electron one.
const wizardId = () => product.appId + ".setup" + (process.env.HARD_SETUP_QA_BUILD ? "_setupqa" : "");
function option(name: string): string { const i = process.argv.indexOf(name); return i >= 0 ? process.argv[i + 1] || "" : ""; }
function checkRoot(root: string): void {
  if (!isAbsolute(root) || !existsSync(join(root, "Uninstall hard-" + product.id + ".exe")) || !existsSync(join(root, exeName())) || resolve(root).toLowerCase() === resolve(profile).toLowerCase()) throw new Error("Не найдена установленная программа");
}
function execute(exe: string, args: string[], timeout = 180000): Promise<number> {
  return new Promise((resolve, reject) => execFile(exe, args, { windowsHide: true, timeout, encoding: "utf8", maxBuffer: 1024 * 1024 }, error => {
    if (!error) resolve(0); else if (typeof error.code === "number") resolve(error.code); else reject(new Error("Операция не завершилась. Проверьте, закрыта ли программа, и повторите."));
  }));
}
function windowsQuote(value: string): string {
  return '"' + value.replace(/(\\*)"/g, '$1$1\\"').replace(/(\\+)$/g, '$1$1') + '"';
}
// NSIS requires /D= as the unquoted final tail, including spaces. Normal CRT
// argument quoting silently ignores it and can install into the wrong folder.
function executeNsis(exe: string, args: string[]): Promise<number> {
  return new Promise((resolve, reject) => {
    const child = spawn(exe, args.map(a => a.startsWith("/D=") || a.startsWith("_?=") || !/[\s"]/.test(a) ? a : windowsQuote(a)), {
      windowsHide: true, windowsVerbatimArguments: true, argv0: windowsQuote(exe), stdio: "ignore",
    });
    child.once("error", () => reject(new Error("Не удалось запустить установку. Повторите операцию.")));
    child.once("exit", code => resolve(code ?? 2));
  });
}
function registrationInfo(key: string): { present: boolean; path: string } {
  const file = join(app.getPath("userData"), "registration-" + key + ".json");
  execFileSync(helper(), ["registration", key, file], { windowsHide: true, timeout: 8000, stdio: "ignore" });
  const value = jsonFile(file);
  return { present: value?.present === true || !!value?.path, path: String(value?.path || "") };
}
function registration(): string {
  // electron-builder's stable UUIDv5 key, derived from the public product id.
  const keys: Record<string, string> = JSON.parse(readFileSync(join(__dirname, "setup-registry.json"), "utf8"));
  return registrationInfo(keys[product.id]).path;
}
const FORMER_INSTALLATIONS = [
  { appId: "ru.rimborso.crm.pilot", executable: "hard-crm" },
  { appId: "ru.rimborso.crm.manager.internal", executable: "hard-crm" },
  { appId: "ru.rimborso.crm.analyst.internal", executable: "hard-crm" },
  ...["hard", "manager", "analyst"].flatMap(id => [
    { appId: "ru.rimborso.rehearsal." + id, executable: "hard-" + id },
    { appId: "ru.rimborso.rehearsal.release-upgrade." + id, executable: "hard-" + id },
  ]),
];
function formerRegistryKey(appId: string): string {
  const bytes = createHash("sha1").update(Buffer.from("50e065bc313411e69bab38c9862bdaf3", "hex")).update(appId).digest().subarray(0, 16);
  bytes[6] = (bytes[6] & 15) | 80; bytes[8] = (bytes[8] & 63) | 128;
  const hex = bytes.toString("hex");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
async function removeFormerInstallations(): Promise<void> {
  for (const former of FORMER_INSTALLATIONS) {
    const key = formerRegistryKey(former.appId), found = registrationInfo(key);
    if (!found.present) continue;
    if (!found.path) {
      execFileSync(helper(), ["unregister", key], { windowsHide: true, timeout: 8000, stdio: "ignore" });
      if (registrationInfo(key).present) throw new Error("Windows не сняла регистрацию прежней CRM.");
      removedFormer.push(former.appId);
      continue;
    }
    const executable = former.executable + ".exe", uninstaller = join(found.path, "Uninstall " + former.executable + ".exe");
    if (!existsSync(join(found.path, executable)) || !existsSync(uninstaller)) throw new Error("Прежняя CRM найдена, но её деинсталлятор повреждён: " + found.path);
    progress("Удаляем прежнюю CRM…");
    await closeApplication(found.path, executable);
    const native = join(app.getPath("userData"), "former-remove-" + key + ".exe");
    rawFs.copyFileSync(uninstaller, native);
    const code = await executeNsis(native, ["/S", "/currentuser", "_?=" + found.path]);
    for (let i = 0; i < 100 && existsSync(join(found.path, executable)); i++) await new Promise(r => setTimeout(r, 200));
    if (code !== 0 || existsSync(join(found.path, executable)) || registrationInfo(key).present)
      throw new Error("Прежняя CRM не удалилась. Профиль сохранён; повторите установку.");
    removedFormer.push(former.appId);
  }
}
// Hard was released under another name until 3.4.16. Its shortcuts point to the
// executable this installation replaces: remove them next to the new ones.
// Taskbar pins keep working and are left to Windows.
const FORMER_NAMES: Record<string, string[]> = { hard: ["Взыскание СНГ"] };
function removeFormerShortcuts(): void {
  const names = new Set((FORMER_NAMES[product.id] || []).map(name => name + (process.env.HARD_SETUP_QA_BUILD ? " — проверка" : "") + ".lnk"));
  if (!names.size) return;
  const installed = resolve(join(target, exeName())).toLowerCase();
  const folders = [app.getPath("desktop"), join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs")];
  const visit = (folder: string, depth: number) => {
    let entries;
    try { entries = readdirSync(folder, { withFileTypes: true }); } catch { return; }
    for (const entry of entries) {
      const file = join(folder, entry.name);
      if (entry.isDirectory()) { if (depth > 0) visit(file, depth - 1); }
      else if (names.has(entry.name)) {
        try { if (resolve(shell.readShortcutLink(file).target).toLowerCase() === installed) rmSync(file); } catch { /* a shortcut of another copy */ }
      }
    }
  };
  for (const folder of folders) visit(folder, 1);
}
async function closeApplication(root:string,exe:string) {
  if (await execute(helper(), [root,exe], 8000)===0)return;
  progress("Завершаем работу программы…");
  const check = await execute(helper(), ["close",root,exe], 45000);
  // The helper ends any program that did not refuse to leave. One that is still
  // running refused: an unsaved form or a send in progress is kept for the user.
  if (check === 2) throw new Error("Программа ещё работает: не сохранена изменённая форма или отправляется запись. Сохраните форму, дождитесь отправки или завершите работу программы через значок у часов (правой кнопкой мыши — «Завершить работу») и нажмите «Повторить».");
  if (check !== 0) throw new Error("Windows не подтвердила завершение программы. Повторите операцию.");
}
export function startUninstaller(): void {
  if (!product) { app.exit(2); return; }
  const ready = option("--hard-uninstall-ready");
  if (ready) { removing = true; target = resolve(ready); boot(); return; }
  // Never keep a running frontend inside the directory being removed.
  const root = dirname(process.execPath), temporary = mkdtempSync(join(tmpdir(), "hard-wizard-"));
  try {
    for (const entry of readdirSync(root, { withFileTypes: true })) {
      if (entry.isFile() && !/^Uninstall |\.log$|^hard-install\.json$/i.test(entry.name)) cpSync(join(root, entry.name), join(temporary, entry.name));
    }
    cpSync(join(root, "locales"), join(temporary, "locales"), { recursive: true });
    mkdirSync(join(temporary, "resources"));
    for (const file of ["app.asar", "process-check.exe"]) rawFs.copyFileSync(join(root, "resources", file), join(temporary, "resources", file));
    const forwarded = process.argv.filter(arg => /^\/S$/i.test(arg) || /^--remote-debugging-port=\d+$/.test(arg));
    // This child owns the interactive window. SW_HIDE suppresses its first
    // ShowWindow call on Windows, even after BrowserWindow.show().
    const p = spawn(join(temporary, exeName()), ["--hard-uninstall-ready", root, ...forwarded], { detached: true, windowsHide: false, stdio: "ignore" }); p.unref();
    app.exit(0);
  }
  catch { app.exit(2); }
}
export function startInstaller(): void { if (!product) { app.exit(2); return; } boot(); }
function boot(): void {
  preview = process.argv.includes("--setup-preview");
  app.setName(product.name + " — мастер");
  if (process.platform === "win32") app.setAppUserModelId(wizardId());
  const user = mkdtempSync(join(tmpdir(), "hard-wizard-profile-"));
  app.setPath("userData", user);
  app.once("will-quit", () => {
    try {
      const cleanup = join(tmpdir(), "hard-cleanup-" + process.pid + ".exe"); cpSync(helper(), cleanup);
      for (const dir of [user, ...(process.argv.includes("--hard-uninstall-ready") ? [dirname(process.execPath)] : [])]) {
        if (dirname(resolve(dir)).toLowerCase() !== resolve(tmpdir()).toLowerCase() || !/^hard-wizard-/.test(dir.split(/[\\/]/).pop() || "")) continue;
        const p = spawn(cleanup, ["cleanup", dir, String(process.pid)], { detached: true, windowsHide: true, stdio: "ignore" }); p.unref();
      }
    } catch { /* OS temporary-directory cleanup remains available */ }
  });
  profile = process.env.HARD_SETUP_QA_DATA || join(process.env.LOCALAPPDATA || "", "Hard", product.dataName, "data");
  app.whenReady().then(async () => {
    if (!removing) target = registration() || join(process.env.LOCALAPPDATA || "", "Programs", "hard-" + product.id);
    const d = process.argv.find(a => /^\/D=/i.test(a));
    if (d && !removing) target = resolve(d.slice(3));
    if (removing) { checkRoot(target); const registered = registration(); if (!registered || resolve(registered).toLowerCase() !== resolve(target).toLowerCase()) throw new Error("Папка не совпадает с установленной программой"); }
    const silent = process.argv.some(a => /^\/S$/i.test(a));
    // electron-updater starts the wizard silently with --updated. The window
    // shows progress, applies the transaction and closes by itself.
    automaticUpdate = silent && !preview && !removing && process.argv.includes("--updated");
    if (!preview && silent && !automaticUpdate) {
      const code = await apply(""); app.exit(code.ok ? 0 : 2); return;
    }
    if (!removing && !automaticUpdate) candidates = discoverProfiles(product.id, { appData: app.getPath("appData"), localAppData: process.env.LOCALAPPDATA, home: app.getPath("home"),
      shortcuts: [app.getPath("desktop"), join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs")], readShortcut: p => shell.readShortcutLink(p) }, profile);
    win = new BrowserWindow({ width: 960, height: 700, minWidth: 820, minHeight: 610, frame: false, thickFrame: false, show: false, backgroundColor: "#f8eee0", title: product.name + (removing ? " — удаление" : " — установка"),
      icon: join(__dirname, 'setup', 'icon.ico'),
      webPreferences: { preload: join(__dirname, "setup-preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false } });
    const url = pathToFileURL(join(__dirname, "setup", "index.html")).href;
    function trusted(e: Electron.IpcMainInvokeEvent): void { if (e.sender !== win?.webContents || e.senderFrame !== win.webContents.mainFrame || e.senderFrame.url !== url) throw new Error("Недопустимый запрос"); }
    ipcMain.handle("setup:state", e => { trusted(e); return state(); });
    ipcMain.handle("setup:choose", async (e, kind: unknown) => {
      trusted(e); if (busy || completed || removing || hasProfile(profile, product.id)) return state();
      if (kind !== "folder" && kind !== "file") return state();
      const result = await dialog.showOpenDialog(win!, { title: kind === "folder" ? "Где лежала прежняя программа?" : "Ярлык или EXE прежней программы", properties: kind === "folder" ? ["openDirectory"] : ["openFile"],
        filters: kind === "file" ? [{ name: "Программа, ярлык или настройки", extensions: ["lnk", "exe", "json"] }] : undefined });
      if (!result.canceled) {
        const found = profilesAt(result.filePaths[0], product.id, p => shell.readShortcutLink(p));
        if (!found.length) return { ...state(), message: "Здесь подходящих настроек не нашлось. Выберите папку комплекта или его ярлык." };
        candidates = [...new Map([...found, ...candidates].map(c => [c.source, c])).values()];
      }
      return state();
    });
    ipcMain.handle("setup:apply", async (e, source: unknown) => { trusted(e); if (typeof source !== "string") return { ok: false }; return apply(source); });
    ipcMain.handle("setup:recover", async e => { trusted(e); return apply("", true); });
    ipcMain.handle("setup:finish", (e, launch: unknown) => { trusted(e); if (busy) return false; if (completed && !removing && launch === true) { const p = spawn(join(target, exeName()), [], { detached: true, stdio: "ignore", windowsHide: true }); p.unref(); } app.quit(); return true; });
    ipcMain.on("setup:window", (e, action: string) => { if (e.sender !== win?.webContents) return; if (action === "minimize") win?.minimize(); if (action === "close" && !busy) app.quit(); });
    win.on("close", e => { if (busy) e.preventDefault(); });
    win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    win.webContents.on("will-navigate", (e, next) => { if (next !== url) e.preventDefault(); });
    await win.loadURL(url);
    if (process.platform === "win32") await execute(helper(), ["window", win.getNativeWindowHandle().readBigUInt64LE().toString(), String(process.pid)], 8000);
    win.show();
    if (preview && process.env.HARD_SETUP_SHOT) { await new Promise(r => setTimeout(r, 800)); const shot = await win.webContents.capturePage(); writeFileSync(process.env.HARD_SETUP_SHOT, shot.toPNG()); app.quit(); }
  }).catch(() => { if (win) win.webContents.send("setup:progress", "Не удалось открыть мастер. Повторите запуск установщика."); else app.exit(2); });
  app.on("window-all-closed", () => app.quit());
}
function state() { return { name: product.name, version: app.getVersion(), removing, target, visible: win?.isVisible() ?? false, installed: existsSync(join(target, exeName())), current: hasProfile(profile, product.id),
  candidates: candidates.map(c => ({ source: c.source, label: c.label, last: c.last, kind: c.kind })), preview, automaticUpdate,
  canRecover: !removing && product.id !== "analyst" && existsSync(join(target, exeName())), backup: lastBackup, removedFormer }; }
function progress(text: string) { win?.webContents.send("setup:progress", text); }
async function apply(source: string, recovery = false): Promise<{ ok: boolean; message?: string; backup?: string; removedFormer?: string[] }> {
  if (busy || completed || preview) return { ok: false, message: preview ? "Это предварительный просмотр" : "Дождитесь окончания операции" };
  busy = true;
  removedFormer = [];
  let recoveryBackup = "", recoveryReceipt = "";
  try {
    const candidate = source ? candidates.find(c => c.source === source) : null;
    if (source && (!candidate || hasProfile(profile, product.id))) throw new Error("Действующий вход уже сохранён. Перенос поверх него запрещён.");
    const dataLocation = relative(target, profile);
    if (!dataLocation || (!isAbsolute(dataLocation) && !/^\.\.(?:[\\/]|$)/.test(dataLocation)))
      throw new Error("Папка программы содержит рабочий профиль. Для сохранения данных нужна другая папка программы.");
    const payload = join(process.resourcesPath, "application-installer.exe");
    if (recovery) {
      if (removing || product.id === "analyst") throw new Error("Восстановление недоступно для этой операции.");
      checkRoot(target);
      const registered = registration();
      if (!registered || resolve(registered).toLowerCase() !== resolve(target).toLowerCase()) throw new Error("Установленная программа не совпадает с записью Windows. Восстановление остановлено.");
    }
    if (removing) checkRoot(target);
    else {
      progress("Проверяем файл установки…");
      const manifest = jsonFile(join(process.resourcesPath, "setup-payload.json"));
      if (!manifest || manifest.product !== product.id || manifest.version !== app.getVersion() ||
          createHash("sha512").update(readFileSync(payload)).digest("base64") !== manifest.sha512)
        throw new Error("Установщик повреждён. Используйте новую копию файла.");
    }
    await closeApplication(target,exeName());
    if (recovery) {
      progress("Сохраняем резервную копию профиля…");
      const saved = prepareBackup(profile, product.id as "hard" | "soft" | "manager",
        process.env.HARD_SETUP_QA_RECOVERY || join(process.env.LOCALAPPDATA || "", "Hard", "recovery"));
      recoveryBackup = saved.backup;
      recoveryReceipt = saved.receipt;
      lastBackup = saved.backup;
    }
    if (removing || recovery) {
      progress("Удаляем программу…");
      // Run an independent copy with NSIS's explicit _?= root. Otherwise the
      // uninstaller relaunches itself and its first process may exit early.
      const native = join(app.getPath("userData"), "native-remove.exe");
      rawFs.copyFileSync(join(target, "Uninstall hard-" + product.id + ".exe"), native);
      const code = await executeNsis(native, ["/S", "/currentuser", "_?=" + target]);
      for (let i = 0; i < 100 && existsSync(join(target, exeName())); i++) await new Promise(r => setTimeout(r, 200));
      if (code !== 0 || existsSync(join(target, exeName())) || registration()) throw new Error("Удаление не завершено. Настройки сохранены; повторите операцию.");
      removeFormerShortcuts();
    }
    if (!removing) {
      await removeFormerInstallations();
      progress("Устанавливаем " + product.name + "…");
      // electron-updater passes --force-run to the OUTER wizard. Forward it
      // to NSIS, which owns launching the installed executable after replacement.
      const code = await executeNsis(payload, ["/S", "/currentuser", ...process.argv.filter(a => a === "--updated" || a === "--force-run"), "/D=" + target]);
      if (code !== 0 || !existsSync(join(target, exeName()))) throw new Error(code === 2
        ? "Не удалось заменить файлы прежней версии. Повторите обновление через несколько секунд."
        : "Windows не завершила установку. Повторите операцию.");
      removeFormerShortcuts();
      if (candidate) { progress("Переносим выбранные настройки…"); importData(candidate.source, profile, product.id); }
    }
    if (recovery) {
      progress("Сбрасываем старый вход в новой версии…");
      const code = await execute(join(target, exeName()), ["--hard-recovery-cleanup", "--hard-recovery-receipt=" + recoveryReceipt], 60000);
      const receipt = jsonFile(recoveryReceipt);
      if (code !== 0 || receipt?.status !== "completed") throw new Error(String(receipt?.error || "Новая версия не подтвердила сброс входа. Профиль и резервная копия сохранены."));
    }
    completed = true; return { ok: true, backup: recoveryBackup || undefined, removedFormer };
  } catch (error) { return { ok: false, message: (error as Error).message + (recoveryBackup ? " Резервная копия: " + recoveryBackup : "") }; }
  finally { busy = false; }
}
