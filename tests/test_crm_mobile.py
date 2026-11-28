"""Mobile boundary against actual isolated canonical engines, never live data."""
import asyncio
from contextlib import suppress
from datetime import datetime,timezone
import hashlib
import sqlite3
import uuid
import os,time,pytest
from types import SimpleNamespace
import aiohttp
from aiohttp.test_utils import TestClient,TestServer
from crm.mobile_backend import SyntheticBackend
from crm import mobile_server
from crm.mobile_server import create_app
from crm.mobile_server import Sessions
from crm.contract import CRMError

def test_server_posix_export_is_returned_as_a_owned_download_handle(tmp_path):
    store=Sessions(tmp_path,os.urandom(32));owner='mobile:analyst'
    fid,path,name=store.reserve(owner,'snapshot.xlsx');path.write_bytes(b'PK synthetic')
    value=store.public_files(owner,{'path':str(path),'nested':[str(path)]})
    assert value['path'].startswith('mobile-file:') and value['nested'][0]==value['path']
    assert store.file(owner,value['path'])[0]==path


def test_mobile_storage_migration_does_not_expire_existing_receipts_and_files(tmp_path):
    path=tmp_path/'mobile-sessions.sqlite3'
    with sqlite3.connect(path) as conn:
        conn.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY,sealed BLOB NOT NULL,expires REAL NOT NULL);'
                           'CREATE TABLE ended_sessions(id TEXT PRIMARY KEY,sealed BLOB);'
                           'CREATE TABLE files(id TEXT PRIMARY KEY,owner TEXT NOT NULL,path TEXT NOT NULL,name TEXT NOT NULL);'
                           'CREATE TABLE downloads(id TEXT PRIMARY KEY,owner TEXT NOT NULL,sealed BLOB NOT NULL);')
        conn.execute("INSERT INTO ended_sessions VALUES('legacy-logout',X'00')")
        conn.execute("INSERT INTO downloads VALUES('legacy-download','owner',X'00')")
    file=tmp_path/'files'/'legacy'/'report.xlsx';file.parent.mkdir(parents=True);file.write_bytes(b'old')
    with sqlite3.connect(path) as conn:conn.execute('INSERT INTO files VALUES(?,?,?,?)',('legacy-file','owner',str(file),'report.xlsx'))
    store=Sessions(tmp_path,os.urandom(32));store.cleanup()
    with store.connect() as conn:
        assert conn.execute('SELECT created_at>0 FROM ended_sessions').fetchone()[0]
        assert conn.execute('SELECT created_at>0 FROM downloads').fetchone()[0]
        assert conn.execute('SELECT created_at>0 FROM files').fetchone()[0]
    assert file.exists()


def test_mobile_storage_cleanup_removes_expired_sessions_and_old_files(tmp_path):
    store=Sessions(tmp_path,os.urandom(32));owner='mobile:old'
    sid=store.write(dict(csrf='old',expires_at=int((time.time()-1)*1000)))
    assert store.read(sid) is None
    store.forget(sid,retain=True)
    with store.connect() as conn:
        conn.execute('UPDATE ended_sessions SET created_at=?',(time.time()-31*86400,))
    fid,path,name=store.reserve(owner,'old.xlsx');path.write_bytes(b'old')
    with store.connect() as conn:conn.execute('UPDATE files SET created_at=?',(time.time()-8*86400,))
    store.cleanup()
    with store.connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM ended_sessions').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM files').fetchone()[0]==0
    assert not path.exists()


def test_session_transaction_releases_its_database_handle(tmp_path):
    store=Sessions(tmp_path,os.urandom(32))
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute('SELECT 1')

@pytest.mark.parametrize('replaced', [False, True])
def test_finished_session_cannot_be_revived_by_a_late_request(tmp_path,replaced):
    store=Sessions(tmp_path,os.urandom(32));state=dict(expires_at=int((time.time()+60)*1000),csrf='synthetic')
    sid=store.write(state);late=store.read(sid)
    if replaced:
        active=store.write(state,replaces=sid)
    else:
        store.forget(sid)
        active=store.write(state)
    store.cleanup()
    with pytest.raises(CRMError) as denied:store.write(late,sid)
    assert denied.value.status==401 and store.read(sid) is None
    assert store.read(active)==state

