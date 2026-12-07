"""Allowlisted employee applications, bound to a person only upon manager approval."""
import json
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import accounts
import db
import pc_registration
import staff_roster
import employee_identity

EMAIL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+'-]{0,63}@rim-borso\.ru\Z")
LIFETIME = timedelta(days=7)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def normalize_email(value):
    return str(value or '').strip().casefold()


def init_schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS account_registration_emails (
        email TEXT PRIMARY KEY, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        removed_by TEXT, removed_at TEXT)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS account_registration_requests (
        id TEXT PRIMARY KEY, email TEXT NOT NULL, username TEXT NOT NULL,
        password_hash TEXT NOT NULL, device_kind TEXT NOT NULL,
        fingerprint TEXT NOT NULL, device_label TEXT NOT NULL, public_key TEXT,
        login_channel TEXT NOT NULL, registration_ip TEXT NOT NULL,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', account_id INTEGER,
        approved_employee TEXT, approved_by TEXT, approved_at TEXT,
        reset_by TEXT, reset_at TEXT)''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS one_pending_registration_email
        ON account_registration_requests(email) WHERE status='pending' ''')
    conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS one_pending_registration_username
        ON account_registration_requests(username) WHERE status='pending' ''')
    conn.execute('''CREATE INDEX IF NOT EXISTS registration_requests_pending
        ON account_registration_requests(status,expires_at)''')


def _expire(conn, now=None):
    conn.execute("UPDATE account_registration_requests SET status='expired' "
                 "WHERE status='pending' AND expires_at<=?", (now or _now(),))


def _allowed(conn, email):
    return bool(EMAIL_RE.fullmatch(email) and conn.execute(
        'SELECT 1 FROM account_registration_emails WHERE email=? AND removed_at IS NULL',
        (email,)).fetchone())


def gate(email):
    email = normalize_email(email)
    with db.connect() as conn:
        return {'ok': True, 'allowed': _allowed(conn, email)}


def _error(text, status=400):
    return {'ok': False, 'error': text, 'http_status': status}


def _replayed(existing, username, password, kind, fingerprint):
    same = (existing['username'] == username and existing['fingerprint'] == fingerprint
            and existing['device_kind'] == kind)
    if not same or not accounts.verify_password(password, existing['password_hash']):
        return _error('По этому адресу уже есть заявка с другого устройства или с другими данными. '
                      'Руководитель может сбросить её.', 409)
    with db.connect() as conn:
        live = conn.execute("SELECT 1 FROM account_registration_requests WHERE id=? AND status='pending' AND expires_at>?",
                            (existing['id'], _now())).fetchone()
    if not live:
        return _error('Заявка уже закрыта или истекла. Обновите экран.', 409)
    return {'ok': True, 'pending': True, 'request_id': existing['id'], 'replayed': True}


