"""Allowlisted, phone-first applications; identity is chosen only by the manager."""
from datetime import datetime, timedelta, timezone

import pytest

import accounts
import db
import web
from test_manager_sees_unreviewed_device import (  # noqa: F401
    EMP, EMP_SECRET, MGR, PUBLIC, call, world)

EMAIL = 'new.employee@rim-borso.ru'
PHONE = {'kind': 'phone', 'fp': 'registration-phone-a', 'label': 'Synthetic Phone A'}


def allow(world, email=EMAIL):
    return call('POST', '/api/manager/registration', world, {'action': 'allow', 'email': email})


def gate(email=EMAIL, device=PHONE):
    return call('POST', '/api/account/register_gate', body={'email': email, 'audience': 'mobile', 'device': device})


def apply(email=EMAIL, username='new-employee', device=PHONE, password=EMP_SECRET):
    return call('POST', '/api/account/register', body={
        'email': email, 'username': username, 'password': password,
        'audience': 'mobile', 'device': device})


def listing(world):
    status, body = call('GET', '/api/manager/registration', world)
    assert status == 200, body
    return body


def approve(world, request_id, employee=EMP, **extra):
    return call('POST', '/api/manager/registration', world, {
        'action': 'approve', 'request_id': request_id, 'employee': employee, **extra})


def test_existing_account_still_logs_in_without_email(world):
    assert accounts.create_account('Existing Employee', 'existing-user', EMP_SECRET)['ok']
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET status='active',activated_at=? WHERE username='existing-user'",
                     (accounts._now(),))
        conn.commit()
    status, entered = call('POST', '/api/account/login', body={
        'username': 'existing-user', 'password': EMP_SECRET, 'audience': 'mobile',
        'device': {'kind': 'phone', 'fp': 'existing-phone', 'label': 'Existing Phone'}})
    assert status == 200 and entered['action'] == 'ok_pending' and entered['token']


def test_unlisted_address_is_silent_and_creates_nothing(world):
    status, answer = gate()
    assert status == 200 and answer == {'ok': True, 'allowed': False}
    status, answer = apply()
    assert status == 202 and answer['ok'] and not answer.get('request_id')
    assert call('GET', '/api/account/staff')[0] == 403
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM accounts WHERE role='agent'").fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM account_registration_requests').fetchone()[0] == 0


def test_full_phone_application_is_bound_and_activated_by_the_manager(world):
    assert allow(world)[0] == 200
    assert gate()[1]['allowed'] is True
    status, created = apply()
    assert status == 202 and created['pending'] and created['request_id']
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM accounts WHERE role='agent'").fetchone()[0] == 0
    body = listing(world)
    assert body['requests'][0]['username'] == 'new-employee'
    assert body['requests'][0]['email'] == EMAIL
    assert EMP in {row['employee'] for row in body['employees']}
    assert 'Synthetic Leader' not in {row['employee'] for row in body['employees']}
    status, approved = approve(world, created['request_id'])
    assert status == 200 and approved['ok'] and approved['active']
    with db.connect() as conn:
        account = conn.execute("SELECT * FROM accounts WHERE username='new-employee'").fetchone()
        device = conn.execute('SELECT * FROM account_devices WHERE account_id=?', (account['id'],)).fetchone()
        request = conn.execute('SELECT * FROM account_registration_requests WHERE id=?', (created['request_id'],)).fetchone()
        assert account['employee'] == EMP and account['role'] == 'agent' and account['status'] == 'active'
        assert not account['must_change_password'] and device['status'] == 'active' and device['kind'] == 'phone'
        assert request['status'] == 'approved' and request['approved_by'].startswith(f'manager:{MGR}:')
        assert request['registration_ip'] == PUBLIC and request['fingerprint'] == PHONE['fp']
        assert conn.execute('SELECT count(*) FROM agent_devices').fetchone()[0] == 0
    entered = accounts.login('new-employee', EMP_SECRET, device=PHONE, entrance='public', audience='mobile')
    assert entered['action'] == 'ok' and entered['role'] == 'agent'
    assert EMP not in {row['employee'] for row in listing(world)['employees']}


def test_same_device_replays_but_another_device_or_login_is_refused(world):
    assert allow(world)[0] == 200
    first = apply()[1]
    replay = apply()[1]
    assert replay['request_id'] == first['request_id'] and replay['replayed']
    other_device = {'kind': 'phone', 'fp': 'registration-phone-b', 'label': 'Synthetic Phone B'}
    assert apply(device=other_device)[0] == 409
    assert allow(world, 'second@rim-borso.ru')[0] == 200
    assert apply(email='second@rim-borso.ru', device=other_device)[0] == 409
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM account_registration_requests').fetchone()[0] == 1


