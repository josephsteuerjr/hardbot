// Network/cache concurrency against real transport and encrypted store; synthetic principals only.
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path'),vm=require('node:vm');
const esbuild=require('esbuild'),temp=fs.mkdtempSync(path.join(os.tmpdir(),'hard-read-revalidation-'));
let fetcher;
const electron={app:{getPath:()=>temp},safeStorage:{isEncryptionAvailable:()=>true,encryptString:s=>Buffer.from(s),decryptString:b=>b.toString()},session:{fromPartition:()=>({setProxy:async()=>{},fetch:(...args)=>fetcher(...args)})}};
function load(name){const code=esbuild.buildSync({entryPoints:[path.join(__dirname,'../src/main',name+'.ts')],bundle:true,platform:'node',format:'cjs',external:['electron'],define:{__HARD_PRODUCT__:'"manager"',__HARD_TRANSITION_ORIGIN__:'""'},write:false}).outputFiles[0].text;const m={exports:{}};vm.runInNewContext(code,{module:m,exports:m.exports,Buffer,Response,URLSearchParams,AbortController,setTimeout,clearTimeout,process:{env:{HARD_USER_DATA:temp}},require:n=>n==='electron'?electron:require(n)});return m.exports;}
const tick=()=>new Promise(r=>setTimeout(r,0));
(async()=>{try{
 const store=load('store'),net=load('net');store.writeSettings({server:'https://synthetic.invalid',fieldServer:'https://synthetic.invalid'});store.writeToken('manager');store.writeFieldToken('staff');
 for(const field of [false,true]){
  const call=(...args)=>field?net.callField(...args):net.call(...args),route=field?'/api/person':'/api/manager/person',who=field?'staff':'manager';
  // A 404 of ANOTHER entity. The staff application clears its whole screen cache there (its
  // portfolio changed), so the read is re-issued once. The manager pult does not treat one
  // missing person as a changed login any more: the legitimate read is delivered as answered.
  let release,reads=0;fetcher=async(url)=>{if(url.includes('MISSING'))return new Response('missing',{status:404});if(++reads===1)await new Promise(r=>release=r);return Response.json({ok:true,value:reads===1?'old':'fresh'});};
  const pending=call('GET',route,{rep:'VISIBLE'});await tick();await call('GET',route,{rep:'MISSING'});release();const result=await pending;
  assert.equal(result.ok,true,`${who} legitimate read became a false login error`);
  assert.equal(reads,field?2:1,`${who}: a 404 of another entity ${field?'clears the portfolio cache and re-issues the read once':'must not discard the read'}`);
  assert.equal(result.data.value,field?'fresh':'old');
  // A new authenticated denial must win over the old successful payload.
  reads=0;fetcher=async(url)=>{if(url.includes('MISSING'))return new Response('forbidden',{status:403});if(++reads===1){await new Promise(r=>release=r);return Response.json({ok:true,private:'old'});}return new Response('forbidden',{status:403});};
  const denied=call('GET',route,{rep:'VISIBLE'});await tick();await call('GET',route,{rep:'MISSING'});release();assert.equal((await denied).status,403);assert.equal(reads,2);
  fetcher=async()=>{throw new Error('offline');};assert.equal((await call('GET',route,{rep:'VISIBLE'})).ok,false,'invalidated payload revived offline');
  // Do not reissue a write, or any request for a replaced principal.
  let revision=0;
  for(const method of ['GET','POST']){reads=0;fetcher=async url=>{if(url.includes('MISSING'))return new Response('missing',{status:404});reads++;await new Promise(r=>release=r);return Response.json({ok:true});};const pending=call(method,route,{rep:'VISIBLE'},{note:'synthetic'});await tick();if(field)store.writeFieldToken('new-staff-'+ ++revision);else store.writeToken('new-manager-'+ ++revision);release();assert.equal((await pending).ok,false);assert.equal(reads,1);}
  // A write in flight across another entity's 404: the manager pult returns the answer the
  // server gave (the write is applied; a false 409 would invite a duplicate). The staff
  // application still reports its changed cache generation. Neither re-issues the write.
  reads=0;const write=call('POST',route,{rep:'VISIBLE'},{note:'synthetic'});await tick();await call('GET',route,{rep:'MISSING'});release();
  const written=await write;assert.equal(reads,1,'a write is never re-issued');
  assert.equal(written.ok,!field,field?'staff write across a 404 is not trusted':'manager write must keep the answer the server gave');
  // Cache churn is bounded, rather than an unending read loop.
  reads=0;fetcher=async url=>{if(url.includes('MISSING'))return new Response('missing',{status:404});reads++;await call('GET',route,{rep:'MISSING'});return Response.json({ok:true});};assert.equal((await call('GET',route,{rep:'VISIBLE'})).ok,!field);assert.equal(reads,field?2:1);
 }
 console.log('Read revalidation passed: manager/staff, 404 of another entity (manager read delivered, staff re-issued once), current 403 wins, no stale offline grant, replaced principal, no POST retry, bounded retry.');
}finally{fs.rmSync(temp,{recursive:true,force:true});}})().catch(e=>{console.error(e);process.exitCode=1;});
