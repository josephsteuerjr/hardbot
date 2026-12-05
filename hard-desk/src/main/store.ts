// Хранилище на этом компьютере: настройки открытым JSON, токен и кэш экранов —
// только зашифрованными (safeStorage = DPAPI учётной записи Windows). Скопированный
// на другую машину или под другого пользователя файл токена ничего не даёт.
import { app, safeStorage } from "electron";
import { existsSync, linkSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createDecipheriv, createHash, generateKeyPairSync, randomUUID } from "node:crypto";
import { join } from "node:path";

export interface Settings {
  server?: string;          // https://… — берётся из ссылки входа
  device?: { id?: number; name: string; created_at?: string; username?: string; role?: string; telegram_id?: number };
  fieldServer?: string;     // приложение выездника на ПК: свой вход
  // id — только у входа по ссылке; вход по логину-паролю пишет name/employee/username
  fieldDevice?: { id?: number; name: string; employee?: string; username?: string; telegram_id?: number; created_at?: string; loginChannel?: FieldLoginChannel };
  seenTrayHint?: boolean;
  theme?: "light" | "dark" | "system";
  [k: string]: unknown;
}

const dir = () => app.getPath("userData");
const file = (name: string) => join(dir(), name);
const sharedDir = () => process.env.HARD_USER_DATA ? join(process.env.HARD_USER_DATA, "shared")
  : join(process.env.LOCALAPPDATA || app.getPath("appData"), "Hard", "shared");

// Protected record formats of the replaced version: Windows DPAPI, an AES-GCM
// envelope with a Windows-wrapped key, or Electron safeStorage.
const DIRECT = Buffer.from("CRM-DPAPI-1\n"), ENVELOPE = Buffer.from("CRM-DPAPI-AES-1\n"), ELECTRON = Buffer.from("CRM-ELECTRON-1\n");
export function unprotectWindows(bytes: Buffer): Buffer {
  return execFileSync(join(process.resourcesPath, "process-check.exe"), ["unseal"], {
    input: bytes, windowsHide: true, timeout: 15000, maxBuffer: 1024 * 1024,
  });
}
export function openReplacedRecord(bytes: Buffer): string {
  const starts = (prefix: Buffer) => bytes.subarray(0, prefix.length).equals(prefix);
  if (starts(ELECTRON)) {
    if (!safeStorage.isEncryptionAvailable()) throw Error("Шифрование Windows недоступно.");
    return safeStorage.decryptString(bytes.subarray(ELECTRON.length));
  }
  if (starts(DIRECT)) return unprotectWindows(bytes.subarray(DIRECT.length)).toString("utf8");
  if (!starts(ENVELOPE)) throw Error("Неизвестный формат защищённых данных.");
  const size = bytes.readUInt32BE(ENVELOPE.length), offset = ENVELOPE.length + 4;
  if (size < 32 || size > 2048 || bytes.length < offset + size + 28) throw Error("Повреждён защищённый файл.");
  const end = offset + size + 12, key = unprotectWindows(bytes.subarray(offset, offset + size));
  try {
    if (key.length !== 32) throw Error("Некорректный ключ Windows.");
    const cipher = createDecipheriv("aes-256-gcm", key, bytes.subarray(end - 12, end));
    cipher.setAAD(bytes.subarray(0, end));
    cipher.setAuthTag(bytes.subarray(-16));
    return Buffer.concat([cipher.update(bytes.subarray(end, -16)), cipher.final()]).toString("utf8");
  } finally { key.fill(0); }
}

