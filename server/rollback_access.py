"""Server-side network channels and replacement rules for the SQLite candidate."""

from datetime import datetime, timezone
from ipaddress import ip_address, ip_network
import os


MANAGER_SESSION_ROLES = frozenset({'manager', 'full'})
PROXY_HEADER = 'X-Rimborso-Login-Client'
CLIENT_IP_HEADER = 'X-Rimborso-Login-Client-Ip'
TRUSTED_PROXIES = frozenset(ip_address(s.strip()) for s in os.getenv('HARD_LOGIN_PROXY_PEERS', '').split(',') if s.strip())
INTERNAL_NETWORKS = tuple(ip_network(s.strip()) for s in os.getenv('HARD_LOGIN_INTERNAL_NETWORKS', '').split(',') if s.strip())


def configured_deadline(value):
    if not value:
        return None
    if not (value.endswith('Z') or value.endswith('+00:00')) or 'T' not in value:
        raise ValueError('HARD_LOGIN_REPLACEMENT_UNTIL must be a UTC timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


REPLACEMENT_UNTIL = configured_deadline(os.getenv('HARD_LOGIN_REPLACEMENT_UNTIL', ''))


def channel(request):
    direct = ip_address(request.remote or '')
    if direct not in TRUSTED_PROXIES:
        raise ValueError('Login must arrive through a configured reverse proxy')
    values = request.headers.getall(PROXY_HEADER, [])
    if len(values) != 1:
        raise ValueError('Expected a single ingress address from the login proxy')
    client = ip_address(values[0])
    if getattr(client, 'ipv4_mapped', None):
        client = client.ipv4_mapped
    return ('internal' if any(client in network for network in INTERNAL_NETWORKS) else 'public'), str(client)


def _header_client_ip(request, header):
    try:
        direct = ip_address(request.remote or '')
    except ValueError:
        return None
    if direct not in TRUSTED_PROXIES:
        return None
    values = request.headers.getall(header, [])
    if len(values) != 1:
        return None
    try:
        client = ip_address(values[0])
    except ValueError:
        return None
    if getattr(client, 'ipv4_mapped', None):
        client = client.ipv4_mapped
    return str(client)


def authentic_client_ip(request):
    """Адрес, который доверенный шлюз получил от прокси ИТ в X-Real-IP."""
    return _header_client_ip(request, CLIENT_IP_HEADER)


def client_ip(request):
    """Прежний канал адреса клиента; остаётся запасным до обновления шлюза."""
    return _header_client_ip(request, PROXY_HEADER)


def init_schema(conn):
    columns = {row[1] for row in conn.execute('PRAGMA table_info(account_devices)')}
    if 'login_channel' not in columns:
        conn.execute("ALTER TABLE account_devices ADD COLUMN login_channel TEXT CHECK(login_channel IN ('internal','public'))")
    if 'slot_replaced_at' not in columns:
        conn.execute('ALTER TABLE account_devices ADD COLUMN slot_replaced_at TEXT')
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS unique_active_account_channel_kind "
                 "ON account_devices(account_id,login_channel,kind) "
                 "WHERE login_channel IS NOT NULL AND status='active'")
    conn.execute("DROP INDEX IF EXISTS unique_active_account_channel")
    conn.execute('CREATE TABLE IF NOT EXISTS account_password_reset_receipts ('
                 'account_id INTEGER NOT NULL, operation_id TEXT NOT NULL, actor_uid INTEGER NOT NULL, '
                 'PRIMARY KEY(account_id,operation_id))')
    conn.execute('INSERT OR IGNORE INTO account_password_reset_receipts '
                 'SELECT id,password_reset_operation,password_reset_actor FROM accounts '
                 'WHERE password_reset_operation IS NOT NULL AND password_reset_actor IS NOT NULL')


def pending_token_current(conn, device):
    table = device['token_table']
    if table not in ('agent_devices','manager_devices'):
        return False
    return bool(conn.execute(f'SELECT 1 FROM {table} WHERE id=? AND account_id=? AND revoked_at IS NULL',
                             (device['agent_dev_id'],device['account_id'])).fetchone())


