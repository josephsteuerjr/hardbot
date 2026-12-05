"""Regression tests of the client review of 05.12.2026 — HTTP details and P3 server fixes.

Synthetic people, real SQLite transactions and real HTTP handlers; no production
data. Each test names the finding of _local/client-review-2026-12-05/REVIEW.md."""
import asyncio
import base64
import collections
import gzip
import json
import os
from datetime import date, datetime, timedelta, timezone
from ipaddress import ip_address, ip_network

from aiohttp.test_utils import TestClient, TestServer
import pytest

import control
import db
import promise_report
import rollback_access
import staff_roster
import web
import workload
from test_pc_first_accounts import MANAGER, world  # noqa: F401  (fixture)
from test_client_review_fixes import agent_account, roster_items

@pytest.fixture(autouse=True)
def strict_policy_env(monkeypatch):
    """web.build_app собирается только в строгом режиме: доверенные прокси и
    внутренние сети — константы модуля rollback_access (читаются на импорте),
    режим входа — переменной окружения. Тест объявляет их сам: «одна команда
    pytest» без подготовленного окружения не должна краснить этот файл."""
    monkeypatch.setattr(rollback_access, "TRUSTED_PROXIES", {ip_address("127.0.0.1")})
    monkeypatch.setattr(rollback_access, "INTERNAL_NETWORKS", (ip_network("127.0.0.0/8"),))
    monkeypatch.setattr(rollback_access, "REPLACEMENT_UNTIL", None)
    monkeypatch.setenv("ACCOUNT_CUTOVER_AT_UTC", "2000-01-01T00:00:00Z")


CLIENT = {'X-Client-Version': '3.4.18'}
UID, EMP = 559100, 'Чеков Иннокентий'
REP = 'RCP-FIX'
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
DAY = date.today().isoformat()
OCTET = {'Content-Type': 'application/octet-stream'}


def get(path, headers=None, params=None):
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.get(path, headers={**CLIENT, **(headers or {})}, params=params)
            return r.status, dict(r.headers), (await r.json() if r.content_type == 'application/json' else await r.text())
    return asyncio.run(run())


def post(path, body=None, headers=None, params=None, raw=None):
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.post(path, json=None if raw is not None else body, data=raw,
                                  headers={**CLIENT, **(headers or {})}, params=params)
            return r.status, dict(r.headers), (await r.json() if r.content_type == 'application/json' else await r.text())
    return asyncio.run(run())


def receipt_rows(op):
    with db.connect() as conn:
        return conn.execute('SELECT amount,paid_at,payer_is_client,payer_note,currency FROM payment_evidence '
                            'WHERE op=?', (op,)).fetchone()


# --- P2: чек — реквизиты заголовком, не строкой запроса ---------------------------
def _receipt_world(tmp_path, monkeypatch):
    with db.connect() as conn:
        conn.execute("INSERT INTO clients (contract_id, client, responsible, birth_date, address) VALUES (?,?,?,?,?)",
                     (REP, 'Должников Д.', EMP, '1990-01-01', 'адрес'))
        conn.commit()
    db.set_manager(559001, 'Свой рук', [], [EMP])
    monkeypatch.setattr(web, '_auth', lambda _r: (UID, EMP))
    monkeypatch.setattr(web, 'PHOTO_DIR', tmp_path / 'photos')


def _fields(**values):
    return {'X-Receipt-Fields': base64.b64encode(json.dumps(values, ensure_ascii=False).encode('utf-8')).decode()}


def test_receipt_fields_travel_in_the_header(world, tmp_path, monkeypatch):
    _receipt_world(tmp_path, monkeypatch)
    query = {'rep': REP, 'op': 'fix-header-1'}          # no personal data in the URL any more
    status, _, body = post('/api/receipt', headers={**OCTET, **_fields(
        paid_at='2026-09-28', payer='other', amount='1500,50', note='платил брат', currency='₽')},
        params=query, raw=JPEG)
    assert status == 200, body
    assert body['ok'] is True and 'rejected' not in body
    assert tuple(receipt_rows('fix-header-1')) == (1500.5, '2026-09-28', 0, 'платил брат', '₽')