type PcIdentity = { privateKey: string; publicKey: string; fingerprint: string };
// A refused decryption leaves its error on the OpenSSL queue of this thread, and
// the next key read from a PEM string reports it. Records are therefore checked
// by their own public part and never parsed here; signing with them is unaffected.
function pcKeyOf(saved: unknown): PcIdentity | undefined {
  try {
    const { privateKey, publicKey, fingerprint } = saved as PcIdentity;
    const raw = Buffer.from(publicKey, "base64");
    if (typeof privateKey !== "string" || !privateKey.includes("PRIVATE KEY") || raw.length !== 32 ||
        raw.toString("base64") !== publicKey || createHash("sha256").update(raw).digest("hex") !== fingerprint) throw Error("Ключ компьютера не совпал.");
    return { privateKey, publicKey, fingerprint };
  } catch { return undefined; }
}
function newPcKey(): PcIdentity {
  const pair = generateKeyPairSync("ed25519");
  const raw = pair.publicKey.export({ type: "spki", format: "der" }).subarray(-32);
  return { privateKey: pair.privateKey.export({ type: "pkcs8", format: "pem" }).toString(),
    publicKey: raw.toString("base64"), fingerprint: createHash("sha256").update(raw).digest("hex") };
}
function readablePcKey(path: string): PcIdentity | undefined {
  try { return pcKeyOf(JSON.parse(open(readFileSync(path)))); } catch { return undefined; }
}
/** The key the replaced version kept for this computer. */
function replacedPcKey(): PcIdentity | undefined {
  for (const candidate of [file("pc-identity.profile.bin"), join(sharedDir(), "pc-identity.dpapi")]) {
    try {
      const found = pcKeyOf(JSON.parse(openReplacedRecord(readFileSync(candidate))));
      if (found) return found;
    } catch { /* absent, damaged or protected for another Windows user */ }
  }
  return undefined;
}
function savePcKey(target: string, identity: PcIdentity): void {
  const staged = target + ".tmp-" + randomUUID();
  try {
    writeFileSync(staged, seal(JSON.stringify(identity)), { flag: "wx", flush: true });
    linkSync(staged, target);
  }
  catch (error) { if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error; }
  finally { rmSync(staged, { force: true }); }
}
/** One installation key shared by Hard and Soft for this Windows user. A record
 * another profile protected is left alone: this profile then keeps its own key. */
export function pcIdentity(): PcIdentity {
  const base = sharedDir(), shared = join(base, "pc-identity.bin"), own = file("pc-identity.bin");
  mkdirSync(base, { recursive: true });
  const found = readablePcKey(shared);
  if (found) return found;
  if (!existsSync(shared)) savePcKey(shared, replacedPcKey() ?? newPcKey());
  const fromShared = readablePcKey(shared);
  if (fromShared) return fromShared;
  if (!existsSync(own)) savePcKey(own, replacedPcKey() ?? newPcKey());
  const fromOwn = readablePcKey(own);
  if (!fromOwn) throw new Error("Не удалось сохранить ключ компьютера в профиле Windows.");
  return fromOwn;
}

function ensure(): void {
  mkdirSync(join(dir(), "cache"), { recursive: true });
}

export function readSettings(): Settings {
  try {
    return JSON.parse(readFileSync(file("settings.json"), "utf8")) as Settings;
  } catch {
    return {};
  }
}

export function writeSettings(patch: Partial<Settings>): Settings {
  ensure();
  const next = { ...readSettings(), ...patch };
  for (const k of Object.keys(next)) if (next[k] === undefined) delete next[k];
  writeFileSync(file("settings.json.tmp"), JSON.stringify(next, null, 2));
  renameSync(file("settings.json.tmp"), file("settings.json"));
  return next;
}

function seal(text: string): Buffer {
  if (!safeStorage.isEncryptionAvailable()) throw new Error("шифрование Windows недоступно");
  return safeStorage.encryptString(text);
}

function open(buf: Buffer): string {
  return safeStorage.decryptString(buf);
}

/** Recovery material is durable before the first enroll HTTP request. */
export function preparedEnroll(key: string, token: string): string {
  ensure();
  const name = file("enroll-" + createHash("sha256").update(key).digest("hex") + ".bin");
  if (existsSync(name)) return open(readFileSync(name));
  writeFileSync(name + ".tmp", seal(token), { flush: true });
  renameSync(name + ".tmp", name);
  return token;
}

export function readToken(): string {
  try {
    return open(readFileSync(file("device.key")));
  } catch {
    return "";
  }
}

export function writeToken(token: string): void {
  ensure();
  writeFileSync(file("device.key"), seal(token));
}

const cacheName = (key: string) => join(dir(), "cache", createHash("sha256").update(key).digest("hex").slice(0, 32) + ".bin");

export function cacheGet(key: string): { at: string; data: unknown } | null {
  try {
    const hit = JSON.parse(open(readFileSync(cacheName(key))));
    const age = Date.now() - Date.parse(hit.at);
    return Number.isFinite(age) && age >= 0 && age <= 8 * 60 * 60 * 1000 ? hit : null;
  } catch {
    return null;
  }
}

let cacheEpoch = 0;
export const cacheGeneration = (): number => cacheEpoch;

export function cachePut(key: string, data: unknown, generation = cacheEpoch): void {
  if (generation !== cacheEpoch) return;
  try {
    ensure();
    writeFileSync(cacheName(key), seal(JSON.stringify({ at: new Date().toISOString(), data })));
  } catch {
    /* кэш — удобство: не записался, значит без связи экран будет пустым */
  }
}

