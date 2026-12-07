import { cpSync, existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statfsSync, writeFileSync } from "node:fs";
import { createHash, randomUUID } from "node:crypto";
import { dirname, join, relative, resolve } from "node:path";
import type { ProductId } from "../main/product";
import { jsonFile } from "../main/profile-discovery";

type RecoveryProduct = Extract<ProductId, "hard" | "soft" | "manager">;
type Entry = { path: string; size: number; sha256: string };

function files(root: string): Entry[] {
  const out: Entry[] = [];
  const visit = (dir: string) => {
    for (const name of readdirSync(dir).sort()) {
      const path = join(dir, name), info = lstatSync(path);
      if (info.isSymbolicLink() || !info.isDirectory() && !info.isFile()) throw new Error("Профиль содержит неподдерживаемую ссылку или файл. Копирование остановлено.");
      if (info.isDirectory()) visit(path);
      else out.push({ path: relative(root, path), size: info.size,
        sha256: createHash("sha256").update(readFileSync(path)).digest("hex") });
    }
  };
  if (existsSync(root)) visit(root);
  return out;
}

function copyProfile(source: string, target: string): Entry[] {
  const before = files(source), bytes = before.reduce((sum, entry) => sum + entry.size, 0);
  const stats = statfsSync(dirname(target)), free = stats.bfree * stats.bsize;
  if (free < bytes + 256 * 1024 * 1024) throw new Error("Недостаточно места для резервной копии профиля.");
  for (const entry of before) {
    const from = join(source, entry.path), to = join(target, entry.path);
    mkdirSync(dirname(to), { recursive: true });
    cpSync(from, to, { force: false, errorOnExist: true, verbatimSymlinks: true });
  }
  const after = files(target);
  if (JSON.stringify(before) !== JSON.stringify(after)) throw new Error("Резервная копия не совпала с профилем. Вход не сброшен.");
  return before;
}

function readWork(profile: string, decrypt: (bytes: Buffer) => string): { entries: number; owner: boolean } {
  if (!existsSync(profile)) return { entries: 0, owner: false };
  const queue = join(profile, "calls-pending.bin");
  let entries = 0;
  if (existsSync(queue)) {
    const value = JSON.parse(decrypt(readFileSync(queue)));
    if (!value || !Array.isArray(value.entries)) throw new Error("Очередь звонков повреждена. Вход не сброшен.");
    entries = value.entries.length;
  }
  for (const name of readdirSync(profile)) {
    if (/^draft-[a-f0-9]{64}\.bin$/.test(name)) JSON.parse(decrypt(readFileSync(join(profile, name))));
  }
  if (existsSync(join(profile, "calls-pending.bin.tmp")) || existsSync(join(profile, "field-erase.pending")))
    throw new Error("В профиле есть незавершённая операция с рабочими данными. Сначала нужен разбор профиля.");
  return { entries, owner: entries > 0 };
}

function atomicSettings(profile: string, value: Record<string, unknown>): void {
  const target = join(profile, "settings.json"), temp = target + ".recovery-tmp";
  writeFileSync(temp, JSON.stringify(value, null, 2), { flag: "wx", flush: true });
  renameSync(temp, target);
}

export function resetLogin(profile: string, product: RecoveryProduct, decrypt: (bytes: Buffer) => string): { keptWork: boolean } {
  if (!["hard", "soft", "manager"].includes(product)) throw new Error("Этот продукт не поддерживается восстановлением.");
  const work = readWork(profile, decrypt), settings = jsonFile(join(profile, "settings.json")) || {};
  if (product !== "manager" && work.owner && !settings.fieldDevice?.telegram_id)
    throw new Error("У неотправленных звонков не найден владелец. Вход не сброшен; нужен разбор профиля.");
  let fieldDevice: unknown;
  if (product !== "manager" && work.owner && settings.fieldDevice?.telegram_id) {
    const identity = settings.fieldDevice;
    fieldDevice = { id: identity.id, name: identity.name, telegram_id: identity.telegram_id };
  }
  const next: Record<string, unknown> = { ...settings, device: undefined, fieldDevice, crmCarryOverWait: undefined };
  for (const key of Object.keys(next)) if (next[key] === undefined) delete next[key];
  mkdirSync(profile, { recursive: true });
  atomicSettings(profile, next);
  for (const name of ["device.key", "field.key", "device.key.tmp", "field.key.tmp",
    "crm-account.bin", "crm-account.transitioned.bin", "transition-account.bin", "settings.json.tmp"])
    rmSync(join(profile, name), { force: true });
  for (const name of readdirSync(profile)) if (/^enroll-[a-f0-9]{64}\.bin$/.test(name)) rmSync(join(profile, name), { force: true });
  rmSync(join(profile, "cache"), { recursive: true, force: true });
  return { keptWork: work.owner };
}

export function prepareBackup(profile: string, product: RecoveryProduct, root: string): { backup: string; receipt: string } {
  const operation = randomUUID(), stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const base = join(root, stamp + "-" + product + "-" + operation.slice(0, 8));
  const target = join(base, "profile");
  if (resolve(target).toLowerCase() === resolve(profile).toLowerCase() || relative(profile, target).startsWith("..") === false)
    throw new Error("Некорректная папка резервной копии.");
  mkdirSync(dirname(target), { recursive: true });
  const manifest = copyProfile(profile, target);
  const receipt = join(base, "receipt.json");
  writeFileSync(receipt, JSON.stringify({ operation_id: operation, product, at: new Date().toISOString(),
    source: profile, backup: target, files: manifest.length, status: "prepared",
    sha256: createHash("sha256").update(JSON.stringify(manifest)).digest("hex") }, null, 2), { flag: "wx" });
  return { backup: base, receipt };
}

export function finishBackup(path: string, keptWork: boolean, error = ""): void {
  const receipt = jsonFile(path);
  if (!receipt || receipt.status !== "prepared") throw new Error("Квитанция резервной копии недействительна.");
  const temp = path + ".tmp";
  writeFileSync(temp, JSON.stringify({ ...receipt, status: error ? "failed" : "completed", keptWork,
    finished_at: new Date().toISOString(), error: error || undefined }, null, 2), { flag: "wx", flush: true });
  renameSync(temp, path);
}

export function backupAndReset(profile: string, product: RecoveryProduct, root: string,
                               decrypt: (bytes: Buffer) => string): { backup: string; keptWork: boolean } {
  readWork(profile, decrypt);
  const saved = prepareBackup(profile, product, root);
  const result = resetLogin(profile, product, decrypt);
  finishBackup(saved.receipt, result.keptWork);
  return { backup: saved.backup, keptWork: result.keptWork };
}
