"""Office-filtered CRM events under the same staff scope as team results."""

from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
import json

from . import access, assignments
from .contract import CRMError, instant, now


KINDS = {
    'visit': ('Выезд', 'call_status', 'visit_comment'),
    'call': ('Звонок', 'soft_call_status', 'soft_comment'),
    'promise': ('Обещание', None, None),
    'reported_payment': ('Заявленная оплата', None, None),
    'delivery': ('Передача', None, None),
}
PAGE_SIZE = 100


def _event_rows(conn, authors, zone, start, end):
    markers = ','.join('?' for _ in authors)
    kinds = ','.join('?' for _ in KINDS)
    lower = datetime.combine(start, time.min, zone).astimezone(timezone.utc).isoformat()
    upper = datetime.combine(end, time.min, zone).astimezone(timezone.utc).isoformat()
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
            at = None if row['time_quality'] == 'legacy_day' else row['occurred_at']
            yield dict(row, day=day, at=at)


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
    selected = set(kinds.split(',')) if kinds else set(KINDS)
    if not selected <= KINDS.keys():
        raise CRMError('Неизвестный тип события.')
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
        events.sort(key=lambda row: (row['day'], row['at'] or '', row['sequence']), reverse=True)
        if before is not None:
            position = next((index for index, row in enumerate(events) if row['event_id'] == before), None)
            if position is None:
                raise CRMError('Лента изменилась. Обновите отбор.', 'activity_cursor_missing', 409)
            events = events[position + 1:]
        page = events[:PAGE_SIZE]
        links = _event_details(conn, principal, page)
        result = []
        for row in page:
            identifier, uid, kind = row['event_id'], row['employee_uuid'], row['kind']
            matches = links[identifier]
            contract = next((item for item in matches if item is not None), {})
            label, status_key, comment_key = KINDS[kind]
            payload = json.loads(row['payload_json']) if matches and all(matches) else {}
            values = payload.get('values') or {}
            status = str(values.get(status_key) or '') if status_key else ''
            if kind == 'delivery' and 'delivered' in payload:
                status = 'Вручено' if payload['delivered'] else 'Не вручено'
            result.append(dict(
                event_id=identifier, kind=kind, at=row['at'], day=row['day'],
                employee=staff[uid]['name'], offices=staff[uid]['offices'], title=label,
                status=status, detail=str(values.get(comment_key) or '') if comment_key else '',
                person_uuid=contract.get('person_uuid'), client=contract.get('name'),
                external_id=contract.get('external_id'),
            ))
    return dict(
        as_of=now(), since=start.isoformat(), through=(end - timedelta(days=1)).isoformat(),
        timezone=principal.timezone, staff=list(staff.values()), events=result,
        offices=[dict(office=city, count=len(members)) for city, members in sorted(office_members.items())],
        next_cursor=page[-1]['event_id'] if len(events) > PAGE_SIZE else None,
    )
