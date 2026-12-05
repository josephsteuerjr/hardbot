const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),os=require('node:os'),vm=require('node:vm');
const {buildSync}=require('esbuild');
function load(name,required=require){const text=buildSync({entryPoints:[path.join(__dirname,'../src/main',name)],bundle:true,platform:'node',format:'cjs',write:false}).outputFiles[0].text;const m={exports:{}};vm.runInNewContext(text,{module:m,exports:m.exports,require:required,Buffer,process,__dirname:path.join(__dirname,'../out')});return m.exports;}
const {discoverProfiles,profilesAt}=load('profile-discovery.ts'),{migrateData,importData}=load('migration.ts');
const root=fs.mkdtempSync(path.join(os.tmpdir(),'hard-discovery-test-'));
function fixture(dir,uid=101){fs.mkdirSync(dir,{recursive:true});fs.writeFileSync(path.join(dir,'settings.json'),JSON.stringify({fieldServer:'https://synthetic.invalid',fieldDevice:{id:uid,telegram_id:uid,employee:'Synthetic employee'},theme:'light'}));fs.writeFileSync(path.join(dir,'field.key'),'Synthetic encrypted identity '+uid);fs.writeFileSync(path.join(dir,'calls-pending.bin'),'Synthetic durable work '+uid);}
try{
 const home=path.join(root,'home'),roaming=path.join(root,'Roaming'),desktop=path.join(home,'Desktop');fs.mkdirSync(roaming,{recursive:true});fs.mkdirSync(desktop,{recursive:true});
 const legacy=path.join(root,'arbitrary-folder','data');fixture(legacy);
 const link=path.join(desktop,'Софт — старая программа.lnk');fs.writeFileSync(link,'Synthetic link, never executed');
 const readShortcut=()=>({target:path.join(path.dirname(legacy),'renamed-program.exe')});
 assert.equal(profilesAt(link,'soft',readShortcut).some(p=>p.source===legacy),true);
 const found=discoverProfiles('soft',{appData:roaming,home,shortcuts:[desktop],readShortcut});assert.equal(found.some(p=>p.source===legacy),true);
 const target=path.join(root,'target');migrateData(target,roaming,'soft');assert.equal(JSON.parse(fs.readFileSync(path.join(target,'migration-v1.json'))).source,null);
 fs.mkdirSync(path.join(home,'Downloads'),{recursive:true});const later=path.join(home,'Downloads','Хард прежний','data');fixture(later);
 fs.writeFileSync(path.join(target,'settings.json'),JSON.stringify({theme:'dark'}));migrateData(target,roaming,'soft',{home});assert.equal(JSON.parse(fs.readFileSync(path.join(target,'settings.json'))).fieldDevice,undefined);
 // A completed automatic search cannot silently restore a logged-out identity.
 // The user's explicit migration still works when an old profile appears later.
 importData(later,target,'soft');assert.equal(JSON.parse(fs.readFileSync(path.join(target,'settings.json'))).fieldDevice.id,101);
 const protectedBytes=fs.readFileSync(path.join(target,'field.key'));migrateData(target,roaming,'soft',{home});assert.deepEqual(fs.readFileSync(path.join(target,'field.key')),protectedBytes);
 fs.unlinkSync(path.join(target,'field.key'));fs.writeFileSync(path.join(target,'settings.json'),JSON.stringify({theme:'dark'}));
 migrateData(target,roaming,'soft',{home});assert.equal(fs.existsSync(path.join(target,'field.key')),false);
 const other=path.join(roaming,'Хард-сотрудник');fixture(other,202);const malformed=path.join(roaming,'Хард');fs.mkdirSync(malformed);fs.writeFileSync(path.join(malformed,'settings.json'),'{broken');
 const ambiguous=path.join(root,'ambiguous');migrateData(ambiguous,roaming,'soft',{home});assert.equal(fs.existsSync(path.join(ambiguous,'field.key')),false);assert.equal(fs.existsSync(path.join(ambiguous,'migration-choice.json')),true);
 const rollback=path.join(root,'rollback');fs.mkdirSync(rollback);fs.writeFileSync(path.join(rollback,'settings.json'),'{}');fs.writeFileSync(path.join(rollback,'Local State'),'Original empty encryption profile');
 let failed=false;const fsStub={...fs,renameSync(a,b){if(!failed&&b===path.join(rollback,'settings.json')){failed=true;throw new Error('Synthetic publish failure');}return fs.renameSync(a,b);}};
 const isolated=load('migration.ts',name=>name==='node:fs'?fsStub:require(name));assert.throws(()=>isolated.importData(later,rollback,'soft'));
 assert.equal(fs.readFileSync(path.join(rollback,'settings.json'),'utf8'),'{}');assert.equal(fs.readFileSync(path.join(rollback,'Local State'),'utf8'),'Original empty encryption profile');assert.equal(fs.existsSync(path.join(rollback,'field.key')),false);
 assert.equal(JSON.parse(fs.readFileSync(path.join(later,'settings.json'))).fieldDevice.id,101);
 // Аналитик: ключ компьютера пульта (Ed25519 под DPAPI своего пользователя Windows) едет вместе с настройками
 // в ту же папку — иначе питон-сторона выпустит новый ключ, и пульт станет для сервера новым устройством.
 // Ключ, который этот пользователь не раскрывает (принесён с другого компьютера), не берём: без файла
 // питон-сторона выпустит новый сама, а с чужим вход сломан. Помощник заменён заглушкой: protect копирует
 // настройки, unseal отказывает на посторонний ключ; настоящая шифрация — в test-migration-crypto.py.
 const keyName='analyst-pc-key.bin',helperCalls=[],renames=[];
 const childStub={execFileSync(file,args,options){helperCalls.push(args[0]);
  if(args[0]==='protect'){fs.copyFileSync(args[1],args[2]);return Buffer.alloc(0);}
  assert.equal(args[0],'unseal');assert.ok(options.input.length>0);assert.equal(options.stdio.join(','),'pipe,pipe,ignore');
  if(options.input.toString()==='Synthetic foreign key')throw new Error('Synthetic refusal of the helper');
  return Buffer.alloc(0);}};
 const recording={...fs,renameSync(a,b){renames.push(b);return fs.renameSync(a,b);}};
 const moved=load('migration.ts',name=>name==='node:child_process'?childStub:name==='node:fs'?recording:require(name));
 const pult=(dir,token,key)=>{fs.mkdirSync(dir,{recursive:true});fs.writeFileSync(path.join(dir,'backend-settings.json'),JSON.stringify({profiles:{Synthetic:{url:'https://synthetic.invalid',device_token:token}},active:'Synthetic'}));if(key)fs.writeFileSync(path.join(dir,keyName),key);};
 const source=path.join(root,'Старый пульт'),analyst=path.join(root,'analyst');pult(source,'synthetic-token','Synthetic computer key');
 moved.importData(source,analyst,'analyst');
 assert.equal(fs.readFileSync(path.join(analyst,keyName),'utf8'),'Synthetic computer key');assert.equal(fs.readFileSync(path.join(source,keyName),'utf8'),'Synthetic computer key');
 assert.ok(fs.readFileSync(path.join(analyst,'backend-settings.json'),'utf8').includes('synthetic-token'));
 assert.deepEqual(helperCalls,['protect','unseal']);assert.equal(renames.at(-1),path.join(analyst,'backend-settings.json'));assert.ok(renames.indexOf(path.join(analyst,keyName))<renames.length-1);
 // В новой папке уже мог лежать ключ неподключённого пульта — его сменяет перенесённый, прежний остаётся копией.
 const earlier=path.join(root,'analyst-earlier-key');fs.mkdirSync(earlier);fs.writeFileSync(path.join(earlier,keyName),'Key of an unbound pult');
 moved.importData(source,earlier,'analyst');
 assert.equal(fs.readFileSync(path.join(earlier,keyName),'utf8'),'Synthetic computer key');assert.equal(fs.readFileSync(path.join(earlier,keyName+'.before-migration'),'utf8'),'Key of an unbound pult');
 // Рядом с настройками нет ключа — в новой папке ничего лишнего не появляется, помощника о ключе не спрашивают.
 const bare=path.join(root,'Пульт без ключа'),bareTarget=path.join(root,'analyst-bare');pult(bare,'synthetic-token');helperCalls.length=0;
 moved.importData(bare,bareTarget,'analyst');
 assert.deepEqual(fs.readdirSync(bareTarget).sort(),['backend-settings.json','migration-v1.json']);assert.deepEqual(helperCalls,['protect']);
 // Чужой ключ помощник не раскрыл: настройки переехали, ключ не переносился и остался в прежней папке.
 const foreign=path.join(root,'Пульт с чужим ключом'),foreignTarget=path.join(root,'analyst-foreign');pult(foreign,'synthetic-token','Synthetic foreign key');
 moved.importData(foreign,foreignTarget,'analyst');
 assert.equal(fs.existsSync(path.join(foreignTarget,keyName)),false);assert.ok(fs.existsSync(path.join(foreignTarget,'backend-settings.json')));assert.equal(fs.readFileSync(path.join(foreign,keyName),'utf8'),'Synthetic foreign key');
 // Откат: настройки не опубликовались — принесённый ключ исчезает, а прежний ключ папки возвращается на место.
 const refusing=name=>name==='node:child_process'?childStub:name==='node:fs'?{...fs,renameSync(a,b){if(b.endsWith('backend-settings.json')&&b.startsWith(root))throw new Error('Synthetic publish failure');return fs.renameSync(a,b);}}:require(name);
 const rolled=load('migration.ts',refusing),was=path.join(root,'analyst-rollback'),fresh=path.join(root,'analyst-rollback-fresh');
 fs.mkdirSync(was);fs.writeFileSync(path.join(was,keyName),'Key of an unbound pult');
 assert.throws(()=>rolled.importData(source,was,'analyst'),/Synthetic publish failure/);
 assert.equal(fs.readFileSync(path.join(was,keyName),'utf8'),'Key of an unbound pult');assert.equal(fs.existsSync(path.join(was,'backend-settings.json')),false);
 assert.throws(()=>rolled.importData(source,fresh,'analyst'),/Synthetic publish failure/);
 assert.deepEqual(fs.readdirSync(fresh),[]);
 console.log('Profile discovery passed: folder/EXE/shortcut, explicit retry after empty search, no automatic restoration after logout, ambiguous identities, atomic rollback, analyst computer key moved, refused or rolled back with its settings.');
}finally{assert.ok(root.startsWith(path.join(os.tmpdir(),'hard-discovery-test-')));fs.rmSync(root,{recursive:true,force:true});}
