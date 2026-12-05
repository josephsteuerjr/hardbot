"""Regression tests of the client review of 05.12.2026 — server accounts and gates.

Synthetic people, real SQLite transactions and real HTTP handlers; no production
accounts. Every test here failed on revision 1869b9d (see
_local/client-review-2026-12-05/REVIEW.md, P1 and P2)."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from ipaddress import ip_address, ip_network

from aiohttp.test_utils import TestClient, TestServer
import pytest

import accounts
import control
import db
import root_bootstrap
import rollback_access
import web
from test_owner_root_bootstrap import OP, OWNER, owner  # noqa: F401  (fixture)
from test_pc_first_accounts import (  # noqa: F401  (fixtures and helpers)
    MANAGER, PASSWORD, http, identity, proof, world)

CLIENT = {'X-Client-Version': '3.4.18'}
USERNAME = 'synthetic-owner'
PRESERVED = 'Preserved Employee'


# --- helpers ---------------------------------------------------------------------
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


def _owner_login(secret=PASSWORD):
    pc = identity()
    return accounts.login(USERNAME, secret, device={'kind': 'desktop', 'fp': pc[2]}, entrance='internal',
                          audience='analyst', pc_proof=proof(pc, '', USERNAME, secret))


@pytest.fixture
def primary(owner):  # noqa: F811  (builds on the imported fixture)
    """The owner's primary profile: one active PC session."""
    root_bootstrap.provision(USERNAME, PASSWORD, OP, root_bootstrap.challenge(OP)['nonce'])
    first = _owner_login()
    assert first['action'] == 'ok', first
    with db.connect() as c:
        uid = c.execute('SELECT telegram_id FROM accounts WHERE username=?', (USERNAME,)).fetchone()[0]
    return {'uid': uid, 'token': first['token'], 'headers': {'X-Pult-Token': first['token']}}


def _manager_account(uid, name, login_name, role):
    """A manager row plus that manager's personal account (the regular flow)."""
    db.set_manager(uid, name, [], [PRESERVED], role=role)
    made = accounts.create_account(name, login_name, PASSWORD, role=role, telegram_id=uid)
    assert made['ok'], made
    assert accounts.approve_account(login_name, 'synthetic-one')['ok']
    assert accounts.approve_account(login_name, 'synthetic-two')['ok']
    assert accounts.change_password(login_name, PASSWORD, 'Changed123!')['ok']


def _manager_login(name, secret):
    pc = identity()
    return accounts.login(name, secret, device={'kind': 'desktop', 'fp': pc[2]}, entrance='internal',
                          audience='manager', pc_proof=proof(pc, '', name, secret))


def _enters(result):
    """A login that is let in (at once or after the usual device approval)."""
    assert result['action'] in ('ok', 'ok_pending'), result


def agent_account(username, employee):
    made = accounts.create_account(employee, username, 'Synthetic123!', office='Synthetic office')
    assert made['ok'], made
    assert accounts.change_password(username, 'Synthetic123!', 'Changed123!')['ok']
    with db.connect() as conn:
        return dict(conn.execute('SELECT id,telegram_id FROM accounts WHERE username=?', (username,)).fetchone())


def phone_login(username, fp, channel='internal'):
    return accounts.login(username, 'Changed123!', device={'kind': 'phone', 'fp': fp, 'label': 'test ' + fp},
                          entrance=channel, audience='mobile')


def pc_login(username, pc, channel='internal'):
    return accounts.login(username, 'Changed123!', device={'kind': 'desktop', 'fp': pc[2], 'label': 'test PC'},
                          entrance=channel, audience='employee',
                          pc_proof=proof(pc, '', username, 'Changed123!'))


def manager_approves(account_id):
    with db.connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM account_devices WHERE account_id=? AND status='pending'",
                                          (account_id,)).fetchall()]
    for device_id in ids:
        result = accounts.manager_approve(MANAGER, device_id=device_id, observed_pc=True)
        assert result.get('ok'), result