def test_receipt_header_rules_and_query_fallback(world, tmp_path, monkeypatch):
    _receipt_world(tmp_path, monkeypatch)
    # a broken header is ignored; the query still works (old shells)
    status, _, body = post('/api/receipt', headers={**OCTET, 'X-Receipt-Fields': '%%not-base64%%'},
                           params={'rep': REP, 'op': 'fix-header-2', 'amount': '100'}, raw=JPEG)
    assert status == 200 and body['ok'] is True, (status, body)
    assert receipt_rows('fix-header-2')[0] == 100
    # field errors do not lose the receipt; the header wins over the query
    status, _, body = post('/api/receipt', headers={**OCTET, **_fields(
        amount='много', paid_at='2099-01-01', payer='other', note='')},
        params={'rep': REP, 'op': 'fix-header-3', 'amount': '5'}, raw=JPEG)
    assert status == 200, body
    assert body['rejected'] == {'amount': 'format', 'paid_at': 'future', 'payer_note': 'required'}
    assert receipt_rows('fix-header-3')[0] is None


# --- производительность: крупный JSON — компактно и вне цикла событий ---------------
def test_big_json_is_compact_utf8_and_gzipped():
    payload = {'ok': True, 'name': 'Привет, мир', 'rows': [{'a': 1, 'b': None}, {'a': 2, 'b': 'x'}]}
    raw = web._dump_compact(payload, gz=False)
    assert raw == '{"ok":true,"name":"Привет, мир","rows":[{"a":1,"b":null},{"a":2,"b":"x"}]}'.encode('utf-8')
    assert json.loads(gzip.decompress(web._dump_compact(payload, gz=True))) == payload


def test_big_json_responses(world, monkeypatch):
    monkeypatch.setattr(web, '_uid', lambda _r: MANAGER)
    monkeypatch.setattr(web, '_employee', lambda _uid, _r: EMP)
    monkeypatch.setattr(web, '_remember_from_init', lambda _r: None)
    monkeypatch.setattr(web, '_auth', lambda _r: (MANAGER, EMP))
    monkeypatch.setattr(web, '_manager_scope', lambda _uid: [])
    for path in ('/api/bootstrap', '/api/cards'):
        status, headers, body = get(path)
        assert status == 200 and body['ok'] is True, (path, status, body)
        assert headers['Content-Encoding'] == 'gzip' and headers['Vary'] == 'Accept-Encoding', path
        assert headers['Content-Type'] == 'application/json', path
        assert headers['Cache-Control'] == 'no-store', path
        assert 'Server-Timing' in headers, path
    assert web._dump_compact({'k': [1.5, None, '«']}, gz=False) == b'{"k":[1.5,null,"\xc2\xab"]}'


def test_plain_client_gets_uncompressed_big_json(world, monkeypatch):
    monkeypatch.setattr(web, '_uid', lambda _r: MANAGER)
    monkeypatch.setattr(web, '_employee', lambda _uid, _r: EMP)
    monkeypatch.setattr(web, '_remember_from_init', lambda _r: None)
    monkeypatch.setattr(web, '_manager_scope', lambda _uid: [])

    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.get('/api/bootstrap', headers={'Accept-Encoding': 'identity', **CLIENT})
            return r.status, dict(r.headers), await r.read()
    status, headers, raw = asyncio.run(run())
    assert status == 200 and 'Content-Encoding' not in headers and json.loads(raw)['ok'] is True


# --- P3: no-store на JSON с персональными данными -----------------------------------
def test_json_under_api_and_admin_is_never_stored(world, monkeypatch):
    monkeypatch.setattr(web, '_admin', lambda _r: None)
    monkeypatch.setattr(web, '_manager_gate', lambda _r: (MANAGER, {'name': 'Рук'}, ['Own Employee']))
    monkeypatch.setattr(web, '_routing_backends', lambda: [])
    monkeypatch.setattr(web, '_stats_envelope', lambda *a, **k: {'ok': True})
    monkeypatch.setattr(web, '_uid', lambda _r: MANAGER)
    for path in ('/admin/accounts.json', '/admin/managers', '/admin/staff_roster.json',
                 '/admin/export.json'):
        status, headers, body = get(path)
        assert status == 200, (path, status, body)
        assert 'json' in headers['Content-Type'], (path, headers['Content-Type'])
        assert headers['Cache-Control'].startswith('no-store'), (path, headers['Cache-Control'])
    status, headers, body = post('/admin/period', {'from': DAY, 'to': DAY})
    assert status == 200 and headers['Cache-Control'].startswith('no-store'), body


