// Answers of the manager main process that used to lie to the page (review of 05.12.2026):
// a 404 of one entity turned a neighbouring request into a false 409 (also a POST the
// server had already applied); a refused PC challenge was shown as «Нет связи»; any
// 401 except device_revoked/device_unknown said «Доступ отозван» but kept the dead token
// on disk; a 200 gateway/captive HTML page was accepted as empty data and overwrote the
// offline screen cache; «..» in a path escaped the allow list with the token attached.
// Real net.ts + store.ts in a vm sandbox, synthetic principals, no network and no profile.
// HARD_NET_SOURCE points to another src/main (an unmodified copy) to print the «before» lines.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const esbuild = require('esbuild');
const pcProof = require('./mock-pc-proof.cjs')();

const sources = process.env.HARD_NET_SOURCE || path.join(__dirname, '../src/main');
const base = process.env.HARD_QA_ROOT ? path.join(process.env.HARD_QA_ROOT, 'net-authority') : os.tmpdir();
fs.mkdirSync(base, { recursive: true });
const temp = fs.mkdtempSync(path.join(base, 'run-'));
const SERVER = 'https://synthetic.invalid';
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const page = () => new Response('<html>captive portal</html>', { status: 200, headers: { 'Content-Type': 'text/html' } });

let answer = async () => { throw new Error('No scripted answer'); };
const asked = [];
const electron = {
  app: { getPath: () => temp, getVersion: () => '3.4.18' },
  safeStorage: { isEncryptionAvailable: () => true, encryptString: text => Buffer.from(Buffer.from(text).toString('base64')),
    decryptString: bytes => Buffer.from(bytes.toString(), 'base64').toString() },
  session: { fromPartition: () => ({ setProxy: async () => {}, fetch: (url, init) => { asked.push(url); return answer(url, init); } }) },
};
function load(name) {
  const code = esbuild.buildSync({ entryPoints: [path.join(sources, name + '.ts')], bundle: true, platform: 'node', format: 'cjs',
    external: ['electron'], write: false,
    define: { __HARD_PRODUCT__: '"manager"', __HARD_TRANSITION_ORIGIN__: '""', __HARD_TRANSITION_PUBLIC_KEY__: '""' } }).outputFiles[0].text;
  const m = { exports: {} };
  vm.runInNewContext(code, { module: m, exports: m.exports, Buffer, Response, URLSearchParams, AbortController, setTimeout, clearTimeout,
    process: { env: { HARD_USER_DATA: temp } }, require: name => name === 'electron' ? electron : require(name) });
  return m.exports;
}
const show = r => `status=${r.status} kind=${r.kind ?? "-"} text=${JSON.stringify(r.text ?? "")}${r.ok ? ` data=${JSON.stringify(r.data ?? null)}` : ""}`;
const cacheKey = (method, p, token) => crypto.createHash('sha256').update(SERVER + '\n' + token).digest('hex') + ' ' + method + ' ' + p;

