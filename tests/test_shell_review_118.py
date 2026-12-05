"""Оболочка 118: первый экран из снимка, продолжение смены, честный «Выйти», чек заголовком,
чужой 401/403 не стирает телефон, отказ показан отказом, прогрев не мешает человеку.

Проверяется НАСТОЯЩАЯ оболочка (server/miniapp/index.html) под node через
tests/shell_harness.js; люди, токены и ответы — синтетика. Пункты — из ревью
05.12.2026 (_local/client-review-2026-12-05/REVIEW.md) и задания по медленному
первому экрану.
"""
import json
from pathlib import Path

from shell_node import run_shell

INDEX = (Path(__file__).resolve().parent.parent / "server" / "miniapp" / "index.html").read_text("utf-8")

A = "TOK-A-aaaaaaaaaaaaaaaaaaaa"
HOST = "https://hard.test/"

PRELUDE = f'const A = "{A}", HOST = "{HOST}";\n' + r"""
const T = "app_token_sqlite_20261203", R = "account_role_sqlite_20261203";
const PERSONS = [{ rep: "R1", client: "ИВАНОВ И.", visited: false, n: 1, totals: [], ids: [], tels: [] },
                 { rep: "R2", client: "ПЕТРОВ П.", visited: false, n: 1, totals: [], ids: [], tels: [] }];
const FRESH = [PERSONS[0]];
const BOOT = { ok: true, uid: 7, kind: "agent", lang: "ru", persons: FRESH, roles: null,
               meta: { dropdowns: {}, formProtocolVersion: 3 }, employee: "Первый П." };
const snap = persons => ({ lang: "ru", meta: { dropdowns: {}, formProtocolVersion: 3 }, persons, kind: "agent", uid: 7,
                           employee: "Первый П.", roles: null, at: Date.now(), _credential: "token:" + A, _mode: "field" });
const login = role => ({ [T]: A, [R]: role });
const NOT_COURIER = { "/api/courier/context": () => ({ status: 404, body: {} }) };
const ME = { uid: 7, employee: "Первый П." };
const rows = html => String(html || "").split('class="pcard').length - 1;
// Сервер отвечает на портфель только после отдельного разрешения сценария.
function gatedBootstrap() {
  let release; const gate = new Promise(r => { release = r; });
  const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER, {
    "/api/bootstrap": async () => { await gate; return { status: 200, body: BOOT }; } }) });
  return { srv, release: () => release() };
}
const GEO = `navigator.geolocation={watchPosition:(ok,err,o)=>{return 1;},clearWatch(){},
  getCurrentPosition(ok){ok({coords:{latitude:1,longitude:2,accuracy:5},timestamp:Date.now()});}};`;
const localDay = d => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
"""


def _scenario(body: str) -> dict:
    return run_shell(PRELUDE + body)


# --- первый экран из снимка (медленное открытие, жалоба владельца) ---------------------------

def test_first_screen_is_drawn_from_the_snapshot_before_the_portfolio_arrives():
    out = _scenario(r"""
      const g = gatedBootstrap();
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: g.srv });
      await sleep(150);
      out.before = { list: !!p.el("plist"), rows: rows(p.html("plist")), answered: p.run("STATE.online") };
      g.release(); await p.booted();
      out.after = { rows: rows(p.html("plist")), persons: p.run("STATE.persons.length"), online: p.run("STATE.online") };
    """)
    # Портфель ещё не приехал, а список уже на экране — из снимка, после подтверждения входа.
    assert out["before"]["list"] is True and out["before"]["rows"] == 2, out
    assert out["after"] == {"rows": 1, "persons": 1, "online": True}, out


def test_a_touched_first_screen_is_not_redrawn_with_fresh_data():
    out = _scenario(r"""
      const g = gatedBootstrap();
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: g.srv });
      await sleep(150);
      const drawn = p.el("plist");
      for (const fn of p.docListeners.pointerdown || []) fn({});
      g.release(); await p.booted();
      out.same = p.el("plist") === drawn; out.rows = rows(p.html("plist")); out.persons = p.run("STATE.persons.length");
    """)
    # Человек уже тронул экран: свежие данные приходят в состояние, список из-под пальца не убирают.
    assert out["same"] is True and out["rows"] == 2 and out["persons"] == 1, out


