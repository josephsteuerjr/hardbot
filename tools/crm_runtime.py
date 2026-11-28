"""Explicit operator commands; never infer a database or cutover cohort."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # flat /app layout in Docker
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
from crm import schema,storage,primary_fence
from crm.contract import canonical,digest


def review_cutover(ids):
    with storage.connect(readonly=True) as conn, primary_fence.connect(readonly=True) as primary:
        primary.execute('BEGIN')
        review = primary_fence.cutover_review(primary_fence._cutover_rows(conn, primary, ids))
    return dict(review, contracts=len(ids), ids_sha256=digest(ids), old_work_writes='will_close', activated=False)


def rollback_schema_9(expected=None):
    """Return to the schema-9 API during the rollout before grants become effective."""
    if not storage.postgres_enabled():
        raise ValueError('Schema rollback requires PostgreSQL')
    from crm.shared_auth import NAMESPACE
    with storage.connect(readonly=expected is None) as conn:
        if expected is not None:
            storage.begin(conn)
        meta = {row[0]: row[1] for row in conn.execute(
            "SELECT key,value FROM crm_meta WHERE key IN ('schema_version','instance_id','deployment_namespace')")}
        if (meta.get('deployment_namespace') != NAMESPACE or not meta.get('instance_id')
                or meta.get('schema_version') != '10'):
            raise ValueError('Expected the configured CRM database on schema 10')
        blockers = dict(
            registered_accounts=conn.execute(
                "SELECT COUNT(*) FROM crm_actor_links l JOIN crm_employees e USING(employee_uuid) "
                "WHERE l.evidence='crm-registration' OR e.source='crm-registration'"
            ).fetchone()[0],
            grant_accounts=conn.execute('SELECT COUNT(*) FROM crm_actor_access WHERE access_model=2').fetchone()[0],
            grant_activations=conn.execute("SELECT COUNT(*) FROM crm_grant_changes WHERE action IN "
                "('access_model_activated','access_model_changed')").fetchone()[0],
            new_credentials=conn.execute("SELECT COUNT(*) FROM crm_background_credentials WHERE left(sealed,1)='{'").fetchone()[0],
            # The schema-9 API builds its Principal from this JSON and rejects the newer keys.
            new_authorities=conn.execute("SELECT COUNT(*) FROM crm_background_authorities WHERE "
                "jsonb_exists_any(authority_json::jsonb,ARRAY['grants','access_model','grant_id','policy_revision',"
                "'account_bound','registered_manager','primary_manager_scope','primary_team_verified',"
                "'recover_legacy_receipt'])").fetchone()[0],
        )
        proof = digest([meta, blockers])
        if expected is not None:
            if expected != proof or any(blockers.values()):
                raise ValueError('Rollback conditions changed or grant-based work or CRM registrations already exist')
            conn.execute("UPDATE crm_meta SET value='9' WHERE key='schema_version'")
    return dict(from_schema=10, to_schema=9, blockers=blockers, eligible=not any(blockers.values()),
                rollback_sha256=proof, applied=expected is not None)


def grants_bootstrap(actor_uid):
    from crm import access, grants
    from crm.roles import GRANT_ROLE_CAPABILITIES
    with storage.connect() as conn:
        existing=conn.execute("SELECT grant_id FROM crm_grants WHERE actor_uid=? AND role='owner' AND territory='all' AND revoked_at IS NULL",(actor_uid,)).fetchone()
        if existing:return dict(grant_id=existing[0],created=False)
        legacy=access.from_uid(conn,actor_uid,owner=True)
        grant=grants.upsert(conn,actor_uid,role='owner',territory='all',capabilities=GRANT_ROLE_CAPABILITIES['owner'],
                            all_contracts=True,read_all_contracts=True,is_default=True,changed_by_uid=actor_uid)
        grants.set_model(conn,actor_uid,2,changed_by_uid=actor_uid)
        conn.commit()
        return dict(grant_id=grant.grant_id,created=True,employee_uuid=legacy.employee_uuid)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['migrate','rollback-schema-9','plan','activate','status','logistics-staff','contact-status','grants-bootstrap'])
    parser.add_argument('--contracts',type=Path);parser.add_argument('--expected-sha256')
    parser.add_argument('--roster',type=Path)
    parser.add_argument('--evidence',type=Path)
    parser.add_argument('--actor-uid',type=int)
    args=parser.parse_args()
    if args.action=='grants-bootstrap':
        if not args.actor_uid:parser.error('grants-bootstrap requires --actor-uid')
        print(canonical(grants_bootstrap(args.actor_uid)));return
    if args.action=='contact-status':
        from crm import withdrawals
        if not args.evidence:
            parser.error('contact-status requires --evidence')
        evidence=json.loads(args.evidence.read_text(encoding='utf-8-sig'))
        apply=args.expected_sha256 is not None
        if apply and digest(evidence)!=args.expected_sha256:
            raise ValueError('The reviewed evidence digest must match')
        with storage.connect(readonly=not apply) as conn:
            if apply:
                storage.begin(conn)
            result=withdrawals.apply_confirmed(conn,evidence,apply=apply)
        print(canonical(result));return
    if args.action=='logistics-staff':
        from crm import logistics
        if not args.roster:
            parser.error('logistics-staff requires --roster')
        manifest=json.loads(args.roster.read_text(encoding='utf-8-sig'))
        with storage.connect(readonly=args.expected_sha256 is None) as conn:
            if args.expected_sha256 is not None:
                storage.begin(conn)
            result=logistics.configure_staff(conn,manifest,args.expected_sha256)
        print(canonical(result));return
    if args.action=='migrate':
        with storage.connect() as conn:
            schema.initialize(conn)
            if storage.postgres_enabled():conn.execute((Path(__file__).with_name('crm_runtime_permissions.sql')).read_text())
        print(canonical(dict(schema_version=schema.VERSION,migrated=True)));return
    if args.action=='rollback-schema-9':
        print(canonical(rollback_schema_9(args.expected_sha256)));return
    if args.action in {'plan','activate'}:
        ids=json.loads(args.contracts.read_text()) if args.contracts else None
        if not isinstance(ids,list) or not ids or any(not isinstance(v,str) for v in ids) or len(ids)!=len(set(ids)):raise ValueError('Explicit unique contract UUID list required')
        ids=sorted(ids)
        review=review_cutover(ids)
        if args.action=='activate':
            if args.expected_sha256!=review['selection_sha256']:
                raise ValueError('The reviewed contract selection and current assignments must match')
            if any(review['assignment_differences'].values()):
                raise ValueError('Reconcile the current assignee differences before activation')
            print(canonical(primary_fence.activate(ids, expected_sha256=args.expected_sha256)));return
        print(canonical(review));return
    with storage.connect(readonly=True) as conn:
        meta={r[0]:r[1] for r in conn.execute("SELECT key,value FROM crm_meta WHERE key IN ('schema_version','distribution_mode','primary_fence_id')")}
        status=[dict(r) for r in conn.execute('SELECT worker,heartbeat_at,ok,code FROM crm_runtime_status')]
        print(canonical(dict(meta=meta,workers=status,primary_ready=primary_fence.ready(conn),
            pending_projections=conn.execute('SELECT COUNT(*) FROM crm_primary_pending').fetchone()[0],
            source_conflicts=conn.execute("SELECT COUNT(*) FROM crm_migration_issues WHERE resolved_at IS NULL AND kind IN ('primary_assignment_conflict','primary_work_conflict')").fetchone()[0])))


if __name__=='__main__':main()