/** Одна запись устарела (сервер ответил 404 на эту сущность). Эпоху НЕ сдвигает:
 *  404 одной сущности — не смена входа. Раньше каждый 404 сдвигал эпоху, и запрос,
 *  ушедший до него, возвращался странице ложным 409 «Вход или права изменились» —
 *  в том числе POST, который сервер уже выполнил. Смена входа и прав — clearCache(). */
export function cacheRemove(key: string): void {
  try { rmSync(cacheName(key), { force: true }); } catch { /* unavailable cache is optional */ }
}

export function clearCache(required = false): void {
  cacheEpoch++;
  try {
    const c = join(dir(), "cache");
    if (existsSync(c)) for (const f of readdirSync(c)) rmSync(join(c, f), { force: true });
  } catch (error) {
    if (required) throw error;
  }
}

/** Отзыв или «Выйти»: стереть токен, устройство и все кэши экранов. */
export function wipe(): void {
  try { rmSync(file("device.key"), { force: true }); } catch { /* */ }
  clearCache();
  writeSettings({ device: undefined });
}

// Приложение выездника на ПК — СВОЙ токен и свои поля настроек: один exe на
// машине может быть и пультом руководителя, и приложением выездника; входы
// независимы (на сервере это разные классы устройств).
export function readLocalFieldToken(): string {
  try {
    return open(readFileSync(file("field.key")));
  } catch {
    return "";
  }
}

type FieldLoginChannel = "internal" | "public";
interface SharedFieldLogin {
  origin: string;
  uid: number;
  channel: FieldLoginChannel;
  revision: number;
  token: string;
}
type FieldRevocation = "server" | "logout";
export interface FieldSession {
  token: string;
  shared?: Omit<SharedFieldLogin,"token">;
  revoked?: FieldRevocation;
}

const sharedLoginPrefix = (origin: string, uid: number, channel: FieldLoginChannel): string =>
  "field-login-" + createHash("sha256").update(JSON.stringify([origin, uid, channel])).digest("hex") + "-";

function readSharedFieldLogin(settings: Settings): FieldSession | undefined {
  const origin = settings.fieldServer, uid = settings.fieldDevice?.telegram_id;
  const channel = settings.fieldDevice?.loginChannel;
  if (!origin || !uid || (channel !== "internal" && channel !== "public")) return undefined;
  const base = sharedDir();
  const prefix = sharedLoginPrefix(origin, uid, channel);
  if (!existsSync(base)) return undefined;
  let latest = 0;
  for (const name of readdirSync(base)) {
    if (!name.startsWith(prefix)) continue;
    const match = /^(\d+)\.bin(?:\.(?:erase|revoked))?$/.exec(name.slice(prefix.length));
    const revision = match ? Number(match[1]) : 0;
    if (Number.isSafeInteger(revision) && revision > latest) latest = revision;
  }
  if (!latest) return undefined;
  const target = join(base, prefix + latest + ".bin");
  const shared = {origin, uid, channel, revision: latest};
  if (existsSync(target + ".erase")) return {token:"",shared,revoked:"server"};
  if (existsSync(target + ".revoked")) return {token:"",shared,revoked:"logout"};
  try {
    const value = JSON.parse(open(readFileSync(target))) as SharedFieldLogin;
    return value.origin === origin && value.uid === uid && value.channel === channel && value.revision === latest &&
      /^[A-Za-z0-9_-]{20,512}$/.test(value.token) ? {token:value.token,shared} : {token:""};
  } catch {
    return {token:""};
  }
}

export function readFieldSession(): FieldSession {
  if (existsSync(file("field-erase.pending"))) return {token:"",revoked:"server"};
  const local = readLocalFieldToken();
  return local ? readSharedFieldLogin(readSettings()) ?? {token:local} : {token:""};
}

export const readFieldToken = (): string => readFieldSession().token;

export function saveSharedFieldLogin(login: SharedFieldLogin): void {
  if (!Number.isSafeInteger(login.uid) || !login.uid || !Number.isSafeInteger(login.revision) || login.revision < 1 ||
      !/^[A-Za-z0-9_-]{20,512}$/.test(login.token)) throw new Error("Сервер не подтвердил общий вход.");
  const base = sharedDir();
  mkdirSync(base, { recursive: true });
  const target = join(base, sharedLoginPrefix(login.origin, login.uid, login.channel) + login.revision + ".bin");
  const temp = target + ".tmp-" + randomUUID();
  try {
    writeFileSync(temp, seal(JSON.stringify(login)), { flag: "wx", flush: true });
    renameSync(temp, target);
  } finally {
    rmSync(temp, { force: true });
  }
}