def test_cookie_csrf_origin_and_client_role_cannot_elevate(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        async with TestClient(TestServer(create_app(backend,tmp_path/'mobile')),cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            response=await client.get('/mobile/boot');boot=await response.json();assert boot['session'] is None
            assert response.headers['Cache-Control']=='no-store'
            assert 'HttpOnly' in str(response.cookies)
            assert (await client.post('/mobile/login',json={'action':'synthetic','role':'manager'})).status==403
            headers={'X-CRM-CSRF':boot['csrf']}
            assert (await client.post('/mobile/login',headers={**headers,'Origin':'https://foreign.invalid'},json={'action':'synthetic','role':'manager'})).status==403
            assert (await client.post('/mobile/login',headers=headers,json={'action':'synthetic','role':'employee'})).status==200
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            assert boot['session']['context']['role']=='employee'
            assert not any(k in str(boot) for k in ('credential','crm_session','X-Local-Secret'))
            response=await client.post('/mobile/api',headers=headers,json={'method':'GET','action':'context','body':{'role':'manager','actor_uid':91002}})
            assert (await response.json())['role']=='employee'
            assert (await client.post('/mobile/api',headers=headers,json={'method':'POST','action':'window-frame'})).status==400
            assert (await client.post('/mobile/admin',headers=headers,json={'action':'local','args':['/profile',{}]})).status==403
    asyncio.run(run())

def test_authenticated_mobile_login_survives_two_idle_days_and_upgrades_existing_cookie(tmp_path,monkeypatch):
    clock=[time.time()]
    monkeypatch.setattr(mobile_server,'time',SimpleNamespace(time=lambda:clock[0]))
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        app=create_app(backend,tmp_path/'mobile')
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            response=await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},
                                       json={'action':'synthetic','role':'employee'})
            duration=mobile_server.LOGIN_COOKIE_SECONDS
            assert response.status==200 and int(response.cookies['crm_mobile_v1']['max-age'])==duration
            sid=response.cookies['crm_mobile_v1'].value
            sessions=app['mobile_sessions']
            current=sessions.read(sid)
            assert current['expires_at']==int((clock[0]+duration)*1000)
            current.update(lifetime_seconds=48*3600,expires_at=int((clock[0]+60)*1000))
            sessions.write(current,sid)
            for elapsed in (0,48*3600+1):
                clock[0]+=elapsed
                response=await client.get('/mobile/boot')
                boot=await response.json()
                assert boot['session']['owner']==current['owner']
                assert boot['session']['expires_at']==int((clock[0]+duration)*1000)
                assert response.cookies['crm_mobile_v1'].value==sid
            response=await client.post('/mobile/logout',headers={'X-CRM-CSRF':boot['csrf']},json={})
            assert response.status==200 and sessions.read(sid) is None
            assert (await (await client.get('/mobile/boot')).json())['session'] is None
    asyncio.run(run())


def test_unchanged_context_is_not_rewritten_on_every_api_call(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        app=create_app(backend,tmp_path/'mobile')
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            response=await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={'action':'synthetic','role':'employee'})
            sid=response.cookies['crm_mobile_v1'].value
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            sessions=app['mobile_sessions']
            with sessions.connect() as conn:before=conn.execute('SELECT sealed,expires FROM sessions WHERE id=?',(sid,)).fetchone()
            for action in ('context','work-portfolio','work-portfolio'):
                response=await client.post('/mobile/api',headers=headers,json={'method':'GET','action':action,'body':{},'query':{}})
                assert response.status==200
                with sessions.connect() as conn:after=conn.execute('SELECT sealed,expires FROM sessions WHERE id=?',(sid,)).fetchone()
                assert tuple(after)==tuple(before)
    asyncio.run(run())


def test_storage_full_is_a_temporary_error_and_does_not_end_the_session(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        app=create_app(backend,tmp_path/'mobile')
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            response=await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={'action':'synthetic','role':'employee'})
            sid=response.cookies['crm_mobile_v1'].value
            sessions=app['mobile_sessions'];original=sessions.write
            def unavailable(*args,**kwargs):raise sqlite3.OperationalError('database or disk is full')
            sessions.write=unavailable
            response=await client.get('/mobile/boot')
            assert response.status==503 and (await response.json())['error']=='storage_unavailable'
            sessions.write=original
            assert sessions.read(sid) is not None
            assert (await client.get('/mobile/boot')).status==200
    asyncio.run(run())