def test_security_headers_store_rule_is_for_json_only():
    from aiohttp.test_utils import make_mocked_request

    from aiohttp import web as aiohttp_web

    async def headers_for(path, response):
        await web._security_headers(make_mocked_request('GET', path, app=aiohttp_web.Application()), response)
        return response.headers.get('Cache-Control')

    async def run():
        return (await headers_for('/api/x', aiohttp_web.json_response({'a': 1})),
                await headers_for('/admin/x', aiohttp_web.json_response({'a': 1})),
                await headers_for('/tiles/x.png', aiohttp_web.Response(body=b'x', content_type='image/png')),
                await headers_for('/', aiohttp_web.json_response({'a': 1})),
                await headers_for('/api/x', aiohttp_web.json_response({'a': 1}, headers={'Cache-Control': 'public, max-age=60'})))
    assert asyncio.run(run()) == ('no-store', 'no-store', None, None, 'public, max-age=60')


def test_login_response_with_a_token_is_not_stored(world, monkeypatch):
    import ipaddress
    import rollback_access
    monkeypatch.setattr(rollback_access, 'TRUSTED_PROXIES', frozenset({ipaddress.ip_address('127.0.0.1')}))
    web._ADMIN_FAILS.clear()
    agent_account('fix-agent-nostore', 'Own Employee')

    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.post('/api/account/login', headers={**CLIENT, 'X-Rimborso-Login-Client': '203.0.113.9'},
                                  json={'username': 'fix-agent-nostore', 'password': 'Changed123!', 'audience': 'mobile',
                                        'device': {'kind': 'phone', 'fp': 'phone-nostore'}})
            return r.status, dict(r.headers), await r.json()
    status, headers, body = asyncio.run(run())
    assert status == 200 and body.get('token'), body
    assert headers['Cache-Control'].startswith('no-store')


# --- P3: реестр — base_sha256 и «висячая» ссылка на руководителя ---------------------
def test_roster_apply_refuses_a_stale_base(world):
    items = roster_items()
    first = staff_roster.preview(items)
    assert first['ok'] and len(first['base_sha256']) == 64
    # someone else changes the roster between the preview and «Apply»
    changed = [dict(item) for item in items]
    changed[0]['office'] = 'Другой офис'
    other = staff_roster.preview(changed)
    assert staff_roster.apply(changed, other['sha256'], by='other', base_sha256=other['base_sha256'])['ok']
    stale = staff_roster.apply(items, first['sha256'], by='late', base_sha256=first['base_sha256'])
    assert stale['ok'] is False and stale['stale_base'] is True and 'изменился' in stale['error']
    with db.connect() as conn:
        kept = conn.execute("SELECT count(*) FROM staff_roster WHERE office='Другой офис'").fetchone()[0]
    assert kept == 1, 'the late apply overwrote the other session'
    # without base_sha256 (an old pult) the apply works as before
    fresh = staff_roster.preview(items)
    assert staff_roster.apply(items, fresh['sha256'], by='old-pult')['ok']