def test_manager_can_reset_and_expired_application_no_longer_blocks(world):
    assert allow(world)[0] == 200
    created = apply()[1]
    assert call('POST', '/api/manager/registration', world,
                {'action': 'reset', 'request_id': created['request_id']})[0] == 200
    replacement = apply(device={'kind': 'phone', 'fp': 'registration-phone-c', 'label': 'Phone C'})[1]
    assert replacement['request_id'] != created['request_id']
    with db.connect() as conn:
        conn.execute('UPDATE account_registration_requests SET expires_at=? WHERE id=?',
                     ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), replacement['request_id']))
        conn.commit()
    assert not listing(world)['requests']
    assert apply(device=PHONE)[0] == 202


def test_only_company_addresses_and_employees_in_scope_can_be_used(world):
    assert allow(world, 'person@gmail.com')[0] == 400
    assert allow(world)[0] == 200
    created = apply()[1]
    with db.connect() as conn:
        conn.execute("INSERT INTO clients(contract_id,client,responsible) VALUES('FOREIGN-1','Foreign Client','Foreign Employee')")
        conn.commit()
    assert 'Foreign Employee' in {row['employee'] for row in listing(world)['employees']}
    status, _ = approve(world, created['request_id'], employee='Foreign Employee')
    assert status == 403
    assert approve(world, created['request_id'])[0] == 200


def test_removing_an_address_closes_its_pending_application(world):
    assert allow(world)[0] == 200
    created = apply()[1]
    assert call('POST', '/api/manager/registration', world,
                {'action': 'remove', 'email': EMAIL})[0] == 200
    assert gate()[1]['allowed'] is False
    assert approve(world, created['request_id'])[0] == 400
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM account_registration_requests WHERE id=?",
                            (created['request_id'],)).fetchone()[0] == 'reset'


def test_forged_pc_signature_is_rejected_after_the_allowlist_gate(world):
    from test_pc_first_accounts import identity
    assert allow(world)[0] == 200
    pc = identity()
    device = {'kind': 'desktop', 'fp': pc[2], 'label': 'Synthetic PC'}
    status, result = call('POST', '/api/account/register', body={
        'email': EMAIL, 'username': 'forged-pc', 'password': EMP_SECRET, 'device': device,
        'pc_proof': {'challenge_id': 'unknown', 'signature': 'forged'}})
    assert status == 400 and 'компьютера' in result['error']
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM account_registration_requests').fetchone()[0] == 0


def test_pc_application_keeps_signed_proof_and_personal_observation(world):
    from test_pc_first_accounts import identity, proof
    assert allow(world)[0] == 200
    pc = identity()
    device = {'kind': 'desktop', 'fp': pc[2], 'label': 'Synthetic PC'}
    signed = proof(pc, EMAIL, 'pc-employee', EMP_SECRET)
    status, created = call('POST', '/api/account/register', body={
        'email': EMAIL, 'username': 'pc-employee', 'password': EMP_SECRET,
        'device': device, 'pc_proof': signed})
    assert status == 202 and created['request_id']
    assert approve(world, created['request_id'])[0] == 400
    status, approved = approve(world, created['request_id'], observed_pc=True)
    assert status == 200 and approved['role'] == 'agent'
    entered = accounts.login('pc-employee', EMP_SECRET, device=device, entrance='public',
                             audience='employee', pc_proof=proof(pc, '', 'pc-employee', EMP_SECRET))
    assert entered['action'] == 'ok'


def test_email_gate_has_the_same_address_and_device_limit(world):
    assert accounts.create_account('Existing Employee', 'existing-user', EMP_SECRET)['ok']
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET status='active',activated_at=? WHERE username='existing-user'", (accounts._now(),))
        conn.commit()
    for _ in range(20):
        assert gate()[0] == 200
    assert gate()[0] == 429
    assert gate(device={'kind': 'phone', 'fp': 'registration-phone-other', 'label': 'Other'})[0] == 429
    status, entered = call('POST', '/api/account/login', body={
        'username': 'existing-user', 'password': EMP_SECRET, 'audience': 'mobile', 'device': PHONE})
    assert status == 200 and entered['token']
    assert not web._ADMIN_FAILS and not web._ADMIN_DEVICE_FAILS


