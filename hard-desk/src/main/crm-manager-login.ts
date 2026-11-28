/** Read-only reuse of the current Windows user's existing Manager login.
 * This module is main-process-only; no credential or profile path is exposed
 * through preload. Local role/name fields are never authorization evidence.
 */
import { createDecipheriv, createHash } from 'node:crypto';
import { lstatSync, readFileSync, existsSync } from 'node:fs';
import { join, dirname, resolve, parse } from 'node:path';
import { execFileSync } from 'node:child_process';
import { directOpen, isDirect, unprotectWindows } from './windows-dpapi';
import {ownLogin,ownFingerprint} from './crm-account';
import {CRM_REHEARSAL} from './product';

export const PILOT_BASE = 'https://hard.rimborso.ru/crm-pilot';
const AUTHORITY_ORIGINS = new Set(['https://hard.rimborso.ru', 'https://hard.rimborso.ru:8080',
  // Existing profiles can retain the project's former address. It is only
  // local provenance: exchange ALWAYS targets PILOT_BASE on the current host.
  'https://rim-borso.duckdns.org']);
function trustedAuthority(value: unknown): boolean {
  try {
    if (typeof value !== 'string') return false;
    const url = new URL(value);
    return AUTHORITY_ORIGINS.has(url.origin) && url.pathname === '/' &&
      !url.username && !url.password && !url.search && !url.hash;
  } catch { return false; }
}

export class ManagerLoginError extends Error {
  constructor(public code: string, message: string) { super(message); }
}

export function managerProfile(): string {
  if (!process.env.LOCALAPPDATA) throw new ManagerLoginError('profile_missing', 'Windows не сообщил папку профиля.');
  return join(process.env.LOCALAPPDATA, 'Hard', 'manager', 'data');
}

function checkedFile(profile: string, name: string, maximum: number): Buffer {
  const target = resolve(profile, name);
  if (dirname(target) !== resolve(profile)) throw new Error('Invalid profile filename');
  let cursor = target;
  while (cursor !== parse(cursor).root) {
    const info = lstatSync(cursor);
    if (info.isSymbolicLink()) throw new ManagerLoginError('profile_redirected', 'Папка входа перенаправлена. Автоматическое подключение остановлено.');
    cursor = dirname(cursor);
  }
  const info = lstatSync(target);
  if (!info.isFile() || info.size > maximum) throw new ManagerLoginError('profile_invalid', 'Сохранённый вход имеет неизвестный формат.');
  return readFileSync(target);
}

export function managerFingerprint(profile = managerProfile()): string {
  return createHash('sha256').update(checkedFile(profile, 'device.key', 16384)).digest('hex');
}

export function existingManagerStatus(): { available: boolean; text: string } {
  try {
    const profile = managerProfile();
    if (!existsSync(join(profile, 'device.key'))) return {available: false, text: 'Сначала войдите в установленный Руководитель на этом компьютере.'};
    const settings = JSON.parse(checkedFile(profile, 'settings.json', 1024 * 1024).toString('utf8'));
    if (!trustedAuthority(settings.server)) return {available: false, text: 'Сохранённый Руководитель подключён к другому серверу.'};
    managerFingerprint(profile);
    return {available: true, text: 'Найден сохранённый вход Руководителя. Личность и права проверит сервер.'};
  } catch { return {available: false, text: 'Не удалось прочитать сохранённый вход Руководителя.'}; }
}

