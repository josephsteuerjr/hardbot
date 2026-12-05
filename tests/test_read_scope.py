"""Область чтения экрана (db.read_scope): соединение, память на время запроса и их границы.

Тяжёлые экраны за один запрос открывали больше тысячи соединений (SQLite на каждом
заново читает схему базы) и по многу раз спрашивали одно и то же. Область даёт им
одно соединение на поток и память до конца запроса. Здесь проверяется, что вне
области ничего не изменилось, что вложенный блок по-прежнему живёт своей
транзакцией, и что ответы из памяти совпадают с теми, что даёт SQL.
"""
import asyncio
import contextlib
import json
import random
import sqlite3
import threading
from datetime import date, datetime

import pytest

import db
import scoring_model
import staff_roster
import web

MGR = 560001
EMP = "Отсводов О."


def _usable(conn) -> bool:
    try:
        conn.execute("SELECT 1")
        return True
    except sqlite3.ProgrammingError:
        return False


def test_without_a_scope_every_block_keeps_its_own_connection():
    with db.connect() as first, db.connect() as second:
        assert first is not second
    assert not _usable(first) and not _usable(second)


def test_scope_shares_one_connection_per_thread_and_closes_it_at_the_end():
    with db.read_scope():
        with db.connect() as first:
            first.execute("CREATE TABLE IF NOT EXISTS scope_probe (x INTEGER)")
        with db.connect() as second:
            assert second is first
            second.execute("INSERT INTO scope_probe VALUES (1)")
            second.commit()
        assert _usable(first), "соединение живёт до конца области, а не до конца блока"
        with db.connect() as third:
            assert third.execute("SELECT count(*) FROM scope_probe").fetchone()[0] == 1
    assert not _usable(first), "после запроса соединение закрыто"
    with db.connect() as conn:
        conn.execute("DROP TABLE IF EXISTS scope_probe")


def test_nested_block_gets_its_own_connection_and_its_close_does_not_touch_the_outer():
    with db.read_scope():
        with db.connect() as outer:
            outer.execute("CREATE TABLE IF NOT EXISTS scope_probe (x INTEGER)")
            with db.connect() as inner:
                assert inner is not outer
            assert not _usable(inner)
            with contextlib.closing(db.connect()) as closed:      # так делает account_policy.activate
                closed.execute("SELECT 1")
            assert not _usable(closed)
            assert _usable(outer)
            outer.execute("INSERT INTO scope_probe VALUES (7)")
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM scope_probe").fetchone()[0] == 1
        conn.execute("DROP TABLE IF EXISTS scope_probe")


def test_explicit_close_inside_the_scope_is_honoured():
    with db.read_scope():
        conn = db.connect()
        conn.close()
        with db.connect() as again:
            assert again is not conn and _usable(again)
        with db.connect() as after_block:
            pass
        assert after_block is again


def test_open_manual_transaction_keeps_the_shared_connection_to_itself():
    with db.read_scope():
        owner = db.connect()                      # без «with», со своей транзакцией — как пути записи
        owner.execute("BEGIN IMMEDIATE")
        with db.connect() as other:
            assert other is not owner, "чужая незакрытая транзакция не должна достаться следующему блоку"
        assert owner.in_transaction
        owner.rollback()
        with db.connect() as again:
            assert again is owner


def test_cached_answers_are_copies():
    with db.read_scope():
        first = db._memo(("probe",), lambda: [{"a": 1, "names": {"x"}, "pair": ([1],)}])
        first[0]["a"] = 2
        first[0]["names"].add("y")
        first[0]["pair"][0].append(9)
        first.append({})
        assert db._memo(("probe",), lambda: []) == [{"a": 1, "names": {"x"}, "pair": ([1],)}]


