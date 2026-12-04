"""Password entry through the SQLite HTTP gateway and its real device store."""
import asyncio
from ipaddress import ip_address, ip_network

from aiohttp.test_utils import TestClient, TestServer
import pytest

import accounts
import db
import rollback_access
import web
from test_pc_first_accounts import PASSWORD, identity, proof


USERNAME = "synthetic-manager"
NAME = "Synthetic Manager"
UID = 760001
PUBLIC = "198.51.100.24"
INTERNAL = "10.10.0.24"


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "slots.db")
    monkeypatch.setattr(db, "admin_bootstrap_marker", lambda: tmp_path / "bootstrap")
    monkeypatch.setenv("ACCOUNT_CUTOVER_AT_UTC", "2000-01-01T00:00:00Z")
    monkeypatch.setattr(rollback_access, "TRUSTED_PROXIES", {ip_address("127.0.0.1")})
    monkeypatch.setattr(rollback_access, "INTERNAL_NETWORKS", (ip_network("10.10.0.0/16"),))
    monkeypatch.setattr(rollback_access, "REPLACEMENT_UNTIL", None)
    db.init_db()
    db.set_manager(UID, NAME, [], [])
    initial_password = "SyntheticInitial8!"
    assert accounts.create_account(NAME, USERNAME, initial_password, role="manager", telegram_id=UID, by="test")["ok"]
    assert accounts.approve_account(USERNAME, by="principal:synthetic")["active"]
    assert accounts.change_password(USERNAME, initial_password, PASSWORD)["ok"]
    web._ADMIN_FAILS.clear()


async def login(client, kind, fingerprint, ip=PUBLIC, signed=None):
    body = {"username": USERNAME, "password": PASSWORD,
            "audience": "manager" if kind == "desktop" else "mobile",
            "device": {"kind": kind, "fp": fingerprint, "label": "Synthetic device"}}
    if signed is not None:
        body["pc_proof"] = proof(signed, "", USERNAME)
    response = await client.post("/api/account/login", json=body,
                                 headers={rollback_access.PROXY_HEADER: ip, "X-Client-Version": "3.4.14"})
    result = await response.json()
    assert response.status == 200, result
    return result


async def allowed(client, session, kind):
    path = "/api/manager/device/me" if kind == "desktop" else "/api/bootstrap"
    headers = {"X-Pult-Token": session["token"], "X-Client-Version": "3.4.14"}
    if kind == "phone":
        headers.update({"X-Client-Version": "3.2.0", "X-Shell-Version": "117"})
    response = await client.get(path, headers=headers)
    return response.status == 200 and not (await response.json()).get("pending", False)


def device_id(fingerprint):
    with db.connect() as conn:
        return conn.execute("SELECT id FROM account_devices WHERE fingerprint=? ORDER BY id DESC LIMIT 1",
                            (fingerprint,)).fetchone()[0]


def test_manager_public_phone_and_pc_coexist_and_rotate_independently(gateway):
    async def scenario():
        async with TestClient(TestServer(web.build_app(None))) as client:
            signed = identity()
            desktop = await login(client, "desktop", signed[2], signed=signed)
            mobile = await login(client, "phone", "known-phone")
            assert desktop["action"] == mobile["action"] == "ok"
            assert desktop["login_channel"] == mobile["login_channel"] == "public"
            assert await allowed(client, desktop, "desktop")
            assert await allowed(client, mobile, "phone")

            desktop_again = await login(client, "desktop", signed[2], signed=signed, ip=INTERNAL)
            assert desktop_again["action"] == "ok"
            assert desktop_again["login_channel"] == "internal"
            assert not await allowed(client, desktop, "desktop")
            assert await allowed(client, desktop_again, "desktop")
            assert await allowed(client, mobile, "phone")

            new_phone = await login(client, "phone", "new-phone", ip=INTERNAL)
            assert new_phone["action"] == "ok_pending"
            assert await allowed(client, mobile, "phone")
            assert accounts.approve_device(device_id("new-phone"), "principal:synthetic")["active"]
            assert not await allowed(client, mobile, "phone")
            assert await allowed(client, new_phone, "phone")
            assert await allowed(client, desktop_again, "desktop")

            recovered = await login(client, "phone", "known-phone")
            assert recovered["action"] == "ok"
            assert await allowed(client, recovered, "phone")
            assert not await allowed(client, new_phone, "phone")
            assert await allowed(client, desktop_again, "desktop")

            assert accounts.revoke_account_device(device_id("known-phone"), by="principal:synthetic")
            assert (await login(client, "phone", "known-phone", ip=INTERNAL))["action"] == "ok_pending"
            assert await allowed(client, desktop_again, "desktop")
    asyncio.run(scenario())


def test_legacy_manager_pc_displaced_by_phone_can_reenter_after_window(gateway):
    async def scenario():
        async with TestClient(TestServer(web.build_app(None))) as client:
            signed = identity()
            old_pc = await login(client, "desktop", signed[2], signed=signed)
            then = accounts._now()
            with db.connect() as conn:
                # Model a confirmed desktop superseded by a phone under the old index.
                conn.execute("UPDATE account_devices SET status='revoked',revoked_at=?,slot_replaced_at=? WHERE kind='desktop'",
                             (then, then))
                conn.execute("CREATE UNIQUE INDEX unique_active_account_channel ON account_devices(account_id,login_channel) "
                             "WHERE login_channel IS NOT NULL AND status='active'")
            phone = await login(client, "phone", "still-active-phone")
            db.init_db()
            reopened = await login(client, "desktop", signed[2], signed=signed)
            assert reopened["action"] == "ok"
            assert await allowed(client, reopened, "desktop")
            assert not await allowed(client, old_pc, "desktop")
            assert await allowed(client, phone, "phone")
    asyncio.run(scenario())
