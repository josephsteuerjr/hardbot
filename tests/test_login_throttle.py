"""Trusted ingress addresses and independent address/device failure windows."""
import asyncio
import time
from ipaddress import ip_address
from unittest.mock import Mock

import pytest
from aiohttp import web as aio_web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

import rollback_access
import web
import db
from test_manager_sees_unreviewed_device import PUBLIC, call, world  # noqa: F401


def request(headers, remote='127.0.0.1'):
    transport = Mock()
    transport.get_extra_info.side_effect = lambda name, default=None: (remote, 0) if name == 'peername' else default
    return make_mocked_request('POST', '/api/account/login', headers=headers, transport=transport)


def test_authentic_client_ip_is_accepted_only_from_the_trusted_gateway(monkeypatch):
    monkeypatch.setattr(rollback_access, 'TRUSTED_PROXIES', {ip_address('127.0.0.1')})
    trusted = {rollback_access.CLIENT_IP_HEADER: '198.51.100.24'}
    assert rollback_access.authentic_client_ip(request(trusted)) == '198.51.100.24'
    assert rollback_access.authentic_client_ip(request(trusted, remote='192.0.2.10')) is None
    assert rollback_access.authentic_client_ip(request({})) is None
    assert rollback_access.authentic_client_ip(request({rollback_access.CLIENT_IP_HEADER: 'not-an-ip'})) is None
    duplicate = request([(rollback_access.CLIENT_IP_HEADER, '198.51.100.24'),
                         (rollback_access.CLIENT_IP_HEADER, '198.51.100.25')])
    assert rollback_access.authentic_client_ip(duplicate) is None


def test_admin_peer_prefers_the_new_header_and_keeps_the_old_fallback(monkeypatch):
    monkeypatch.setattr(rollback_access, 'TRUSTED_PROXIES', {ip_address('127.0.0.1')})
    both = {rollback_access.PROXY_HEADER: '203.0.113.9',
            rollback_access.CLIENT_IP_HEADER: '198.51.100.24'}
    assert web._admin_peer(request(both)) == '198.51.100.24'
    assert web._admin_peer(request({rollback_access.PROXY_HEADER: '203.0.113.9'})) == '203.0.113.9'
    forged = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.24'}, remote='192.0.2.10')
    monkeypatch.setattr(web.db, 'get_setting', lambda _key: '')
    assert web._admin_peer(forged) == '192.0.2.10'


def test_address_and_device_windows_are_independent(monkeypatch):
    monkeypatch.setattr(rollback_access, 'TRUSTED_PROXIES', {ip_address('127.0.0.1')})
    first = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.24'})
    first['login_device_fp'] = 'device-a'
    for _ in range(web._ADMIN_FAIL_LIMIT):
        _admin_auth_failed(first)
    same_device_elsewhere = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.25'})
    same_device_elsewhere['login_device_fp'] = 'device-a'
    other_device_same_address = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.24'})
    other_device_same_address['login_device_fp'] = 'device-b'
    unrelated = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.26'})
    unrelated['login_device_fp'] = 'device-b'
    with pytest.raises(aio_web.HTTPTooManyRequests):
        web._admin_too_many_fails(first)
    with pytest.raises(aio_web.HTTPTooManyRequests):
        web._admin_too_many_fails(same_device_elsewhere)
    with pytest.raises(aio_web.HTTPTooManyRequests):
        web._admin_too_many_fails(other_device_same_address)
    web._admin_too_many_fails(unrelated)
    assert 'Retry-After' in _last_limit_headers(first)


def _admin_auth_failed(request):
    web._admin_auth_failed(request, scope='account')


def _last_limit_headers(request):
    try:
        web._admin_too_many_fails(request)
    except aio_web.HTTPTooManyRequests as exc:
        return exc.headers
    raise AssertionError('limit was not reached')