def _token_id(table, token):
    with db.connect() as conn:
        row = conn.execute(f'SELECT id FROM {table} WHERE token_hash=?', (db.app_token_key(token),)).fetchone()
    return int(row['id']) if row else 0


def gate(table, token):
    """'ok' while the server accepts the token; a revoked token is refused (and
    dropped at first presentation), exactly as every request middleware does."""
    if table == 'manager_devices':
        return db.manager_device_check(token, '127.0.0.1')[0]
    return db.agent_device_check(token, '127.0.0.1')[0]


def roster_items():
    import json
    import staff_roster
    with db.connect() as c:
        rows = staff_roster.rows(c, active_only=False)
    return [{'employee': r['employee'], 'office': r['office'], 'products': json.loads(r['products']),
             'manager_uid': r['manager_uid'], 'active': bool(r['active']),
             'offices': json.loads(r['offices'] or '[]'), 'product_names': json.loads(r['product_names'] or '{}'),
             'direction': r['direction']} for r in rows]


def post(path, body, headers=None):
    """(status, JSON) of one request against a fresh application."""
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.post(path, json=body, headers={**CLIENT, **(headers or {})})
            return r.status, await r.json()
    return asyncio.run(run())


# --- P1: the owner's primary profile in «Руководители» ----------------------------
def test_owner_row_is_marked_and_read_only(primary):
    with db.connect() as c:
        before = tuple(c.execute('SELECT name,role FROM managers WHERE telegram_id=?', (primary['uid'],)).fetchone())
    status, data = http('GET', '/admin/managers', headers=primary['headers'])
    assert status == 200, status
    mine = [m for m in data['managers'] if m['telegram_id'] == primary['uid']]
    assert len(mine) == 1 and mine[0]['owner_root'] is True and mine[0]['account_username'] == USERNAME
    assert all(m['owner_root'] is False for m in data['managers'] if m['telegram_id'] != primary['uid'])

    for body in ({'telegram_id': primary['uid'], 'name': 'Root Owner Renamed', 'cities': [], 'employees': []},
                 {'telegram_id': primary['uid'], 'name': 'Synthetic Owner', 'cities': [], 'employees': [PRESERVED],
                  'role': 'manager'},
                 {'telegram_id': primary['uid'], 'name': 'Synthetic Owner', 'cities': [], 'employees': [PRESERVED],
                  'role': 'security'}):
        status, data = http('POST', '/admin/manager', body, headers=primary['headers'])
        assert status == 403 and data['error'] == accounts.PRIMARY_PROFILE_TEXT, (status, data)
    status, data = http('POST', '/admin/manager_delete', {'telegram_id': primary['uid']}, headers=primary['headers'])
    assert status == 403 and data['error'] == accounts.PRIMARY_PROFILE_TEXT, (status, data)
    for body in ({'action': 'disable', 'username': USERNAME}, {'action': 'reset', 'username': USERNAME},
                 {'action': 'delete', 'username': USERNAME, 'confirm_username': USERNAME}):
        status, data = http('POST', '/admin/account_action.json', body, headers=primary['headers'])
        assert status == 403, (body, status, data)

    # The row is intact and the only administrative entrance still works.
    with db.connect() as c:
        row = c.execute('SELECT name,role FROM managers WHERE telegram_id=?', (primary['uid'],)).fetchone()
        account = c.execute('SELECT employee,role,status FROM accounts WHERE username=?', (USERNAME,)).fetchone()
    assert tuple(row) == before, 'the owner row was changed'
    assert tuple(account) == ('root-owner', 'analyst', 'active'), tuple(account)
    assert http('GET', '/admin/accounts.json', headers=primary['headers'])[0] == 200
    _enters(_owner_login())


