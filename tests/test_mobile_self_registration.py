"""Allowlisted phone signup, real SQLite and HTTP, synthetic identities only."""
import pytest
import account_registration
import accounts
import db
import web
from test_pc_first_accounts import world, http, PASSWORD, MANAGER, pc_login, identity

EMAIL = 'mobile-own@rim-borso.ru'
PHONE = {'kind': 'phone', 'fp': 'synthetic-phone-001', 'label': 'Synthetic iPhone'}


def signup(name='Own Employee', username='mobile-own', **extra):
    account_registration.change(MANAGER, {'action': 'allow', 'email': EMAIL})
    return http('POST', '/api/account/register', {
        'email': EMAIL, 'username': username, 'password': PASSWORD,
        'device': PHONE, **extra})


def approve(username='mobile-own', name='Own Employee', uid=MANAGER):
    with db.connect() as conn:
        request = conn.execute('SELECT id FROM account_registration_requests WHERE username=?', (username,)).fetchone()
    return account_registration.change(uid, {'action': 'approve', 'request_id': request['id'], 'employee': name})


def login(username='mobile-own', device=PHONE):
    return accounts.login(username, PASSWORD, device=device, entrance='public', audience='mobile')


def slot(username='mobile-own'):
    with db.connect() as c:
        return dict(c.execute('SELECT d.* FROM account_devices d JOIN accounts a ON a.id=d.account_id WHERE a.username=? ORDER BY d.id DESC LIMIT 1', (username,)).fetchone())


def test_phone_signup_pending_then_own_manager_unlocks_without_pc(world):
    status, result = signup(role='full', office='Forged office', telegram_id=MANAGER)
    assert status == 202 and result['pending'] and result['request_id'] and not result.get('token')
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM accounts').fetchone()[0] == 0
    with pytest.raises(PermissionError):
        approve(uid=MANAGER + 1)
    assert approve()['active']
    entered = login()
    assert entered['action'] == 'ok' and entered['role'] == 'agent'
    status, data = http('GET', '/api/bootstrap', headers={'X-App-Token': entered['token']})
    assert status == 200 and not data.get('pending') and data['employee'] == 'Own Employee'
    row = accounts.entered_list()[0]
    assert row['ready'] and not row['desktop_ready'] and row['desktop'] is None
    with db.connect() as c:
        assert c.execute("SELECT count(*) FROM account_devices WHERE kind='desktop'").fetchone()[0] == 0
        assert c.execute('SELECT office FROM accounts').fetchone()[0] == 'Synthetic office'
    assert not accounts.approve_device(slot()['id'], 'forged-admin')['ok']


@pytest.mark.parametrize('extra', [
    {'device': {'kind': 'desktop', 'fp': 'synthetic-desktop'}},
    {'device': {'kind': 'phone', 'fp': ''}}, {'device': 'forged'},
    {'device': None}, {'pc_proof': {'challenge_id': 'forged', 'signature': 'forged'}},
])
def test_mobile_cannot_create_unsigned_pc_or_ignore_bad_signature(world, extra):
    assert signup(**extra)[0] == 400
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM accounts').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM account_registration_requests').fetchone()[0] == 0


def test_phone_signup_duplicate_and_privileged_identity_remain_rejected(world):
    first = signup()[1]
    assert signup()[1]['request_id'] == first['request_id']
    other = dict(PHONE, fp='synthetic-phone-002')
    assert signup(device=other)[0] == 409
    assert approve()['active']
    second = signup(username='another-login')[1]
    assert second['request_id'] != first['request_id']
    with pytest.raises(ValueError, match='незарегистрированного сотрудника'):
        approve(username='another-login')
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM accounts').fetchone()[0] == 1


def test_phone_replacement_revokes_old_token_and_pc_stays_pending(world):
    signup()
    assert approve()['active']
    first_login = login()
    first = slot()
    assert accounts.device_gate_by_token('agent_devices', first['agent_dev_id'])[0] == 'ok'
    second = login(device={'kind': 'phone', 'fp': 'synthetic-phone-002', 'label': 'Replacement'})
    latest = slot()
    assert latest['status'] == 'pending' and second['action'] == 'ok_pending'
    assert accounts.device_gate_by_token('agent_devices', first['agent_dev_id'])[0] == 'ok'
    assert accounts.manager_approve(MANAGER, device_id=latest['id'])['active']
    assert accounts.device_gate_by_token('agent_devices', first['agent_dev_id'])[0] == 'blocked'
    assert not http('GET', '/api/bootstrap', headers={'X-App-Token': second['token']})[1].get('pending')
    pc = pc_login('mobile-own', identity())
    assert pc['action'] == 'ok_pending'
    d = slot()
    assert d['kind'] == 'desktop' and not accounts.manager_approve(MANAGER, device_id=d['id'])['ok']
    assert accounts.manager_approve(MANAGER, device_id=d['id'], observed_pc=True)['active']


def test_soft_phone_records_call_and_hard_has_separate_portfolio(world):
    with db.connect() as c:
        c.execute("INSERT INTO clients(contract_id,client,responsible,responsible_soft) VALUES('SYN-MOBILE','Synthetic Client','Own Employee','Own Employee')")
    signup()
    assert approve()['active']
    result = login()
    headers = {'X-App-Token': result['token'], 'X-Work-Product': 'soft'}
    status, soft = http('GET', '/api/bootstrap?mode=soft', headers=headers)
    assert status == 200 and len(soft['persons']) == 1 and soft['roles']['soft']
    status, saved = http('POST', '/api/save', {
        'rep': 'SYN-MOBILE', 'kind': 'call', 'finish': True, 'op_id': 'synthetic-mobile-call',
        'form_version': web.FORM_PROTOCOL_VERSION, 'input_keys': ['soft_call_status', 'soft_comment'],
        'values': {'soft_call_status': 'Нет контакта', 'soft_comment': 'Synthetic phone note'}, 'append_comment': True}, headers)
    assert status == 200 and saved['ok'], saved
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM calls').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM visits').fetchone()[0] == 0
    status, hard = http('GET', '/api/bootstrap?mode=field', headers={'X-App-Token': result['token'], 'X-Work-Product': 'hard'})
    assert status == 200 and len(hard['persons']) == 1 and hard['roles']['field']
