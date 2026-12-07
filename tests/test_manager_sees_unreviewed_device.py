"""Баг владельца 06.12.2026: «у сотрудника висит подтверждение, а у руководителя написано, что всё
подтверждено».

Причина: пропуск сотрудника (device_gate_by_token) в строгом режиме требует записи личной сверки
руководителем (pc_observation / phone_identity), а список «Вход команды» смотрел только на статус
устройства. Устройство, активированное «политикой» или администратором без такой записи, оставляло
сотрудника в «ждёт», а руководителю показывалось «Доступ открыт» без кнопки.

Настоящие маршруты, настоящая база во временной папке; руководитель входит по паролю со своего
устройства, тест играет роль шлюза (X-Rimborso-Login-Client — адрес клиента).
"""
import asyncio
import json
from ipaddress import ip_address, ip_network

import pytest
from aiohttp.test_utils import TestClient, TestServer

import accounts
import db
import rollback_access
import web
from test_pc_first_accounts import PASSWORD, identity, proof

MGR, NAME, USERNAME = 781001, "Synthetic Leader", "synthetic-leader"
EMP, EMP_USER, EMP_SECRET = "Own Employee", "self-own", "chosen123"
PUBLIC = "203.0.113.9"
PCS = {}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "unreviewed.db")
    monkeypatch.setattr(db, "admin_bootstrap_marker", lambda: tmp_path / "bootstrap")
    monkeypatch.setattr(web, "DEV", False)
    monkeypatch.setenv("ACCOUNT_CUTOVER_AT_UTC", "2000-01-01T00:00:00Z")
    monkeypatch.setattr(rollback_access, "TRUSTED_PROXIES", {ip_address("127.0.0.1")})
    monkeypatch.setattr(rollback_access, "INTERNAL_NETWORKS", (ip_network("10.0.0.0/8"),))
    monkeypatch.setattr(rollback_access, "REPLACEMENT_UNTIL", None)
    db.init_db()
    PCS.clear()
    with db.connect() as c:
        c.execute("INSERT INTO clients(contract_id,client,responsible) VALUES(?,?,?)", ("OWN-1", "Synthetic Client", EMP))
    db.set_manager(MGR, NAME, [], [EMP])
    initial = "SyntheticInitial8!"
    assert accounts.create_account(NAME, USERNAME, initial, role="manager", telegram_id=MGR, by="test")["ok"]
    assert accounts.approve_account(USERNAME, by="principal:synthetic")["active"]
    assert accounts.change_password(USERNAME, initial, PASSWORD)["ok"]
    web._ADMIN_FAILS.clear()
    signed = PCS.setdefault("leader-pc", identity())
    result = accounts.login(USERNAME, PASSWORD, device={"kind": "desktop", "fp": signed[2], "label": "Leader PC"},
                            entrance="public", audience="manager", ip=PUBLIC, pc_proof=proof(signed, "", USERNAME))
    assert result["action"] == "ok", result
    return {"X-Pult-Token": result["token"]}


def call(method, path, headers=None, body=None):
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.request(method, path, headers={"X-Client-Version": "3.4.14",
                                                            rollback_access.PROXY_HEADER: PUBLIC, **(headers or {})}, json=body)
            return r.status, json.loads(await r.text()) if r.content_type == "application/json" else {}
    return asyncio.run(run())


def register():
    pc = PCS.setdefault("pc", identity())
    result = accounts.create_account(EMP, EMP_USER, EMP_SECRET, self_service=True,
                                     registration_channel='public', registration_pc=proof(pc, EMP, EMP_USER, EMP_SECRET))
    return (201 if result.get('ok') else 400), result


def staff_login():
    pc = PCS["pc"]
    return accounts.login(EMP_USER, EMP_SECRET, device={"kind": "desktop", "fp": pc[2], "label": "Staff PC"},
                          entrance="public", audience="employee", ip=PUBLIC, pc_proof=proof(pc, "", EMP_USER, EMP_SECRET))


def _device_id():
    """Компьютер СОТРУДНИКА (не руководителя): его в рабочей базе и активировали без сверки."""
    with db.connect() as c:
        return c.execute("SELECT d.id FROM account_devices d JOIN accounts a ON a.id=d.account_id "
                         "WHERE a.username=? AND d.kind='desktop' ORDER BY d.id LIMIT 1", (EMP_USER,)).fetchone()[0]