def test_owner_devices_cannot_be_revoked_from_the_manager_screens(primary):
    status, listing = http('GET', '/admin/manager_devices.json', headers=primary['headers'])
    assert status == 200, status
    rows = listing.get('devices') or listing.get('items') or []
    mine = [d for d in rows if d.get('telegram_id') == primary['uid']]
    assert mine, listing
    status, data = http('POST', '/admin/manager_device/revoke.json', {'id': mine[0]['id']}, headers=primary['headers'])
    assert status == 403, (status, data)
    status, data = http('POST', '/admin/manager_device/revoke.json', {'telegram_id': primary['uid'], 'all': True},
                        headers=primary['headers'])
    assert status == 403, (status, data)
    status, data = http('POST', '/admin/app_revoke', {'telegram_id': primary['uid']}, headers=primary['headers'])
    assert status == 403, (status, data)
    assert http('GET', '/admin/accounts.json', headers=primary['headers'])[0] == 200


def test_manager_device_revoke_still_works_for_other_managers(primary):
    uid, name, login_name = OWNER + 6, 'Synthetic Sixth', 'synthetic-manager-device'
    _manager_account(uid, name, login_name, 'manager')
    live = _manager_login(login_name, 'Changed123!')
    _enters(live)
    with db.connect() as c:
        device = c.execute('SELECT id FROM manager_devices WHERE account_id='
                           '(SELECT id FROM accounts WHERE username=?)', (login_name,)).fetchone()[0]
    status, data = http('POST', '/admin/manager_device/revoke.json', {'id': device}, headers=primary['headers'])
    assert status == 200 and data['revoked'] == 1, (status, data)


# --- P1: «Сохранить» in «Руководителях» keeps the manager's account in step ----------
def test_manager_edit_syncs_the_account_and_keeps_entrances(primary):
    uid, name, login_name = OWNER + 1, 'Synthetic Manager', 'synthetic-manager-edit'
    _manager_account(uid, name, login_name, 'manager')
    live = _manager_login(login_name, 'Changed123!')
    _enters(live)
    headers = {'X-Pult-Token': live['token']}
    assert http('GET', '/api/manager/summary', headers=headers)[0] == 200

    # what «Сохранить» sends: the same row with a corrected name
    body = {'telegram_id': uid, 'name': 'Synthetic Manager (fixed typo)', 'cities': [], 'employees': [PRESERVED],
            'role': 'manager'}
    status, data = http('POST', '/admin/manager', body, headers=primary['headers'])
    assert status == 200 and data['ok'], (status, data)
    assert http('GET', '/api/manager/summary', headers=headers)[0] == 200, 'the live pult was closed by the edit'
    _enters(_manager_login(login_name, 'Changed123!'))

    status, data = http('POST', '/admin/manager', {**body, 'name': 'Synthetic Second', 'role': 'security'},
                        headers=primary['headers'])
    assert status == 200 and data['ok'], (status, data)
    assert http('GET', '/api/manager/summary', headers=headers)[0] == 200, 'the live pult was closed by the edit'
    _enters(_manager_login(login_name, 'Changed123!'))
    with db.connect() as c:
        managers = dict(c.execute('SELECT name,role FROM managers WHERE telegram_id=?', (uid,)).fetchone())
        account = dict(c.execute('SELECT employee,role,status FROM accounts WHERE telegram_id=?', (uid,)).fetchone())
    assert managers == {'name': 'Synthetic Second', 'role': 'security'}
    assert account == {'employee': 'Synthetic Second', 'role': 'security', 'status': 'active'}

    # The list tells the pult which row has an account.
    status, data = http('GET', '/admin/managers', headers=primary['headers'])
    row = [m for m in data['managers'] if m['telegram_id'] == uid][0]
    assert row['account_username'] == login_name and row['owner_root'] is False


def test_manager_edit_without_role_syncs_the_rows_effective_role(primary):
    """An old pult that sends no role still leaves account == row."""
    uid, name, login_name = OWNER + 3, 'Synthetic Third', 'synthetic-manager-norole'
    _manager_account(uid, name, login_name, 'manager')
    with db.connect() as c:      # a row that says «security» while the account says «manager»
        c.execute("UPDATE managers SET role='security' WHERE telegram_id=?", (uid,))
        c.commit()
    assert _manager_login(login_name, 'Changed123!')['action'] == 'blocked'
    status, data = http('POST', '/admin/manager', {'telegram_id': uid, 'name': name, 'cities': [],
                                                  'employees': [PRESERVED]}, headers=primary['headers'])
    assert status == 200 and data['ok'], (status, data)
    _enters(_manager_login(login_name, 'Changed123!'))