def test_offline_start_after_the_first_screen_shows_the_snapshot():
    """Снимок уже на экране, а портфель не приехал: приложение продолжает работать с него.
    Переменная снимка объявлялась внутри try и читалась в catch — каждый офлайн-старт
    после первого экрана падал с ReferenceError."""
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER, {
        "/api/bootstrap": () => "neterr" }) });
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted();
      out.rows = rows(p.html("plist")); out.online = p.run("STATE.online"); out.problems = out.__problems;
      delete out.__problems;
    """)
    assert out["rows"] == 2 and out["online"] is False, out
    assert not out.get("problems"), out


# --- запись смены переживает перезагрузку -----------------------------------------------------

def test_shift_recording_survives_a_reload_and_uses_the_local_date():
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER,
        { "/api/track": () => ({ status: 200, body: { ok: true } }) }) });
      const now = new Date();
      const w = newWorld({ ls: Object.assign(login("agent"), { hb_day_on_sqlite_20261203: JSON.stringify(
        { session: "day:" + localDay(now) + "-s1", started: 1, employee: "Первый П." }) }) });
      const p = await openPage(w, { url: HOST, server: srv });
      p.run(GEO);
      await p.booted();
      out.on = p.run("DAY.on"); out.session = p.run("DAY.session"); out.owner = p.run("DAY.owner");
      out.kept = w.ls.getItem("hb_day_on_sqlite_20261203") != null;
      out.localDay = p.run("localDay(new Date(2026,11,5,23,30))");
    """)
    assert out["on"] is True, "запись смены не продолжилась после перезагрузки"
    assert out["session"] == _local_day() and out["owner"] == "Первый П." and out["kept"] is True, out
    assert out["localDay"] == "2026-12-05", "дата смены считается по UTC, а не по местному времени"


def _local_day():
    import datetime
    now = datetime.datetime.now()
    return f"day:{now.year}-{now.month:02d}-{now.day:02d}-s1"


def test_another_employees_shift_is_not_resumed():
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: NOT_COURIER });
      const now = new Date();
      const w = newWorld({ ls: Object.assign(login("agent"), { hb_day_on_sqlite_20261203: JSON.stringify(
        { session: "day:" + localDay(now) + "-s1", started: 1, employee: "Другой Д." }) }) });
      const p = await openPage(w, { url: HOST, server: srv });
      p.run(GEO);
      await p.booted();
      out.on = p.run("DAY.on"); out.cleared = w.ls.getItem("hb_day_on_sqlite_20261203") == null;
    """)
    assert out == {"on": False, "cleared": True}, out


# --- очередь ----------------------------------------------------------------------------------

def test_note_deletion_answered_ok_false_leaves_the_queue():
    """Старый сервер на повтор уже удалённой заметки отвечает 200 {ok:false} — это выполнено."""
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER,
        { "/api/note_delete": () => ({ status: 200, body: { ok: false } }) }) });
      const w = newWorld({ ls: login("agent"), idb: { queue: [
        { op_id: "nd-1", kind: "note_delete", id: 5, _owner: { uid: 7, employee: "Первый П." } } ] } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted(); await p.run("flushQueue()"); await settle(w);
      out.queue = w.dump().queue; out.online = p.run("STATE.online");
    """)
    assert out == {"queue": [], "online": True}, out


# --- «Выйти» ----------------------------------------------------------------------------------

def _logout(role, answer, extra=None):
    """role None — вход по легаси-ссылке (без записи роли аккаунта на телефоне)."""
    stored = {"app_token_sqlite_20261203": A} if role is None else {"app_token_sqlite_20261203": A, "account_role_sqlite_20261203": role}
    routes = "{ '/api/account/logout': () => (" + answer + ")"
    for path, reply in (extra or {}).items():
        routes += ", '" + path + "': () => (" + reply + ")"
    routes += " }"
    return _scenario(
        "const srv = fakeServer({ routes: " + routes + " });\n"
        "const w = newWorld({ ls: " + json.dumps(stored) + " });\n"
        "const p = await openPage(w, { url: HOST, server: srv });\n"
        "out.ok = await p.run('dropTokenOnServer(\"" + A + "\")');\n"
        "out.sent = p.fetchLog.filter(r => r.url.indexOf('logout') >= 0)\n"
        "  .map(r => [r.url, r.headers['X-App-Token'] && 'app', r.headers['X-Pult-Token'] && 'pult']);\n")


def test_manager_logout_sends_the_manager_header():
    out = _logout("manager", "{ status: 200, body: { ok: true } }")
    assert out["ok"] is True, out
    assert out["sent"] == [["/api/account/logout", None, "pult"]], out


def test_agent_logout_sends_the_agent_header():
    out = _logout("agent", "{ status: 200, body: { ok: true } }")
    assert out["ok"] is True and out["sent"] == [["/api/account/logout", "app", None]], out


def test_logout_of_a_token_the_server_no_longer_knows_counts_as_revoked():
    out = _logout("manager", "{ status: 401, text: 'auth' }")
    assert out["ok"] is True, out


