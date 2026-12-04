"""Persist the relationship between a visit draft and the files accepted for it."""

import re


def reference(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,64}', value):
        raise ValueError('Некорректный идентификатор формы выезда')
    return value


def init_schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS rollback_visits (
        contract_id TEXT NOT NULL, actor_uid INTEGER NOT NULL, visit_ref TEXT NOT NULL,
        op_id TEXT NOT NULL UNIQUE, PRIMARY KEY (contract_id,actor_uid,visit_ref))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS rollback_visit_photos (
        file TEXT PRIMARY KEY NOT NULL, contract_id TEXT NOT NULL, actor_uid INTEGER NOT NULL,
        visit_ref TEXT NOT NULL)''')
    conn.execute('''CREATE INDEX IF NOT EXISTS rollback_photo_reference
        ON rollback_visit_photos(contract_id,actor_uid,visit_ref)''')


def visit(conn, contract_id, actor_uid, visit_ref, op_id, *, new):
    if not op_id:
        raise ValueError('Форма с фотографиями требует идентификатор выезда')
    key = (contract_id,actor_uid,visit_ref)
    prior = conn.execute('SELECT op_id FROM rollback_visits WHERE contract_id=? AND actor_uid=? AND visit_ref=?',key).fetchone()
    if prior and prior[0] == op_id:
        return
    if prior or not new or conn.execute('SELECT 1 FROM rollback_visits WHERE op_id=?',(op_id,)).fetchone():
        raise ValueError('Эта форма уже сохранена с другим идентификатором')
    conn.execute('INSERT INTO rollback_visits VALUES (?,?,?,?)',(*key,op_id))


def photo(conn, file, contract_id, actor_uid, visit_ref, *, new):
    key = (contract_id,actor_uid,visit_ref)
    prior = conn.execute('SELECT contract_id,actor_uid,visit_ref FROM rollback_visit_photos WHERE file=?',(file,)).fetchone()
    if prior and tuple(prior) == key:
        return
    if prior or not new:
        raise ValueError('Этот снимок уже принят для другой операции')
    conn.execute('INSERT INTO rollback_visit_photos VALUES (?,?,?,?)',(file,*key))


def linked_photos(conn):
    """Resolve files even when their upload finished after the visit was saved."""
    return conn.execute('''SELECT v.op_id, p.file, p.contract_id, p.actor_uid, g.sha256, g.size_bytes
        FROM rollback_visit_photos p
        JOIN rollback_visits v USING(contract_id,actor_uid,visit_ref)
        JOIN visits log ON log.op_id=v.op_id AND log.contract_id=p.contract_id AND log.agent_id=p.actor_uid
        JOIN photo_geo g ON g.file=p.file AND g.contract_id=p.contract_id AND g.telegram_id=p.actor_uid
        ORDER BY v.op_id,p.file''')
