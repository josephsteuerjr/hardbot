// Synthetic recovery transactions: backup identity, reset scope and unsent-work retention.
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm');
const esbuild=require('esbuild');
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'hard-recovery-unit-'));
const built=esbuild.buildSync({entryPoints:[path.join(__dirname,'../src/setup/recovery.ts')],bundle:true,platform:'node',format:'cjs',write:false}).outputFiles[0].text;
const m={exports:{}};vm.runInNewContext(built,{module:m,exports:m.exports,require,Buffer,process,console,URL,TextDecoder,TextEncoder});
const recovery=m.exports,decrypt=b=>b.toString('utf8');
const write=(dir,name,value)=>{fs.mkdirSync(dir,{recursive:true});fs.writeFileSync(path.join(dir,name),value);};
try{
  const profile=path.join(temp,'field'),root=path.join(temp,'backups');
  write(profile,'settings.json',JSON.stringify({fieldServer:'https://synthetic.invalid',fieldDevice:{id:1,name:'PC',telegram_id:101,username:'old',loginChannel:'public'},device:{username:'stale'},theme:'light'}));
  write(profile,'field.key','old-token');write(profile,'device.key','stale-manager');write(profile,'crm-account.bin','legacy');write(profile,'transition-account.bin','legacy');
  write(profile,'enroll-'+ 'a'.repeat(64)+'.bin','enroll');write(profile,'pc-identity.bin','computer-key');
  write(profile,'cache','');
  fs.rmSync(path.join(profile,'cache'),{force:true});fs.mkdirSync(path.join(profile,'cache'));write(path.join(profile,'cache'),'private.bin','cached');
  const queue=JSON.stringify({owner:'synthetic-owner',entries:[{body:{op_id:'unsent'}}]});write(profile,'calls-pending.bin',queue);
  const draft='draft-'+'b'.repeat(64)+'.bin';write(profile,draft,JSON.stringify({fields:{comment:'unsent'}}));
  const result=recovery.backupAndReset(profile,'soft',root,decrypt);
  assert.equal(result.keptWork,true);assert.ok(fs.existsSync(path.join(result.backup,'receipt.json')));
  const settings=JSON.parse(fs.readFileSync(path.join(profile,'settings.json'),'utf8'));
  assert.deepEqual(settings,{fieldServer:'https://synthetic.invalid',fieldDevice:{id:1,name:'PC',telegram_id:101},theme:'light'});
  for(const name of ['field.key','device.key','crm-account.bin','transition-account.bin'])assert.equal(fs.existsSync(path.join(profile,name)),false);
  assert.equal(fs.existsSync(path.join(profile,'cache')),false);assert.equal(fs.readFileSync(path.join(profile,'calls-pending.bin'),'utf8'),queue);
  assert.equal(fs.readFileSync(path.join(profile,'pc-identity.bin'),'utf8'),'computer-key');
  assert.equal(fs.readFileSync(path.join(result.backup,'profile','field.key'),'utf8'),'old-token');
  assert.equal(JSON.parse(fs.readFileSync(path.join(result.backup,'profile','settings.json'),'utf8')).fieldDevice.username,'old');

  const manager=path.join(temp,'manager');write(manager,'settings.json',JSON.stringify({server:'https://synthetic.invalid',device:{username:'old-manager'},theme:'dark'}));
  write(manager,'device.key','token');const clean=recovery.backupAndReset(manager,'manager',root,decrypt);
  assert.equal(clean.keptWork,false);assert.equal(fs.existsSync(path.join(manager,'device.key')),false);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(manager,'settings.json'),'utf8')),{server:'https://synthetic.invalid',theme:'dark'});

  const broken=path.join(temp,'broken');write(broken,'settings.json',JSON.stringify({fieldDevice:{telegram_id:101},other:'kept'}));
  write(broken,'field.key','token');write(broken,'calls-pending.bin','not-json');
  assert.throws(()=>recovery.backupAndReset(broken,'hard',root,decrypt));
  assert.equal(fs.readFileSync(path.join(broken,'field.key'),'utf8'),'token');
  assert.equal(JSON.parse(fs.readFileSync(path.join(broken,'settings.json'),'utf8')).other,'kept');

  const unknown=path.join(temp,'unknown-owner');write(unknown,'settings.json',JSON.stringify({fieldServer:'https://synthetic.invalid'}));
  write(unknown,'calls-pending.bin',queue);write(unknown,'field.key','token');
  assert.throws(()=>recovery.backupAndReset(unknown,'hard',root,decrypt),/владелец/);
  assert.equal(fs.readFileSync(path.join(unknown,'field.key'),'utf8'),'token');
  console.log('Recovery unit checks passed: verified backup, stale login reset, UID/work retention, manager reset and fail-closed damage.');
}finally{fs.rmSync(temp,{recursive:true,force:true});}
