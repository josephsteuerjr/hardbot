const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { spawn } = require('node:child_process');
const { app, safeStorage } = require('electron');
const esbuild = require('esbuild');
const pcProof = require('./mock-pc-proof.cjs')();

const root = path.resolve(__dirname, '..');
const childMode = process.env.RIMBOR_TEST_FIELD_CHILD;
const syntheticHome = childMode ? process.env.RIMBOR_TEST_FIELD_HOME : fs.mkdtempSync(path.join(os.tmpdir(), 'shared-field-session-'));
const origin = 'https://isolated-field.invalid';
const active = new Map();
let lastRevision = 0;
let delayed = null;
let delayedDenial = null;
let delayedLogout = null;
let blockedCache = null;

function client(product, channel, profile) {
  const data = path.join(syntheticHome, profile);
  const sessionByRoute = {
    setProxy: async () => {},
    fetch: async (target, options) => {
      const {pathname} = new URL(target);
      const headers = new Headers(options.headers);
      if (pathname === '/api/account/pc_challenge') return Response.json(pcProof.issue(JSON.parse(options.body)));
      if (pathname === '/api/account/login') {
        const request = JSON.parse(options.body);
        pcProof.verify(request);
        const uid = request.username === 'other-user' ? 702 : 701;
        const revision = ++lastRevision;
        const raw = ('test-bearer-' + uid + '-' + channel + '-' + revision).padEnd(44, 'x');
        active.set(`${uid}:${channel}`,raw);
        if (delayed && delayed.profile === profile) {
          const previous = delayed;
          delayed = null;
          previous.arrived();
          await previous.resume;
        }
        return Response.json({action:'ok', token:raw, employee:'Isolated Employee', username:request.username,
          uid, role:'agent', login_channel:channel, session_revision:revision});
      }
      if (delayedDenial && delayedDenial.profile === profile && pathname === '/api/bootstrap') {
        const request = delayedDenial;
        delayedDenial = null;
        request.arrived();
        await request.resume;
        return Response.json({}, {status:401});
      }
      const supplied = headers.get('X-App-Token');
      const valid = [...active].find(([,token]) => token === supplied);
      if (!valid) return Response.json({}, {status:401});
      if (pathname === '/api/agent/device/logout') {
        active.delete(valid[0]);
        if (delayedLogout) {
          const previous = delayedLogout;
          delayedLogout = null;
          previous.arrived();
          await previous.resume;
        }
        return Response.json({ok:true});
      }
      return Response.json({ok:true, uid:Number(valid[0].split(':')[0]), product});
    },
  };
  const electron = {
    app: { getPath: () => data, getVersion: () => '3.4.14' },
    safeStorage,
    session: { fromPartition: () => sessionByRoute },
  };
  const fileApi = {...fs, rmSync: (file, options) => {
    if (blockedCache && path.dirname(file) === blockedCache) throw new Error('Synthetic locked Windows cache file');
    fs.rmSync(file,options);
  }};
  const load = name => {
    const code = esbuild.buildSync({ entryPoints:[path.join(root,'src/main',name+'.ts')], bundle:true,
      platform:'node', format:'cjs', external:['electron'], define:{__HARD_PRODUCT__: JSON.stringify(product),
        __HARD_TRANSITION_ORIGIN__:'""',__HARD_TRANSITION_PUBLIC_KEY__:'""'},write:false }).outputFiles[0].text;
    const module = {exports:{}};
    vm.runInNewContext(code,{module,exports:module.exports,Buffer,Response,Headers,URL,URLSearchParams,AbortController,
      setTimeout,clearTimeout,process:{env:{...process.env,HARD_USER_DATA:syntheticHome}},
      require:name=>name==='electron'?electron:name==='node:fs'?fileApi:require(name)});
    return module.exports;
  };
  return { net:load('net'), store:load('store'), data };
}

function separateProcess(mode, extra={}) {
  return new Promise((resolve,reject)=>{
    const env={...process.env,...extra,RIMBOR_TEST_FIELD_CHILD:mode,RIMBOR_TEST_FIELD_HOME:syntheticHome};
    delete env.ELECTRON_RUN_AS_NODE;
    const worker=spawn(process.execPath,[__filename],{env,windowsHide:true,stdio:['ignore','pipe','pipe']});
    let output='',errors='';
    worker.stdout.setEncoding('utf8').on('data',part=>output+=part);
    worker.stderr.setEncoding('utf8').on('data',part=>errors+=part);
    worker.on('error',reject);
    worker.on('close',code=>{
      if(code!==0)return reject(new Error(errors || `Child failed (${code})`));
      try{resolve(JSON.parse(output.trim().split('\n').at(-1)));}catch(error){reject(error);}
    });
  });
}

