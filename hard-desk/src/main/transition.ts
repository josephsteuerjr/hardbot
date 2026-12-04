import { app, net } from "electron";
import { existsSync, lstatSync, readFileSync, renameSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { DEFAULT_SERVER, PRODUCT_ID } from "./product";
import { openReplacedRecord, readCallQueue, readFieldToken, readSettings, unprotectWindows, writeFieldToken, writeSettings } from "./store";
import { fetchBuffered } from "./transport";

declare const __HARD_TRANSITION_ORIGIN__: string;
type Transfer = { uid: number; credential: string; product?: string };
type Account = { credential?: string; kind?: string; uid?: number; pending?: boolean; password?: boolean; login_required?: boolean };
const TOKEN = /^[A-Za-z0-9_-]{20,512}$/;
const data = () => app.getPath("userData");

function smallFile(path: string): Buffer {
  const file = lstatSync(path);
  if (!file.isFile() || file.isSymbolicLink() || file.size === 0 || file.size > 32768) throw Error("Файл требует сверки.");
  return readFileSync(path);
}
function crmRecord(path: string): Account {
  return JSON.parse(openReplacedRecord(smallFile(path))) as Account;
}
/** Calls left by the program from before the CRM belong to a sign-in that no
 * longer exists: they can neither be sent nor signed in under. They are set
 * aside next to the profile instead of blocking the next sign-in. */
function setAsideLegacyCalls(): void {
  for (const name of ["calls-pending.bin", "calls-pending.bin.tmp"]) {
    const source = join(data(), name);
    if (!existsSync(source)) continue;
    try {
      if (name === "calls-pending.bin" && !readCallQueue()?.entries.length) continue;
      renameSync(source, source.replace(/(\.bin(?:\.tmp)?)$/, ".before-crm$1"));
    } catch { /* An unreadable queue stays in place. */ }
  }
}
function accepted(transfer: Account | Transfer | null): transfer is Transfer {
  return !!transfer && Number.isSafeInteger(transfer.uid) && transfer.uid !== 0 &&
    typeof transfer.credential === "string" && TOKEN.test(transfer.credential);
}
type Pending = { transfer: Transfer | null; source: string; settle: () => void };
/** Each source is read at most once per start. The saved sign-in of the replaced
 * version is retired only once the server has answered for it: a start without
 * an answer keeps it for the next one. */
function nextTransfer(): Pending {
  const handed = join(data(), "transition-account.bin"), saved = join(data(), "crm-account.bin");
  const settle = () => { try { renameSync(saved, saved.replace(/\.bin$/, ".transitioned.bin")); } catch { /* Read again on the next start. */ } };
  if (existsSync(handed)) {
    let transfer: Transfer | null = null;
    try {
      // Sign-in written by the removed transition gate of 3.4.15–3.4.16: plain Windows protection.
      const value = JSON.parse(unprotectWindows(smallFile(handed)).toString("utf8")) as Transfer;
      if (value.product === PRODUCT_ID && accepted(value)) transfer = value;
    } catch { /* An unreadable record leaves the usual sign-in form. */ }
    setAsideLegacyCalls();
    try { unlinkSync(handed); } catch { /* The gate record is not read twice either way. */ }
    return { transfer, source: "transition-account.bin", settle() {} };
  }
  if (!existsSync(saved)) return { transfer: null, source: "", settle() {} };
  let transfer: Transfer | null = null;
  try {
    const value = crmRecord(saved);
    // Only a confirmed employee session continues in Hard or Soft.
    if (value.kind === "employee" && !value.login_required && !value.pending && !value.password && accepted(value))
      transfer = { uid: value.uid, credential: value.credential };
  } catch { /* An unreadable record leaves the usual sign-in form. */ }
  setAsideLegacyCalls();
  if (!transfer) settle();
  return { transfer, source: "crm-account.bin", settle };
}

/** Continue the sign-in of the previous CRM in this program. Nothing here can
 * stop the start: on any failure the usual sign-in form opens. */
export async function resumeTransition(): Promise<string | undefined> {
  if (process.platform !== "win32" || (PRODUCT_ID !== "hard" && PRODUCT_ID !== "soft")) return undefined;
  const settings = readSettings();
  const pending = nextTransfer();
  const { transfer, source } = pending;
  if (!source) {
    if (settings.crmCarryOverWait) writeSettings({ crmCarryOverWait: undefined });
    return undefined;
  }
  if (!transfer) return "сохранённый вход прежней CRM не подходит для этой программы — нужен вход по логину и паролю";
  // After a start without an answer the next attempts wait a little, so that
  // working without a connection is not delayed every time.
  const waiting = Number(settings.crmCarryOverWait) || 0;
  if (waiting && Date.now() - waiting < 10 * 60_000) return undefined;
  // A sign-in made in this program in the meantime is never replaced by the old session.
  if (readFieldToken()) { pending.settle(); return undefined; }

  const origin = __HARD_TRANSITION_ORIGIN__ || DEFAULT_SERVER;
  if ((settings.fieldServer && settings.fieldServer !== origin) ||
      (settings.fieldDevice?.telegram_id && settings.fieldDevice.telegram_id !== transfer.uid)) {
    pending.settle();
    return "профиль на этом компьютере принадлежит другому входу или серверу — он не изменён";
  }
  let response: Response;
  try {
    response = await fetchBuffered((url, init) => net.fetch(url, init), origin + "/api/identity", {
      headers: { "X-App-Token": transfer.credential, "X-Work-Product": PRODUCT_ID, "X-Client-Version": app.getVersion() },
    }, 8000);
  } catch {
    writeSettings({ crmCarryOverWait: Date.now() });
    return "сервер не ответил о входе прежней CRM — вход будет перенесён при следующем запуске";
  }
  pending.settle();
  if (!response.ok) return "сервер не подтвердил вход прежней CRM (HTTP " + response.status + ") — нужен вход по логину и паролю";
  const identity = await response.json() as { uid?: number; pending?: boolean; employee?: string; username?: string };
  if (identity.uid === 0 || identity.pending) return "сервер ещё не подтвердил устройство прежней версии — нужен вход по логину и паролю";
  if (identity.uid !== transfer.uid) return "сервер узнал другую учётную запись — нужен вход по логину и паролю";
  writeFieldToken(transfer.credential);
  writeSettings({ crmCarryOverWait: undefined, fieldServer: origin, fieldDevice: { ...settings.fieldDevice, name: settings.fieldDevice?.name || "Windows",
    employee: identity.employee || settings.fieldDevice?.employee, username: identity.username || settings.fieldDevice?.username,
    telegram_id: transfer.uid } });
  return "вход прежней CRM перенесён из " + source;
}
