import asyncio
from ipaddress import ip_address, ip_network
import threading
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

import db
import rollback_access
import web


@pytest.fixture(autouse=True)
def own_database(tmp_path, monkeypatch):
    """Сервер собирается только в строгом режиме и на инициализированной базе:
    тест объявляет и то и другое сам, а не надеется на порядок прогона."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "portfolio.db")
    monkeypatch.setattr(db, "admin_bootstrap_marker", lambda: tmp_path / "bootstrap")
    monkeypatch.setattr(rollback_access, "TRUSTED_PROXIES", {ip_address("127.0.0.1")})
    monkeypatch.setattr(rollback_access, "INTERNAL_NETWORKS", (ip_network("127.0.0.0/8"),))
    monkeypatch.setattr(rollback_access, "REPLACEMENT_UNTIL", None)
    monkeypatch.setenv("ACCOUNT_CUTOVER_AT_UTC", "2000-01-01T00:00:00Z")
    db.init_db()


def prepare(monkeypatch, build):
    monkeypatch.setattr(web, "_auth", lambda request: (77, "Тестовый сотрудник"))
    monkeypatch.setattr(web, "lang_of", lambda uid: "ru")
    monkeypatch.setattr(web, "_CARDS_BUILD_LIMIT", asyncio.Semaphore(1))
    monkeypatch.setattr(web, "_CARDS_BUILDS", set())
    monkeypatch.setattr(web, "_cards_payload", build)


def payload():
    return {"ok": True, "cards": {}, "diagnostics": {"server_ms": 1}}


def test_slow_prefetch_keeps_public_version_available(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def build(*args):
        started.set()
        assert release.wait(5), "Public request did not run during prefetch"
        return payload()

    prepare(monkeypatch, build)

    async def scenario():
        async with TestClient(TestServer(web.build_app())) as client:
            # В строгом режиме /api/ требует версию протокола клиента (иначе 426).
            slow = asyncio.create_task(client.get("/api/cards", headers={"X-Client-Version": "3.4.18"}))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                version = await asyncio.wait_for(client.get("/version.json"), 1)
                assert version.status == 200
                assert not slow.done()
            finally:
                release.set()
            response = await slow
            assert response.status == 200
            assert (await response.json())["cards"] == {}

    asyncio.run(scenario())


def test_cancelled_request_holds_build_slot_until_worker_finishes(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def build(*args):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return payload()

    prepare(monkeypatch, build)

    async def scenario():
        first = asyncio.create_task(web._cards(SimpleNamespace(query={})))
        second = None
        try:
            assert await asyncio.to_thread(started.wait, 2)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(web._cards(SimpleNamespace(query={})))
            await asyncio.sleep(0)
            assert len(calls) == 1 and not second.done()
            release.set()
            assert (await asyncio.wait_for(second, 2)).status == 200
            assert len(calls) == 2
            assert not web._CARDS_BUILDS
        finally:
            release.set()
            await asyncio.gather(first, *([second] if second else []), return_exceptions=True)

    asyncio.run(scenario())