def test_roster_error_names_the_employee_and_the_list_heals_a_dangling_manager(world, monkeypatch):
    items = roster_items()
    items[0]['manager_uid'] = 999000111
    with pytest.raises(ValueError) as refused:
        staff_roster.preview(items)
    assert items[0]['employee'] in str(refused.value)

    with db.connect() as conn:
        conn.execute("UPDATE staff_roster SET manager_uid=999000111 WHERE employee_id="
                     "(SELECT id FROM employee_identities WHERE display_name=?)", (items[0]['employee'],))
        conn.commit()
    monkeypatch.setattr(web, '_admin', lambda _r: None)
    status, _, data = get('/admin/staff_roster.json')
    assert status == 200 and len(data['base_sha256']) == 64
    shown = [r for r in data['employees'] if r['employee'] == items[0]['employee']][0]
    assert shown['manager_uid'] is None, 'a link to a manager who no longer exists is shown as a manager'
    healed = [{'employee': r['employee'], 'office': r['office'], 'products': json.loads(r['products']),
               'manager_uid': r['manager_uid'], 'active': bool(r['active']),
               'offices': json.loads(r['offices'] or '[]'),
               'product_names': json.loads(r['product_names'] or '{}'), 'direction': r['direction']}
              for r in data['employees']]
    status, _, preview = post('/admin/staff_roster.json', {'items': healed})
    assert status == 200, preview
    status, _, applied = post('/admin/staff_roster.json', {
        'items': healed, 'apply': True, 'expected_sha256': preview['sha256'], 'base_sha256': preview['base_sha256']})
    assert status == 200 and applied['ok'], applied
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM staff_roster WHERE manager_uid=999000111').fetchone()[0] == 0


# --- P3: заметка — повтор удаления не останавливает очередь -------------------------
def test_note_delete_is_idempotent(world, monkeypatch):
    monkeypatch.setattr(web, '_auth', lambda _r: (UID, EMP))
    status, _, body = post('/api/note', {'text': 'заметка'})
    assert status == 200 and body['ok'] is True, body
    note_id = body['id']
    first = post('/api/note_delete', {'id': note_id})
    again = post('/api/note_delete', {'id': note_id})
    never = post('/api/note_delete', {'id': 987654321})
    assert (first[0], first[2]) == (again[0], again[2]) == (never[0], never[2]) == (200, {'ok': True}), \
        (first, again, never)
    assert get('/api/notes')[2]['notes'] == []
    assert post('/api/note_delete', {'id': 'abc'})[0] == 400
    other = db.add_note(UID + 1, 'чужая')
    assert db.delete_note(UID, other) is False                # a live note of another person is not mine to delete
    assert [n['id'] for n in db.notes_for(UID + 1)] == [other]
    assert db.delete_note(UID + 1, note_id) is True           # nothing live of theirs under this id → done


# --- P3: нормы выездов — одна запись и 400 на невалидный JSON ------------------------
def test_visit_plans_are_written_in_one_transaction(world):
    assert db.set_visit_plans({'Own Employee': 8, 'Zero Portfolio': 0, '': 5, 'Foreign Employee': 'x'}) == \
        ['Own Employee', 'Zero Portfolio', 'Foreign Employee']
    assert db.visit_plan_map() == {'Own Employee': 8}
    assert db.set_visit_plans({'Own Employee': 12, 'Zero Portfolio': 9}) == ['Own Employee', 'Zero Portfolio']
    assert db.visit_plan_map() == {'Own Employee': 12, 'Zero Portfolio': 9}
    assert db.set_visit_plans({}) == [] and db.set_visit_plans(None) == []


def test_manager_plan_rejects_bad_json(world, monkeypatch):
    monkeypatch.setattr(web, '_manager_gate', lambda _r: (MANAGER, {'name': 'Рук'}, ['Own Employee']))
    monkeypatch.setattr(web, '_routing_backends', lambda: [])
    monkeypatch.setattr(web.workload, 'suggested_map', lambda *a, **k: {})
    status, _, body = post('/api/manager/plan', raw=b'{not json', headers={'Content-Type': 'application/json'})
    assert status == 400 and body == {'error': 'body'}, (status, body)
    status, _, body = post('/api/manager/plan', {'plan': {'Own Employee': 9, 'Чужой': 7}})
    assert status == 200 and body['ok'] is True, body
    assert db.visit_plan_map() == {'Own Employee': 9}
    status, _, body = post('/api/manager/plan', ['not', 'an', 'object'])
    assert status == 400 and body == {'error': 'body'}