def test_settings_are_read_once_and_own_write_is_seen_at_once():
    db.init_db()
    db.set_setting("scope_probe", "one")
    try:
        with db.read_scope():
            assert db.get_setting("scope_probe") == "one"
            with db._open(check_same_thread=True) as other:       # запись другого запроса
                other.execute("INSERT INTO settings (key, value) VALUES ('scope_probe', 'two') "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
                other.commit()
            assert db.get_setting("scope_probe") == "one", "внутри запроса-чтения — снимок"
            db.set_setting("scope_probe", "three")
            assert db.get_setting("scope_probe") == "three", "своя запись видна сразу"
            assert db.get_setting("scope_probe_missing") is None
        assert db.get_setting("scope_probe") == "three"
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key='scope_probe'")
            conn.commit()


def test_role_reset_drops_the_cached_manager():
    db.init_db()
    db.set_manager(MGR, "Первое имя", [], [EMP])
    try:
        with db.read_scope():
            assert db.get_manager(MGR)["name"] == "Первое имя"
            db.set_manager(MGR, "Второе имя", [], [EMP])
            assert db.get_manager(MGR)["name"] == "Второе имя"
            changed = db.get_manager(MGR)
            changed["name"] = "испорчено"
            assert db.get_manager(MGR)["name"] == "Второе имя"
    finally:
        db.delete_manager(MGR)


def test_worker_threads_join_the_scope_and_activity_is_counted_once(monkeypatch):
    db.init_db()
    threads = []
    real = db._activity_stats

    def counted():
        threads.append(threading.get_ident())
        return real()

    monkeypatch.setattr(db, "_activity_stats", counted)

    async def go():
        with db.read_scope() as scope:
            a = await asyncio.to_thread(db.activity_stats)
            b = await asyncio.to_thread(db.activity_stats)
            c = db.activity_stats()
            return scope, a, b, c, list(scope.connections.values())

    scope, a, b, c, connections = asyncio.run(go())
    assert a == b == c and len(threads) == 1
    assert connections and all(not _usable(conn) for conn in connections)


def test_scope_ends_on_error_and_nested_scope_is_the_same_one():
    with pytest.raises(RuntimeError):
        with db.read_scope() as outer:
            with db.connect() as conn:
                pass
            with db.read_scope() as inner:
                assert inner is outer
            raise RuntimeError("boom")
    assert db._SCOPE.get() is None and not _usable(conn)


def test_read_screen_opens_the_scope_for_the_request_only():
    seen = []

    @web._read_screen
    async def handler(_request):
        seen.append(db._SCOPE.get())
        with db.connect() as first:
            first.execute("SELECT 1")
        with db.connect() as second:
            pass
        return first, second

    first, second = asyncio.run(handler(None))
    assert second is first
    assert seen and seen[0] is not None and db._SCOPE.get() is None
    assert not _usable(first)


def test_thread_that_outlives_the_scope_does_not_reuse_its_connections():
    async def go():
        with db.read_scope():
            with db.connect() as conn:
                conn.execute("SELECT 1")
            return db._SCOPE.get()

    scope = asyncio.run(go())
    token = db._SCOPE.set(scope)                  # поток, скопировавший контекст до конца запроса
    try:
        in_thread = []
        threading.Thread(target=lambda: in_thread.append(
            (db._memo(("x",), lambda: 1), [db._SCOPE.get() is not None]))).start()
        with db.connect() as conn:
            assert conn._scope is None and _usable(conn)
    finally:
        db._SCOPE.reset(token)
    assert in_thread and ("x",) not in scope.values


def _seed_calls():
    db.init_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM calls WHERE op_id LIKE 'scope-probe-%'")
        # «SCOPE-5» записан РАНЬШЕ «SCOPE-1», но в отсортированном списке идёт позже:
        # так проверяется порядок «первая порция — первой».
        rows = [("SCOPE-5", "2026-10-05", json.dumps(["SCOPE-77"])),
                ("SCOPE-1", "2026-10-01", None),
                ("SCOPE-2", "2026-10-02", json.dumps(["SCOPE-3", 5, "SCOPE-1"])),
                ("SCOPE-3", "2026-10-03", "not json"),
                ("SCOPE-4", "2026-10-04", json.dumps({"a": "SCOPE-6"})),
                ("SCOPE-6", "2026-10-06", json.dumps("SCOPE-7")),
                ("SCOPE-8", "2026-10-08", "[]"),
                (None, "2026-10-09", json.dumps([7, None, True, "SCOPE-9"])),
                ("SCOPE-9", "2026-10-20", "")]
        for n, (cid, day, group) in enumerate(rows):
            conn.execute("INSERT INTO calls(contract_id,employee,created_at,values_json,contracts_json,payload,op_id) "
                         "VALUES(?,?,?,?,?,?,?)", (cid, EMP, day, "{}", group, "probe", "scope-probe-%d" % n))
        conn.commit()


def _drop_calls():
    with db.connect() as conn:
        conn.execute("DELETE FROM calls WHERE op_id LIKE 'scope-probe-%'")
        conn.commit()


def test_calls_for_contracts_in_scope_equals_sql():
    _seed_calls()
    many = ["SCOPE-%d" % n for n in range(1, 700)]
    asks = [["SCOPE-1"], ["SCOPE-2", "SCOPE-3"], ["SCOPE-1", "SCOPE-5"], ["SCOPE-5", "SCOPE-1"], ["SCOPE-6"],
            ["SCOPE-7"], ["SCOPE-8"], ["SCOPE-9"], many, [], ["nope"], [""]]
    try:
        with db.read_scope():
            for asked in asks:
                for until in ("2026-12-31", "2026-10-03", "2026-10-09", ""):
                    sql = [tuple(r) for r in db._calls_for_contracts_sql(sorted(set(asked)), until)]
                    assert [tuple(r) for r in db.calls_for_contracts(asked, until)] == sql, (asked[:3], until)
        sql_many = [r["contract_id"] for r in db._calls_for_contracts_sql(sorted(many), "2026-12-31")]
        assert sql_many[0] == "SCOPE-1", "строка «SCOPE-5» записана раньше, но её порция вторая"
        assert [r["contract_id"] for r in db.calls_for_contracts(["SCOPE-5", "SCOPE-1"], "2026-12-31")] == \
            [r["contract_id"] for r in db._calls_for_contracts_sql(["SCOPE-5", "SCOPE-1"], "2026-12-31")]
    finally:
        _drop_calls()


def test_clients_by_ids_in_scope_equals_sql():
    db.init_db()
    with db.connect() as conn:
        conn.execute("DELETE FROM clients WHERE contract_id LIKE 'SCOPE-C%'")
        for n, client in ((1, "Бета"), (2, "Альфа"), (3, "Альфа")):
            conn.execute("INSERT INTO clients (contract_id, client, responsible, birth_date) VALUES (?,?,?,?)",
                         ("SCOPE-C%d" % n, client, EMP, "1990-01-0%d" % n))
        conn.commit()
    try:
        with db.read_scope():
            for asked in (["SCOPE-C1", "SCOPE-C2", "missing"], ["SCOPE-C3"], ["SCOPE-C2", "SCOPE-C1", "SCOPE-C3"],
                          [], [None, ""], list(reversed(["SCOPE-C%d" % n for n in range(1, 601)]))):
                clean = [c for c in asked if c]
                sql = [tuple(r) for r in db._clients_by_ids(sorted({str(c) for c in clean}))]
                assert [tuple(r) for r in db.clients_by_ids(asked)] == sql, asked[:3]
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM clients WHERE contract_id LIKE 'SCOPE-C%'")
            conn.commit()


def test_roster_names_in_scope_equal_plain_reads():
    db.init_db()
    with db.read_scope():
        inside = {name: staff_roster.product_author_names(name) for name in (EMP, "Нет такого", "", "Отсводов")}
        inside["again"] = staff_roster.product_author_names(EMP)
    outside = {name: staff_roster.product_author_names(name) for name in (EMP, "Нет такого", "", "Отсводов")}
    assert inside["again"] == outside[EMP]
    for name in outside:
        assert inside[name] == outside[name]


def _slow_parse(value):
    """Прежний разбор даты — эталон."""
    text = str(value or "").strip()[:10]
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def test_fast_date_parse_matches_the_former_one():
    random.seed(2026)
    samples = ["2026-01-05", "2026-1-5", "2026-01-5", "2026-1-05", "05.01.2026", "05.01.26", "2026-13-01",
               "2026-00-10", "2026-02-30", "0000-01-01", "2026- 1-05", "2026-01-05 12:30", "", None, "   ",
               "2026/01/05", "05-01-2026", "٢٠٢٦-٠١-٠٥", "2026-01-0٥", "2026-01-05x", 20260105, "2026-01-0" + "5"]
    samples += ["%04d-%02d-%02d" % (y, m, d) for y, m, d in
                ((random.randint(0, 9999), random.randint(0, 20), random.randint(0, 40)) for _ in range(400))]
    for value in samples:
        assert scoring_model._parse_date(value) == _slow_parse(value), value
    today = date(2026, 12, 5)
    assert scoring_model._parse_date(today) is today
    stamp = datetime(2026, 12, 5, 10)
    assert scoring_model._parse_date(stamp) is stamp          # дата или момент времени возвращаются как есть


def test_model_expects_once_per_contract_and_explains_the_same():
    model = scoring_model.Model({"base_p": 0.1, "base_a": 1000.0, "calibration": 1.2,
                                 "lifts": {"country": {"рф": [2.0, 1.5]}, "contact": {"—": [0.5, 1.0]}}})
    items = [{"debt": "50 000", "country": "РФ", "contact_with": "", "visits": 2, "kd_date": "2024-01-05"},
             {"debt": 0, "country": "", "visits": 0}, {"debt": "", "promise_date": "01.02.2026"}]
    today = date(2026, 12, 5)
    plain = [model.expected(it, today) for it in items]
    feats = [scoring_model.features(it, today) for it in items]
    assert [model.expected(it, today, feats=f) for it, f in zip(items, feats)] == plain
    for it, f in zip(items, feats):
        assert model.contributions(it, today, feats=f) == model.contributions(it, today)
        assert scoring_model.explain(model, it, top=2, today=today, feats=f) == scoring_model.explain(model, it, top=2, today=today)