def find_device(conn, account_id, fingerprint, kind, login_channel):
    device = conn.execute('SELECT * FROM account_devices WHERE account_id=? AND fingerprint=? AND kind=? '
                          "AND login_channel=? AND status<>'revoked' ORDER BY id DESC LIMIT 1",
                          (account_id, fingerprint, kind, login_channel)).fetchone()
    if device:
        return device
    if manager_uses_device_slots(conn, account_id):
        # A legacy approval can still authorize a fresh login, but only after
        # checking the latest approval/revocation for the same installation.
        return None
    if conn.execute("SELECT 1 FROM account_devices WHERE account_id=? AND login_channel=? AND status='active'",
                    (account_id, login_channel)).fetchone():
        return None
    return conn.execute('SELECT * FROM account_devices WHERE account_id=? AND fingerprint=? AND kind=? '
                        "AND login_channel IS NULL AND status='active' AND approved_at IS NOT NULL ORDER BY id DESC LIMIT 1",
                        (account_id, fingerprint, kind)).fetchone()


def manager_uses_device_slots(conn, account_id):
    role = conn.execute('SELECT role FROM accounts WHERE id=?', (account_id,)).fetchone()
    return bool(role and role[0] in MANAGER_SESSION_ROLES)


def latest_device_decision(conn, device):
    return conn.execute(
        "SELECT status,approved_at,slot_replaced_at FROM account_devices "
        "WHERE account_id=? AND kind=? AND fingerprint=? AND status IN ('active','revoked') "
        "AND (approved_at IS NOT NULL OR status='revoked') "
        "ORDER BY COALESCE(revoked_at,approved_at,first_seen) DESC,id DESC LIMIT 1",
        (device['account_id'], device['kind'], device['fingerprint'])).fetchone()


def trusted_manager_device(conn, account, device):
    if (account['role'] not in MANAGER_SESSION_ROLES or account['status'] != 'active'
            or not account['activated_at'] or account['must_change_password']
            or account['password_review_pending']):
        return False
    decision = latest_device_decision(conn, device)
    return bool(decision and decision['approved_at']
                and (decision['status'] == 'active' or decision['slot_replaced_at']))


def can_replace(conn, account, device, now):
    if (REPLACEMENT_UNTIL is None or now >= REPLACEMENT_UNTIL or account['role'] not in {'agent', 'manager', 'security', 'full', 'analyst'}
            or account['status'] != 'active' or not account['activated_at']
            or account['must_change_password'] or account['password_review_pending']):
        return False
    if account['role'] in MANAGER_SESSION_ROLES:
        previous = latest_device_decision(conn, device)
        manually_revoked = bool(previous and previous['status'] == 'revoked' and not previous['slot_replaced_at'])
    else:
        previous = conn.execute("SELECT slot_replaced_at FROM account_devices WHERE account_id=? AND kind=? AND fingerprint=? "
                                "AND (login_channel=? OR login_channel IS NULL) AND status='revoked' ORDER BY id DESC LIMIT 1",
                                (account['id'], device['kind'], device['fingerprint'], device['login_channel'])).fetchone()
        manually_revoked = bool(previous and not previous[0])
    if account['role']=='analyst' and not conn.execute(
            'SELECT 1 FROM account_admin_grants WHERE account_id=?',(account['id'],)).fetchone():
        return False
    return not manually_revoked and bool(conn.execute(
        "SELECT 1 FROM account_devices WHERE account_id=? AND status='active' AND approved_at IS NOT NULL "
        "AND (?='agent' OR kind=?) LIMIT 1",(account['id'],account['role'],device['kind'])).fetchone())


def replace_previous(conn, device, revoked_at, by, revoke_tokens):
    if not device['login_channel']:
        return
    # Слот — (аккаунт, канал, kind): замена отзывает прежнее устройство ТОГО ЖЕ
    # вида. Без фильтра по kind подтверждение ПК отзывало подтверждённый телефон
    # сотрудника на том же канале, и наоборот (ревью 05.12).
    match = "SELECT id FROM account_devices WHERE account_id=? AND status='active' AND id<>? AND kind=? "
    key = (device['account_id'], device['id'], device['kind'])
    if manager_uses_device_slots(conn, device['account_id']):
        old = conn.execute(match, key).fetchall()
    else:
        channel = device['login_channel']
        old = conn.execute(match + "AND (login_channel=? OR "
                           "(login_channel IS NULL AND entrance=? AND approved_at IS NOT NULL))",
                           (*key, channel, channel)).fetchall()
    for row in old:
        conn.execute("UPDATE account_devices SET status='revoked',revoked_at=?,slot_replaced_at=? WHERE id=?",
                     (revoked_at, revoked_at, row['id']))
        revoke_tokens(conn, row['id'], by)
