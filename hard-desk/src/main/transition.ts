import { app, net } from "electron";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, lstatSync, readFileSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { DEFAULT_SERVER, PRODUCT_ID } from "./product";
import { readCallQueue, readSettings, writeFieldToken, writeSettings } from "./store";
import { fetchBuffered } from "./transport";

declare const __HARD_TRANSITION_ORIGIN__: string;
type Transfer = { uid: number; credential: string; product: string };

export async function resumeTransition(): Promise<void> {
  if (process.platform !== "win32" || (PRODUCT_ID !== "hard" && PRODUCT_ID !== "soft")) return;
  const path = join(app.getPath("userData"), "transition-account.bin");
  if (!existsSync(path)) return;
  const file = lstatSync(path);
  if (!file.isFile() || file.isSymbolicLink() || file.size > 32768) throw Error("Профиль перехода требует сверки.");

  const bytes = readFileSync(path);
  const plaintext = execFileSync(join(process.resourcesPath, "process-check.exe"), ["unseal-transition"], {
    input: bytes, windowsHide: true, timeout: 5000, maxBuffer: 32768,
  });
  let transfer: Transfer;
  try { transfer = JSON.parse(plaintext.toString("utf8")); }
  finally { plaintext.fill(0); }
  if (!Number.isSafeInteger(transfer.uid) || transfer.uid === 0 || transfer.product !== PRODUCT_ID ||
      typeof transfer.credential !== "string" || !/^[A-Za-z0-9_-]{20,512}$/.test(transfer.credential))
    throw Error("Профиль перехода требует сверки.");

  const origin = __HARD_TRANSITION_ORIGIN__ || DEFAULT_SERVER;
  const response = await fetchBuffered((url, init) => net.fetch(url, init), origin + "/api/identity", {
    headers: { "X-App-Token": transfer.credential, "X-Work-Product": PRODUCT_ID, "X-Client-Version": app.getVersion() },
  }, 8000);
  if (!response.ok) throw Error("Сервер не подтвердил вход.");
  const identity = await response.json() as { uid?: number; employee?: string; username?: string };
  if (identity.uid !== transfer.uid) throw Error("Сервер вернул другую учётную запись.");

  const settings = readSettings(), queue = readCallQueue();
  const owner = createHash("sha256").update(origin + "\nuid:" + transfer.uid).digest("hex");
  if ((settings.fieldServer && settings.fieldServer !== origin) || (queue?.entries.length && queue.owner !== owner) ||
      (settings.fieldDevice?.telegram_id && settings.fieldDevice.telegram_id !== transfer.uid))
    throw Error("Прежний профиль принадлежит другому входу.");
  if (!readFileSync(path).equals(bytes)) throw Error("Профиль изменился во время перехода.");
  writeFieldToken(transfer.credential);
  writeSettings({ fieldServer: origin, fieldDevice: { ...settings.fieldDevice, name: settings.fieldDevice?.name || "Windows",
    employee: identity.employee || settings.fieldDevice?.employee, username: identity.username || settings.fieldDevice?.username,
    telegram_id: transfer.uid } });
  unlinkSync(path);
}
