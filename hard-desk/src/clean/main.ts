import { app, BrowserWindow, ipcMain, shell } from "electron";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { tmpdir } from "node:os";
import { execFile, execFileSync, spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { pathToFileURL } from "node:url";

const PRODUCTS = [
  { id: "hard", name: "Взыскание Хард", appId: "ru.rimborso.hard.field" },
  { id: "soft", name: "Взыскание Софт", appId: "ru.rimborso.hard.soft" },
  { id: "manager", name: "Взыскание СНГ — Руководитель", appId: "ru.rimborso.hard.manager" },
] as const;
const FORMER = [
  { appId: "ru.rimborso.crm.pilot", executable: "hard-crm" },
  { appId: "ru.rimborso.crm.manager.internal", executable: "hard-crm" },
  { appId: "ru.rimborso.crm.analyst.internal", executable: "hard-crm" },
  ...["hard", "manager", "analyst"].flatMap(id => [
    { appId: "ru.rimborso.rehearsal." + id, executable: "hard-" + id },
    { appId: "ru.rimborso.rehearsal.release-upgrade." + id, executable: "hard-" + id },
  ]),
];
const KNOWN = [
  ...PRODUCTS.map(p => ({ appId: p.appId, executable: "hard-" + p.id })),
  { appId: "ru.rimborso.hard.analyst", executable: "hard-analyst" }, ...FORMER,
];
const EXECUTABLES = new Set(KNOWN.map(item => item.executable + ".exe"));
const QA = !!process.env.HARD_CLEAN_QA_BUILD;
const SUFFIX = QA ? "_setupqa" : "";
const helper = () => join(process.resourcesPath, "process-check.exe");
const programRoot = () => process.env.HARD_CLEAN_QA_PROGRAMS || join(process.env.LOCALAPPDATA || "", "Programs");
const receiptRoot = () => process.env.HARD_CLEAN_QA_RECEIPTS || app.getPath("desktop");
let win: BrowserWindow | null = null;
let busy = false, completed = false, progressText = "", receipt = "", detected: string[] = [], lastError = "";
let removed: string[] = [], removalNotes: string[] = [], unregistered: string[] = [];

function execute(exe: string, args: string[], timeout = 180000): Promise<number> {
  return new Promise((resolve, reject) => execFile(exe, args, { windowsHide: true, timeout, encoding: "utf8", maxBuffer: 1024 * 1024 }, error => {
    if (!error) resolve(0); else if (typeof error.code === "number") resolve(error.code); else reject(error);
  }));
}
function windowsQuote(value: string): string {
  return '"' + value.replace(/(\\*)"/g, '$1$1\\"').replace(/(\\+)$/g, '$1$1') + '"';
}
function executeNsis(exe: string, args: string[]): Promise<number> {
  return new Promise((resolve, reject) => {
    const child = spawn(exe, args.map(a => a.startsWith("/D=") || a.startsWith("_?=") || !/[\s"]/.test(a) ? a : windowsQuote(a)), {
      windowsHide: true, windowsVerbatimArguments: true, argv0: windowsQuote(exe), stdio: "ignore",
    });
    const timer = setTimeout(() => { child.kill(); resolve(2); }, 60000);
    child.once("error", error => { clearTimeout(timer); reject(error); });
    child.once("exit", code => { clearTimeout(timer); resolve(code ?? 2); });
  });
}
function registryKey(appId: string): string {
  const bytes = createHash("sha1").update(Buffer.from("50e065bc313411e69bab38c9862bdaf3", "hex")).update(appId).digest().subarray(0, 16);
  bytes[6] = (bytes[6] & 15) | 80; bytes[8] = (bytes[8] & 63) | 128;
  const hex = bytes.toString("hex");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}
function jsonCommand(command: string, value: string): any {
  if (command === "version") {
    try {
      const output = execFileSync(helper(), [command, value], { windowsHide: true, timeout: 10000, encoding: "utf8" });
      return JSON.parse(output);
    } catch { return null; }
  }
  const file = join(app.getPath("userData"), command + "-" + createHash("sha256").update(value).digest("hex") + ".json");
  const code = spawnSync(helper(), [command, value, file], { windowsHide: true, timeout: 10000, stdio: "ignore" }).status;
  if (code !== 0) return null;
  try { return JSON.parse(readFileSync(file, "utf8")); } catch { return null; }
}
function registration(appId: string): { present: boolean; path: string } {
  return jsonCommand("registration", registryKey(appId + SUFFIX)) || { present: false, path: "" };
}
function unregister(appId: string): void {
  const code = spawnSync(helper(), ["unregister", registryKey(appId + SUFFIX)], { windowsHide: true, timeout: 10000, stdio: "ignore" }).status;
  if (code !== 0 || registration(appId).present) throw new Error("Windows не снял регистрацию " + appId);
  unregistered.push(appId);
}
function safeProgramRoot(root: string, executable: string): string {
  if (!isAbsolute(root)) throw new Error("Некорректная папка программы");
  const path = resolve(root), lower = path.toLowerCase();
  const forbidden = [process.env.USERPROFILE, process.env.LOCALAPPDATA, process.env.APPDATA, app.getPath("desktop"), app.getPath("downloads"), app.getPath("documents")]
    .filter(Boolean).map(value => resolve(String(value)).toLowerCase());
  if (dirname(path) === path || forbidden.includes(lower) || lower === resolve(app.getPath("userData")).toLowerCase()) throw new Error("Небезопасная папка программы: " + path);
  if (!existsSync(join(path, executable + ".exe")) && !existsSync(join(path, "resources", "app.asar")) && !existsSync(join(path, "hard-install.json")))
    throw new Error("Папка не похожа на нашу установку: " + path);
  return path;
}
async function removeInstallation(root: string, executable: string, appId = ""): Promise<void> {
  root = safeProgramRoot(root, executable);
  const executables = readdirSync(root).filter(name => EXECUTABLES.has(name));
  for (const current of [...new Set([executable + ".exe", ...executables])]) {
    const code = await execute(helper(), ["kill", root, current], 30000);
    if (code !== 0) throw new Error("Не удалось завершить " + current);
  }
  if (appId) {
    const uninstaller = join(root, "Uninstall " + executable + ".exe");
    if (existsSync(uninstaller)) {
      const copy = join(app.getPath("userData"), "remove-" + executable + ".exe");
      cpSync(uninstaller, copy);
      const result = await executeNsis(copy, ["/S", "/currentuser", "_?=" + root]);
      if (result !== 0) removalNotes.push("Прямое удаление после отказа деинсталлятора: " + executable);
    }
  }
  if (existsSync(root)) {
    await execute(helper(), ["kill", root, "Uninstall " + executable + ".exe"], 30000);
    let lastError: unknown = null;
    for (let attempt = 0; attempt < 40 && existsSync(root); attempt++) {
      try { rmSync(root, { recursive: true, force: true }); lastError = null; }
      catch (error) { lastError = error; await new Promise(r => setTimeout(r, 500)); }
    }
    if (existsSync(root)) throw new Error("Не удалось удалить папку: " + root + (lastError ? " — " + String(lastError) : ""));
  }
  if (appId) unregister(appId);
  removed.push(root);
}
function shortcutRoots(): string[] {
  if (process.env.HARD_CLEAN_QA_SHORTCUTS) return [process.env.HARD_CLEAN_QA_SHORTCUTS];
  return [app.getPath("desktop"), join(app.getPath("appData"), "Microsoft", "Windows", "Start Menu", "Programs"),
    join(app.getPath("appData"), "Microsoft", "Internet Explorer", "Quick Launch", "User Pinned", "Taskbar")];
}
function walk(folder: string, depth: number, visit: (path: string) => void): void {
  let entries;
  try { entries = readdirSync(folder, { withFileTypes: true }); } catch { return; }
  for (const entry of entries) {
    const path = join(folder, entry.name);
    if (entry.isDirectory() && depth > 0) walk(path, depth - 1, visit);
    else if (entry.isFile()) visit(path);
  }
}
function discoverRoots(): Set<string> {
  const roots = new Set<string>();
  walk(programRoot(), 4, path => { if (EXECUTABLES.has(path.split(/[\\/]/).pop() || "")) roots.add(dirname(path)); });
  for (const base of shortcutRoots()) walk(base, 2, path => {
    if (!/\.lnk$/i.test(path)) return;
    try {
      const target = shell.readShortcutLink(path).target;
      if (EXECUTABLES.has(target.split(/[\\/]/).pop() || "")) roots.add(dirname(target));
    } catch {}
  });
  return roots;
}
function dataRoots(): string[] {
  if (process.env.HARD_CLEAN_QA_DATA) return [process.env.HARD_CLEAN_QA_DATA];
  const local = process.env.LOCALAPPDATA || "", roaming = process.env.APPDATA || "";
  return [join(local, "Hard"), join(roaming, "Хард"), join(roaming, "hard-desk"),
    join(roaming, "Хард-сотрудник"), join(roaming, "Хард-аналитик"),
    ...KNOWN.map(item => join(local, item.appId)), ...KNOWN.map(item => join(roaming, item.appId))];
}
function removeShortcuts(): void {
  for (const base of shortcutRoots()) walk(base, 2, path => {
    if (!/\.lnk$/i.test(path)) return;
    try {
      const target = shell.readShortcutLink(path).target;
      if (EXECUTABLES.has(target.split(/[\\/]/).pop() || "")) rmSync(path, { force: true });
    } catch {}
  });
}
async function installProduct(id: string, version: string): Promise<void> {
  const payload = join(process.resourcesPath, "product-installers", id + ".exe");
  const manifest = JSON.parse(readFileSync(join(process.resourcesPath, "product-installers", id + ".json"), "utf8"));
  if (manifest.product !== id || manifest.version !== version || createHash("sha512").update(readFileSync(payload)).digest("base64") !== manifest.sha512)
    throw new Error("Повреждён пакет " + id);
  const target = join(programRoot(), "hard-" + id);
  const code = await executeNsis(payload, ["/S", "/currentuser", "/D=" + target]);
  if (code !== 0) throw new Error("Установка не удалась: " + id);
  const file = join(target, "hard-" + id + ".exe");
  if (!existsSync(file)) throw new Error("После установки нет EXE: " + file);
  const observed = jsonCommand("version", file);
  if (!observed || (observed.file_version !== version && observed.product_version !== version && observed.file_version !== version + ".0" && observed.product_version !== version + ".0"))
    throw new Error("Новая версия не подтверждена: " + id + " " + JSON.stringify(observed));
}
async function run(selected: string[]): Promise<{ ok: boolean; message?: string; receipt?: string }> {
  if (busy || completed) return { ok: false };
  busy = true; removed = []; removalNotes = []; unregistered = []; receipt = ""; lastError = "";
  try {
    const knownRoots = new Map<string, { executable: string; appIds: string[] }>();
    for (const item of KNOWN) {
      const found = registration(item.appId);
      if (!found.present) continue;
      if (!found.path) { unregister(item.appId); removed.push(item.appId); continue; }
      const current = knownRoots.get(found.path);
      if (current) current.appIds.push(item.appId);
      else knownRoots.set(found.path, { executable: item.executable, appIds: [item.appId] });
    }
    for (const [root, value] of knownRoots) {
      progressText = "Удаляем " + value.executable; win?.webContents.send("clean:progress", progressText);
      await removeInstallation(root, value.executable, value.appIds[0]);
      for (const appId of value.appIds.slice(1)) unregister(appId);
    }
    for (const root of discoverRoots()) {
      if (removed.includes(root) || !existsSync(root)) continue;
      const executable = readdirSync(root).find(name => EXECUTABLES.has(name));
      if (!executable) continue;
      progressText = "Удаляем остаток " + executable; win?.webContents.send("clean:progress", progressText);
      await removeInstallation(root, executable.replace(/\.exe$/i, ""));
    }
    for (const root of dataRoots()) if (existsSync(root)) rmSync(root, { recursive: true, force: true });
    removeShortcuts();
    for (const id of selected) {
      progressText = "Устанавливаем " + id; win?.webContents.send("clean:progress", progressText);
      await installProduct(id, app.getVersion());
    }
    completed = true;
    const report = { operation: "clean-installer-20261208", version: app.getVersion(), removed, unregistered, removal_notes: removalNotes,
      installed: selected, data_removed: true, backups_created: false, at: new Date().toISOString() };
    mkdirSync(receiptRoot(), { recursive: true });
    receipt = join(receiptRoot(), "clean-install-" + Date.now() + ".json");
    writeFileSync(receipt, JSON.stringify(report, null, 2) + "\n");
    return { ok: true, receipt };
  } catch (error) { lastError = (error as Error).message; return { ok: false, message: lastError }; }
  finally { busy = false; }
}
app.whenReady().then(async () => {
  const profile = mkdtempSync(join(tmpdir(), "hard-clean-install-")); app.setPath("userData", profile);
  detected = KNOWN.filter(item => registration(item.appId).present).map(item => item.executable.replace(/^hard-/, ""));
  detected = [...new Set([...detected, ...[...discoverRoots()].flatMap(root => {
    try { return readdirSync(root).filter(name => EXECUTABLES.has(name)).map(name => name.replace(/^hard-/, "").replace(/\.exe$/i, "")); } catch { return []; }
  })])];
  win = new BrowserWindow({ width: 900, height: 700, minWidth: 760, minHeight: 600, frame: false, show: false,
    backgroundColor: "#f8eee0", title: "Чистая установка 3.4.24", icon: join(__dirname, "icon.ico"),
    webPreferences: { preload: join(__dirname, "preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false } });
  const url = pathToFileURL(join(__dirname, "index.html")).href;
  const trusted = (e: Electron.IpcMainInvokeEvent) => { if (e.sender !== win?.webContents || e.senderFrame !== win.webContents.mainFrame || e.senderFrame.url !== url) throw new Error("invalid sender"); };
  ipcMain.handle("clean:state", e => { trusted(e); return { products: PRODUCTS, detected, version: app.getVersion(), busy, completed, progress: progressText, receipt, error: lastError }; });
  ipcMain.handle("clean:start", async (e, selected: unknown, confirmed: unknown) => {
    trusted(e);
    const ids = Array.isArray(selected) ? [...new Set(selected.filter(id => PRODUCTS.some(p => p.id === id)))] : [];
    if (!ids.length || confirmed !== true) return { ok: false, message: "Подтвердите полное удаление данных." };
    return run(ids);
  });
  ipcMain.on("clean:window", (e, action: string) => { if (e.sender !== win?.webContents) return; if (action === "minimize") win?.minimize(); if (action === "close" && !busy) app.quit(); });
  win.on("close", e => { if (busy) e.preventDefault(); });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", (e, next) => { if (next !== url) e.preventDefault(); });
  await win.loadURL(url); win.show();
});
app.on("window-all-closed", () => app.quit());