export function readExistingManagerSession(profile = managerProfile(), unprotect = unprotectWindows,
  keyName = 'device.key', serverKey = 'server'): { credential: string; fingerprint: string } {
  const settingsRaw = checkedFile(profile, 'settings.json', 1024 * 1024);
  const settings = JSON.parse(settingsRaw.toString('utf8'));
  if (!trustedAuthority(settings[serverKey])) throw new ManagerLoginError('authority_mismatch', 'Сохранённый вход относится к другому серверу.');
  const blob = checkedFile(profile, keyName, 16384);
  let credential: string, stateRaw: Buffer | undefined, key: Buffer | undefined;
  try {
    if (isDirect(blob)) credential = directOpen(blob);
    else if (['v10', 'v11'].includes(blob.subarray(0, 3).toString('ascii'))) {
      if (blob.length < 32) throw new Error('Invalid encrypted token');
      stateRaw = checkedFile(profile, 'Local State', 16 * 1024 * 1024);
      const wrapped = Buffer.from(JSON.parse(stateRaw.toString('utf8')).os_crypt.encrypted_key, 'base64');
      if (wrapped.subarray(0, 5).toString('ascii') !== 'DPAPI') throw new Error('Unknown Windows key');
      key = unprotect(wrapped.subarray(5));
      if (key.length !== 32) throw new Error('Invalid Windows key');
      const cipher = createDecipheriv('aes-256-gcm', key, blob.subarray(3, 15));
      cipher.setAuthTag(blob.subarray(-16));
      credential = Buffer.concat([cipher.update(blob.subarray(15, -16)), cipher.final()]).toString('utf8');
    } else {
      credential = unprotect(blob).toString('utf8');
    }
    if (!/^[A-Za-z0-9_-]{20,512}$/.test(credential)) throw new Error('Invalid token');
  } catch {
    throw new ManagerLoginError('windows_login_unavailable', 'Windows не подтвердил сохранённый вход. Откройте исходную программу под тем же пользователем Windows.');
  } finally { key?.fill(0); }
  const currentServer = JSON.parse(checkedFile(profile, 'settings.json', 1024 * 1024).toString('utf8'))[serverKey];
  if (currentServer !== settings[serverKey] ||
      !blob.equals(checkedFile(profile, keyName, 16384)) ||
      (stateRaw && !stateRaw.equals(checkedFile(profile, 'Local State', 16 * 1024 * 1024)))) {
    throw new ManagerLoginError('login_changed', 'Вход Руководителя изменился во время проверки. Повторите подключение.');
  }
  return {credential, fingerprint: createHash('sha256').update(blob).digest('hex')};
}