def test_workload_get_does_not_recalculate_the_whole_team(world, monkeypatch):
    seen = {}
    monkeypatch.setattr(web, '_manager_gate', lambda _r: (MANAGER, {'name': 'Рук'}, ['Own Employee']))
    monkeypatch.setattr(web, '_routing_backends', lambda: [])
    monkeypatch.setattr(web, '_stats_envelope', lambda *a, **k: {'ok': True})

    def record(mgr, rng, team, **kwargs):
        seen.update(kwargs)
        return {}
    monkeypatch.setattr(web.workload, 'workload_data', record)
    status, _, body = get('/api/manager/workload?refresh=1')
    assert status == 200, body
    assert 'refresh' not in seen, 'GET still asks for a recalculation'


def test_workload_cache_is_locked_and_dated_by_the_office_day(world, monkeypatch):
    import workday
    assert workload._cache_day() == workday.today().isoformat()
    marker = {'per_visit_min': 3.5, 'total_min': 70, 'km': 12.0, 'n': 5, 'src': 'test'}
    monkeypatch.setattr(workload, 'travel_estimate', lambda *a, **k: marker)
    assert workload.travel_for('Own Employee', [], None, backends=[], vroom_url=None) == marker
    calls = []
    monkeypatch.setattr(workload, 'travel_estimate', lambda *a, **k: calls.append(1) or marker)
    cached = workload.travel_for('Own Employee', [], None, backends=[], vroom_url=None)
    assert cached == {**marker, 'day': workload._cache_day()} and calls == [], 'a fresh entry was recalculated'
    monkeypatch.setattr(workload, 'travel_estimate', lambda *a, **k: marker)
    assert workload.travel_for('Own Employee', [], None, backends=[], vroom_url=None, refresh=True) == marker
    # a stale entry of «yesterday» (the container's UTC day used to decide) is not served
    monkeypatch.setattr(workload, '_cache_day', lambda: '2000-01-01')
    assert workload.travel_for('Own Employee', [], None, backends=[], vroom_url=None) == marker


# --- P3: история вердиктов обзвона ---------------------------------------------------
def test_control_verdicts_keep_their_history(world):
    day = '2026-01-05'
    assert db.control_record(424242, 'cash_to_employee', '', MANAGER) is None       # not selected → 404 as before
    db.control_select(day, [(424242, 'случайная выборка', 'Own Employee')])
    first = db.control_record(424242, 'cash_to_employee', 'взял наличные', MANAGER)
    assert first['outcome'] == 'cash_to_employee' and first['previous'] is None
    second = db.control_record(424242, 'no_visit', 'перепроверил: выезда не было', MANAGER + 1)
    assert second['outcome'] == 'no_visit' and second['previous']['outcome'] == 'cash_to_employee'
    with db.connect() as conn:
        log = conn.execute('SELECT outcome,note,checker_uid FROM control_check_log WHERE visit_id=424242 '
                           'ORDER BY id').fetchall()
    assert [tuple(r) for r in log] == [('cash_to_employee', 'взял наличные', MANAGER),
                                       ('no_visit', 'перепроверил: выезда не было', MANAGER + 1)]


# --- P3: бюджет контрольного обзвона — на офис, а не на компанию ----------------------
def test_callback_budget_is_per_office(world, monkeypatch):
    manager = {'telegram_id': MANAGER, 'name': 'Рук'}
    team = ['Own Employee', 'Zero Portfolio']
    offices = {'Own Employee': 'Office A', 'Zero Portfolio': 'Office B'}
    monkeypatch.setattr(control, 'offices_for', lambda _team: (offices, []))
    monkeypatch.setattr(control, '_entries', lambda emp, _from, _to: [
        {'_vid': n, 'date': DAY, 'saved_at': DAY + 'T10:00:00',
         'person': {'rep': 'SYN-%d' % n, 'client': 'Synthetic', 'contracts': []}}
        for n in range(1000 * (team.index(emp) + 1), 1000 * (team.index(emp) + 1) + 40)])
    monkeypatch.setattr(control, '_payloads', lambda _ids: {})
    monkeypatch.setattr(control, '_visit_flags', lambda *_a: [])

    first = control.callbacks(manager, team, DAY, office='Office A')
    second = control.callbacks(manager, team, DAY, office='Office B')
    assert len(first['items']) >= 3 and {i['employee'] for i in first['items']} == {'Own Employee'}
    assert len(second['items']) >= 3 and {i['employee'] for i in second['items']} == {'Zero Portfolio'}, \
        'the second office got an empty list after the first one took the day budget'
    both = control.callbacks(manager, team, DAY)
    assert {i['employee'] for i in both['items']} == set(team)
    assert len(both['items']) == len(first['items']) + len(second['items'])   # budgets are per day