export function writeFieldToken(token: string): void {
  ensure();
  const target = file("field.key"), temp = target + ".tmp";
  writeFileSync(temp, seal(token), { flush: true });
  renameSync(temp, target);
}

export interface PendingCall { body: Record<string, unknown>; error?: string }
export interface CallQueue { owner: string; entries: PendingCall[] }
export function readCallQueue(): CallQueue | null {
  const path = file("calls-pending.bin");
  if (!existsSync(path)) return null;
  return JSON.parse(open(readFileSync(path))) as CallQueue;
}
export function writeCallQueue(queue: CallQueue): void {
  ensure();
  const path = file("calls-pending.bin"), temp = path + ".tmp";
  writeFileSync(temp, seal(JSON.stringify(queue)), { flush: true });
  renameSync(temp, path);
}
export function clearCallQueue(): void {
  for (const name of ["calls-pending.bin", "calls-pending.bin.tmp"]) rmSync(file(name), { force: true });
}

export function readDraft(key: string): unknown {
  const name = file("draft-" + createHash("sha256").update(key).digest("hex") + ".bin");
  return existsSync(name) ? JSON.parse(open(readFileSync(name))) : null;
}

export function hasFieldWork(): boolean {
  if (readCallQueue()?.entries.length) return true;
  for (const name of readdirSync(app.getPath("userData"))) {
    if (!/^draft-[a-f0-9]+\.bin$/.test(name)) continue;
    try {
      const draft = JSON.parse(open(readFileSync(file(name))));
      if (draft?.fields || draft?.office || typeof draft?.comment === "string") return true;
    } catch { return true; } // damaged work must be recovered before installing
  }
  return false;
}

// Durable unsent work may survive an update. Reject damaged storage, rather
// than requiring every valid offline queue to be sent before installation.
export function validateFieldWork(): void {
  readCallQueue();
  for(const name of readdirSync(app.getPath("userData"))){
    if(/^draft-[a-f0-9]+\.bin$/.test(name))JSON.parse(open(readFileSync(file(name))));
  }
}
export function writeDraft(key: string, draft: unknown): void {
  ensure();
  const name = file("draft-" + createHash("sha256").update(key).digest("hex") + ".bin");
  if (draft === null) { rmSync(name, { force: true }); return; }
  const data = JSON.stringify(draft);
  if (data.length > 256000) throw new Error("Черновик слишком большой");
  writeFileSync(name + ".tmp", seal(data), { flush: true }); renameSync(name + ".tmp", name);
}

export function wipeField(opts?: {discardWork?: boolean; expected?: FieldSession}): boolean {
  const settings = readSettings(), identity = settings.fieldDevice;
  const current = readFieldSession(), expected = opts?.expected ?? current;
  if (current.token !== expected.token || current.revoked !== expected.revoked ||
      current.shared?.revision !== expected.shared?.revision || current.shared?.channel !== expected.shared?.channel ||
      current.shared?.uid !== expected.shared?.uid || current.shared?.origin !== expected.shared?.origin) return false;
  const shared = expected.shared;
  if (shared && !expected.revoked) {
    const target = join(sharedDir(), sharedLoginPrefix(shared.origin, shared.uid, shared.channel) + shared.revision + ".bin");
    try { writeFileSync(target + (opts?.discardWork ? ".erase" : ".revoked"), "", { flag: "wx", flush: true }); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error; }
    rmSync(target, {force:true});
    if (readFieldSession().token) return false;
  }
  const pending = opts?.discardWork ? null : readCallQueue();
  const pendingErase = file("field-erase.pending");
  if(opts?.discardWork){
    writeFileSync(pendingErase, "", {flush:true});
    clearCallQueue();
    for(const name of readdirSync(app.getPath("userData"))){
      if(/^draft-[a-f0-9]+\.bin(?:\.tmp)?$/.test(name))rmSync(file(name),{force:true});
    }
  }
  clearCache(opts?.discardWork);
  rmSync(file("field.key"), { force: true });
  // The revoked token and cached cards go away. Retain only the principal
  // needed to recover its encrypted unsent calls after a new link is issued.
  writeSettings({ fieldDevice: pending?.entries.length && identity?.telegram_id
    ? { id: identity.id, name: identity.name, telegram_id: identity.telegram_id }
    : undefined });
  if (opts?.discardWork) rmSync(pendingErase, {force:true});
  return true;
}
