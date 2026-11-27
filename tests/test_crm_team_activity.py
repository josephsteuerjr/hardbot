import asyncio
from datetime import datetime, time, timedelta, timezone
import sqlite3
from zoneinfo import ZoneInfo

from aiohttp.test_utils import TestClient, TestServer

from crm import shared_server, storage, store, team_activity, team_territories
from test_crm_assignments import allocation_world
from test_crm_core import crm_world
from test_crm_grant_work import manager_grants, one_contract_call


def test_activity_uses_current_team_and_office_attribution(crm_world, monkeypatch):
    world = allocation_world(crm_world)
    manager, _, foreign = manager_grants(world)
    other = world['stranger']
    own_call = one_contract_call(world)
    own_call['payload']['values']['soft_comment'] = 'Own office call'
    other_call = one_contract_call(world)
    other_call['contract_ids'] = [foreign]
    other_call['base_revisions'] = {foreign: {'call': 0}}
    other_call['payload']['values']['soft_comment'] = 'Foreign office call'
    own_event = store.command(world['member'], own_call)['event_id']
    foreign_event = store.command(other, other_call)['event_id']

    def offices(principal, rows, *, shared):
        return {row['employee_uuid']: dict(
            name=row['name'], country='TJ',
            offices=['Office B' if row['employee_uuid'] == other.employee_uuid else 'Office A'],
        ) for row in rows}

    monkeypatch.setattr(team_territories, 'staff', offices)

    class Auth:
        async def authenticate(self, request):
            return {'team': manager, 'employee': world['member'],
                    'owner': world['owner']}[request.headers['X-Fixture-Role']]

    async def scenario():
        async with TestClient(TestServer(shared_server.create_app(sessions=Auth()))) as client:
            async def fetch(role, status=200, **query):
                async with client.get('/api/crm/activity', params=query,
                                      headers={'X-Fixture-Role': role}) as response:
                    result = await response.json()
                    assert response.status == status, result
                    return result

            team = await fetch('team', period='today', office='Office A')
            assert [event['event_id'] for event in team['events']] == [own_event]
            assert team['events'][0]['person_uuid'] == world['person']
            assert team['events'][0]['kind'] == 'call'
            assert [office['office'] for office in team['offices']] == ['Office A']
            await fetch('team', status=403, period='today', office='Office B')
            await fetch('team', status=403, period='today', employee_uuid=other.employee_uuid)
            await fetch('employee', status=403, period='today')
            assert not (await fetch('team', period='yesterday'))['events']

            owner = await fetch('owner', period='today', office='Office B')
            assert [event['event_id'] for event in owner['events']] == [foreign_event]

    asyncio.run(scenario())


def test_legacy_audit_checks_binding_time_and_contract_scope(crm_world, monkeypatch, tmp_path):
    world = allocation_world(crm_world)
    manager, _, foreign = manager_grants(world)
    employee = world['member']
    stranger = world['stranger']
    own = world['contracts'][0]
    with storage.connect() as conn:
        for contract, legacy in [(own, 'own-card'), (foreign, 'other-card')]:
            conn.execute('UPDATE crm_contracts SET legacy_id=? WHERE contract_uuid=?', (legacy, contract))
        names = {row['employee_uuid']: row['name']
                 for row in conn.execute('SELECT employee_uuid,name FROM crm_employees')}
    zone = ZoneInfo(manager.timezone)
    day = datetime.now(zone).date() - timedelta(days=1)

    def timestamp(hour):
        return datetime.combine(day, time(hour), zone).astimezone(timezone.utc).replace(tzinfo=None).isoformat()

    primary = tmp_path / 'primary-audit.db'
    with sqlite3.connect(primary) as conn:
        conn.executescript('''
            CREATE TABLE agent_bind(telegram_id INTEGER PRIMARY KEY,employee TEXT,approved INTEGER,created_at TEXT);
            CREATE TABLE audit(id INTEGER PRIMARY KEY,ts TEXT,actor INTEGER,action TEXT,target TEXT,detail TEXT);
        ''')
        conn.executemany('INSERT INTO agent_bind VALUES(?,?,1,?)', [
            (employee.actor_uid, names[employee.employee_uuid], timestamp(10)),
            (stranger.actor_uid, names[stranger.employee_uuid], timestamp(10)),
        ])
        conn.executemany('INSERT INTO audit VALUES(?,?,?,?,?,?)', [
            (1, timestamp(9), employee.actor_uid, 'view_card', 'own-card', 'Before this binding'),
            (2, timestamp(11), employee.actor_uid, 'app_login', None, 'Private login detail'),
            (3, timestamp(12), employee.actor_uid, 'photo', 'own-card', 'Private photo detail'),
            (4, timestamp(13), employee.actor_uid, 'view_card', 'other-card', 'Out-of-scope client'),
            (5, timestamp(14), stranger.actor_uid, 'view_card', 'other-card', 'Out-of-scope author'),
            (6, timestamp(15), employee.actor_uid, 'save_call', 'own-card', 'Use the facts journal'),
        ])
    monkeypatch.setenv('HARD_CRM_PRIMARY_DB', str(primary))
    monkeypatch.setattr(team_territories, 'staff', lambda principal, rows, **_: {
        row['employee_uuid']: dict(name=row['name'], offices=[]) for row in rows
    })
    query = dict(period='custom', date_from=day.isoformat(), date_to=day.isoformat())
    result = team_activity.read(manager, **query)
    assert result['legacy_audit_available']
    events = result['events']
    assert [row['kind'] for row in events] == ['photo', 'login']
    assert events[0]['person_uuid'] == world['person']
    assert events[0]['history_event_id'] is None
    assert events[1]['person_uuid'] is None
    assert all(not row['detail'] for row in events)
    assert [row['kind'] for row in team_activity.read(manager, kinds='photo', **query)['events']] == ['photo']
    assert [row['event_id'] for row in team_activity.read(manager, before=events[0]['event_id'], **query)['events']] == [
        events[1]['event_id'],
    ]
    assert [row['kind'] for row in team_activity.read(world['owner'], **query)['events']] == [
        'view', 'view', 'photo', 'login',
    ]
    with sqlite3.connect(primary) as conn:
        conn.execute('INSERT INTO audit VALUES(?,?,?,?,?,?)',
                     (7, timestamp(11), manager.actor_uid, 'mgr_rebind', str(employee.actor_uid), 'Changed binding'))
    assert [row['kind'] for row in team_activity.read(manager, **query)['events']] == ['photo']
    with sqlite3.connect(primary) as conn:
        conn.execute('UPDATE agent_bind SET employee=? WHERE telegram_id=?',
                     (names[stranger.employee_uuid], employee.actor_uid))
    assert team_activity.read(manager, **query)['events'] == []