def test_account_logout_is_not_confirmed_by_a_foreign_refusal():
    """403 без тела — не наш сервер (шлюз, каптивная сеть): отзыв не подтверждён, и запасной
    /api/logout, отвечающий 200 любому токену, аккаунтному входу подтверждением не служит."""
    out = _logout("manager", "{ status: 403, body: {} }")
    assert out["ok"] is False, out
    assert out["sent"] == [["/api/account/logout", None, "pult"]], out


def test_legacy_link_logout_falls_back_to_the_link_endpoint():
    out = _logout(None, "{ status: 404, body: {} }", { "/api/logout": "{ status: 200, body: { ok: true } }" })
    assert out["ok"] is True, out
    assert [s[0] for s in out["sent"]] == ["/api/account/logout", "/api/logout"], out


# --- чек ----------------------------------------------------------------------------------------

def test_receipt_details_travel_in_a_header_not_in_the_address():
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER,
        { "/api/receipt": () => ({ status: 200, body: { ok: true } }) }) });
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted();
      p.run("STATE.cur={rep:'R1'}");
      await p.run(`sendReceipt("R1",{amount:1500.5,paid_at:"2026-11-28",payer_other:true,note:"платил брат",visit_op:"op-9"},
        {bytes:new Blob([new Uint8Array([1,2,3])]),ext:".jpg"})`);
      await settle(w);
      const rec = p.fetchLog.find(r => r.url.indexOf("/api/receipt") === 0);
      out.url = rec && rec.url; out.fields = rec && Buffer.from(rec.headers["X-Receipt-Fields"] || "", "base64").toString("utf8");
      out.queue = w.dump().queue;
    """)
    # В адресе — только кто и какая операция: строка запроса оседает в журнале шлюза.
    assert out["url"].startswith("/api/receipt?rep=R1&op=") and "&" not in out["url"][len("/api/receipt?rep=R1&op="):], out
    assert json.loads(out["fields"]) == {"paid_at": "2026-11-28", "payer": "other", "amount": "1500.5",
                                         "note": "платил брат", "visit": "op-9"}, out
    assert out["queue"] == [], out


# --- чужой 401/403 -------------------------------------------------------------------------------

def _identity(answer, with_cards=True):
    cards = ", cards: { R1: {} }" if with_cards else ""
    return _scenario(
        'const srv = fakeServer({ routes: { "/api/identity": () => (' + answer + ') } });\n'
        'const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) }' + cards + ' } });\n'
        'const p = await openPage(w, { url: HOST, server: srv });\n'
        'await p.booted();\n'
        'out.token = w.ls.getItem(T); out.kv = w.dump().kv; out.cards = w.dump().cards; out.online = p.run("STATE.online");\n')


def test_a_foreign_403_does_not_wipe_the_phone():
    out = _identity("{ status: 403, body: {} }")
    # Чужой отказ на пути к серверу — «сети нет», а не «вход отозван»: телефон не стирается.
    assert out["token"] == A and out["kv"] == ["bootstrap"] and out["cards"] == ["R1"], out
    assert out["online"] is False, out


def test_a_captive_portals_401_does_not_wipe_the_phone():
    out = _identity("{ status: 401, text: '<html>login</html>' }", with_cards=False)
    assert out["token"] == A and out["kv"] == ["bootstrap"], out


def test_our_own_401_wipes_the_phone():
    out = _identity("{ status: 401, text: 'auth' }")
    assert out["token"] is None and out["kv"] == [] and out["cards"] == [], out


# --- отказ сервера -------------------------------------------------------------------------------

def test_a_permanent_save_refusal_is_a_refusal_not_saved_for_later():
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER,
        { "/api/save": () => ({ status: 403, body: { error: "Договор отозван" } }) }) });
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted();
      out.result = await p.run(`submitSavedOperation({op_id:"s1",kind:"save",rep:"R1",values:{call_status:"x"},
        input_keys:["call_status"],at:1,form_version:3},{rep:"R1",finish:true,op_id:"s1"})`);
      await settle(w);
      out.queue = await p.run(`IDB.all("queue").then(q=>q.map(x=>({op:x.op_id,failed:x.failed})))`);
    """)
    assert out["result"]["refused"] is True and out["result"]["detail"] == "Договор отозван", out
    # Запись не потеряна и видна для ручного разбора — как отказы после досыла.
    assert out["queue"] == [{"op": "s1", "failed": "server-403"}], out


def test_the_payment_form_is_offered_only_with_the_soft_role():
    assert INDEX.count("${softRole()?manualPaymentForm(d):\"\"}") == 2
    assert "${manualPaymentForm(d)}" not in INDEX


# --- руководитель после входа ----------------------------------------------------------------------

