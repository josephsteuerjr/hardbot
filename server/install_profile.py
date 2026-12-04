"""Explicit Windows product selection for a confirmed employee account."""

import asyncio

from aiohttp import web


SCHEMA = """
CREATE TABLE IF NOT EXISTS field_transition_profiles (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id),
    install_hard INTEGER NOT NULL CHECK(install_hard IN (0,1)),
    install_soft INTEGER NOT NULL CHECK(install_soft IN (0,1)),
    approved_ref TEXT NOT NULL CHECK(length(trim(approved_ref)) > 0),
    CHECK(install_hard=1 OR install_soft=1)
)
"""
PRODUCTS = ('hard', 'soft')


def stage_profiles(connection, approved, *, replace=False):
    """Apply an already approved list on the selected SQLite database."""
    plan = {}
    for row in approved:
        account_id = row['account_id']
        products = row['products']
        reference = row['approved_ref']
        if (type(account_id) is not int or account_id <= 0 or account_id in plan
                or not isinstance(products, list) or not products
                or not all(isinstance(product, str) and product in PRODUCTS for product in products)
                or len(set(products)) != len(products) or not isinstance(reference, str)
                or not reference.strip() or len(reference) > 160):
            raise ValueError('Invalid or duplicate approved installation profile')
        account = connection.execute('SELECT role,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if account is None or tuple(account) != ('agent', 'active'):
            raise ValueError('An approved installation profile requires an active employee account')
        plan[account_id] = (int('hard' in products), int('soft' in products), reference.strip())
    connection.execute(SCHEMA)
    if replace:
        connection.execute('DELETE FROM field_transition_profiles')
    connection.executemany(
        'INSERT INTO field_transition_profiles(account_id,install_hard,install_soft,approved_ref) VALUES (?,?,?,?) '
        'ON CONFLICT(account_id) DO UPDATE SET install_hard=excluded.install_hard, '
        'install_soft=excluded.install_soft, approved_ref=excluded.approved_ref',
        [(account_id, *values) for account_id, values in plan.items()],
    )
    return len(plan)


def profile_for_device(connection, account_id, token_id):
    account = connection.execute('''
        SELECT a.telegram_id FROM accounts a
        JOIN account_devices d ON d.account_id=a.id
        JOIN account_token_sessions s ON s.device_id=d.id
        WHERE a.id=? AND s.token_table='agent_devices' AND s.token_id=?
          AND a.role='agent' AND a.status='active' AND a.must_change_password=0
          AND d.kind='desktop' AND d.status='active'
    ''', (account_id, token_id)).fetchone()
    if not account or not account[0]:
        raise web.HTTPForbidden()
    row = connection.execute('SELECT install_hard,install_soft FROM field_transition_profiles WHERE account_id=?',
                             (account_id,)).fetchone()
    if row is None:
        raise web.HTTPConflict()
    products = [name for name, enabled in zip(PRODUCTS, row) if enabled]
    return {'ok': True, 'actor_uid': account[0], 'products': products}


def install(app, *, connect, resolve_device, device_gate):
    def resolve(request):
        if (not request.headers.get('X-App-Token') or request.headers.get('X-Pult-Token')
                or request.headers.get('X-Device-Token')):
            raise web.HTTPUnauthorized()
        entry = resolve_device(request)
        if not entry or entry[2] != 'agent_devices':
            raise web.HTTPUnauthorized()
        token_id, account_id, table = entry
        if device_gate(table, token_id)[0] != 'ok':
            raise web.HTTPForbidden()
        with connect() as connection:
            return profile_for_device(connection, account_id, token_id)

    async def get_profile(request):
        result = await asyncio.to_thread(resolve, request)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    app.router.add_get('/api/desktop/install-profile', get_profile, allow_head=False)