def submit(email, username, password, *, device, channel, ip, pc_proof=None):
    email = normalize_email(email)
    username = accounts.normalize_username(username)
    if not EMAIL_RE.fullmatch(email):
        return {'ok': True, 'pending': True}
    with db.connect() as conn:
        if not _allowed(conn, email):
            return {'ok': True, 'pending': True}
    if not accounts.USERNAME_RE.fullmatch(username):
        return _error('Логин: 3–32 символа, латиница/цифры/._- , начинается с буквы или цифры.')
    if not accounts._valid_password(password or ''):
        return _error('Пароль от 8 символов, с буквой и цифрой.')
    device = device if isinstance(device, dict) else {}
    kind = 'desktop' if pc_proof is not None else 'phone'
    fingerprint = str(device.get('fp') or '').strip()
    if device.get('kind') != kind or not 8 <= len(fingerprint) <= 256:
        return _error('Приложение не сообщило устройство регистрации.')
    label = str(device.get('label') or ('Компьютер' if kind == 'desktop' else 'Телефон'))[:120]
    with db.connect() as conn:
        existing = conn.execute("SELECT * FROM account_registration_requests WHERE email=? AND status='pending' AND expires_at>?",
                                (email, _now())).fetchone()
    if existing:
        return _replayed(existing, username, password, kind, fingerprint)
    password_hash = accounts.hash_password(password)
    identifier = secrets.token_urlsafe(24)
    created_at = _now()
    expires_at = (datetime.now(timezone.utc) + LIFETIME).isoformat(timespec='seconds')
    with db.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        _expire(conn)
        if not _allowed(conn, email):
            conn.commit()
            return {'ok': True, 'pending': True}
        if conn.execute('SELECT 1 FROM accounts WHERE username=?', (username,)).fetchone():
            conn.rollback()
            return _error('Такой логин уже есть.', 409)
        existing = conn.execute("SELECT * FROM account_registration_requests WHERE email=? AND status='pending'",
                                (email,)).fetchone()
        if existing:
            conn.rollback()
            return _replayed(existing, username, password, kind, fingerprint)
        if conn.execute("SELECT 1 FROM account_registration_requests WHERE username=? AND status='pending'",
                        (username,)).fetchone():
            conn.rollback()
            return _error('Этот логин уже используется в другой заявке.', 409)
        public_key = None
        if pc_proof is not None:
            proof = pc_registration.consume(conn, pc_proof, email, username, password)
            if not proof or proof['fingerprint'] != fingerprint:
                conn.rollback()
                return _error('Заявка компьютера недействительна или истекла. Повторите регистрацию в программе.')
            public_key = proof['public_key']
        try:
            conn.execute('''INSERT INTO account_registration_requests(
                id,email,username,password_hash,device_kind,fingerprint,device_label,public_key,
                login_channel,registration_ip,created_at,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (identifier, email, username, password_hash, kind, fingerprint, label, public_key,
                 channel, str(ip or '')[:64], created_at, expires_at))
        except sqlite3.IntegrityError:
            conn.rollback()
            return _error('Такая заявка или логин уже существует. Обновите экран.', 409)
        conn.commit()
    db.audit_access(0, 'account_registration_request', username,
                    f'request={identifier} email={email} ip={ip} fp={fingerprint} kind={kind}')
    return {'ok': True, 'pending': True, 'request_id': identifier}


def _unregistered(conn):
    privileged = accounts._privileged_names(conn)
    enrolled = set()
    for row in conn.execute('SELECT employee FROM accounts'):
        enrolled.update(employee_identity.person_keys(conn, row['employee']))
    result = []
    for row in staff_roster.candidates(conn):
        keys = employee_identity.person_keys(conn, row['employee'])
        if keys & privileged or keys & enrolled:
            continue
        result.append({'employee': row['employee'], 'employee_id': row.get('employee_id') or '',
                       'office': row.get('office') or '', 'products': json.loads(row['products'])})
    return result


def snapshot(uid, manager, team, *, is_owner=False):
    if not manager or not db.manager_caps(manager.get('role'), is_owner=is_owner)['binds_edit']:
        raise PermissionError('Регистрацией управляет руководитель.')
    with db.connect() as conn:
        _expire(conn)
        emails = [dict(row) for row in conn.execute(
            'SELECT email,created_by,created_at FROM account_registration_emails '
            'WHERE removed_at IS NULL ORDER BY email')]
        requests = [dict(row) for row in conn.execute(
            "SELECT id,email,username,device_kind,device_label,login_channel,"
            "created_at,expires_at FROM account_registration_requests "
            "WHERE status='pending' ORDER BY created_at")]
        employees = _unregistered(conn)
    return {'ok': True, 'emails': emails, 'requests': requests, 'employees': employees}


def _audit_request(conn, request, uid, actor, decision, ip, detail=''):
    accounts._approval_event(conn, request['account_id'], None, uid, actor,
                             'registration_request', decision, ip,
                             f"request={request['id']} login={request['username']} {detail}")


def change(uid, body, *, is_owner=False, ip=''):
    if not isinstance(body, dict):
        raise ValueError('Проверьте действие.')
    action = str(body.get('action') or '')
    with db.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        manager, team = accounts._manager_review_context(uid, is_owner)
        if not manager:
            raise PermissionError('Регистрацией управляет руководитель.')
        actor = f"manager:{uid}:{manager.get('name') or ''}"
        _expire(conn)
        if action in ('allow', 'remove'):
            email = normalize_email(body.get('email'))
            if not EMAIL_RE.fullmatch(email):
                raise ValueError('Укажите адрес сотрудника в домене @rim-borso.ru.')
            now = _now()
            if action == 'allow':
                conn.execute('''INSERT INTO account_registration_emails(email,created_by,created_at)
                    VALUES(?,?,?) ON CONFLICT(email) DO UPDATE SET created_by=excluded.created_by,
                    created_at=excluded.created_at,removed_by=NULL,removed_at=NULL''',
                    (email, actor, now))
            else:
                changed = conn.execute('UPDATE account_registration_emails SET removed_by=?,removed_at=? '
                                       'WHERE email=? AND removed_at IS NULL', (actor, now, email)).rowcount
                if not changed:
                    raise ValueError('Этого адреса нет в белом списке.')
                requests = conn.execute("SELECT * FROM account_registration_requests WHERE email=? AND status='pending'",
                                        (email,)).fetchall()
                conn.execute("UPDATE account_registration_requests SET status='reset',reset_by=?,reset_at=? "
                             "WHERE email=? AND status='pending'", (actor, now, email))
                for request in requests:
                    _audit_request(conn, request, uid, actor, 'reset', ip, 'address removed')
            conn.commit()
            db.audit_access(uid, 'registration_email_' + action, email, f'by={actor} ip={ip}')
            return {'ok': True, 'email': email}
        request_id = str(body.get('request_id') or '')
        request = conn.execute('SELECT * FROM account_registration_requests WHERE id=?', (request_id,)).fetchone()
        if not request or request['status'] != 'pending':
            raise ValueError('Заявка уже закрыта или истекла. Обновите список.')
        if action == 'reset':
            now = _now()
            conn.execute("UPDATE account_registration_requests SET status='reset',reset_by=?,reset_at=? WHERE id=?",
                         (actor, now, request_id))
            _audit_request(conn, request, uid, actor, 'reset', ip)
            conn.commit()
            db.audit_access(uid, 'account_registration_reset', request['username'], f'by={actor} ip={ip}')
            return {'ok': True, 'request_id': request_id, 'reset': True}
        if action != 'approve':
            raise ValueError('Неизвестное действие.')
        if request['device_kind'] == 'desktop' and body.get('observed_pc') is not True:
            raise ValueError('Лично сверьте сотрудника и его компьютер перед подтверждением.')
        if not _allowed(conn, request['email']):
            raise ValueError('Адрес больше не находится в белом списке.')
        employee = str(body.get('employee') or '').strip()
        matches = [row for row in _unregistered(conn) if db._name_key(row['employee']) == db._name_key(employee)]
        if len(matches) != 1:
            raise ValueError('Выберите одного незарегистрированного сотрудника из общего реестра.')
        selected = matches[0]
        probe = {'employee': selected['employee'], 'role': 'agent', 'status': 'awaiting', 'telegram_id': None}
        if not accounts._reviewable(conn, probe, uid, manager, team):
            raise PermissionError('Этот сотрудник не входит в вашу команду.')
        created = accounts.create_account(selected['employee'], request['username'], '',
            office=selected['office'], role='agent', by='self-registration',
            registration_ip=request['registration_ip'], registration_channel=request['login_channel'],
            password_digest=request['password_hash'], _connection=conn)
        if not created.get('ok'):
            conn.rollback()
            return _error(created.get('error') or 'Аккаунт не создан.', 409)
        account = conn.execute('SELECT * FROM accounts WHERE id=(SELECT id FROM accounts WHERE username=?)',
                               (request['username'],)).fetchone()
        now = accounts._now()
        conn.execute("UPDATE accounts SET status='active',must_change_password=0,approvals=?,"
                     "activated_by=?,activated_at=?,updated_at=? WHERE id=?",
                     (json.dumps([actor]), actor, now, now, account['id']))
        device = conn.execute('''INSERT INTO account_devices(
            account_id,kind,fingerprint,label,status,entrance,first_seen,approved_by,approved_at,
            approvals,public_key,login_channel) VALUES(?,?,?,?,'active',?,?,?,?,?,?,?)''',
            (account['id'], request['device_kind'], request['fingerprint'], request['device_label'],
             request['login_channel'], request['created_at'], actor, now, json.dumps([actor]),
             request['public_key'], request['login_channel']))
        conn.execute("UPDATE account_registration_requests SET status='approved',account_id=?,"
                     "approved_employee=?,approved_by=?,approved_at=? WHERE id=?",
                     (account['id'], selected['employee'], actor, _now(), request_id))
        accounts._approval_event(conn, account['id'], None, uid, actor, 'account', 'approved', ip,
                                 'awaiting -> active; allowlisted registration')
        if request['device_kind'] == 'desktop':
            accounts._approval_event(conn, account['id'], device.lastrowid, uid, actor,
                                     'pc_observation', 'approved', ip, 'Employee selected from the common registry')
        else:
            accounts._approval_event(conn, account['id'], device.lastrowid, uid, actor,
                                     'phone_identity', 'approved', ip, 'Employee selected from the common registry')
        accounts._approval_event(conn, account['id'], device.lastrowid, uid, actor,
                                 'device', 'approved', ip, 'pending -> active; registration approved')
        _audit_request(conn, request, uid, actor, 'approved', ip, f"employee={selected['employee']}")
        conn.commit()
    db.reset_role_caches()
    db.audit_access(uid, 'account_registration_approve', selected['employee'],
                    f"request={request_id} account={account['id']} by={actor} ip={ip}")
    return {'ok': True, 'active': True, 'request_id': request_id,
            'account_id': account['id'], 'employee': selected['employee'], 'role': 'agent'}