function childAction() {
  assert(safeStorage.isEncryptionAvailable());
  assert(path.dirname(path.resolve(syntheticHome))===path.resolve(os.tmpdir()));
  assert(path.basename(syntheticHome).startsWith('shared-field-session-'));
  const peer = client('soft','internal','soft');
  if(childMode==='key') {
    return {fingerprint:peer.store.pcIdentity().fingerprint};
  }
  assert.equal(childMode,'rotate');
  const revision = Number(process.env.RIMBOR_TEST_FIELD_REVISION);
  peer.store.saveSharedFieldLogin({origin,uid:701,channel:'internal',revision,
    token:('test-child-bearer-'+revision).padEnd(44,'x')});
  return {saved:true};
}

async function main() {
  assert(safeStorage.isEncryptionAvailable(), 'DPAPI unavailable');
  const keys = await Promise.all([separateProcess('key'),separateProcess('key')]);
  assert.equal(keys[0].fingerprint,keys[1].fingerprint);
  const hard = client('hard','internal','hard'), soft = client('soft','internal','soft');
  const publicApp = client('hard','public','public'), separate = client('soft','internal','separate');
  const auth = (target, username='own-user') => target.net.accountLogin(origin,username,'Isolated1!');
  for (const target of [hard,soft,publicApp]) assert((await auth(target)).ok);
  assert((await auth(separate,'other-user')).ok);
  assert.equal(hard.store.readFieldToken(),soft.store.readFieldToken());
  assert.notEqual(hard.store.readFieldToken(),publicApp.store.readFieldToken());
  assert.notEqual(hard.store.readFieldToken(),separate.store.readFieldToken());
  const staleSession = hard.store.readFieldSession();

  let release, arrived;
  delayed = {profile:'hard',resume:new Promise(ok=>{release=ok;}),arrived:null};
  const sent = new Promise(ok=>{arrived=ok;});
  delayed.arrived = arrived;
  const late = auth(hard);
  await sent;
  assert((await auth(soft)).ok);
  const newest = soft.store.readFieldToken();
  release();
  assert((await late).ok);
  assert.equal(hard.store.readFieldToken(),newest);
  assert.equal(soft.store.readFieldToken(),newest);
  assert.equal(hard.store.wipeField({discardWork:true,expected:staleSession}),false);
  assert.equal(soft.store.readFieldToken(),newest);
  let releaseDenial, denialArrived;
  const started = new Promise(ok=>{denialArrived=ok;});
  delayedDenial = {profile:'hard',arrived:denialArrived,resume:new Promise(ok=>{releaseDenial=ok;})};
  const lateDenial = hard.net.callField('GET','/api/bootstrap');
  await started;
  const revision = ++lastRevision;
  assert((await separateProcess('rotate',{RIMBOR_TEST_FIELD_REVISION:String(revision)})).saved);
  const fromOtherProcess = ('test-child-bearer-'+revision).padEnd(44,'x');
  active.set('701:internal',fromOtherProcess);
  releaseDenial();
  assert.notEqual((await lateDenial).kind,'revoked');
  assert.equal(hard.store.readFieldToken(),fromOtherProcess);
  assert.equal(soft.store.readFieldToken(),fromOtherProcess);
  for (const target of [hard,soft]) {
    const result = await target.net.callField('GET','/api/bootstrap');
    assert(result.ok && result.data.uid === 701);
  }
  const encrypted = fs.readdirSync(path.join(syntheticHome,'shared')).filter(name=>name.startsWith('field-login-') && name.endsWith('.bin'));
  assert(encrypted.length >= 5);
  for(const name of encrypted){
    const bytes=fs.readFileSync(path.join(syntheticHome,'shared',name));
    assert(!bytes.includes(Buffer.from('test-bearer-'))&&!bytes.includes(Buffer.from('test-child-bearer-')));
  }
  assert(fs.readdirSync(path.join(hard.data,'cache')).length);
  assert(fs.readdirSync(path.join(soft.data,'cache')).length);
  let notifications = 0;
  hard.net.setRevokedHandler(()=>{ notifications++; });
  soft.net.setRevokedHandler(()=>{ notifications++; });
  active.delete('701:internal');
  assert.equal((await hard.net.callField('GET','/api/bootstrap')).kind,'revoked');
  assert.equal(hard.store.readFieldToken(),'');
  assert.equal(soft.store.readFieldToken(),'');
  assert.equal((await soft.net.callField('GET','/api/bootstrap')).kind,'revoked');
  assert.equal(fs.readdirSync(path.join(hard.data,'cache')).length,0);
  assert.equal(fs.readdirSync(path.join(soft.data,'cache')).length,0);
  assert.equal(notifications,2);
  assert((await auth(hard)).ok);
  assert((await auth(soft)).ok);
  await hard.net.logoutField();
  assert.equal((await soft.net.callField('GET','/api/bootstrap')).kind,'revoked');
  assert.equal(hard.store.readFieldToken(),'');
  assert.equal(soft.store.readFieldToken(),'');
  assert(publicApp.store.readFieldToken() && separate.store.readFieldToken());

  for (const target of [hard,soft]) {
    assert((await auth(target)).ok);
    target.store.writeDraft('test',{draft:true});
    target.store.writeCallQueue({owner:'synthetic',entries:[{body:{synthetic:true}}]});
  }
  await Promise.all([hard.net.logoutField(),soft.net.logoutField()]);
  for (const target of [hard,soft]) {
    assert.equal(target.store.readDraft('test').draft,true);
    assert.equal(target.store.readCallQueue().entries.length,1);
    target.store.clearCallQueue();
  }

  for (const target of [hard,soft]) {
    assert((await auth(target)).ok);
    target.store.writeCallQueue({owner:'synthetic',entries:[{body:{synthetic:true}}]});
  }
  let releaseLogout, logoutArrived;
  const pendingLogout = new Promise(ok=>{logoutArrived=ok;});
  delayedLogout = {arrived:logoutArrived,resume:new Promise(ok=>{releaseLogout=ok;})};
  const voluntaryLogout = hard.net.logoutField();
  await pendingLogout;
  assert.equal((await soft.net.callField('GET','/api/bootstrap')).kind,'revoked');
  releaseLogout();
  await voluntaryLogout;
  for (const target of [hard,soft]) {
    assert.equal(target.store.readCallQueue().entries.length,1);
    target.store.clearCallQueue();
  }

  for (const [mode, clear] of [['cold',()=>soft.net.fieldIsEnrolled()],['logout',()=>soft.net.logoutField()],['locked',()=>soft.net.fieldIsEnrolled()]]) {
    assert((await auth(hard)).ok);
    assert((await auth(soft)).ok);
    assert((await soft.net.callField('GET','/api/bootstrap')).ok);
    soft.store.writeDraft('test',{draft:true});
    soft.store.writeCallQueue({owner:'synthetic',entries:[{body:{synthetic:true}}]});
    active.delete('701:internal');
    assert.equal((await hard.net.callField('GET','/api/bootstrap')).kind,'revoked');
    assert(fs.readdirSync(path.join(soft.data,'cache')).length);
    if (mode==='locked') {
      blockedCache = path.join(soft.data,'cache');
      assert.equal(soft.net.fieldIsEnrolled(),false);
      assert(fs.existsSync(path.join(soft.data,'field-erase.pending')));
      assert.equal((await auth(soft)).status,409);
      assert.equal((await soft.net.accountRegister(origin,'Synthetic','employee','Synthetic1!')).status,409);
      assert.equal((await soft.net.enrollField('synthetic')).status,409);
      blockedCache = null;
    }
    await clear();
    assert(!fs.existsSync(path.join(soft.data,'field-erase.pending')));
    assert.equal(fs.readdirSync(path.join(soft.data,'cache')).length,0);
    assert.equal(soft.store.readDraft('test'),null);
    assert.equal(soft.store.readCallQueue(),null);
  }
  console.log(JSON.stringify({profiles:4,dpapi:true,both_products_opened:true,out_of_order_login_safe:true,
    logout_cleared_shared_login:true,other_network_and_uid_preserved:true,stale_revoke_kept_new_login:true,
    server_revocation_cleared_both_local_caches:true,both_renderer_callbacks_notified:true,
    parallel_processes_reused_one_pc_key:true,late_denial_preserved_new_session_from_separate_process:true,
    cold_bootstrap_and_logout_discard_known_server_revoked_work:true,parallel_voluntary_logout_preserved_unsent_work:true,
    logout_mark_blocks_destructive_heartbeat_before_response:true,locked_cache_deferred_erase_blocks_all_enrollment_and_retries:true}));
}

app.whenReady().then(()=>childMode?console.log(JSON.stringify(childAction())):main())
  .then(()=>app.exit(0)).catch(error=>{console.error(error);app.exit(1);});