_LEAD = r"""
  const boot = Object.assign({}, BOOT, { roles: { manager: true, employees: ["Первый П."] } });
  const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER, {
    "/api/bootstrap": () => ({ status: 200, body: boot }),
    "/api/manager/stats": () => ({ status: 200, body: {} }) }) });
  const ls = Object.assign(login("manager"), { "sqlite-mode:7": "lead" });
  if (__TAB__) ls["sqlite-lead-tab:7"] = __TAB__;
  const w = newWorld({ ls });
  const p = await openPage(w, { url: HOST, server: srv });
  await p.booted();
  const screen = p => ({ view: p.run("DG.view"), tab: p.run("DG.tab"),
    on: (/<button class="on" onclick="([^"]+)"/.exec(p.html("bottomnavInner")) || [])[1] });
"""


def _lead(tab):
    return _LEAD.replace("__TAB__", json.dumps(tab))


def test_the_manager_opens_the_table_he_used_last():
    """Холодный старт и вход по паролю возвращали руководителя всегда на «Сводку», даже если
    он работал в «Сотрудниках». «Навигатор» не восстанавливается: приложение не должно
    открываться запросом геолокации."""
    out = _scenario(_lead("team") + r"""
      out.team = screen(p);
      await p.run("renderDigest()");
      out.remembered = w.ls.getItem("sqlite-lead-tab:7");
      await p.run("boot()");
      out.digest = screen(p);
      w.ls.setItem("sqlite-lead-tab:7", "map");     // непонятное значение — сводка
      await p.run("boot()");
      out.unknown = screen(p);
    """)
    assert out["team"] == {"view": "team", "tab": "team", "on": "renderTeam()"}, out
    assert out["remembered"] == "digest", out
    assert out["digest"] == out["unknown"] == {"view": "stats", "tab": "digest", "on": "renderDigest()"}, out


def test_without_a_remembered_table_the_manager_opens_the_digest():
    out = _scenario(_lead(None) + r"""
      out.first = screen(p);
      out.written = w.ls.getItem("sqlite-lead-tab:7");
    """)
    assert out["first"] == {"view": "stats", "tab": "digest", "on": "renderDigest()"}, out
    assert out["written"] == "digest", out


def test_the_remembered_table_is_profile_data_and_is_erased_with_the_profile():
    assert INDEX.count("sqlite-lead-tab:") == 2, INDEX.count("sqlite-lead-tab:")   # ключ и стирание вместе с профилем
    assert "sqlite-presence:|sqlite-lead-tab:)/.test(key)" in INDEX


# --- прогрев и карточка ----------------------------------------------------------------------------

def test_card_warm_up_waits_and_is_skipped_on_data_saving():
    out = _scenario(r"""
      const srv = fakeServer({ tokens: { [A]: Object.assign({ cards: { R1: { rep: "R1" } } }, ME) }, routes: NOT_COURIER });
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) } } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted();
      out.scheduled = p.run("WARM_TIMER !== null");
      p.run("navigator.connection={saveData:true};scheduleWarm()");
      out.saving = { timer: p.run("WARM_TIMER !== null"), fetches: p.tokensSeen("/api/cards").length };
      await p.run("warmCards(true)"); await settle(w);
      out.manual = p.tokensSeen("/api/cards").length; out.cards = w.dump().cards;
    """)
    # Сразу за первым экраном карточки больше не качаются; на экономии трафика — не качаются сами.
    assert out["scheduled"] is True, out
    assert out["saving"] == {"timer": False, "fetches": 0}, out
    assert out["manual"] == 1 and out["cards"] == ["R1"], out


def test_the_card_opens_from_the_cache_and_takes_the_fresh_one():
    out = _scenario(r"""
      let release; const gate = new Promise(r => { release = r; });
      const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER, {
        "/api/person": async () => { await gate; return { status: 200, body: { rep: "R1", client: "СВЕЖИЙ И.", contracts: [], fresh: true } }; } }) });
      const w = newWorld({ ls: login("agent"), idb: { kv: { bootstrap: snap(PERSONS) }, cards: { R1: { rep: "R1", client: "ИЗ КЭША И.",
        contracts: [], _cacheCredential: "token:" + A, _cacheUid: 7 } } } });
      const p = await openPage(w, { url: HOST, server: srv });
      await p.booted();
      const opening = p.run(`openP("R1")`);
      await sleep(120);
      out.shown = p.run("STATE.cur&&STATE.cur.client");
      release(); await opening; await settle(w);
      out.fresh = p.run("STATE.cur&&STATE.cur.fresh");
    """)
    # Карточка из кэша открывается сразу после подтверждённого входа; свежая приходит следом.
    assert out == {"shown": "ИЗ КЭША И.", "fresh": True}, out
