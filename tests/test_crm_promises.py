import asyncio
from datetime import datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from aiohttp.test_utils import TestClient, TestServer

from crm import shared_server, store
from test_crm_assignments import allocation_world
from test_crm_core import crm_world
from test_crm_grant_work import manager_grants


def test_current_promises_follow_scope_and_confirmed_payments(crm_world, monkeypatch):
    world = allocation_world(crm_world)
    manager, _, foreign = manager_grants(world)
    own, future = world['contracts']
    zone = ZoneInfo(manager.timezone)
    today = datetime.now(zone).date()
    due = today - timedelta(days=2)

    def moment(day):
        return datetime.combine(day, time(8), zone).isoformat()

    def record(actor, contract, kind, payload, *, day=None, revision=None):
        with monkeypatch.context() as patch:
            if day is not None:
                patch.setattr(store, 'now', lambda: moment(day))
            return store.command(actor, dict(
                schema_version=1, operation_id=str(uuid4()), kind=kind, contract_ids=[contract],
                payload=payload, base_revisions={contract: revision} if revision else {},
            ))

    def promise(actor, contract, amount, deadline, *, made, revision):
        return record(actor, contract, 'promise', dict(amount=amount, currency='RUB', due_at=moment(deadline)),
                      day=made, revision={'forecast': revision})

    member = world['member']
    owner = world['owner']
    promise(member, own, '80', due - timedelta(days=1), made=today - timedelta(days=8), revision=0)
    latest = promise(member, own, '120', due, made=today - timedelta(days=6), revision=1)
    promise(member, future, '200', today + timedelta(days=1), made=today - timedelta(days=7), revision=0)
    promise(world['stranger'], foreign, '900', due, made=today - timedelta(days=7), revision=0)
    record(member, own, 'reported_payment', dict(amount='120', currency='RUB', paid_at=today.isoformat()))

    def confirm(amount, source_id, day, currency='RUB'):
        record(owner, own, 'payment_confirmed', dict(
            amount=amount, currency=currency, source='QA accounting', source_id=source_id, paid_at=day.isoformat(),
        ))

    confirm('500', 'earlier', today - timedelta(days=7))
    confirm('500', 'different-currency', today, 'UZS')
    confirm('30', 'partial', today)
    record(member, own, 'call', dict(values={'soft_comm_date': (today - timedelta(days=1)).isoformat(),
                                            'soft_call_status': 'Нет контакта'}),
           day=today - timedelta(days=1), revision={'call': 0})

    class Auth:
        async def authenticate(self, request):
            return {'team': manager, 'employee': member, 'owner': owner}[request.headers['X-Fixture-Role']]

    async def scenario():
        async with TestClient(TestServer(shared_server.create_app(sessions=Auth()))) as client:
            async def fetch(role='team', status=200, **query):
                async with client.get('/api/crm/promises', params=query, headers={'X-Fixture-Role': role}) as response:
                    result = await response.json()
                    assert response.status == status, result
                    return result

            await fetch('employee', status=403)
            await fetch(employee_uuid=world['stranger'].employee_uuid, status=403)
            result = await fetch()
            assert result['totals'] == {'overdue': 1, 'upcoming': 1}
            row, = result['rows']
            assert row['promise_event_id'] == latest['event_id']
            assert row['person_uuid'] == world['person']
            assert row['contract_uuid'] == own and row['days_overdue'] == 2
            assert row['amount'] == '120.00' and row['received'] == '30.00' and row['remaining'] == '90.00'
            assert row['last_contact'] == (today - timedelta(days=1)).isoformat()
            assert {row['contract_uuid'] for row in (await fetch('owner'))['rows']} == {own, foreign}
            row, = (await fetch(state='upcoming'))['rows']
            assert row['contract_uuid'] == future and row['days_overdue'] == 0

            confirm('90', 'remaining', today)
            assert (await fetch())['rows'] == []

    asyncio.run(scenario())