export type EntrySource = 'manager' | 'hard' | 'soft' | 'analyst' | 'crm';
export const ENTRY_SOURCES: EntrySource[] = ['crm','manager', 'soft', 'hard', 'analyst'];
export const ENTRY_LABELS: Record<EntrySource, string> = {
  manager: 'Руководитель', hard: 'Сотрудник Хард', soft: 'Сотрудник Софт', analyst: 'Аналитик',crm:'CRM',
};
function entryProfile(source: EntrySource): string {
  if (!ENTRY_SOURCES.includes(source) || !process.env.LOCALAPPDATA)
    throw new ManagerLoginError('profile_missing', 'Не найден сохранённый вход.');
  return join(process.env.LOCALAPPDATA, 'Hard', source, 'data');
}
export function entryFingerprint(source: EntrySource): string {
  if(source==='crm')return ownFingerprint();
  if (source === 'manager') return managerFingerprint();
  const profile = entryProfile(source);
  if (source === 'analyst') return analystCredentials(profile).fingerprint;
  const settings = JSON.parse(checkedFile(profile, 'settings.json', 1024 * 1024).toString('utf8'));
  if (!trustedAuthority(settings.fieldServer))
    throw new ManagerLoginError('authority_mismatch', 'Сохранённый вход относится к другому серверу.');
  return createHash('sha256').update(JSON.stringify([source, new URL(settings.fieldServer).origin]))
    .update(checkedFile(profile, 'field.key', 16384)).digest('hex');
}
function analystRecord(profile: string): {raw: Buffer; record: any} {
  const raw = checkedFile(profile, 'backend-settings.json', 1024 * 1024);
  const value = JSON.parse(raw.toString('utf8'));
  const record = value.profiles ? value.profiles[value.active] : value;
  if (!record || !trustedAuthority(record.url))
    throw new ManagerLoginError('authority_mismatch', 'Сохранённый вход относится к другому серверу.');
  return {raw, record};
}
function analystDeviceFingerprint(): string {
  const source = process.env.HARD_CRM_SOURCE;
  const executable = source ? process.env.PYTHON || 'python' : join(process.resourcesPath, 'backend', 'hard-backend.exe');
  const args = source ? ['-X', 'utf8', '-m', 'pult.desk_backend', '--crm-device-fingerprint'] : ['--crm-device-fingerprint'];
  const result = execFileSync(executable, args, {cwd: source, windowsHide: true, timeout: 15000,
    maxBuffer: 4096, encoding: 'utf8'}).trim();
  if (!/^[a-f0-9]{64}$/.test(result)) throw new Error('Не подтверждено устройство Аналитика.');
  return result;
}
export function readExistingLogin(source: EntrySource): {credential: string; fingerprint: string;
  kind: 'manager' | 'employee' | 'analyst' | 'analyst-device'; deviceFingerprint?: string; profileUrl?:string} {
  if(source==='crm')return ownLogin();
  if(CRM_REHEARSAL)throw new ManagerLoginError('profile_missing','Используйте учётную запись тестовой CRM.');
  if (source === 'manager') return {...readExistingManagerSession(), kind: 'manager'};
  const profile = entryProfile(source), fingerprint = entryFingerprint(source);
  if (source !== 'analyst') {
    const result = readExistingManagerSession(profile, unprotectWindows, 'field.key', 'fieldServer');
    if (entryFingerprint(source) !== fingerprint) throw new Error('Сохранённый вход изменился.');
    return {...result, fingerprint, kind: 'employee'};
  }
  return analystCredentials(profile);
}
let cachedAnalyst: {key:string;value:{credential:string;fingerprint:string;kind:'analyst'|'analyst-device';profileUrl:string;deviceFingerprint?:string}} | undefined;
function analystCredentials(profile:string) {
  const {raw, record} = analystRecord(profile);
  const active = JSON.parse(raw.toString('utf8')).active || '';
  const key = JSON.stringify([profile,active,record.url,record.device_token]);
  if (cachedAnalyst?.key === key) return cachedAnalyst.value;

  let credential = String(record.device_token || '');
  if (credential.startsWith('dpapi-v1:'))
    credential = unprotectWindows(Buffer.from(credential.slice(9), 'base64')).toString('utf8');
  const kind = credential.startsWith('account:') ? 'analyst' : 'analyst-device';
  if (kind === 'analyst') credential = credential.slice(8);
  if (!/^[A-Za-z0-9_-]{20,512}$/.test(credential)) throw new Error('Сохранённый вход Аналитика недоступен.');
  if (!raw.equals(checkedFile(profile, 'backend-settings.json', 1024 * 1024))) throw new Error('Вход Аналитика изменился.');
  const fingerprint = createHash('sha256').update(JSON.stringify(['analyst',active,record.url,kind,credential])).digest('hex');
  const value = {credential,fingerprint,kind:kind as 'analyst'|'analyst-device',profileUrl:record.url,
    ...(kind === 'analyst-device' ? {deviceFingerprint:analystDeviceFingerprint()} : {})};
  cachedAnalyst = {key,value};
  return value;
}
export function existingLogins(): {source: EntrySource; label: string; available: boolean}[] {
  if(CRM_REHEARSAL)return [{source:'crm',label:ENTRY_LABELS.crm,available: (()=>{try{ownLogin();return true;}catch{return false;}})()}];
  return ENTRY_SOURCES.map(source => {
    try {
      if(source==='crm'){ownLogin();return {source,label:ENTRY_LABELS[source],available:true};}
      if (source === 'manager') return {source, label: ENTRY_LABELS[source], available: existingManagerStatus().available};
      const profile = entryProfile(source);
      if (source === 'analyst') analystRecord(profile);
      else {
        entryFingerprint(source);
        const settings = JSON.parse(checkedFile(profile, 'settings.json', 1024 * 1024).toString('utf8'));
        if (!trustedAuthority(settings.fieldServer)) throw new Error('Other origin');
      }
      return {source, label: ENTRY_LABELS[source], available: true};
    } catch { return {source, label: ENTRY_LABELS[source], available: false}; }
  });
}
