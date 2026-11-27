// Saved 3.4.7 Windows login against isolated CRM and primary route fixtures.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const childProcess = require('node:child_process');
const {app, BrowserWindow, dialog, net} = require('electron');

const qa = process.env.HARD_CRM_QA_ROOT;
assert(qa, 'Explicit isolated QA root required');
const desk = path.resolve(__dirname, '..');
app.getVersion = () => JSON.parse(fs.readFileSync(path.join(desk,'package.json'))).version;
const userData = path.join(qa, 'profile');
process.env.HARD_USER_DATA = userData;
process.env.HARD_CRM_SOURCE = path.dirname(desk);
process.env.LOCALAPPDATA = path.join(qa, 'local-app-data');
const profile = path.join(process.env.LOCALAPPDATA, 'Hard', 'manager', 'data');
fs.mkdirSync(profile, {recursive:true});
fs.mkdirSync(userData, {recursive:true});

const actor = 303;
const employee = '33333333-3333-4333-8333-333333333333';
const credential = 'synthetic-manager-account-for-owner-qa';
const origin = 'https://hard.rimborso.ru';
const crm = origin + '/crm-pilot';
const previousGrant = {grant_id:'manager-grant', actor_uid:actor, role:'manager', territory:'team', is_default:true, capabilities:['analytics','exchange']};
const ownerGrant = {grant_id:'owner-grant', actor_uid:actor, role:'owner', territory:'all', capabilities:['analytics','exchange','assign']};
const grants = [previousGrant, ownerGrant];
const account = {id:11, actor_uid:101, username:'qa-employee', employee:'QA Employee', role:'agent', status:'active', devices:[]};
const names = {portfolio:'Портфель', team:'Команда', exchange:'Обмен', connection:'Подключение',
  'manager-statistics':'Показатели команды', statistics:'Отчёты по реестру'};
const workspace = ids => ({schema_version:1, defaultModule:'portfolio', tree:ids.map(id => ({id, title:names[id], children:[]}))});
const context = grant => ({
  actor_uid:actor, employee_uuid:employee, role:grant.role, owner:grant.role==='owner', account_bound:true,
  team_id:'qa-team', grant_id:grant.grant_id, grants, access_model:2, policy_revision:4, capabilities:grant.capabilities,
  fields:[], dropdowns:{}, cohorts:[], staff:[{employee_uuid:employee, name:'QA Manager'}],
  active_workspace:workspace(grant.role==='owner'?Object.keys(names):['portfolio','team','connection']),
});
const seal = value => childProcess.execFileSync(path.join(desk,'installer/bin/process-check.exe'), ['seal'],
  {input:Buffer.from(value), windowsHide:true});
const tokenFor = grant => 'crm1.' + (grant===ownerGrant?'O':'M').repeat(180);
const record = grant => ({
  token:tokenFor(grant), expires_at:Math.floor(Date.now()/1000)+1800, employee_uuid:employee, actor_uid:actor,
  access_model:2, policy_revision:4, grant_id:grant.grant_id, grants,
  source:'manager', fingerprint:crypto.createHash('sha256').update(fs.readFileSync(path.join(profile,'device.key'))).digest('hex'),
});
if (!fs.existsSync(path.join(userData, 'settings.json'))) {
  fs.writeFileSync(path.join(profile,'settings.json'), JSON.stringify({server:origin}));
  fs.writeFileSync(path.join(profile,'device.key'), seal(credential));
  fs.writeFileSync(path.join(userData,'settings.json'), JSON.stringify({
    crmConnection:{mode:'remote',server:crm,role:'manager',source:'manager',auth:'existing-login'},
    crmLast:{origin:crm,role:'manager',owner:'old-workspace',context:context(previousGrant)},
  }));
  fs.writeFileSync(path.join(userData,'crm-shared-session.bin'),
    Buffer.concat([Buffer.from('CRM-DPAPI-1\n'), seal(JSON.stringify(record(previousGrant)))]));
}

let preferred = 0;
const realFetch = net.fetch.bind(net);
net.fetch = async (url, init={}) => {
  if (!String(url).startsWith('https:')) return realFetch(url, init);
  const target = new URL(url);
  assert.equal(target.origin, origin);
  const route = target.pathname;
  if (route.endsWith('/auth/exchange')) {
    assert.equal(init.headers['X-Pult-Token'], credential);
    const chooseOwner = init.headers['X-CRM-Workspace'] === 'owner';
    if (chooseOwner) preferred++;
    const grant = init.headers['X-CRM-Grant']
      ? grants.find(item => item.grant_id === init.headers['X-CRM-Grant'])
      : chooseOwner ? ownerGrant : previousGrant;
    assert(grant);
    return Response.json({ok:true, ...record(grant)}, {headers:{'X-CRM-Namespace':'crm-shared-pilot-v1'}});
  }
  if (route.endsWith('/context'))
    return Response.json(context(init.headers.Authorization==='Bearer '+tokenFor(ownerGrant)?ownerGrant:previousGrant));
  if (route.startsWith('/api/manager/')) {
    assert.equal(init.headers['X-Pult-Token'], credential);
    if (route.endsWith('/device/me')) return Response.json({subject:{type:'manager',actor_uid:actor}});
    if (route.endsWith('/team')) return Response.json({ok:true,employees:[
      {employee_id:11, account_id:account.id, employee:account.employee, account},
    ]});
  }
  if (route.endsWith('/portfolio'))
    return Response.json({people:[],total_people:0,total_contracts:0,truncated:false});
  if (route.endsWith('/anchor'))
    return Response.json({anchor_id:crypto.randomUUID(),installation_id:'synthetic-installation',server_at:new Date().toISOString()});
  if (route.endsWith('/grant-catalog')) return Response.json({ok:true, actors:[], roles:[], employees:[]});
  return Response.json({error:'fixture_route', text:route}, {status:404});
};

