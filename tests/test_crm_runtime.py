import asyncio
import json
from pathlib import Path
import shutil
import pytest
from crm import runtime,shared_auth,storage,assignments,primary_fence
from crm.contract import CRMError
from test_crm_core import crm_world
from test_crm_primary_fence import setup
from test_crm_assignments import apply,preview


def test_primary_package_reconciles_existing_crm_routes_and_modules(tmp_path):
    from tools import crm_primary_package
    baseline=tmp_path/'baseline'
    for name in ('db.py','accounts.py','team_work.py','web.py','call_scripts.py','crm_registration.py',
                 'staff_roster.py','crm_identity.py','account_access.py'):
        target=baseline/name;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(Path(crm_primary_package.SOURCE)/name,target)
    result=crm_primary_package.build(baseline,tmp_path/'ordinary')
    prepared=(tmp_path/'ordinary/web.py').read_text(encoding='utf-8')
    routes=crm_primary_package.route_handlers(prepared)
    for method,route in (('get','/api/manager/team'),('post','/api/manager/team/device-revoke'),
                         ('get','/api/manager/call-script'),('post','/api/manager/call-script'),('get','/api/call-script')):
        assert (method,route) in routes
    assert prepared.count('install_release_gate(app)')==1
    assert result['web.py']['before_sha256']
    registration=crm_primary_package.build_registration(baseline,tmp_path/'registration')
    prepared=(tmp_path/'registration/web.py').read_text(encoding='utf-8')
    assert prepared.count("add_get('/api/account/crm-registration'")==1
    assert prepared.count("add_post('/api/account/crm-registration'")==1
    assert registration['crm_registration.py']['before_sha256']==registration['crm_registration.py']['after_sha256']


def test_grants_bootstrap_creates_one_global_owner(crm_world):
    from tools.crm_runtime import grants_bootstrap
    actor=crm_world['member'].actor_uid
    first=grants_bootstrap(actor)
    assert first['created']
    second=grants_bootstrap(actor)
    assert second['grant_id']==first['grant_id'] and not second['created']
    from crm import grants,storage
    with storage.connect(readonly=True) as conn:
        assert conn.execute("SELECT access_model FROM crm_actor_access WHERE actor_uid=?",(actor,)).fetchone()[0]==2
        assert conn.execute("SELECT COUNT(*) FROM crm_grants WHERE actor_uid=? AND role='owner' AND revoked_at IS NULL",(actor,)).fetchone()[0]==1


def test_restart_finishes_job_but_live_revocation_stops_each_pack(crm_world,monkeypatch):
    w,_=setup(crm_world,monkeypatch);p=w['managers'][0]
    primary_fence.activate(w['contracts']);monkeypatch.setattr(assignments,'MAX_SLOTS',1)
    active=[True];calls=[]
    async def verify(token):
        calls.append(token)
        if not active[0]:raise shared_auth.fault('manager_required',403)
        return dict(uid=p.actor_uid,device_id=51,name='Synthetic',role='manager')
    def service():return shared_auth.Sessions(b'k'*32,verify,resolve=lambda _:p,audit=lambda *_:None,background_store=runtime.remember)
    token='synthetic-authority-only-for-test-0123456789'
    issued=asyncio.run(service().exchange(token))
    result,_=apply(w,preview(w))
    with storage.connect() as c:
        sealed=c.execute('SELECT sealed FROM crm_background_credentials').fetchone()[0]
        assert token not in sealed
        assert not sealed.startswith('{')
    assert asyncio.run(service().background_principal(sealed)) == p
    with pytest.raises(CRMError):asyncio.run(service().background_principal(issued['token'][5:]))
    with pytest.raises(CRMError):service().open('crm1.'+sealed.rstrip('='))
    restarted=service()
    active[0]=False
    assert asyncio.run(runtime.tick(restarted))['denied_accounts']==1
    assert assignments.job(p,job_id=result['job_id'])['applied_slots']==0
    active[0]=True
    asyncio.run(runtime.tick(restarted))
    assert assignments.job(p,job_id=result['job_id'])['applied_slots']==1
    asyncio.run(runtime.tick(service()))
    assert assignments.job(p,job_id=result['job_id'])['state']=='completed'
    assert len(calls)>=4
    with storage.connect() as c:assert c.execute('SELECT ok FROM crm_runtime_status').fetchone()[0]==1


def test_invalid_primary_is_visible_in_service_status(crm_world,monkeypatch):
    import sqlite3
    w,path=setup(crm_world,monkeypatch);primary_fence.activate(w['contracts'])
    with sqlite3.connect(path) as c:c.execute('DROP TRIGGER crm_primary_guard_identity')
    asyncio.run(runtime.tick(None))
    with storage.connect() as c:
        assert tuple(c.execute('SELECT ok,code FROM crm_runtime_status').fetchone())==(0,'primary_fence_unavailable')


def test_report_uses_fresh_team_at_next_slot_without_polling_idle_credentials(crm_world,monkeypatch):
    from dataclasses import replace
    from datetime import datetime,timedelta,timezone
    from crm import manager_reports,three_hour
    w,_=setup(crm_world,monkeypatch);primary_fence.activate(w['contracts']);p=w['managers'][0]
    manager_reports.read(p)
    assert runtime.credentials()==[]
    future=(datetime.now(timezone.utc)+timedelta(hours=4)).isoformat()
    monkeypatch.setattr(manager_reports,'now',lambda:future);monkeypatch.setattr(three_hour,'now',lambda:future)
    fresh=replace(p,employee_scope=p.employee_scope|{w['target']})
    monkeypatch.setattr(three_hour,'country_scopes',lambda conn,principal:{})
    result=manager_reports.tick({(p.actor_uid,fresh.grant_id):fresh})
    assert result=={'completed':1,'blocked':0}
    with storage.connect() as c:
        authority=json.loads(c.execute("SELECT authority_json FROM crm_background_authorities WHERE kind='report'").fetchone()[0])
        assert w['target'] in authority['employee_scope']
        assert not {'grants','access_model','policy_revision','grant_id'}.intersection(authority)
        assert manager_reports.pending(c)==[]



def test_background_credentials_keep_each_grant_separate(crm_world,monkeypatch):
    from crm import grants
    monkeypatch.setattr(grants,'model',lambda conn,actor:2)
    monkeypatch.setattr(runtime.manager_reports,'pending',lambda conn,*,include_reports=True:[
        {'actor_uid':303,'authority_json':json.dumps({'grant_id':g,'access_model':2})}
        for g in ('grant-a','grant-b')] if include_reports else [])
    runtime.remember(303,'sealed-grant-a','grant-a')
    runtime.remember(303,'sealed-grant-b','grant-b')
    runtime.remember(303,'unrelated-grant','grant-c')
    assert runtime.credentials(include_reports=False)==[]
    items=runtime.credentials()
    assert {(item['grant_id'],item['sealed']) for item in items}=={
        ('grant-a','sealed-grant-a'),('grant-b','sealed-grant-b')}

    class Sessions:
        async def background_principal(self,sealed):
            from types import SimpleNamespace
            return SimpleNamespace(grant_id='grant-a' if sealed=='sealed-grant-a' else 'grant-b')

    seen={}
    monkeypatch.setattr(runtime.manager_reports,'tick',lambda verified,**kw:seen.update(verified=verified) or {'completed':0,'blocked':0})
    monkeypatch.setattr(runtime.primary_fence,'project_pending',lambda:{'ready':True})
    asyncio.run(runtime.tick(Sessions()))
    assert set(seen['verified'])=={(303,'grant-a'),(303,'grant-b')}
