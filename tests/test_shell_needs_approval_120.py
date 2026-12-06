"""Оболочка 120: «Вход команды» руководителя — заявкой является и устройство, которое активно без личной
сверки (needs_approval), а не только «pending». Баг владельца 06.12.2026: у сотрудника висит
подтверждение, а у руководителя написано, что всё подтверждено.

Проверяется НАСТОЯЩАЯ оболочка (server/miniapp/index.html) под node через tests/shell_harness.js;
люди, токены и ответы — синтетика."""
from shell_node import run_shell

A = "TOK-A-aaaaaaaaaaaaaaaaaaaa"
HOST = "https://hard.test/"

PRELUDE = f'const A = "{A}", HOST = "{HOST}";\n' + r"""
const T = "app_token_sqlite_20261203", R = "account_role_sqlite_20261203";
const FRESH = [{ rep: "R1", client: "ИВАНОВ И.", visited: false, n: 1, totals: [], ids: [], tels: [] }];
const BOOT = { ok: true, uid: 7, kind: "agent", lang: "ru", persons: FRESH, roles: null,
               meta: { dropdowns: {}, formProtocolVersion: 3 }, employee: "Первый П." };
const login = role => ({ [T]: A, [R]: role });
const NOT_COURIER = { "/api/courier/context": () => ({ status: 404, body: {} }) };
const ME = { uid: 7, employee: "Первый П." };
"""

TEAM = r"""
  const boot = Object.assign({}, BOOT, { roles: { manager: true, employees: ["Первый П."] } });
  // Сотрудник ждёт в двух разных ситуациях: устройство активно, но сверки не было; устройство ожидает.
  const unreviewed = { username: "unreviewed", employee: "Синтетиков С.", office: "Стенд", status: "active", role: "agent",
    state: "pending", state_reason: "Устройство подтверждено без личной сверки: подтвердите сотрудника и устройство, чтобы открыть доступ.",
    ready: false, can_approve: true, can_reset_password: true, devices: [
      { id: 95, kind: "phone", label: "Телефон без сверки", status: "active", needs_approval: true, at: "2026-12-06T09:00:00" }],
    phone: { label: "Телефон без сверки", at: "2026-12-06T09:00:00", confirmed: false }, desktop: null };
  const waiting = { username: "waiting", employee: "Синтетиков П.", office: "Стенд", status: "active", role: "agent",
    state: "pending", ready: false, can_approve: true, can_reset_password: true, devices: [
      { id: 96, kind: "desktop", label: "Новый компьютер", status: "pending", at: "2026-12-06T09:05:00" }],
    phone: null, desktop: { label: "Новый компьютер", at: "2026-12-06T09:05:00", confirmed: false } };
  const ready = { username: "ready", employee: "Готовов Г.", office: "Стенд", status: "active", role: "agent",
    state: "ready", ready: true, can_approve: true, can_reset_password: true, devices: [
      { id: 97, kind: "phone", label: "Телефон", status: "active", needs_approval: false, at: "2026-12-01T09:00:00" }],
    phone: { label: "Телефон", at: "2026-12-01T09:00:00", confirmed: true }, desktop: null };
  const entered = { ok: true, employees: [unreviewed, waiting, ready], entered: [unreviewed, waiting, ready],
    summary: { total: 3, requests: 2, pending: 2, ready: 1 }, manager: { name: "Руководитель стенда", role: "manager" },
    generated_at: "2026-12-06T10:00:00Z", resources: {} };
  const approved = [];
  const srv = fakeServer({ tokens: { [A]: ME }, routes: Object.assign({}, NOT_COURIER, {
    "/api/bootstrap": () => ({ status: 200, body: boot }),
    "/api/manager/stats": () => ({ status: 200, body: {} }),
    "/api/manager/entered": () => ({ status: 200, body: JSON.parse(JSON.stringify(entered)) }),
    "/api/manager/account_approve": rec => {
      const body = JSON.parse(rec.body); approved.push(body);
      if (body.device_id === 95 && body.observed_pc === false) {
        unreviewed.devices[0].needs_approval = false; unreviewed.state = "ready"; unreviewed.ready = true;
        unreviewed.phone.confirmed = true; entered.summary.requests = 1; entered.summary.pending = 1;
      }
      return { status: 200, body: { ok: true, active: true } };
    } }) });
  const w = newWorld({ ls: Object.assign(login("manager"), { "sqlite-mode:7": "lead" }) });
  const p = await openPage(w, { url: HOST, server: srv });
  await p.booted();
  await p.run("dgGo('account_entries')"); await settle(w);
"""


def _scenario(body: str) -> dict:
    return run_shell(PRELUDE + TEAM + body)


def test_active_device_without_review_is_listed_as_a_request_next_to_a_pending_one():
    out = _scenario(r"""
      out.view = p.run("DG.view");
      out.body = p.html("dgbody");
      out.waiting = p.html("team-entry-pending");
    """)
    assert out["view"] == "account_entries", out
    assert "Заявки · 2" in out["body"], out["body"][:400]
    waiting = out["waiting"]
    assert "<h3>Ждут подтверждения</h3>" in waiting
    # Сначала тот, кто ждёт без статуса «pending», затем ожидающий; подтверждённый — не заявка.
    assert "Синтетиков С." in waiting and "Телефон без сверки" in waiting
    assert "Синтетиков П." in waiting and "Новый компьютер" in waiting
    assert "Готовов Г." not in waiting
    assert 'dgApproveAccountDevice(0,0' in waiting and 'dgApproveAccountDevice(1,0' in waiting
    assert not out.get("__problems"), out.get("__problems")


def test_filter_of_requests_keeps_both_kinds_of_request():
    out = _scenario(r"""
      p.run("DG.entryFilter='pending'; dgAccountEntriesDraw()");
      out.list = p.html("team-entry-list");
    """)
    assert "Синтетиков С." in out["list"] and "Синтетиков П." in out["list"]
    assert "Готовов Г." not in out["list"]


def test_confirming_the_unreviewed_phone_sends_the_request_and_the_list_shrinks():
    out = _scenario(r"""
      p.run("__confirm=[]; dgConfirmAccountDevice=async m=>{__confirm.push(m);return true;};");
      await p.run("dgApproveAccountDevice(0, 0, { disabled: false, isConnected: false })"); await settle(w);
      out.confirm = p.run("__confirm");
      out.approved = approved;
      out.waitingAfter = p.html("team-entry-pending");
      out.bodyAfter = p.html("dgbody");
    """)
    assert len(out["confirm"]) == 1 and "Синтетиков С." in out["confirm"][0], out
    assert out["approved"] == [{"device_id": 95, "observed_pc": False}], out
    assert "Синтетиков С." not in out["waitingAfter"] and "Синтетиков П." in out["waitingAfter"], out["waitingAfter"][:400]
    assert "Заявки · 1" in out["bodyAfter"]
    assert not out.get("__problems"), out.get("__problems")