def _activate_without_review(device_id, approved_by="policy:device-confirmation-paused"):
    """Как в рабочей базе: устройство активно, записи личной сверки нет."""
    with db.connect() as c:
        c.execute("UPDATE accounts SET status='active' WHERE username=?", (EMP_USER,))
        c.execute("UPDATE account_devices SET status='active',approved_by=?,approved_at=? WHERE id=?",
                  (approved_by, accounts._now(), device_id))


def _team(world):
    body = call("GET", "/api/manager/entered", world)[1]
    row = next(r for r in body["entered"] if r["employee"] == EMP)
    return body, row, next(d for d in row["devices"] if d["kind"] == "desktop")


def test_active_device_without_review_is_a_request_for_the_manager(world):
    assert register()[0] == 201
    staff_login()
    _activate_without_review(_device_id())
    body, row, device = _team(world)
    assert device["status"] == "active" and device["needs_approval"] is True
    assert row["state"] == "pending" and "личной сверки" in row["state_reason"]
    assert row["can_approve"] is True and row["ready"] is False
    assert body["summary"]["requests"] == 1 and body["summary"]["pending"] == 1
    assert row["desktop"]["confirmed"] is False


def test_employee_is_released_once_the_manager_confirms(world):
    assert register()[0] == 201
    staff_token = staff_login()["token"]
    device_id = _device_id()
    _activate_without_review(device_id)
    assert call("GET", "/api/bootstrap", {"X-App-Token": staff_token})[1].get("pending") is True
    assert _team(world)[2]["needs_approval"] is True
    assert call("POST", "/api/manager/account_approve", world, {"device_id": device_id, "observed_pc": True})[1]["active"]
    bootstrap = call("GET", "/api/bootstrap", {"X-App-Token": staff_token})[1]
    assert not bootstrap.get("pending") and bootstrap["employee"] == EMP
    body, row, device = _team(world)
    assert device["needs_approval"] is False and row["state"] == "ready" and row["ready"] is True
    assert body["summary"]["requests"] == 0


def test_pending_registration_is_a_request_and_reads_ready_only_after_review(world):
    assert register()[0] == 201
    staff_login()
    body, row, device = _team(world)
    assert device["status"] == "pending" and device["needs_approval"] is True and row["state"] == "pending"
    assert body["summary"]["requests"] == 1
    assert call("POST", "/api/manager/account_approve", world, {"device_id": device["id"], "observed_pc": True})[1]["active"]
    body, row, device = _team(world)
    assert device["needs_approval"] is False and row["state"] == "ready" and body["summary"]["requests"] == 0


def test_admin_approved_device_without_observation_is_a_request_too(world):
    """Подтверждено администратором без личной сверки — сотрудник ждёт так же."""
    assert register()[0] == 201
    staff_login()
    _activate_without_review(_device_id(), approved_by="principal:egor")
    _, row, device = _team(world)
    assert device["needs_approval"] is True and row["state"] == "pending"


def test_a_computer_without_a_key_gets_the_reason_and_the_way_out(world):
    """Активный компьютер старого входа без ключа подтвердить нельзя (ключ нужен самой проверке). Раньше
    руководитель нажимал «Подтвердить ПК» и получал «сверьте лично» — фразу про отсутствие отметки сверки,
    хотя отметка стояла, — и ходил по кругу (адверсарное ревью 06.12.2026)."""
    assert register()[0] == 201
    staff_login()
    device_id = _device_id()
    _activate_without_review(device_id)
    with db.connect() as c:
        c.execute("UPDATE account_devices SET public_key=NULL WHERE id=?", (device_id,))
    assert _team(world)[2]["needs_approval"] is True
    status, answer = call("POST", "/api/manager/account_approve", world, {"device_id": device_id, "observed_pc": True})
    assert status == 404 and "нет ключа подтверждения" in answer["error"] and "войти на нём заново" in answer["error"]
    with db.connect() as c:
        assert c.execute("SELECT status,approved_by FROM account_devices WHERE id=?", (device_id,)).fetchone()["status"] == "active"
    # Отметка личной сверки не поставлена — сотрудник по-прежнему ждёт нового входа.
    assert _team(world)[2]["needs_approval"] is True