(async () => {
  const store = load('store'), net = load('net');
  const results = [];
  const run = async (name, check) => {
    try { await check(); console.log('PASS ' + name); results.push(true); }
    catch (error) { console.log('FAIL ' + name + ': ' + String(error.message).split('\n')[0]); results.push(false); }
  };
  const signedIn = (token = 'probe-token-1') => { store.writeSettings({ server: SERVER }); store.writeToken(token); };
  const howOften = p => asked.filter(url => new URL(url).pathname === p).length;
  // name → [status, delay ms]; the server answers in that order regardless of the ask order.
  const timed = plan => async url => {
    const name = new URL(url).pathname.split('/').pop();
    const [status, delay] = plan[name];
    await sleep(delay);
    return status === 200 ? json({ ok: true, name }) : json({ error: 'employee' }, status);
  };

  await run('three: two 404 do not turn a neighbouring 200 into 409', async () => {
    signedIn(); asked.length = 0; answer = timed({ a: [404, 20], b: [404, 30], c: [200, 40] });
    const [a, b, c] = await Promise.all(['a', 'b', 'c'].map(n => net.call('GET', '/api/manager/' + n)));
    console.log('  three /api/manager/a: ' + show(a)); console.log('  three /api/manager/b: ' + show(b)); console.log('  three /api/manager/c: ' + show(c));
    assert.equal(a.kind, 'notfound'); assert.equal(b.kind, 'notfound');
    assert.equal(c.ok, true, 'the server answered 200 to this read'); assert.equal(c.status, 200); assert.equal(c.kind, undefined);
    assert.equal(JSON.stringify(c.data), JSON.stringify({ ok: true, name: 'c' })); // data is built in another vm realm
    assert.equal(asked.length, 3, 'no request is re-issued behind the page\'s back');
  });
  await run('post: a write applied by the server is not returned as 409', async () => {
    signedIn(); asked.length = 0; answer = timed({ a: [404, 20], plan: [200, 40] });
    const [get, post] = await Promise.all([net.call('GET', '/api/manager/a'), net.call('POST', '/api/manager/plan', undefined, { plan: 'saved-on-server' })]);
    console.log('  post  GET  /api/manager/a: ' + show(get)); console.log('  post  POST /api/manager/plan: ' + show(post));
    assert.equal(get.kind, 'notfound');
    assert.equal(post.ok, true, 'the server applied this write'); assert.equal(post.status, 200);
    assert.equal(JSON.stringify(post.data), JSON.stringify({ ok: true, name: 'plan' }));
    assert.equal(howOften('/api/manager/plan'), 1, 'a write is never re-issued');
  });
  await run('control: three 200 answers unchanged', async () => {
    signedIn(); asked.length = 0; answer = timed({ a: [200, 20], b: [200, 30], c: [200, 40] });
    const all = await Promise.all(['a', 'b', 'c'].map(n => net.call('GET', '/api/manager/' + n)));
    all.forEach((r, i) => console.log('  control /api/manager/' + 'abc'[i] + ': ' + show(r)));
    assert.deepEqual(all.map(r => r.ok && r.data.name), ['a', 'b', 'c']); assert.equal(asked.length, 3);
  });

  let notifications = 0;
  net.setRevokedHandler(() => { notifications++; });
  await run('challenge: a refused PC check keeps its status and words (manager entry)', async () => {
    for (const login of ['accountManagerLogin', 'accountLogin']) {
      signedIn(); asked.length = 0;
      answer = async url => new URL(url).pathname === '/api/account/pc_challenge'
        ? new Response('too many attempts', { status: 429, headers: { 'Retry-After': '60' } }) : json({ ok: true });
      let r = await net[login](SERVER, 'probe-manager', 'Synthetic123!');
      console.log(`  challenge ${login} 429: ` + show(r));
      assert.equal(r.ok, false); assert.equal(r.status, 429); assert.equal(r.kind, 'server'); assert.match(r.text, /Слишком много попыток/);
      answer = async url => new URL(url).pathname === '/api/account/pc_challenge' ? json({ ok: false, error: 'Ключ компьютера не подошёл' }, 400) : json({ ok: true });
      r = await net[login](SERVER, 'probe-manager', 'Synthetic123!');
      console.log(`  challenge ${login} 400: ` + show(r));
      assert.equal(r.ok, false); assert.equal(r.status, 400); assert.equal(r.kind, 'forbidden'); assert.equal(r.text, 'Ключ компьютера не подошёл');
      // A network failure is still a network failure, and the previous entry stays.
      answer = async () => { throw new Error('ERR_INTERNET_DISCONNECTED'); };
      r = await net[login](SERVER, 'probe-manager', 'Synthetic123!');
      console.log(`  challenge ${login} offline: ` + show(r));
      assert.equal(r.kind, 'offline'); assert.equal(r.text, net.OFFLINE);
      answer = async () => { throw new Error('ERR_CERT_AUTHORITY_INVALID'); };
      r = await net[login](SERVER, 'probe-manager', 'Synthetic123!');
      assert.equal(r.kind, 'cert'); assert.equal(r.text, net.CERT_BAD);
      assert.equal(howOften('/api/account/login'), 0, 'no password leaves before the computer is checked');
      assert.equal(store.readToken(), 'probe-token-1');
    }
  });
  await run('challenge: an accepted PC check still signs and enters (manager entry)', async () => {
    signedIn(); asked.length = 0;
    answer = async (url, init) => {
      if (url.endsWith('/api/account/pc_challenge')) return json(pcProof.issue(JSON.parse(init.body)));
      assert.ok(url.endsWith('/api/account/login')); pcProof.verify(JSON.parse(init.body));
      return json({ action: 'ok', token: 'account-manager', uid: 101, role: 'manager', username: 'synthetic' });
    };
    const r = await net.accountManagerLogin(SERVER, 'synthetic', 'Synthetic123!');
    console.log('  challenge accepted: ' + show(r));
    assert.equal(r.ok, true); assert.equal(store.readToken(), 'account-manager');
  });

  await run('registration: the email gate and signed application do not write a login token', async () => {
    const previous = store.readFieldToken();
    answer = async (url, init) => {
      const body = JSON.parse(init.body);
      if (url.endsWith('/api/account/register_gate')) {
        assert.equal(body.email, 'new@rim-borso.ru'); assert.equal(body.device.kind, 'desktop');
        return json({ ok: true, allowed: true });
      }
      if (url.endsWith('/api/account/pc_challenge')) return json(pcProof.issue(body));
      assert.ok(url.endsWith('/api/account/register'));
      pcProof.verify(body, 'new@rim-borso.ru');
      return json({ ok: true, pending: true, request_id: 'synthetic-request' }, 202);
    };
    const gate = await net.accountRegistrationGate(SERVER, 'new@rim-borso.ru');
    assert.equal(gate.ok, true); assert.equal(gate.data.allowed, true);
    const registered = await net.accountRegister(SERVER, 'new@rim-borso.ru', 'new-user', 'Synthetic123!');
    assert.equal(registered.ok, true); assert.equal(registered.data.request_id, 'synthetic-request');
    assert.equal(store.readFieldToken(), previous);
  });

  await run('401: any refused computer token is wiped and reported as revoked', async () => {
    for (const [label, reply] of [['device_legacy', () => json({ error: 'device_legacy' }, 401)], ['plain auth', () => new Response('auth', { status: 401 })]]) {
      signedIn('probe-token-1'); store.cachePut(cacheKey('GET', '/api/manager/portfolio', 'probe-token-1'), { private: 'synthetic screen' });
      const before = notifications; answer = reply;
      const r = await net.call('GET', '/api/manager/portfolio');
      console.log(`  401 ${label}: ` + show(r));
      assert.equal(r.kind, 'revoked'); assert.equal(r.status, 401); assert.equal(r.text, net.REVOKED);
      assert.equal(store.readToken(), '', 'a dead token must not stay on disk');
      assert.equal(store.readSettings().device, undefined); assert.equal(store.readSettings().server, SERVER, 'the entry screen still knows the server');
      assert.equal(store.cacheGet(cacheKey('GET', '/api/manager/portfolio', 'probe-token-1')), null, 'screens of the closed entry are not kept');
      assert.equal(notifications, before + 1, 'the page is told once');
    }
  });
  await run('401: self-service account paths keep their own meaning', async () => {
    signedIn(); answer = () => new Response('auth', { status: 401 });
    const sessions = await net.call('GET', '/api/account/sessions');
    const password = await net.call('POST', '/api/account/password', undefined, { username: 'synthetic', current: 'old', new: 'new12345' });
    console.log('  401 account sessions: ' + show(sessions));
    assert.equal(sessions.kind, 'forbidden'); assert.match(sessions.text, /нет подтверждённой учётки/);
    assert.equal(password.kind, 'forbidden');
    assert.equal(store.readToken(), 'probe-token-1', 'a link entry without an account is still a working manager entry');
  });
  await run('body: a gateway page is an error and does not touch the screen cache', async () => {
    signedIn(); answer = async () => json({ ok: true, screen: 'good' });
    assert.equal((await net.call('GET', '/api/manager/portfolio')).data.screen, 'good');
    answer = async () => page();
    const r = await net.call('GET', '/api/manager/portfolio');
    console.log('  200 with an HTML body: ' + show(r));
    assert.equal(r.ok, false, 'an HTML page is not data'); assert.equal(r.status, 502); assert.equal(r.kind, 'server'); assert.match(r.text, /шлюз|страница/);
    assert.equal(store.cacheGet(cacheKey('GET', '/api/manager/portfolio', 'probe-token-1')).data.screen, 'good', 'the offline copy of the screen survives');
    answer = async () => new Response('', { status: 200 });
    const empty = await net.call('GET', '/api/manager/portfolio');
    console.log('  200 with an empty body: ' + show(empty));
    assert.equal(empty.ok, false); assert.equal(empty.status, 502);
  });
  await run('body: a real JSON null stays empty data, as before', async () => {
    signedIn(); answer = async () => new Response('null', { status: 200, headers: { 'Content-Type': 'application/json' } });
    const r = await net.call('GET', '/api/manager/portfolio');
    console.log('  200 with a JSON null body: ' + show(r));
    assert.equal(r.ok, true); assert.equal(r.data, null);
    assert.equal(JSON.stringify(store.cacheGet(cacheKey('GET', '/api/manager/portfolio', 'probe-token-1')).data), 'null');
  });
  await run('path: the allow list is checked on the normalised address', async () => {
    signedIn(); asked.length = 0; answer = async () => json({ ok: true });
    for (const p of ['/api/manager/../../api/bootstrap', '/api/control/../../admin/devices.json', '/api/manager/%2e%2e/%2e%2e/api/bootstrap',
      '/api/manager/..\\..\\api/bootstrap', '/api/manager/./x', '/api/manager/x/..', '/api/bootstrap/../manager/portfolio', '//other.invalid/api/manager/x',
      '/api/admin', 'api/manager/x', '/api/managerx/y']) {
      const r = await net.call('GET', p);
      if (r.ok || r.text !== 'запрещённый путь') { console.log('  path ' + JSON.stringify(p) + ': ' + show(r)); assert.fail(JSON.stringify(p) + ' left the allow list'); }
    }
    assert.equal(asked.length, 0, 'nothing is sent with the token for a refused path');
    for (const [method, p] of [['GET', '/api/manager/person'], ['GET', '/api/control/overview'], ['GET', '/api/manager/a.b/c'], ['GET', '/api/manager/x.y'],
      ['GET', '/api/account/sessions'], ['POST', '/api/account/password']]) {
      const r = await net.call(method, p);
      if (!r.ok) { console.log('  path ' + method + ' ' + p + ': ' + show(r)); assert.fail(method + ' ' + p + ' is an allowed path'); }
    }
    console.log('  9 refused paths sent 0 requests; 6 allowed paths answered 200');
  });
  const failed = results.filter(r => !r).length;
  console.log(`${failed ? 'FAILED' : 'Network authority passed'}: ${results.length - failed}/${results.length}` +
    `${process.env.HARD_NET_SOURCE ? ' against ' + sources : ''}. A 404 of one entity, a refused PC check, a dead token, a gateway page and «..» paths are reported truthfully.`);
  process.exitCode = failed ? 1 : 0;
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  const resolved = fs.realpathSync(temp);
  assert.ok(resolved.startsWith(fs.realpathSync(base) + path.sep));
  fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 30, retryDelay: 200 });
});
