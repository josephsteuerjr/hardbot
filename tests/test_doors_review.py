"""Regression tests of the route audit of 07.12.2026 — the doors that work without a login
(_local/security-release-20261207/DOORS.md). Synthetic people, real SQLite transactions and
real HTTP handlers; no production accounts."""
import asyncio

from aiohttp.test_utils import TestClient, TestServer

import db
import web
from test_client_review_fixes import (  # noqa: F401  (fixtures and helpers)
    CLIENT, _enters, _manager_account, _manager_login, http, post, strict_policy_env, world)
from test_owner_root_bootstrap import OWNER  # noqa: F401


def _pult(offset, name, login_name, role):
    """A pult session of the given role: the manager row, the personal account and a live token."""
    _manager_account(OWNER + offset, name, login_name, role)
    live = _manager_login(login_name, 'Changed123!')
    _enters(live)
    return {'X-Pult-Token': live['token']}


def test_root_challenge_successes_are_counted_per_address(world):
    """Every successful request of this step writes to the database; an invalid identifier is its
    only failure. Counted by failures alone, a door without a login wrote without any limit."""
    web._ADMIN_FAILS.clear()
    flood, other = '203.0.113.50', '198.51.100.77'

    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            async def challenge(client_ip, number):
                # the identifier is the key of the row: another address must name its own request
                r = await client.post('/api/account/root_challenge',
                                      json={'operation_id': 'synthetic-%s-%04d' % (client_ip.rsplit('.', 1)[1], number)},
                                      headers={**CLIENT, 'X-Rimborso-Login-Client': client_ip})
                return r.status
            out = [await challenge(flood, i) for i in range(web._ADMIN_FAIL_LIMIT)]
            out.append(await challenge(flood, web._ADMIN_FAIL_LIMIT))
            out.append(await challenge(other, 0))
            return out
    out = asyncio.run(run())
    assert out[:-2] == [200] * web._ADMIN_FAIL_LIMIT, out
    assert out[-2] == 429, 'the address is still writing after the limit'
    assert out[-1] == 200, 'another address shares the counter'
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM owner_bootstrap_challenges').fetchone()[0] == web._ADMIN_FAIL_LIMIT + 1


def test_root_challenge_successes_do_not_count_as_wrong_passwords(world):
    """The entries have their own tag: the password door of the same address answers as before."""
    web._ADMIN_FAILS.clear()
    client_ip = '198.51.100.77'
    headers = {**CLIENT, 'X-Rimborso-Login-Client': client_ip}
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            out = []
            for i in range(5):
                r = await client.post('/api/account/root_challenge', json={'operation_id': 'synthetic-step-%04d' % i}, headers=headers)
                out.append(r.status)
            r = await client.post('/api/account/password', json={'username': 'nobody', 'current': 'wrong-password-1',
                                                                 'new': 'Another456!'}, headers=headers)
            out.append(r.status)
            return out
    out = asyncio.run(run())
    assert out == [200] * 5 + [403], out
    assert [tag for _at, tag in web._ADMIN_FAILS[client_ip]] == ['root_challenge'] * 5 + ['account']


def test_operator_approval_page_is_gone(world):
    """In the strict mode the operator approval page is dead: the operator code is not exchanged for
    a token, and the panel handles admit personal accounts only. Answered like the other doors of the
    former entrance. (Was checked in test_account_cutover.py by its content; that file needs the
    server's policy in the environment, this file declares it itself.)"""
    status, body = http('GET', '/ops/approve')
    assert status == 410 and body['error'] == 'legacy_cutover', (status, body)


def test_read_only_security_pult_cannot_write_employee_facts(world):
    """A «security» account passes identification and may inspect; it may not change the facts of an
    employee — notes and track points are such facts, like card fields and markers."""
    headers = _pult(50, 'Synthetic Security', 'synthetic-security-doors', 'security')
    assert http('GET', '/api/notes', headers=headers)[0] == 200
    for path, body in (('/api/note', {'text': 'synthetic note'}),
                       ('/api/note_delete', {'id': 1}),
                       ('/api/track', {'session_id': 'synthetic-session',
                                       'points': [{'ts': 1796400000, 'lat': 41.0, 'lon': 69.0}]})):
        status, data = http('POST', path, body, headers=headers)
        assert status == 403 and data['error'] == 'read_only', (path, status, data)
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM notes').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM track_points').fetchone()[0] == 0


def test_manager_pult_keeps_writing_notes_and_tracks(world):
    """The guard is for «security» only: a manager's pult writes as before."""
    headers = _pult(51, 'Synthetic Manager', 'synthetic-manager-doors', 'manager')
    status, data = http('POST', '/api/note', {'text': 'synthetic note'}, headers=headers)
    assert status == 200 and data['ok'], (status, data)
    status, data = http('POST', '/api/track', {'session_id': 'synthetic-session',
                                               'points': [{'ts': 1796400000, 'lat': 41.0, 'lon': 69.0}]}, headers=headers)
    assert status == 200 and data['ok'], (status, data)
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM notes').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM track_points').fetchone()[0] == 1
