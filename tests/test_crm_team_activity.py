import asyncio

from aiohttp.test_utils import TestClient, TestServer

from crm import shared_server, store, team_territories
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
