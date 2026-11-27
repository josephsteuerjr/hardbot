"""Office-filtered CRM events under the same staff scope as team results."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import json
import os

from . import access, assignments, primary_fence
from .contract import CRMError, instant, now


KINDS = {
    'visit': ('Выезд', 'call_status', 'visit_comment'),
    'call': ('Звонок', 'soft_call_status', 'soft_comment'),
    'promise': ('Обещание', None, None),
    'reported_payment': ('Заявленная оплата', None, None),
    'delivery': ('Передача', None, None),
}
AUDIT_KINDS = {
    'app_login': ('login', 'Вход в приложение'),
    'view_card': ('view', 'Открытие карточки'),
    'photo': ('photo', 'Запрос загрузки фото'),
    'marker': ('mark', 'Отметка на карте'),
}
PAGE_SIZE = 100


def _bounds(zone, start, end):
    return tuple(datetime.combine(day, time.min, zone).astimezone(timezone.utc) for day in (start, end))


def _event_rows(conn, authors, zone, start, end):
    markers = ','.join('?' for _ in authors)
    kinds = ','.join('?' for _ in KINDS)
    lower, upper = (bound.isoformat() for bound in _bounds(zone, start, end))
    rows = conn.execute(
        f"SELECT event_id, sequence, employee_uuid, kind, occurred_at, time_quality, payload_json "
        f"FROM crm_events WHERE employee_uuid IN ({markers}) AND kind IN ({kinds}) "
        "AND (time_quality='legacy_day' OR (time_quality<>'legacy_unknown' AND occurred_at>=? AND occurred_at<?))",
        (*authors, *KINDS, lower, upper),
    )
    for row in rows:
        try:
            day = assignments.fact_day(row, zone)
        except (CRMError, ValueError, TypeError):
            continue
        if start.isoformat() <= day < end.isoformat():
            at = None if row['time_quality'] == 'legacy_day' else instant(row['occurred_at']).isoformat()
            yield dict(row, day=day, at=at)


def _audit_instant(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _binding_start(value):
    from workday import FIELD_TZ

    if isinstance(value, str) and len(value) == 10:
        try:
            # Legacy bindings often record a day only. A row from that same
            # day could precede a change of the person using the login.
            return datetime.combine(date.fromisoformat(value) + timedelta(days=1), time.min, FIELD_TZ)
        except (ValueError, OverflowError):
            return None
    return _audit_instant(value)


def _audit_contracts(conn, principal, roster, targets):
    result = defaultdict(list)
    ids = sorted(targets)
    for offset in range(0, len(ids), 400):
        chunk = ids[offset:offset + 400]
        markers = ','.join('?' for _ in chunk)
        for row in conn.execute(
            'SELECT c.legacy_id,c.contract_uuid,c.person_uuid,c.external_id,p.name '
            'FROM crm_contracts c JOIN crm_people p USING(person_uuid) '
            f'WHERE c.legacy_id IN ({markers})', chunk,
        ):
            result[row['legacy_id']].append(dict(row))
    unique = {key: rows[0] for key, rows in result.items() if len(rows) == 1}
    if principal.owner or not unique:
        return unique
    # Portfolio-wide reading does not grant viewing the old access journal.
    at = now()
    allowed = set()
    candidates = sorted(row['contract_uuid'] for row in unique.values())
    for offset in range(0, len(candidates), 400):
        chunk = candidates[offset:offset + 400]
        markers = ','.join('?' for _ in chunk)
        for row in conn.execute(
            "SELECT contract_uuid,employee_uuid FROM crm_effective_assignments "
            "WHERE capability IN ('call','visit') AND starts_at<=? AND (ends_at IS NULL OR ends_at>?) "
            f"AND contract_uuid IN ({markers})", (at, at, *chunk),
        ):
            if row['employee_uuid'] in roster:
                allowed.add(row['contract_uuid'])
    return {key: row for key, row in unique.items() if row['contract_uuid'] in allowed}


def _legacy_audit(conn, principal, roster, staff, zone, start, end, selected):
    from db import _name_key

    actions = [action for action, (kind, _) in AUDIT_KINDS.items() if kind in selected]
    if not actions or not staff:
        return []
    actors = {
        row['actor_uid']: row['employee_uuid']
        for row in conn.execute('SELECT actor_uid,employee_uuid FROM crm_actor_links WHERE active=1')
        if row['employee_uuid'] in staff
    }
    if not actors:
        return []
    lower, upper = _bounds(zone, start, end)
    with primary_fence.connect(readonly=True) as primary:
        primary.execute('BEGIN')
        bindings = {}
        for row in primary.execute(
            'SELECT telegram_id,employee,created_at FROM agent_bind WHERE approved=1 '
            'AND telegram_id IN (SELECT value FROM json_each(?))', (json.dumps(list(actors)),),
        ):
            uid = row['telegram_id']
            if _name_key(row['employee']) == _name_key(staff[actors[uid]]['name']):
                since = _binding_start(row['created_at'])
                if since is not None:
                    bindings[uid] = since
        if not bindings:
            return []
        for row in primary.execute(
            "SELECT target,MAX(ts) AS last_change FROM audit WHERE action IN ('mgr_rebind','mgr_unbind') "
            "AND target IN (SELECT value FROM json_each(?)) GROUP BY target", (json.dumps(list(map(str, bindings))),),
        ):
            uid = int(row['target'])
            changed = _audit_instant(row['last_change'])
            if changed is not None:
                bindings[uid] = max(bindings[uid], changed)
        markers = ','.join('?' for _ in actions)
        events = []
        for row in primary.execute(
            'SELECT id,ts,actor,action,target FROM audit WHERE actor IN (SELECT value FROM json_each(?)) '
            f'AND action IN ({markers}) AND ts>=? AND ts<?',
            (json.dumps(list(bindings)), *actions, lower.replace(tzinfo=None).isoformat(),
             upper.replace(tzinfo=None).isoformat()),
        ):
            at = _audit_instant(row['ts'])
            if at is not None and lower <= at < upper and at > bindings[row['actor']]:
                events.append((row, at))

    contracts = _audit_contracts(conn, principal, roster, {row['target'] for row, _ in events if row['target']})
    result = []
    for row, at in events:
        kind, title = AUDIT_KINDS[row['action']]
        contract = contracts.get(row['target']) if kind != 'login' else None
        if kind != 'login' and contract is None:
            continue
        result.append(dict(
            event_id=f"legacy-audit:{row['id']}", sequence=row['id'],
            employee_uuid=actors[row['actor']], kind=kind, title=title, contract=contract or {},
            at=at.isoformat(), day=at.astimezone(zone).date().isoformat(),
        ))
    return result


def _event_details(conn, principal, rows):
    links = defaultdict(list)
    if not rows:
        return links
    readable = None if access.reads_all(principal) else access.readable_contracts(conn, principal)
    markers = ','.join('?' for _ in rows)
    for row in conn.execute(
        "SELECT ec.event_id, c.contract_uuid, c.person_uuid, c.external_id, p.name "
        "FROM crm_event_contracts ec JOIN crm_contracts c USING(contract_uuid) JOIN crm_people p USING(person_uuid) "
        f"WHERE ec.event_id IN ({markers}) ORDER BY c.external_id, c.contract_uuid",
        tuple(row['event_id'] for row in rows),
    ):
        links[row['event_id']].append(dict(row) if readable is None or row['contract_uuid'] in readable else None)
    return links


def read(principal, *, period='today', date_from=None, date_to=None, office='', employee_uuid=None,
         kinds='', before=None):
    zone, start, end = assignments.team_results_period(principal, period, date_from, date_to)
    known = KINDS.keys() | {kind for kind, _ in AUDIT_KINDS.values()}
    selected = set(kinds.split(',')) if kinds else known
    if not selected <= known:
        raise CRMError('Неизвестный тип события.')
    legacy_available = bool(os.environ.get('HARD_CRM_PRIMARY_DB'))
    with assignments.snapshot() as (conn, _):
        principal = access.refresh_write(conn, principal)
        roster = assignments.team_results_roster(conn, principal)
        office_members = defaultdict(set)
        for uid, person in roster.items():
            for city in person['offices'] or ['!none']:
                office_members[city].add(uid)
        if office and office not in office_members:
            raise CRMError('Офис недоступен.', 'forbidden', 403)
        staff = {uid: dict(employee_uuid=uid, name=person['name'], offices=person['offices'], call=0, visit=0)
                 for uid, person in roster.items() if not office or uid in office_members[office]}
        if employee_uuid is not None and employee_uuid not in staff:
            raise CRMError('Сотрудник недоступен.', 'forbidden', 403)

        events = []
        if staff:
            for row in _event_rows(conn, staff, zone, start, end):
                uid, kind = row['employee_uuid'], row['kind']
                if kind in assignments.WORK:
                    staff[uid][kind] += 1
                if kind in selected and (employee_uuid is None or uid == employee_uuid):
                    events.append(row)
        if legacy_available:
            selected_staff = staff if employee_uuid is None else {employee_uuid: staff[employee_uuid]}
            events.extend(_legacy_audit(conn, principal, roster, selected_staff, zone, start, end, selected))
        events.sort(key=lambda row: (row['day'], row['at'] or '', row['sequence'], row['event_id']), reverse=True)
        if before is not None:
            position = next((index for index, row in enumerate(events) if row['event_id'] == before), None)
            if position is None:
                raise CRMError('Лента изменилась. Обновите отбор.', 'activity_cursor_missing', 409)
            events = events[position + 1:]
        page = events[:PAGE_SIZE]
        links = _event_details(conn, principal, [row for row in page if row['kind'] in KINDS])
        result = []
        for row in page:
            identifier, uid, kind = row['event_id'], row['employee_uuid'], row['kind']
            status = detail = ''
            if kind in KINDS:
                matches = links[identifier]
                contract = next((item for item in matches if item is not None), {})
                label, status_key, comment_key = KINDS[kind]
                payload = json.loads(row['payload_json']) if matches and all(matches) else {}
                values = payload.get('values') or {}
                status = str(values.get(status_key) or '') if status_key else ''
                detail = str(values.get(comment_key) or '') if comment_key else ''
                if kind == 'delivery' and 'delivered' in payload:
                    status = 'Вручено' if payload['delivered'] else 'Не вручено'
            else:
                label, contract = row['title'], row['contract']
            result.append(dict(
                event_id=identifier, kind=kind, at=row['at'], day=row['day'],
                employee=staff[uid]['name'], offices=staff[uid]['offices'], title=label,
                history_event_id=identifier if kind in KINDS else None, status=status, detail=detail,
                person_uuid=contract.get('person_uuid'), client=contract.get('name'),
                external_id=contract.get('external_id'),
            ))
    return dict(
        as_of=now(), since=start.isoformat(), through=(end - timedelta(days=1)).isoformat(),
        timezone=principal.timezone, staff=list(staff.values()), events=result, legacy_audit_available=legacy_available,
        offices=[dict(office=city, count=len(members)) for city, members in sorted(office_members.items())],
        next_cursor=page[-1]['event_id'] if len(events) > PAGE_SIZE else None,
    )