def test_manager_delete_refuses_while_an_account_exists(primary):
    uid, name, login_name = OWNER + 4, 'Synthetic Fourth', 'synthetic-manager-delete'
    _manager_account(uid, name, login_name, 'manager')
    status, data = http('POST', '/admin/manager_delete', {'telegram_id': uid}, headers=primary['headers'])
    assert status == 409 and data['username'] == login_name and 'Профили и устройства' in data['error'], (status, data)
    assert db.get_manager(uid), 'the row must stay'
    _enters(_manager_login(login_name, 'Changed123!'))

    # The account goes first (the regular screen), then the row may go.
    with db.connect() as c:
        account_id = c.execute('SELECT id FROM accounts WHERE username=?', (login_name,)).fetchone()[0]
    assert accounts.delete_account(login_name, 'test', expected_id=account_id)['ok']
    status, data = http('POST', '/admin/manager_delete', {'telegram_id': uid}, headers=primary['headers'])
    assert status == 200 and data['ok'], (status, data)
    assert db.get_manager(uid) is None


def test_deleting_a_manager_clears_the_roster_pointer(primary):
    import staff_roster
    uid, name, login_name = OWNER + 5, 'Synthetic Fifth', 'synthetic-manager-roster'
    _manager_account(uid, name, login_name, 'manager')
    seed = [{'employee': PRESERVED, 'office': 'Synthetic office', 'products': ['hard', 'soft']}]
    assert staff_roster.apply(seed, staff_roster.preview(seed)['sha256'], by='test')['ok']
    items = roster_items()
    assert [i['employee'] for i in items] == [PRESERVED]
    for item in items:
        item['manager_uid'] = uid
    checked = staff_roster.preview(items)
    assert staff_roster.apply(items, checked['sha256'], by='test')['ok']

    with db.connect() as c:
        account_id = c.execute('SELECT id FROM accounts WHERE username=?', (login_name,)).fetchone()[0]
    assert accounts.delete_account(login_name, 'test', expected_id=account_id)['ok']
    assert http('POST', '/admin/manager_delete', {'telegram_id': uid}, headers=primary['headers'])[0] == 200
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM staff_roster WHERE manager_uid=?', (uid,)).fetchone()[0] == 0
    # …and the roster can be edited afterwards (it answered 400 while the pointer dangled).
    assert staff_roster.preview(roster_items())['ok']


# --- P1: /api/bind closed in strict mode; P1: device slots by kind -----------------
def test_api_bind_is_gone_in_strict_mode(world):
    acc = agent_account('fix-agent-bind', 'Own Employee')
    first = phone_login('fix-agent-bind', 'phone-bind')
    assert first['action'] == 'ok_pending', first
    manager_approves(acc['id'])
    token = phone_login('fix-agent-bind', 'phone-bind')['token']
    assert gate('agent_devices', token) == 'ok'

    status, body = post('/api/bind', {'employee': 'Foreign Employee', 'kind': 'agent'}, {'X-App-Token': token})
    assert status == 410 and body == {'error': 'legacy_cutover'}, (status, body)
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM agent_bind WHERE telegram_id=?',
                            (acc['telegram_id'],)).fetchone()[0] == 0
    assert accounts.set_status('fix-agent-bind', 'disabled', 'test')['ok']      # the account stays manageable


