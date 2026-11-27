"""Open CRM promises under the current team's responsibility."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import json
from zoneinfo import ZoneInfo

from . import assignments
from .contract import CRMError, instant, now


PAGE_SIZE = 100


def _slots(conn, roster, at):
    result = defaultdict(set)
    for row in conn.execute(
        "SELECT contract_uuid,employee_uuid,capability FROM crm_effective_assignments "
        "WHERE capability IN ('call','visit') AND starts_at<=? AND (ends_at IS NULL OR ends_at>?) "
        "AND contract_uuid IN (SELECT contract_uuid FROM crm_entities WHERE kind='promise')",
        (at, at),
    ):
        if row['employee_uuid'] in roster:
            result[row['contract_uuid']].add((row['employee_uuid'], row['capability']))
    return result


def _latest_promises(conn, principal, roster, slots, zone):
    latest = {}
    for row in conn.execute("""
        SELECT x.contract_uuid,x.data_json,c.person_uuid,c.external_id,c.creditor_id,p.name AS client,
               first.event_id,first.employee_uuid,first.occurred_at,first.sequence,author.name AS author
        FROM crm_entities x JOIN crm_contracts c USING(contract_uuid)
        JOIN crm_people p USING(person_uuid)
        JOIN crm_events revision ON revision.event_id=x.event_id
        JOIN crm_events first ON first.event_id=COALESCE(revision.correction_of,revision.event_id)
        LEFT JOIN crm_employees author ON author.employee_uuid=first.employee_uuid
        WHERE x.kind='promise' AND revision.projection_status='applied'
    """):
        cid = row['contract_uuid']
        if cid not in slots and not principal.owner:
            continue
        opened = instant(row['occurred_at'])
        order = (opened, row['sequence'])
        if cid in latest and latest[cid]['order'] >= order:
            continue
        payload = json.loads(row['data_json'])
        # The entered calendar day follows the original office, even if
        # the reader is in another time zone.
        due = payload.get('values', {}).get('promise_date') or instant(payload['due_at']).astimezone(zone).date().isoformat()
        latest[cid] = dict(
            contract_uuid=cid, person_uuid=row['person_uuid'], external_id=row['external_id'],
            creditor=row['creditor_id'], client=row['client'],
            promise_event_id=row['event_id'], author=row['author'] if principal.owner or row['employee_uuid'] in roster else None,
            currency=payload['currency'], amount=Decimal(payload['amount']),
            opened=opened.astimezone(zone).date().isoformat(), due=due, order=order,
            received=Decimal(0), last_contact=None,
        )
    return latest


def _attach_work(conn, promises, slots, zone, today):
    ids = sorted(promises)
    for offset in range(0, len(ids), 400):
        chunk = ids[offset:offset + 400]
        markers = ','.join('?' for _ in chunk)
        for row in conn.execute(
            'SELECT x.contract_uuid,x.data_json,first.occurred_at FROM crm_entities x '
            'JOIN crm_events revision ON revision.event_id=x.event_id '
            'JOIN crm_events first ON first.event_id=COALESCE(revision.correction_of,revision.event_id) '
            "WHERE x.kind='payment_confirmed' AND revision.projection_status='applied' "
            f'AND x.contract_uuid IN ({markers})', chunk,
        ):
            promise = promises[row['contract_uuid']]
            payload = json.loads(row['data_json'])
            paid = payload.get('paid_at') or instant(row['occurred_at']).astimezone(zone).date().isoformat()
            if payload['currency'] == promise['currency'] and promise['opened'] <= paid <= today:
                promise['received'] += Decimal(payload['amount'])
        for row in conn.execute(
            'SELECT c.contract_uuid,e.employee_uuid,e.kind,e.occurred_at,e.time_quality,e.payload_json '
            'FROM crm_event_contracts c JOIN crm_events e USING(event_id) '
            "WHERE e.kind IN ('call','visit') AND e.time_quality<>'legacy_unknown' "
            f'AND c.contract_uuid IN ({markers})', chunk,
        ):
            cid = row['contract_uuid']
            if (row['employee_uuid'], row['kind']) not in slots.get(cid, ()):
                continue
            promise = promises[cid]
            day = assignments.fact_day(row, zone)
            since = max(promise['due'], promise['opened'])
            if since <= day <= today and (promise['last_contact'] is None or promise['last_contact'] < day):
                promise['last_contact'] = day


def read(principal, *, state='overdue', office='', employee_uuid='', search='', offset='0'):
    if state not in {'overdue', 'upcoming'} or not isinstance(search, str) or len(search) > 160:
        raise CRMError('Некорректный отбор обещаний.')
    try:
        start = int(offset)
        if not 0 <= start <= 1000000:
            raise ValueError
    except (ValueError, TypeError):
        raise CRMError('Некорректная страница обещаний.') from None
    zone = ZoneInfo(principal.timezone)
    at = now()
    today = instant(at).astimezone(zone).date()
    today_iso = today.isoformat()
    term = search.strip().casefold()
    with assignments.snapshot() as (conn, _):
        roster = assignments.team_results_roster(conn, principal)
        offices = sorted({city for person in roster.values() for city in person['offices'] or ['!none']})
        if office and office not in offices:
            raise CRMError('Офис недоступен.', 'forbidden', 403)
        staff = {key: person for key, person in roster.items()
                 if not office or office in (person['offices'] or ['!none'])}
        if employee_uuid and employee_uuid not in staff:
            raise CRMError('Сотрудник недоступен.', 'forbidden', 403)
        slots = _slots(conn, roster, at)
        selected = {cid for cid, owners in slots.items() if any(
            key in staff and (not employee_uuid or key == employee_uuid) for key, _ in owners)}
        promises = _latest_promises(conn, principal, roster, slots, zone)
        if office or employee_uuid:
            promises = {cid: row for cid, row in promises.items() if cid in selected}
        _attach_work(conn, promises, slots, zone, today_iso)

    counts = {'overdue': 0, 'upcoming': 0}
    result = []
    for cid, promise in promises.items():
        received = max(promise['received'], Decimal(0))
        amount = promise['amount']
        if received >= amount:
            continue
        responsible = [dict(employee_uuid=key, name=roster[key]['name'], work=work)
                       for key, work in sorted(slots.get(cid, ()), key=lambda pair: (roster[pair[0]]['name'], *pair))]
        if term and not any(term in str(value or '').casefold() for value in (
                promise['client'], promise['external_id'], promise['author'], *(person['name'] for person in responsible))):
            continue
        due = date.fromisoformat(promise['due'])
        status = 'overdue' if due < today else 'upcoming'
        counts[status] += 1
        if status == state:
            row = {key: value for key, value in promise.items() if key not in {'order', 'opened'}}
            row.update(responsible=responsible, days_overdue=max(0, (today - due).days),
                       amount=f'{amount:.2f}', received=f'{received:.2f}', remaining=f'{amount - received:.2f}')
            result.append(row)
    result.sort(key=lambda row: (row['due'], row['client'].casefold(), row['external_id'], row['contract_uuid']))
    end = start + PAGE_SIZE
    return dict(
        as_of=today_iso, basis='crm_promises', state=state, totals=counts,
        offices=offices, staff=[dict(employee_uuid=key, name=person['name']) for key, person in staff.items()],
        rows=result[start:end], next_offset=end if len(result) > end else None,
    )