def test_replays_are_limited_and_do_not_hash_a_new_password(world, monkeypatch):
    import web
    assert accounts.create_account('Existing Employee', 'existing-user', EMP_SECRET)['ok']
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET status='active',activated_at=? WHERE username='existing-user'", (accounts._now(),))
        conn.commit()
    original_hash, original_verify = accounts.hash_password, accounts.verify_password
    counts = {'hash': 0, 'verify': 0}
    def hashed(value):
        counts['hash'] += 1
        return original_hash(value)
    def verified(value, stored):
        counts['verify'] += 1
        return original_verify(value, stored)
    monkeypatch.setattr(accounts, 'hash_password', hashed)
    monkeypatch.setattr(accounts, 'verify_password', verified)
    assert allow(world)[0] == 200
    statuses = [apply()[0] for _ in range(20)]
    assert statuses == [202] * 20
    assert apply()[0] == 429
    assert counts == {'hash': 1, 'verify': 19}
    status, entered = call('POST', '/api/account/login', body={
        'username': 'existing-user', 'password': EMP_SECRET, 'audience': 'mobile', 'device': PHONE})
    assert status == 200 and entered['token']
    assert not web._ADMIN_FAILS and not web._ADMIN_DEVICE_FAILS


def test_explicit_product_alias_cannot_create_a_second_account_for_one_person(world):
    import staff_roster
    rows = [{'employee': EMP, 'products': ['soft'], 'manager_uid': MGR,
             'product_names': {'soft': 'Own Employee SOFT'}}]
    preview = staff_roster.preview(rows)
    assert staff_roster.apply(rows, preview['sha256'], by='synthetic')['ok']
    assert accounts.create_account('Own Employee SOFT', 'alias-user', EMP_SECRET)['ok']
    assert EMP not in {row['employee'] for row in listing(world)['employees']}
    assert not accounts.create_account(EMP, 'second-login', EMP_SECRET)['ok']
    assert allow(world)[0] == 200
    created = apply(username='second-login')[1]
    status, _ = approve(world, created['request_id'])
    assert status == 400
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM accounts WHERE username=?', ('second-login',)).fetchone()[0] == 0


def test_non_owner_analyst_cannot_manage_registration(world):
    from test_pc_first_accounts import identity, proof
    initial = 'Synthetic123!'
    assert accounts.create_account('Synthetic Analyst', 'ordinary-analyst', initial, role='analyst')['ok']
    assert accounts.approve_account('ordinary-analyst', 'principal:test')['ok']
    assert accounts.change_password('ordinary-analyst', initial, EMP_SECRET)['ok']
    with db.connect() as conn:
        account_id = conn.execute("SELECT id FROM accounts WHERE username='ordinary-analyst'").fetchone()[0]
        conn.execute("INSERT INTO account_admin_grants VALUES(?,?,?,?,?,?)",
                     (account_id, 'ordinary-analyst', 'test-fixture', 'synthetic-operation', 'now', 0))
        conn.commit()
    pc = identity()
    entered = accounts.login('ordinary-analyst', EMP_SECRET,
        device={'kind': 'desktop', 'fp': pc[2], 'label': 'Synthetic Analyst PC'}, entrance='public',
        audience='analyst', pc_proof=proof(pc, '', 'ordinary-analyst', EMP_SECRET))
    assert entered['action'] == 'ok'
    headers = {'X-Pult-Token': entered['token']}
    assert call('GET', '/admin/accounts.json', headers)[0] == 200
    status, answer = call('GET', '/admin/registration.json', headers)
    assert status == 403 and answer['error'] == 'registration_owner_required'


def test_primary_owner_can_manage_registration_from_analyst(world):
    assert call('GET', '/admin/registration.json', world)[0] == 403
    with db.connect() as conn:
        account_id = conn.execute("SELECT id FROM accounts WHERE username='synthetic-leader'").fetchone()[0]
        conn.execute("INSERT INTO account_admin_grants VALUES(?,?,?,?,?,?)",
                     (account_id, 'root-owner', 'ssh-root', 'synthetic-owner-operation', 'now', 1))
        conn.commit()
    status, listing = call('GET', '/admin/registration.json', world)
    assert status == 200 and listing['ok'] and not listing['emails']
    assert call('POST', '/admin/registration.json', world,
                {'action': 'allow', 'email': EMAIL})[0] == 200
    created = apply()[1]
    status, listing = call('GET', '/admin/registration.json', world)
    assert status == 200 and listing['emails'][0]['email'] == EMAIL
    assert listing['requests'][0]['id'] == created['request_id']
    status, approved = call('POST', '/admin/registration.json', world, {
        'action': 'approve', 'request_id': created['request_id'], 'employee': EMP})
    assert status == 200 and approved['active'] and approved['role'] == 'agent'
    with db.connect() as conn:
        account = conn.execute("SELECT role,status,employee FROM accounts WHERE username='new-employee'").fetchone()
        request = conn.execute("SELECT approved_by FROM account_registration_requests WHERE id=?",
                               (created['request_id'],)).fetchone()
        assert tuple(account) == ('agent', 'active', EMP)
        assert request['approved_by'].startswith(f'manager:{web.ADMIN_ID}:')