# --- P3: окно журнала доступа — по поясу офиса ----------------------------------------
def test_activity_window_starts_at_the_office_midnight(world):
    employee = 'Own Employee'
    acc = agent_account('fix-agent-window', employee)
    rng = {'from': (date.today() - timedelta(days=2)).isoformat(), 'to': date.today().isoformat()}
    # half an hour after the local midnight of the first day: still that day in the office
    local_start = datetime.fromisoformat(rng['from']).replace(tzinfo=control.TZ)
    stamp = (local_start + timedelta(minutes=30)).astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')
    assert stamp[:10] != rng['from'], 'the probe must lie on the previous UTC date'
    with db.connect() as conn:
        conn.execute("INSERT INTO audit(event_id,ts,actor,action,target) VALUES('synthetic-window-1',?,?,?,?)",
                     (stamp, acc['telegram_id'], 'view_card', 'SYN-WINDOW'))
        conn.commit()
    manager = db.get_manager(MANAGER)
    activity = control.activity(manager, list(manager['employees']), rng)
    assert [e['day'] for e in activity['events'] if e['kind'] == 'view'] == [rng['from']]


# --- P3: отчёт обещаний — окно до 366 дней -------------------------------------------
def test_promise_report_window_is_bounded():
    today = date.today().isoformat()
    with pytest.raises(ValueError, match='до 366 дней'):
        promise_report.parameters('2000-01-01', today, today)
    ok = promise_report.parameters(date.fromordinal(date.today().toordinal() - 365).isoformat(), today, today)
    assert ok['from_date'] < ok['to_date']


# --- P3: растер-тайлы — кэш и предел частоты -----------------------------------------
class _FakeUpstream:
    def __init__(self):
        self.calls = 0

    def get(self, _url):
        self.calls += 1
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    status = 200
    headers = {'Content-Type': 'image/png'}

    async def read(self):
        return b'\x89PNG' + b'\x00' * 32


def test_raster_tiles_are_cached_and_rate_limited(world, monkeypatch):
    upstream = _FakeUpstream()

    async def session():
        return upstream
    monkeypatch.setattr(web, '_raster_session', session)
    monkeypatch.setattr(web, '_RASTER_HITS', {})
    monkeypatch.setattr(web, '_RASTER_CACHE', collections.OrderedDict())

    async def run():
        out = []
        async with TestClient(TestServer(web.build_app(None))) as client:
            for _ in range(2):
                r = await client.get('/tiles/raster/10/600/320.png')
                out.append((r.status, dict(r.headers), await r.read()))
            bad = await client.get('/tiles/raster/10/2000/320.png')
            out.append((bad.status, {}, b''))
            return out
    out = asyncio.run(run())
    assert [s for s, _h, _b in out] == [200, 200, 400], out
    assert upstream.calls == 1, 'the second request for the same tile went to OSM again'
    assert out[0][2] == out[1][2] == b'\x89PNG' + b'\x00' * 32
    assert out[0][1]['Cache-Control'].startswith('public, max-age=86400')
    assert web._tile_allowed('198.51.100.4') is True
    for _ in range(web._RASTER_RATE):
        web._tile_allowed('198.51.100.5')
    assert web._tile_allowed('198.51.100.5') is False
    assert web._tile_allowed('198.51.100.4') is True, 'the limit of one address must not close another'


def test_tile_peer_never_trusts_a_forged_forwarded_for():
    class _Request:
        remote = '203.0.113.7'
        headers = {'X-Forwarded-For': '1.1.1.1'}

        def getall(self, _name):
            return []
    assert web._tile_peer(_Request()) == '203.0.113.7'


