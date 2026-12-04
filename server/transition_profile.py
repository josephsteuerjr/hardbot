"""One-purpose install selection for a previously approved Windows login."""

import asyncio
from contextlib import closing
import json
import os
import re

from aiohttp import web

import db
import rollback_access
import staff_roster
from install_profile import profile_for_device


def lookup(connection, token, channel):
    row = connection.execute('''
        SELECT a.id AS account_id, a.employee, a.telegram_id, t.id AS token_id,
               d.login_channel, d.approved_by, d.approved_at
        FROM agent_devices t
        JOIN account_token_sessions s ON s.token_table='agent_devices' AND s.token_id=t.id
        JOIN account_devices d ON d.id=s.device_id AND d.agent_dev_id=t.id AND d.token_table=s.token_table
        JOIN accounts a ON a.id=t.account_id AND a.id=d.account_id
        WHERE t.token_hash=? AND COALESCE(t.revoked_at,'')='' AND d.kind='desktop'
          AND a.status='active' AND a.role='agent' AND d.status='active'
          AND a.must_change_password=0 AND a.password_review_pending=0
    ''', (db.app_token_key(token),)).fetchall()
    if len(row) != 1:
        raise web.HTTPUnauthorized()
    device = row[0]
    if (not device['approved_by'] or not device['approved_at']
            or device['login_channel'] not in (None, '', channel)
            or connection.execute('SELECT 1 FROM managers WHERE telegram_id=?', (device['telegram_id'],)).fetchone()):
        raise web.HTTPForbidden()
    employee = db._name_key(device['employee'])
    staff = [entry for entry in staff_roster.rows(connection, active_only=False)
             if employee in {db._name_key(name) for name in
                             [entry['employee'], *json.loads(entry['product_names']).values()]}]
    if len(staff) != 1 or not staff[0]['active']:
        raise web.HTTPForbidden()
    profile = profile_for_device(connection, device['account_id'], device['token_id'])
    if set(profile['products']) != set(json.loads(staff[0]['products'])):
        raise web.HTTPConflict()
    return profile


async def handler(request):
    if os.environ.get('HARD_FIELD_TRANSITION_PROFILES') != '1':
        raise web.HTTPNotFound()
    try:
        channel, _ = rollback_access.channel(request)
    except ValueError:
        raise web.HTTPServiceUnavailable() from None
    token = request.headers.get('X-App-Token', '')
    if (len(request.headers.getall('X-App-Token', [])) != 1
            or not re.fullmatch(r'[A-Za-z0-9_-]{20,512}', token)
            or 'X-Pult-Token' in request.headers or 'X-Device-Token' in request.headers):
        raise web.HTTPUnauthorized()

    def resolve():
        with closing(db.connect()) as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            return lookup(connection, token, channel)

    result = await asyncio.to_thread(resolve)
    return web.json_response(result, headers={'Cache-Control': 'no-store'})