def test_replayed_real_call_is_one_event_and_courier_cannot_write_call(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        async with TestClient(TestServer(create_app(backend,tmp_path/'mobile'))) as client:
            boot=await (await client.get('/mobile/boot')).json()
            await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={'action':'synthetic','role':'employee'})
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            async def api(action,body=None,method='POST',query=None):
                response=await client.post('/mobile/api',headers=headers,json=dict(action=action,method=method,body=body or {},query=query or {}));return response.status,await response.json()
            status,portfolio=await api('work-portfolio',method='GET');assert status==200
            row=portfolio['contracts'][0]
            _,initial_card=await api('card',method='GET',query={'person_uuid':row['person_uuid']})
            contract=next(c for c in initial_card['contracts'] if c['contract_uuid']==row['contract_uuid'])
            body=dict(schema_version=1,operation_id=str(uuid.uuid4()),kind='call',contract_ids=[row['contract_uuid']],payload={'values':{'soft_comment':'Mobile protocol test'}},base_revisions={row['contract_uuid']:{'call':contract['revisions'].get('call',0)}},occurred_at=datetime.now(timezone.utc).isoformat())
            first,second=await asyncio.gather(api('command',body),api('command',body))
            assert first[0]==200 and first==second
            _,card=await api('card',method='GET',query={'person_uuid':row['person_uuid']})
            assert sum(e.get('operation_id')==body['operation_id'] or e.get('event_id')==first[1]['event_id'] for e in card['history'])==1
            await client.post('/mobile/login',headers=headers,json={'action':'synthetic','role':'courier'})
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            body['operation_id']=str(uuid.uuid4());assert (await api('command',body))[0]==403
    asyncio.run(run())

def test_uploaded_files_are_owned_and_paths_cannot_escape(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        async with TestClient(TestServer(create_app(backend,tmp_path/'mobile'))) as client:
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            await client.post('/mobile/login',headers=headers,json={'action':'synthetic','role':'analyst'})
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            response=await client.post('/mobile/upload',headers={**headers,'X-CRM-Filename':'sample.xlsx'},data=b'private synthetic file')
            assert response.status==200;file=(await response.json())['file']
            assert await (await client.get('/mobile/file/'+file)).read()==b'private synthetic file'
            assert (await client.post('/mobile/admin',headers=headers,json={'action':'local','args':['/profile',{}]})).status==403
            assert (await client.post('/mobile/admin',headers=headers,json={'action':'local','args':['/imp/load',{'path':'C:/Windows/win.ini'}]})).status==403
            for path in ['/etc/passwd','/admin/../../private.xlsx','\\\\host\\share\\secret.xlsx']:
                assert (await client.post('/mobile/admin',headers=headers,json={'action':'local','args':['/reg/pick',{'path':path}]})).status==403
            folder=await client.post('/mobile/admin',headers=headers,json={'action':'folder','args':[{'file':file,'relative_path':'Republic/Employee/sample.xlsx'}]})
            assert folder.status==200
            folder_id=(await folder.json())['file']
            owned=client.server.app['mobile_sessions'];session=next(v for v in [owned.read(c.value) for c in client.session.cookie_jar] if v and v.get('owner'))
            assert (owned.file(session['owner'],folder_id)[0]/'Republic/Employee/sample.xlsx').read_bytes()==b'private synthetic file'
            assert (await client.post('/mobile/admin',headers=headers,json={'action':'folder','args':[{'file':file,'relative_path':'../escape.xlsx'}]})).status==403
            await client.post('/mobile/login',headers=headers,json={'action':'synthetic','role':'manager'})
            assert (await client.get('/mobile/file/'+file)).status==403
            await client.get('/mobile/boot')
    asyncio.run(run())

def test_logout_invalidates_the_cookie_without_deleting_business_files(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        async with TestClient(TestServer(create_app(backend,tmp_path/'mobile'))) as client:
            boot=await (await client.get('/mobile/boot')).json()
            await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={'action':'synthetic','role':'manager'})
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            assert (await client.post('/mobile/logout',headers=headers,json={})).status==200
            assert (await (await client.get('/mobile/boot')).json())['session'] is None
            assert (tmp_path/'synthetic/crm-pilot.sqlite3').is_file()
    asyncio.run(run())

def test_busy_native_executor_does_not_hold_canonical_reads(tmp_path):
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        async with TestClient(TestServer(create_app(backend,tmp_path/'mobile'))) as client:
            boot=await (await client.get('/mobile/boot')).json()
            await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={'action':'synthetic','role':'manager'})
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            await backend.native_lock.acquire()
            waiting=asyncio.create_task(backend.file_action({'role':'manager'},'report-write',{}))
            try:
                response=await asyncio.wait_for(client.post('/mobile/api',headers=headers,json=dict(method='GET',action='managed-portfolio')),3)
                assert response.status==200 and (await response.json())['people']
                assert not waiting.done()
            finally:
                waiting.cancel()
                try:await waiting
                except asyncio.CancelledError:pass
                backend.native_lock.release()
    asyncio.run(run())


