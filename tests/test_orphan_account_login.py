"""Ответ владельцу 06.12.2026: «с этими пятью аккаунтами не будет проблем, если они снова решат
залогиниться?» — про аккаунты сотрудников, которых нет ни в реестре, ни в справочнике.

Такие аккаунты остались от прежней самостоятельной регистрации (сегодняшняя регистрация такое имя
не пропускает: «ФИО не найдено однозначно в рабочем реестре»). Здесь настоящими маршрутами показано,
что бывает при входе (правила сервера прежние — тест их фиксирует):
* выключенный аккаунт не пускает — это его рабочее состояние;
* новый телефон или компьютер такого сотрудника встаёт в «ждёт»: заявку не видит ни один
  руководитель, ни владелец, подтвердить некому — человек ждёт и доступа не получает;
* вход с устройства, которое уже подтверждено личной сверкой (или заменой на переходе 04.12),
  работает как обычно;
* если человек — настоящий сотрудник, его добавляют в команду руководителя: заявка тут же
  становится видна и подтверждается, сотрудник пускается.
"""
import accounts
import db
from test_manager_sees_unreviewed_device import (  # noqa: F401  (fixture, helpers)
    EMP, MGR, NAME, PASSWORD, PUBLIC, call, identity, proof, world)

GHOST, GHOST_USER = "Person Not In Registry", "ghost-login"


def _ghost():
    """Как в рабочей базе: активный аккаунт самостоятельной регистрации сотрудника, которого нет
    ни в реестре, ни в справочнике (активирован по прежним правилам; сегодняшняя регистрация
    такое имя вообще не пропускает)."""
    initial = "SyntheticGhost8!"
    assert accounts.create_account(GHOST, GHOST_USER, initial, role="agent", by="self-registration")["ok"]
    with db.connect() as c:
        c.execute("UPDATE accounts SET status='active',activated_at=? WHERE username=?", (accounts._now(), GHOST_USER))
    assert accounts.change_password(GHOST_USER, initial, PASSWORD)["ok"]


def _pc_login(pc):
    return accounts.login(GHOST_USER, PASSWORD, device={"kind": "desktop", "fp": pc[2], "label": "Ghost PC"},
                          entrance="public", audience="employee", ip=PUBLIC, pc_proof=proof(pc, "", GHOST_USER, PASSWORD))


def _phone_login(fingerprint):
    return accounts.login(GHOST_USER, PASSWORD, device={"kind": "phone", "fp": fingerprint, "label": "Ghost phone"},
                          entrance="public", audience="employee", ip=PUBLIC)


def _device(kind, fingerprint):
    with db.connect() as c:
        return c.execute("SELECT d.id,d.account_id FROM account_devices d WHERE d.kind=? AND d.fingerprint=?",
                         (kind, fingerprint)).fetchone()


def _confirm(kind, fingerprint, approved_by, action=None):
    """Отметить устройство подтверждённым — так, как его оставил бы в журнале настоящий обзор."""
    device, account_id = _device(kind, fingerprint)
    with db.connect() as c:
        c.execute("UPDATE account_devices SET status='active',approved_by=?,approved_at=? WHERE id=?",
                  (approved_by, accounts._now(), device))
        if action:
            accounts._approval_event(c, account_id, device, MGR, approved_by, action, "approved", PUBLIC,
                                     "observed in person")
        c.commit()
    return device


def _pending(token):
    return call("GET", "/api/bootstrap", {"X-App-Token": token})[1].get("pending")


def test_a_closed_account_is_not_let_in(world):
    _ghost()
    with db.connect() as c:
        c.execute("UPDATE accounts SET status='disabled' WHERE username=?", (GHOST_USER,))
    result = _pc_login(identity())
    assert result["action"] == "blocked" and "закрыт" in result["error"], result


def test_a_new_computer_of_an_unknown_employee_waits_and_nobody_can_confirm(world):
    _ghost()
    pc = identity()
    first = _pc_login(pc)
    assert first["action"] == "ok_pending" and "подтвердит ваш руководитель" in first["error"], first
    assert _pending(first["token"]) is True
    listed = call("GET", "/api/manager/entered", world)[1]["entered"]
    assert [r for r in listed if r["username"] == GHOST_USER] == []       # ни в списке команды...
    assert GHOST_USER not in accounts.manager_reviewable(MGR, is_owner=True)   # ...ни у владельца
    device = _device("desktop", pc[2])[0]
    assert call("POST", "/api/manager/account_approve", world, {"device_id": device, "observed_pc": True})[1] == {
        "ok": False, "error": "account"}
    assert accounts.manager_approve(MGR, device_id=device, is_owner=True) == {"ok": False, "error": "account"}
    # Повторный вход с того же неподтверждённого компьютера — всё так же ждёт.
    assert _pc_login(pc)["action"] == "ok_pending"


def test_a_new_phone_of_an_unknown_employee_waits_too(world):
    _ghost()
    first = _phone_login("synthetic-phone-a")
    assert first["action"] == "ok_pending" and _pending(first["token"]) is True
    assert [r for r in call("GET", "/api/manager/entered", world)[1]["entered"] if r["username"] == GHOST_USER] == []


def test_the_computer_confirmed_in_person_keeps_working(world):
    _ghost()
    pc = identity()
    assert _pc_login(pc)["action"] == "ok_pending"
    _confirm("desktop", pc[2], "manager:%d:%s" % (MGR, NAME), action="pc_observation")
    again = _pc_login(pc)
    assert again["action"] == "ok" and _pending(again["token"]) is not True, again


def test_the_phone_confirmed_by_the_transition_replacement_keeps_working_and_a_new_one_waits(world):
    _ghost()
    assert _phone_login("synthetic-phone-a")["action"] == "ok_pending"
    _confirm("phone", "synthetic-phone-a", "account:rollback-relogin")
    again = _phone_login("synthetic-phone-a")
    assert again["action"] == "ok" and _pending(again["token"]) is not True, again
    # Другой телефон — снова заявка, и снова её некому подтвердить.
    other = _phone_login("synthetic-phone-b")
    assert other["action"] == "ok_pending" and _pending(other["token"]) is True


def test_once_the_person_joins_a_team_the_request_is_seen_and_confirmed(world):
    """Выход для настоящего сотрудника: его добавляют в команду руководителя — заявка видна и подтверждается."""
    _ghost()
    pc = identity()
    assert _pc_login(pc)["action"] == "ok_pending"
    db.set_manager(MGR, NAME, [], [EMP, GHOST])
    device = _device("desktop", pc[2])[0]
    row = next(r for r in call("GET", "/api/manager/entered", world)[1]["entered"] if r["username"] == GHOST_USER)
    assert row["can_approve"] is True and row["devices"][0]["needs_approval"] is True
    assert call("POST", "/api/manager/account_approve", world, {"device_id": device, "observed_pc": True})[1]["active"]
    again = _pc_login(pc)
    assert again["action"] == "ok" and _pending(again["token"]) is not True
