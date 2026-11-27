const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {buildSync} = require('esbuild');

const pathToLive = path.resolve(__dirname, '../src/main/crm-live.ts');
const bundle = buildSync({entryPoints:[pathToLive], bundle:true, write:false, platform:'node', format:'cjs'}).outputFiles[0].text;
function harness() {
  let milliseconds=0, id=0, mode='idle', account='alice';
  const timers=new Map(), calls=[], events=[];
  const old=new Map();
  let answer=async (_cursor)=>({ok:true,status:200,data:{cursor:{assignments:1,facts:0},dirty:false}});
  const stub={exports:{}};
  vm.runInNewContext(bundle,{module:stub,exports:stub.exports,Math:Object.assign(Object.create(Math),{random:()=>0}),
    Date:class extends Date { static now(){return milliseconds;} },
    setTimeout:(run,delay)=>{timers.set(++id,{run,at:milliseconds+delay});return id;},
    clearTimeout:timer=>timers.delete(timer)});
  const live=new stub.exports.CrmLive(async(cursor)=>{calls.push([milliseconds,account]);return answer(cursor);},()=>account,
    key=>old.get(key),(key,cursor)=>old.set(key,cursor),event=>events.push(event),()=>mode);
  async function advance(delta){
    const end=milliseconds+delta;
    for(;;){
      const next=[...timers.entries()].sort((a,b)=>a[1].at-b[1].at)[0];
      if(!next||next[1].at>end)break;
      timers.delete(next[0]);milliseconds=next[1].at;void next[1].run();
      await new Promise(setImmediate);
    }
    milliseconds=end;
  }
  return {live,advance,calls,events,mode:value=>{mode=value;live.wake?.();},
    answer:value=>answer=value,account:value=>account=value};
}
(async()=>{
  const h=harness();
  h.live.start();
  await h.advance(60_000);
  assert.equal(h.calls.length,7,'an idle workspace uses a roughly ten-second cadence');
  const idleCalls=h.calls.length;
  h.mode('paused');
  await h.advance(60_000);
  assert.equal(h.calls.length,idleCalls,'a hidden workspace does not poll');
  h.mode('active');h.live.wake();h.live.wake();
  await h.advance(100);
  assert.equal(h.calls.length,idleCalls+1,'returning to the window requests one check');
  await h.advance(2200);
  assert.equal(h.calls.length,idleCalls+2,'work brings the cadence back to about two seconds');

  const network=harness();
  network.mode('active');network.answer(async()=>({ok:false,status:0}));
  network.live.start();await network.advance(14_000);
  assert.equal(network.calls.length,3,'network errors back off');
  network.answer(async()=>({ok:false,status:403}));
  network.live.wake();await network.advance(100);
  const denied=network.calls.length;
  network.live.wake();await network.advance(60_000);
  assert.equal(network.calls.length,denied,'activity alone must not retry denied authority');
  network.answer(async()=>({ok:true,status:200,data:{cursor:{assignments:0,facts:0},dirty:false}}));
  network.live.start();await network.advance(100);
  assert.equal(network.calls.length,denied+1,'a newly confirmed authority resumes polling');

  const switcher=harness();
  let release;
  switcher.answer(async()=>new Promise(resolve=>{release=resolve;}));
  switcher.live.start();await switcher.advance(100);
  switcher.account('boris');switcher.live.start();
  await switcher.advance(100);
  assert.equal(switcher.calls.length,1,'checks do not overlap across changes of authority');
  switcher.answer(async()=>({ok:true,status:200,data:{cursor:{assignments:1,facts:2},dirty:false}}));
  release({ok:true,status:200,data:{cursor:{assignments:99,facts:99},dirty:true}});
  await new Promise(setImmediate);
  await switcher.advance(100);
  assert.equal(switcher.calls.length,2);
  assert.equal(switcher.events.filter(event=>event.dirty).length,0,'a late response belongs to the original scope');
  console.log('CRM polling cadence, wake, backoff, revocation and scope isolation verified');
})().catch(error=>{console.error(error);process.exitCode=1;});