def test_report_download_rechecks_the_current_scope_before_serving(tmp_path):
    from io import BytesIO
    from uuid import uuid4
    from crm.mobile_backend import ServerExecutor
    from python_calamine import CalamineWorkbook

    class ReportsBackend(SyntheticBackend):
        revision = 1
        narrow_after_write = False
        preset_calls = 0

        async def start(self):
            await super().start()
            self.executor = ServerExecutor(tmp_path / 'xlsx', 'https://hard.rimborso.ru', None)

        async def login(self, body):
            session = await super().login(body)
            session['context'] = await self.request(session, 'GET', 'context')
            return session

        async def request(self, session, method, action, body=None, query=None):
            if action == 'manager-report-download':
                self.preset_calls += 1
            result = await super().request(session, method, action, body, query)
            if action == 'context':
                caps = result['capabilities']
                grant_id = session['role'] + '-report-grant'
                result.update(access_model=2, policy_revision=self.revision, grant_id=grant_id,
                    grants=[dict(grant_id=grant_id, role=session['role'], actor_uid=result['actor_uid'],
                                 capabilities=caps, revision=self.revision,
                                 territory='team' if self.revision == 1 else 'employees')],
                    active_workspace=result['workspace'])
            return result

        async def file_action(self, session, action, body):
            result = await self.executor.file_action(session, action, body)
            if self.narrow_after_write:
                self.revision += 1
            return result

    async def run():
        backend = ReportsBackend(tmp_path / 'synthetic')
        async with TestClient(TestServer(create_app(backend, tmp_path / 'mobile'))) as client:
            async def login(role):
                boot = await (await client.get('/mobile/boot')).json()
                response = await client.post('/mobile/login', headers={'X-CRM-CSRF':boot['csrf']},
                                             json=dict(action='synthetic',role=role))
                assert response.status == 200, await response.text()
                boot = await (await client.get('/mobile/boot')).json()
                return {'X-CRM-CSRF':boot['csrf']}

            for role in ('manager', 'analyst'):
                headers = await login(role)
                body = dict(action=role+'-report', operation_id=str(uuid4()), grant_id=role+'-report-grant',
                            input=dict(mode='report'))
                response = await client.post('/mobile/workbook', headers=headers, json=body)
                assert response.status == 200, await response.text() if response.status != 200 else ''
                original = await response.read()
                with CalamineWorkbook.from_filelike(BytesIO(original)) as book:
                    assert [sheet for sheet in book.sheet_names if sheet != '_CRM_REPORT'] == [
                        'Статистика звонки', 'Статистика sms',
                    ]
                if role == 'manager':
                    preset = dict(action='report-preset', operation_id=str(uuid4()),
                                  grant_id=body['grant_id'], input=dict(preset='daily'))
                    first = await client.post('/mobile/workbook', headers=headers, json=preset)
                    assert first.status == 200
                    second = await client.post('/mobile/workbook', headers=headers, json=preset)
                    assert second.status == 200 and await first.read() == await second.read()
                    assert backend.preset_calls == 1
                backend.revision += 1
                async with client.post('/mobile/workbook', headers=headers, json=body) as response:
                    assert response.status == 409 and (await response.json())['error'] == 'report_scope_changed'

            backend.narrow_after_write = True
            body['operation_id'] = str(uuid4())
            async with client.post('/mobile/workbook', headers=headers, json=body) as response:
                assert response.status == 409 and (await response.json())['error'] == 'report_scope_changed'

    asyncio.run(run())


def test_rotated_session_key_is_an_anonymous_cookie_not_a_server_error(tmp_path):
    original=Sessions(tmp_path,b'a'*32)
    sid=original.write(dict(csrf='old',expires_at=int((time.time()+3600)*1000)))
    rotated=Sessions(tmp_path,b'b'*32)
    assert rotated.read(sid) is None
    async def run():
        backend=SyntheticBackend(tmp_path/'synthetic')
        app=create_app(backend,tmp_path,key=b'b'*32)
        async with TestClient(TestServer(app)) as client:
            headers={'Cookie':f'crm_mobile_v1={sid}'}
            health=await client.get('/mobile/health',headers=headers)
            assert health.status==200 and health.headers['X-Content-Type-Options']=='nosniff'
            boot=await client.get('/mobile/boot',headers=headers)
            assert boot.status==200 and boot.content_type=='application/json'
            assert (await boot.json())['session'] is None
    asyncio.run(run())


