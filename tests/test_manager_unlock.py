"""A scoped manager can clear an account lock without changing the password."""
from datetime import datetime, timedelta

import accounts
import db
from test_manager_sees_unreviewed_device import (  # noqa: F401
    EMP_USER, MGR, call, register, staff_login, world)


def lock_account():
    assert register()[0] == 201
    for n in range(accounts.LOCK_AFTER_FAILS):
        result = accounts.login(EMP_USER, f'WrongPassword{n}', entrance='public', audience='employee',
                                device={'kind': 'desktop', 'fp': 'locked-pc', 'label': 'Locked PC'})
        assert result['action'] == 'bad'
    assert staff_login()['action'] == 'locked'


def entry(world):
    body = call('GET', '/api/manager/entered', world)[1]
    return next(row for row in body['entered'] if row['username'] == EMP_USER)


def unlock(world, **extra):
    body = {'username': EMP_USER, 'operation_id': 'unlock-operation-001', **extra}
    if 'account_id' not in body:
        body['account_id'] = entry(world)['account_id']
    return call('POST', '/api/manager/account_unlock', world, body)


def test_manager_unlocks_immediately_and_replays_the_same_operation(world):
    lock_account()
    row = entry(world)
    assert row['state'] == 'locked' and row['can_unlock'] is True
    status, result = unlock(world)
    assert status == 200 and result['ok'] and result['unlocked']
    assert staff_login()['action'] == 'ok_pending'
    status, replay = unlock(world)
    assert status == 200 and replay['replayed']
    with db.connect() as conn:
        account = conn.execute('SELECT failed_attempts,locked_until FROM accounts WHERE username=?', (EMP_USER,)).fetchone()
        assert tuple(account) == (0, None)
        event = conn.execute("SELECT actor,action,decision FROM account_approval_events "
                             "WHERE action='lock_reset' ORDER BY id DESC LIMIT 1").fetchone()
        assert event['actor'].startswith(f'manager:{MGR}:') and event['decision'] == 'approved'


def test_operation_number_cannot_be_reused_for_another_account(world):
    lock_account()
    assert unlock(world)[0] == 200
    with db.connect() as conn:
        conn.execute("INSERT INTO clients(contract_id,client,responsible) VALUES('OTHER-1','Other Client','Other Employee')")
        conn.commit()
    db.set_manager(MGR, 'Synthetic Leader', [], ['Own Employee', 'Other Employee'])
    created = accounts.create_account('Other Employee', 'other-user', 'OtherPassword123')
    assert created['ok']
    with db.connect() as conn:
        other_id = conn.execute("SELECT id FROM accounts WHERE username='other-user'").fetchone()[0]
    status, result = unlock(world, username='other-user', account_id=other_id)
    assert status == 400 and 'номер операции' in result.get('error', '')


def test_read_only_role_and_expired_lock_get_no_unlock_action(world):
    lock_account()
    account_id = entry(world)['account_id']
    with db.connect() as conn:
        conn.execute("UPDATE managers SET role='security' WHERE telegram_id=?", (MGR,))
        conn.execute("UPDATE accounts SET role='security' WHERE username='synthetic-leader'")
        conn.commit()
    assert call('GET', '/api/manager/entered', world)[0] == 200
    status, denied = unlock(world, account_id=account_id)
    assert status == 403 and denied['error'] == 'read_only'
    with db.connect() as conn:
        conn.execute("UPDATE managers SET role='manager' WHERE telegram_id=?", (MGR,))
        conn.execute("UPDATE accounts SET role='manager' WHERE username='synthetic-leader'")
        conn.commit()
    with db.connect() as conn:
        conn.execute('UPDATE accounts SET locked_until=? WHERE username=?',
                     ((datetime.now() - timedelta(seconds=1)).isoformat(timespec='seconds'), EMP_USER))
        conn.commit()
    assert entry(world)['can_unlock'] is False
    assert unlock(world)[0] == 400


def test_manager_password_reset_also_clears_the_lock(world):
    lock_account()
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET status='active' WHERE username=?", (EMP_USER,))
        conn.commit()
    result = accounts.manager_reset_password(MGR, EMP_USER, 'Replacement123', 'reset-locked-operation')
    assert result['ok']
    with db.connect() as conn:
        account = conn.execute('SELECT failed_attempts,locked_until FROM accounts WHERE username=?', (EMP_USER,)).fetchone()
        assert tuple(account) == (0, None)