def test_no_store_is_not_forced_on_non_json(world, tmp_path, monkeypatch):
    tiles = tmp_path / 'basemap.pmtiles'
    tiles.write_bytes(b'PMTILES' + b'\x00' * 64)
    monkeypatch.setattr(web, 'TILES_FILE', tiles)
    status, headers, body = get('/tiles/basemap.pmtiles')
    assert status == 200 and body.encode('latin-1')[:7] == b'PMTILES'
    assert 'no-store' not in headers.get('Cache-Control', '')


# --- P3: невалидный JSON — 400, а не 500 ----------------------------------------------
def test_invalid_json_body_is_400_not_500(world, monkeypatch):
    monkeypatch.setattr(web, '_admin', lambda _r: None)
    monkeypatch.setattr(web, '_auth', lambda _r: (UID, EMP))
    monkeypatch.setattr(web, '_require_field_write', lambda _uid: None)
    json_header = {'Content-Type': 'application/json'}
    for path in ('/admin/period', '/admin/bind', '/admin/bot_token', '/admin/unassign',
                 '/api/note', '/api/marker', '/api/lang'):
        status, _, body = post(path, raw=b'{not json', headers=json_header)
        assert status == 400 and body == {'error': 'body'}, (path, status, body)
    # an empty body is not JSON either
    status, _, body = post('/admin/period', raw=b'', headers=json_header)
    assert status == 400 and body == {'error': 'body'}, (status, body)


# --- P3: снимки реестра разностного импорта ----------------------------------------------
def test_import_base_snapshots_are_private_and_temp_files_are_cleaned(world, monkeypatch):
    grid = [['КД', 'Должник'], ['0001', 'Синтетический']]
    digest = web._remember_import_base(grid)
    folder = web._import_bases_dir()
    assert (folder / f'{digest}.json.gz').is_file()
    assert not list(folder.glob('*.tmp'))
    if os.name != 'nt':
        assert (folder.stat().st_mode & 0o777) == 0o700
    # an interrupted write leaves no half-written snapshot behind
    def broken(*_a, **_k):
        raise OSError('synthetic disk full')
    with pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(web.os, 'replace', broken)
        with pytest.raises(OSError):
            web._remember_import_base([['другой'], ['грид']])
    assert [p.name for p in folder.iterdir()] == [f'{digest}.json.gz']
    # a stale temp file of an older crash is removed by the next write
    (folder / 'stale.json.gz.tmp').write_bytes(b'x')
    assert web._remember_import_base(grid) == digest
    assert not list(folder.glob('*.tmp'))
    assert web._load_import_base('not-a-digest') is None
    assert web._load_import_base(digest) is not None


# --- P3: «Обещания» Софта следуют явному имени сотрудника из справочника ----------------
def test_soft_promises_follow_the_roster_soft_alias(world):
    import current_promises
    items = roster_items()
    own = next(i for i in items if i['employee'] == 'Own Employee')
    own['product_names'] = {'soft': 'Own Employee (Soft)'}
    assert staff_roster.apply(items, staff_roster.preview(items)['sha256'], by='test')['ok']
    with db.connect() as conn:
        conn.execute("INSERT INTO clients(contract_id,client,birth_date,responsible_soft,partner,debt_today) "
                     "VALUES(?,?,?,?,?,?)", ('SYN-P', 'Клиент', '1990-01-01', 'Own Employee (Soft)', 'Тест', '1000'))
        conn.commit()
    db.save_call_result('SYN-P', 7, 'Own Employee (Soft)',
                        {'soft_call_status': 'Обещает оплатить', 'promise_date': '2026-01-07',
                         'forecast_sum': '100.25'}, 'Статус: Обещает оплатить;', op_id='promise-alias-1',
                        on_date='2026-01-06', saved_at='2026-01-06T10:00:00')
    data = current_promises.soft_data(['Own Employee'], '2026-01-10')
    assert data['totals']['persons'] == 1, data
    assert data['employees'][0]['employee'] == 'Own Employee (Soft)'
    # the alias of one person does not open another team's promises
    assert current_promises.soft_data(['Zero Portfolio'], '2026-01-10')['totals']['persons'] == 0

