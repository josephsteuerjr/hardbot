"""Требование владельца 06.12.2026: блокировка после ТРЁХ неверных паролей — на каждой двери,
где вводят пароль (вход и смена пароля), и чтобы программа показывала причину словами.

Вход и смена пароля — настоящие функции сервера и настоящий маршрут входа; база во временной
папке (хозяйство из test_manager_sees_unreviewed_device). Последние тесты — настоящий код
клиента «Аналитика» при ответах поддельного сервера.
"""
import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest

import accounts
from test_manager_sees_unreviewed_device import (  # noqa: F401  (fixture and helpers)
    EMP_SECRET, EMP_USER, call, proof, register, staff_login, world)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pult.core import api  # noqa: E402


def wrong(n):
    results = [accounts.login(EMP_USER, "wrongpass" + str(i), device={"kind": "desktop", "fp": "lock-pc", "label": "Lock PC"},
                              entrance="public", audience="employee") for i in range(n)]
    return results


def right():
    return staff_login()


def test_threshold_is_three():
    assert accounts.LOCK_AFTER_FAILS == 3


def test_two_wrong_passwords_do_not_lock(world):
    assert register()[0] == 201
    assert [r["action"] for r in wrong(2)] == ["bad", "bad"]
    assert right()["action"] != "locked"


def test_third_wrong_password_locks_and_the_right_one_says_for_how_long(world):
    assert register()[0] == 201
    # Неверный пароль во время блокировки не выдаёт, что аккаунт существует.
    assert [r["action"] for r in wrong(3)] == ["bad", "bad", "bad"]
    locked = right()
    assert locked["action"] == "locked" and not locked.get("token")
    assert "15 минут" in locked["error"]


def test_real_login_route_reports_the_lock_with_its_reason(world):
    assert register()[0] == 201
    seen = []
    for i in range(3):
        seen.append(call("POST", "/api/account/login", body={"username": EMP_USER, "password": "wrongpass" + str(i),
                                                              "entrance": "public", "audience": "employee",
                                                              "device": {"kind": "desktop", "fp": "lock-pc", "label": "Lock PC"}}))
    assert [status for status, _ in seen] == [403, 403, 403]
    status, body = call("POST", "/api/account/login", body={"username": EMP_USER, "password": EMP_SECRET,
                                                            "entrance": "public", "audience": "employee",
                                                            "device": {"kind": "desktop", "fp": "lock-pc", "label": "Lock PC"}})
    assert status == 429 and body["action"] == "locked" and body["ok"] is False
    assert "15 минут" in body["error"] and "token" not in body


def test_wrong_current_password_three_times_locks_the_account_too(world):
    assert register()[0] == 201
    right()
    answers = [accounts.change_password(EMP_USER, "wrongpass" + str(i), "Another123") for i in range(3)]
    assert [a["ok"] for a in answers] == [False, False, False]
    assert right()["action"] == "locked"


def _refuse(code, payload):
    def opener(req, **_kw):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        raise urllib.error.HTTPError(req.full_url, code, "msg", {}, io.BytesIO(data))
    return opener


def test_analyst_shows_the_server_reason_for_a_refused_login():
    bad = {"ok": False, "action": "bad", "error": "Неверный логин или пароль."}
    with pytest.raises(RuntimeError) as refused:
        api.request("https://h/", "POST", "/api/account/login", {"username": "u", "password": "p"}, opener=_refuse(403, bad))
    assert str(refused.value) == "Неверный логин или пароль." and not isinstance(refused.value, api.AccessRevoked)
    locked = {"ok": False, "action": "locked", "error": "Слишком много неудачных попыток. Повторите через 15 минут."}
    with pytest.raises(RuntimeError) as refused:
        api.request("https://h/", "POST", "/api/account/login", {}, opener=_refuse(429, locked))
    assert "15 минут" in str(refused.value)


def test_analyst_shows_the_reason_for_a_refused_password_change():
    with pytest.raises(RuntimeError) as refused:
        api.request("https://h/", "POST", "/api/account/password", {"username": "u", "current": "x", "new": "y"},
                    opener=_refuse(403, {"ok": False, "error": "Текущий пароль неверен."}))
    assert str(refused.value) == "Текущий пароль неверен."


def test_analyst_explains_a_plain_refusal_by_address():
    for path, body in (("/api/account/login", {}), ("/admin/managers.json", None)):
        with pytest.raises(RuntimeError) as refused:
            api.request("https://h/", "POST" if body is not None else "GET", path, body,
                        opener=_refuse(429, b"too many attempts"))
        assert str(refused.value) == api.ADDRESS_LIMIT_TEXT


def test_other_doors_of_the_analyst_are_unchanged():
    with pytest.raises(RuntimeError) as refused:
        api.request("https://h/", "GET", "/admin/managers.json", opener=_refuse(403, {"error": "forbidden"}))
    assert "403" in str(refused.value)
    with pytest.raises(RuntimeError) as refused:
        api.request("https://h/", "GET", "/admin/managers.json", opener=_refuse(401, {"error": "x"}))
    assert str(refused.value) == api.BAD_KEY_TEXT
    with pytest.raises(api.AccessRevoked):
        api.request("https://h/", "GET", "/admin/managers.json", device_token="account:abc",
                    opener=_refuse(403, {"error": "account_admin_access_denied"}))