def test_real_login_route_counts_the_device_from_the_json_body(world):  # noqa: F811
    body = {'username': 'unknown-throttle-user', 'password': 'Wrong123!',
            'audience': 'mobile', 'device': {'kind': 'phone', 'fp': 'throttle-phone', 'label': 'Synthetic'}}
    statuses = [call('POST', '/api/account/login', body=body)[0] for _ in range(web._ADMIN_FAIL_LIMIT)]
    assert statuses == [403] * web._ADMIN_FAIL_LIMIT
    assert call('POST', '/api/account/login', body=body)[0] == 429
    other = dict(body, device={'kind': 'phone', 'fp': 'other-phone', 'label': 'Synthetic'})
    assert call('POST', '/api/account/login',
                headers={rollback_access.PROXY_HEADER: '198.51.100.26'}, body=other)[0] == 403
    assert PUBLIC in web._ADMIN_FAILS and 'throttle-phone' in web._ADMIN_DEVICE_FAILS


def test_success_releases_only_its_own_reservation(monkeypatch):
    monkeypatch.setattr(rollback_access, 'TRUSTED_PROXIES', {ip_address('127.0.0.1')})
    req = request({rollback_access.CLIENT_IP_HEADER: '198.51.100.24'})
    req['login_device_fp'] = 'device-a'
    for _ in range(web._ADMIN_FAIL_LIMIT - 1):
        web._admin_auth_started(req, 'account')
    success = web._admin_auth_started(req, 'account')
    web._admin_auth_release(success)
    assert len(web._ADMIN_FAILS['198.51.100.24']) == web._ADMIN_FAIL_LIMIT - 1
    assert len(web._ADMIN_DEVICE_FAILS['device-a']) == web._ADMIN_FAIL_LIMIT - 1


def test_parallel_login_wave_is_bounded_before_password_work(world, monkeypatch):  # noqa: F811
    original = web.accounts.login
    calls = []
    def delayed(*args, **kwargs):
        calls.append(1)
        time.sleep(0.05)
        return original(*args, **kwargs)
    monkeypatch.setattr(web.accounts, 'login', delayed)
    body = {'username': 'parallel-unknown', 'password': 'Wrong123!', 'audience': 'mobile',
            'device': {'kind': 'phone', 'fp': 'parallel-phone', 'label': 'Synthetic'}}
    async def run():
        async with TestClient(TestServer(web.build_app(None))) as client:
            tasks = [client.post('/api/account/login', json=body,
                                 headers={'X-Client-Version': '3.4.14', rollback_access.PROXY_HEADER: PUBLIC})
                     for _ in range(web._ADMIN_FAIL_LIMIT + 5)]
            responses = await asyncio.gather(*tasks)
            return [response.status for response in responses]
    statuses = asyncio.run(run())
    assert len(calls) == web._ADMIN_FAIL_LIMIT
    assert statuses.count(403) == web._ADMIN_FAIL_LIMIT
    assert statuses.count(429) == 5


def test_password_change_does_not_clear_login_failures(world):  # noqa: F811
    password = 'Chosen123'
    assert web.accounts.create_account('Password Employee', 'password-user', password)['ok']
    with db.connect() as conn:
        conn.execute("UPDATE accounts SET status='active',activated_at=? WHERE username='password-user'",
                     (web.accounts._now(),))
        conn.commit()
    device = {'kind': 'phone', 'fp': 'password-phone', 'label': 'Synthetic'}
    entered = web.accounts.login('password-user', password, device=device, entrance='public', audience='mobile')
    assert entered['action'] == 'ok_pending'
    wrong = {'username': 'unknown-password-counter', 'password': 'Wrong123!', 'audience': 'mobile'}
    assert [call('POST', '/api/account/login', body=wrong)[0] for _ in range(19)] == [403] * 19
    assert len(web._ADMIN_FAILS[PUBLIC]) == 19
    status, changed = call('POST', '/api/account/password', {'X-App-Token': entered['token']},
                           {'username': 'password-user', 'current': password, 'new': 'NewChosen456'})
    assert status == 200 and changed['ok']
    assert len(web._ADMIN_FAILS[PUBLIC]) == 19
    assert call('POST', '/api/account/login', body=wrong)[0] == 403
    assert len(web._ADMIN_FAILS[PUBLIC]) == 20