def test_second_device_kind_keeps_the_first_on_the_same_channel(world):
    for channel, employee in (('public', 'Zero Portfolio'), ('internal', 'Own Employee')):
        username = 'fix-agent-slots-' + channel
        acc = agent_account(username, employee)
        phone = phone_login(username, 'phone-slots', channel)
        assert phone['action'] == 'ok_pending', phone
        manager_approves(acc['id'])
        assert gate('agent_devices', phone['token']) == 'ok'

        desk = pc_login(username, identity(), channel)
        assert desk['action'] == 'ok_pending', desk
        manager_approves(acc['id'])
        assert gate('agent_devices', phone['token']) == 'ok', f'[{channel}] the phone was revoked by the PC approval'
        assert gate('agent_devices', desk['token']) == 'ok'

        back = phone_login(username, 'phone-slots', channel)
        assert back['action'] == 'ok', back
        assert gate('agent_devices', desk['token']) == 'ok', f'[{channel}] the PC was revoked by the phone re-login'
        assert gate('agent_devices', back['token']) == 'ok'


def test_second_device_of_the_same_kind_still_replaces_the_previous(world, monkeypatch):
    """The slot rule itself is unchanged: one phone per channel."""
    monkeypatch.setattr(rollback_access, 'REPLACEMENT_UNTIL', datetime.now(timezone.utc) + timedelta(days=30))
    username = 'fix-agent-replace'
    acc = agent_account(username, 'Own Employee')
    first = phone_login(username, 'phone-one', 'internal')
    manager_approves(acc['id'])
    second = phone_login(username, 'phone-two', 'internal')
    assert second['action'] in ('ok', 'ok_pending'), second
    manager_approves(acc['id'])
    assert gate('agent_devices', first['token']) != 'ok'
    assert gate('agent_devices', second['token']) == 'ok'


# --- P2: failure counters keyed by the client address ------------------------------
def test_failure_counter_is_keyed_by_the_client_address(world):
    web._ADMIN_FAILS.clear()
    attacker, victim = '203.0.113.50', '198.51.100.77'
    pc = identity()
    challenge = {'public_key': pc[1], 'fingerprint': pc[2], 'label': 'test'}
    wrong = {'username': 'nobody', 'current': 'wrong-password-1', 'new': 'Another456!'}

    async def call(path, client_ip, body):
        async with TestClient(TestServer(web.build_app(None))) as client:
            r = await client.post(path, json=body, headers={**CLIENT, 'X-Rimborso-Login-Client': client_ip})
            return r.status

    async def run():
        out = [await call('/api/account/pc_challenge', victim, challenge)]
        out.append(await call('/api/account/password', victim, wrong))
        for i in range(web._ADMIN_FAIL_LIMIT):
            last = await call('/api/account/password', attacker, wrong)
        out.append(last)
        out.append(await call('/api/account/password', attacker, wrong))
        out.append(await call('/api/account/pc_challenge', victim, challenge))
        out.append(await call('/api/account/password', victim, wrong))
        out.append(await call('/api/account/root_challenge', victim, {'operation_id': 'test-operation-1234'}))
        return out

    before, victim_fail, attacker_twentieth, attacker_last, pc_after, password_after, root_after = asyncio.run(run())
    assert before != 429 and victim_fail == 403
    assert attacker_twentieth == 403 and attacker_last == 429
    assert pc_after != 429 and root_after != 429, 'the victim shares the bucket with the attacker'
    assert password_after == 403
    assert set(web._ADMIN_FAILS) == {attacker, victim}