def test_logout_finishes_local_session_when_primary_is_unavailable(tmp_path):
    class LogoutBackend:
        synthetic=False
        crm='https://hard.rimborso.ru/crm-pilot'
        async def start(self):pass
        async def close(self):pass
        async def login(self,body):
            return dict(role='employee',credential='synthetic',context=dict(actor_uid=101,employee_uuid='person',role='employee',access_model=1))
        async def request(self,session,method,action,body=None,query=None,**kwargs):
            if action=='context':return session['context']
            raise AssertionError(action)
        async def logout(self,session):
            raise CRMError('Primary unavailable','upstream_unavailable',503)
    async def run():
        backend=LogoutBackend();app=create_app(backend,tmp_path,key=b'k'*32)
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            login=await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={})
            sid=login.cookies['crm_mobile_v1'].value
            boot=await (await client.get('/mobile/boot')).json()
            response=await client.post('/mobile/logout',headers={'X-CRM-CSRF':boot['csrf']},json={})
            assert response.status==200 and (await response.json())['upstream_revoke_pending'] is True
            assert app['mobile_sessions'].read(sid) is None
            assert app['mobile_sessions'].pending_logouts()
            assert (await (await client.get('/mobile/boot')).json())['session'] is None
    asyncio.run(run())


def test_revoked_pending_device_is_not_reported_as_waiting(tmp_path):
    class PendingBackend:
        synthetic=False
        async def start(self):pass
        async def close(self):pass
        async def login(self,body):
            return dict(role='employee',credential='revoked',pending=dict(status='device',username='pending'),context={})
        async def activate(self,session):
            raise CRMError('Device revoked','authority_denied',403)
    async def run():
        app=create_app(PendingBackend(),tmp_path,key=b'k'*32)
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            assert (await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={})).status==200
            response=await client.get('/mobile/boot')
            result=await response.json()
            assert response.status==403 and result['error']=='access_revoked' and 'pending' not in result
    asyncio.run(run())


def test_grant_replacement_fences_a_late_request_from_the_old_session(tmp_path):
    class RaceBackend:
        synthetic=False
        crm='https://hard.rimborso.ru/crm-pilot'
        async def start(self):pass
        async def close(self):pass
        def __init__(self):
            self.started=asyncio.Event();self.release=asyncio.Event()
        async def login(self,body):
            return dict(role='manager',credential='synthetic',context=dict(actor_uid=101,employee_uuid='person',role='manager',access_model=2,grant_id='A'))
        async def select_grant(self,session,grant):
            session['context']={**session['context'],'grant_id':grant}
            return session['context']
        async def request(self,session,method,action,body=None,query=None,**kwargs):
            if action=='context':return session['context']
            if action=='telemetry':
                self.started.set();await self.release.wait();session['refreshed']=True
                return {'ok':True}
            raise AssertionError(action)
    async def run():
        backend=RaceBackend();app=create_app(backend,tmp_path,key=b'k'*32)
        async with TestClient(TestServer(app)) as client:
            boot=await (await client.get('/mobile/boot')).json()
            login=await client.post('/mobile/login',headers={'X-CRM-CSRF':boot['csrf']},json={})
            old_sid=login.cookies['crm_mobile_v1'].value
            boot=await (await client.get('/mobile/boot')).json();headers={'X-CRM-CSRF':boot['csrf']}
            late=asyncio.create_task(client.post('/mobile/api',headers=headers,json={'method':'POST','action':'telemetry','body':{}}))
            await backend.started.wait()
            selected=await client.post('/mobile/api',headers=headers,json={'method':'POST','action':'grant','body':{'grant_id':'B'}})
            assert selected.status==200 and selected.cookies['crm_mobile_v1'].value!=old_sid
            backend.release.set();late_response=await late
            assert late_response.status==401
            current=await (await client.get('/mobile/boot')).json()
            assert current['session']['context']['grant_id']=='B'
    asyncio.run(run())


def test_background_executor_stops_when_grant_is_revoked(tmp_path):
    from crm.mobile_backend import WindowsExecutor
    key=tmp_path/'executor.key';key.write_bytes(os.urandom(32))
    executor=WindowsExecutor(tmp_path/'executor','https://hard.rimborso.ru',server_key_file=key)
    owner='mobile:revoked'
    folder=executor.home/hashlib.sha256(owner.encode()).hexdigest();folder.mkdir(parents=True)
    executor.state.write(folder/'authority.bin',dict(owner=owner,context={}))
    stopped=asyncio.Event();checks=[]
    async def denied(session):
        checks.append('ensure');raise CRMError('Grant revoked','grant_revoked',403)
    async def stop(actor):
        checks.append('stop');assert actor==owner;stopped.set()
    executor.ensure=denied;executor.stop=stop
    async def run():
        task=asyncio.create_task(executor.recover())
        try:await asyncio.wait_for(stopped.wait(),1)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):await task
    asyncio.run(run())
    assert checks==['ensure','stop']