let primaryRequests = 0;
const primary = http.createServer((request, response) => {
  response.setHeader('Content-Type', 'application/json; charset=utf-8');
  if (request.headers['x-pult-token']!==credential || request.headers['x-device-token']) {
    response.writeHead(403);
    response.end(JSON.stringify({error:'account_admin_access_denied'}));
    return;
  }
  primaryRequests++;
  if (request.url==='/admin/accounts.json') response.end(JSON.stringify({ok:true,accounts:[account]}));
  else {
    response.writeHead(404);
    response.end(JSON.stringify({error:'fixture_route'}));
  }
});

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(condition, explanation) {
  for (let i=0; i<300; i++) {
    if (await condition()) return;
    await pause(100);
  }
  throw Error('Timeout: ' + explanation);
}
dialog.showErrorBox = (title, message) => {
  fs.writeFileSync(path.join(qa,'startup-error.txt'), title+'\n'+message);
  app.exit(1);
};

(async () => {
  try {
    await new Promise(resolve => primary.listen(0, '127.0.0.1', resolve));
    const spawn = childProcess.spawn;
    childProcess.spawn = (program, args, options) => {
      const child = spawn(program, args, options);
      if (args.includes('--crm-analyst')) {
        const end = child.stdin.end.bind(child.stdin);
        child.stdin.end = value => {
          const binding = JSON.parse(value);
          assert.equal(binding.url, origin);
          return end(JSON.stringify({...binding, url:'http://127.0.0.1:'+primary.address().port})+'\n');
        };
      }
      return child;
    };

    require(path.join(desk,'out/main.js'));
    await app.whenReady();
    let win;
    await until(() => win=BrowserWindow.getAllWindows().find(w => w.webContents.getURL()==='hard://app/index.html'), 'CRM window');
    win.webContents.setBackgroundThrottling(false);
    const js = code => win.webContents.executeJavaScript(code, true);
    await until(() => js('window.crm?.state().then(s=>!!s.context)'), 'saved context');
    const state = await js('window.crm.state()');
    assert.equal(state.context.role, 'owner');
    assert.equal(state.context.grant_id, ownerGrant.grant_id);
    assert.equal(state.connection.source, 'manager');
    assert.equal(preferred, 1);

    const click = selector => js('document.querySelector('+JSON.stringify(selector)+').click()');
    const exists = selector => js('!!document.querySelector('+JSON.stringify(selector)+')');
    await until(() => exists('nav [data-section=team]'), 'owner menu');
    const labels = await js('[...document.querySelectorAll("nav [data-section*=statistics]")].map(b=>b.innerText)');
    assert.deepEqual(labels.sort(), [names.statistics, names['manager-statistics']].sort());
    await click('nav [data-section=team]');
    await until(() => exists('[data-team-tab=access]'), 'team access');
    await click('[data-team-tab=access]');
    await until(() => js('document.querySelector("#team-list")?.textContent.includes("qa-employee")'), 'linked account in Team');
    const team = await js('window.crm.api("GET","manager-access",undefined,{resource:"team"})');
    assert(team.ok && team.data.employees.some(item => item.account?.username === account.username), JSON.stringify(team));
    await click('nav [data-section=exchange]');
    await until(() => exists('[data-analyst-tab=files]'), 'import and exchange');
    await click('[data-analyst-tab=enrich]');
    await until(() => js('!!document.querySelector("[data-delivery-queue]")?.dataset.signature'), 'queue status');
    assert.equal(await js('document.querySelectorAll("[data-delivery-queue] .err").length'), 0);
    const result = await js('window.crm.state().then(s=>window.crm.admin("local",["/admin",{method:"GET",path:"/admin/accounts.json"}],s.owner))');
    assert(result.ok, JSON.stringify(result));
    assert(primaryRequests >= 2, 'Team and the admin request share the confirmed account credential');
    await click('[data-analyst-tab=mail]');
    await until(() => exists('#m-time'), 'mail form');
    assert.equal(await js('window.crm.state().then(s=>s.context.grant_id)'), ownerGrant.grant_id);
    fs.writeFileSync(path.join(qa,'RESULT.json'), JSON.stringify({passed:true, usedSavedCredential:true, teamAccounts:true, exchangeQueue:true, mailForm:true}));
    primary.close();
    app.quit();
  } catch (error) {
    fs.writeFileSync(path.join(qa,'FAIL.txt'), error.stack || String(error));
    console.error(error);
    primary.close();
    app.exit(1);
  }
})();