# --- P2: own visits are not «внесено руководителем»; activity shows the employee ----
def test_account_based_employee_is_not_flagged_bymgr_and_is_seen(world):
    employee = 'Own Employee'
    with db.connect() as c:
        c.execute("INSERT INTO clients(contract_id,client,responsible) VALUES('SYN-FIX','Synthetic Client',?)",
                  (employee,))
    acc = agent_account('fix-agent-own', employee)
    first = phone_login('fix-agent-own', 'phone-own')
    assert first['action'] == 'ok_pending', first
    manager_approves(acc['id'])
    token = phone_login('fix-agent-own', 'phone-own')['token']

    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            headers = {**CLIENT, 'X-App-Token': token}
            body = {'rep': 'SYN-FIX', 'values': {'call_status': 'Оплачен'}, 'finish': True, 'kind': 'visit',
                    'op_id': 'synthetic-fix-visit-1', 'form_version': web.FORM_PROTOCOL_VERSION,
                    'input_keys': ['call_status']}
            saved = await client.post('/api/save', json=body, headers=headers)
            opened = await client.get('/api/person?rep=SYN-FIX', headers=headers)
            return saved.status, opened.status

    assert asyncio.run(run()) == (200, 200)
    with db.connect() as c:
        visit = dict(c.execute('SELECT employee,agent_id FROM visits').fetchone())
        assert c.execute('SELECT count(*) FROM agent_bind').fetchone()[0] == 0
    assert visit['agent_id'] == acc['telegram_id']
    assert db.agent_tids(employee) == [acc['telegram_id']]

    manager = db.get_manager(MANAGER)
    team = list(manager['employees'])
    rng = {'from': (date.today() - timedelta(days=3)).isoformat(), 'to': date.today().isoformat()}
    flags = control.flags_of(manager, team, rng, employee)
    assert flags['visits'] and all('bymgr' not in v['flags'] for v in flags['visits']), flags['visits']
    activity = control.activity(manager, team, rng)
    rows_key = next(k for k in ('employees', 'people', 'rows') if k in activity)
    mine = [r for r in activity[rows_key] if r['employee'] == employee]
    assert mine and mine[0]['last_seen'], mine
    assert any(e['employee'] == employee and e['kind'] == 'view' for e in activity['events'])


# --- P2/P3: password change and the lockout oracle ----------------------------------
def test_password_change_keeps_this_session_and_closes_others(world):
    agent_account('fix-agent-pass', 'Own Employee')
    mine = phone_login('fix-agent-pass', 'phone-mine', 'public')
    assert mine['action'] == 'ok_pending', mine
    with db.connect() as c:
        account_id = c.execute("SELECT id FROM accounts WHERE username='fix-agent-pass'").fetchone()[0]
    manager_approves(account_id)
    mine = phone_login('fix-agent-pass', 'phone-mine', 'public')
    assert mine['action'] == 'ok', mine
    other = accounts.login('fix-agent-pass', 'Changed123!', device={'kind': 'phone', 'fp': 'phone-other', 'label': 'other'},
                           entrance='internal', audience='mobile')
    assert other['action'] == 'ok_pending', other
    with db.connect() as c:
        account_id = c.execute("SELECT id FROM accounts WHERE username='fix-agent-pass'").fetchone()[0]
    manager_approves(account_id)
    assert gate('agent_devices', other['token']) == 'ok'

    status, body = post('/api/account/password',
                        {'username': 'fix-agent-pass', 'current': 'Changed123!', 'new': 'Another456!'},
                        {'X-App-Token': mine['token']})
    assert (status, body) == (200, {'ok': True}), (status, body)
    assert gate('agent_devices', mine['token']) == 'ok', 'the session that changed the password must stay'
    assert gate('agent_devices', other['token']) != 'ok', 'the other device stays signed in after the password change'
    assert phone_login('fix-agent-pass', 'phone-mine', 'public')['action'] == 'bad'
    again = accounts.login('fix-agent-pass', 'Another456!', device={'kind': 'phone', 'fp': 'phone-mine',
                                                                    'label': 'again'},
                           entrance='internal', audience='mobile')
    _enters(again)                                                      # approvals survive


def test_password_change_without_token_tells_nothing(world):
    """Unknown login, disabled login and wrong password answer alike."""
    agent_account('fix-agent-disabled', 'Zero Portfolio')
    assert accounts.set_status('fix-agent-disabled', 'disabled', 'test')['ok']
    agent_account('fix-agent-active', 'Own Employee')
    wrong = {'current': 'wrong-current-1', 'new': 'Another456!'}

    async def run():
        out = {}
        async with TestClient(TestServer(web.build_app(None))) as client:
            for label, username in (('unknown', 'nobody-fix'), ('disabled', 'fix-agent-disabled'),
                                    ('active', 'fix-agent-active')):
                r = await client.post('/api/account/password', json={**wrong, 'username': username}, headers=CLIENT)
                out[label] = (r.status, (await r.json())['error'])
        return out

    out = asyncio.run(run())
    assert set(out.values()) == {(403, 'Текущий пароль неверен.')}, out


def test_lockout_answer_and_window(world):
    """A locked login is not told apart from an unknown one; the streak has a window."""
    agent_account('fix-agent-lock', 'Own Employee')
    device = {'kind': 'phone', 'fp': 'phone-lock'}
    unknown = accounts.login('nobody-lock', 'wrong-password-1', device=device, entrance='public', audience='mobile')
    for _ in range(accounts.LOCK_AFTER_FAILS + 2):
        wrong = accounts.login('fix-agent-lock', 'wrong-password-1', device=device, entrance='public',
                               audience='mobile')
    assert wrong['action'] == 'bad' and wrong == unknown, (wrong, unknown)
    right = accounts.login('fix-agent-lock', 'Changed123!', device=device, entrance='public', audience='mobile')
    assert right['action'] == 'locked', right
    assert accounts.change_password('fix-agent-lock', 'Changed123!', 'Another456!')['error'] == \
        'Аккаунт отключён или временно заблокирован.'

    # fifteen quiet minutes later the streak starts over
    with db.connect() as c:
        c.execute("UPDATE accounts SET failed_at=?,locked_until=NULL WHERE username='fix-agent-lock'",
                  ((datetime.now() - timedelta(minutes=accounts.LOCK_MINUTES + 1)).isoformat(timespec='seconds'),))
        c.commit()
    one = accounts.login('fix-agent-lock', 'wrong-password-1', device=device, entrance='public', audience='mobile')
    assert one['action'] == 'bad'
    right = accounts.login('fix-agent-lock', 'Changed123!', device=device, entrance='public', audience='mobile')
    _enters(right)


def test_change_password_refusals(world):
    agent_account('fix-agent-rules', 'Own Employee')
    assert 'совпадает' in accounts.change_password('fix-agent-rules', 'Changed123!', 'Changed123!')['error']
    assert 'от 8 символов' in accounts.change_password('fix-agent-rules', 'Changed123!', 'short1')['error']

def test_first_password_change_keeps_the_pending_session(world):
    """The first (issued) password is changed with the token of the still
    unapproved device: that session must survive, or the person is locked out
    right after the change."""
    employee = 'Own Employee'
    made = accounts.create_account(employee, 'fix-agent-first', 'Initial123!', office='Synthetic office')
    assert made['ok'], made
    device = {'kind': 'phone', 'fp': 'phone-first', 'label': 'first'}
    first = accounts.login('fix-agent-first', 'Initial123!', device=device, entrance='public', audience='mobile')
    assert first['action'] == 'ok_pending' and first.get('token'), first
    with db.connect() as c:
        account_id = c.execute("SELECT id FROM accounts WHERE username='fix-agent-first'").fetchone()[0]
    assert accounts.device_gate_by_token('agent_devices', _token_id('agent_devices', first['token']))[0] != 'ok'

    status, body = post('/api/account/password', {'username': 'fix-agent-first', 'current': 'Initial123!',
                                                  'new': 'Another456!'},
                        {'X-App-Token': first['token'], 'X-Rimborso-Login-Client': '203.0.113.9'})
    assert (status, body) == (200, {'ok': True}), (status, body)
    assert db.agent_device_check(first['token'], '127.0.0.1')[0] == 'ok',         'the session that has just set its first password was revoked'

    manager_approves(account_id)
    status, data = http('GET', '/api/bootstrap', headers={'X-App-Token': first['token']})
    assert status == 200 and data['ok'] is True and data.get('employee') == employee, (status, data)
    with db.connect() as c:
        pending = c.execute("SELECT must_change_password FROM accounts WHERE id=?", (account_id,)).fetchone()[0]
    assert pending == 0
