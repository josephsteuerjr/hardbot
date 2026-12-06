"""Opening the app through the service worker: a cached whole shell is served at
once and refreshed in the background; only a whole shell is ever cached; API
answers are never touched."""
import json
import pathlib
import subprocess

MINIAPP = pathlib.Path(__file__).resolve().parents[1] / 'server/miniapp'

SCRIPT = r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const source=fs.readFileSync(process.argv[1],'utf8');
const WHOLE='<!DOCTYPE html><html><body><script>async function boot(){}</script></body></html>\n';  // целая оболочка
const FRESH='<!DOCTYPE html><html><body><script>async function boot(){/* new */}</script></body></html>';
const TRUNC='<!DOCTYPE html><html><body><script>async function boot(){}</scr';                // оборванный поток
const PORTAL='<html><form>Sign in to the network</form></html>';                              // чужая страница
const shell=text=>new Response(text,{status:200,headers:{'content-type':'text/html; charset=utf-8'}});
async function run(opts){
 const o=Object.assign({mode:'success',cached:WHOLE,path:'/',net:WHOLE,refresh:false},opts);
 const handlers={},result={writes:0,fetches:0,background:null,timers:[]};
 const hit=o.cached?shell(o.cached):undefined;
 const ctx={URL,AbortController,Promise,Headers,Response,Date,
  self:{location:{origin:'https://example.test'},addEventListener:(k,f)=>handlers[k]=f},
  caches:{open:async()=>({match:async key=>{assert.equal(key,'/');return hit;},put:async()=>{result.writes++;}})},
  setTimeout:(fn,ms)=>{result.timers.push(ms);return setTimeout(fn,0)},clearTimeout,
  fetch:async(req,opts)=>{result.fetches++;assert.equal(opts.cache,'no-store');
   if(o.mode==='hang'){await new Promise((_,reject)=>opts.signal.addEventListener('abort',()=>reject(Error('timeout'))));}
   if(o.mode==='failure')throw Error('offline');
   if(o.mode==='server-error')return new Response('bad gateway',{status:502});
   return shell(o.net);}
 };
 vm.runInNewContext(source,ctx);
 if(o.refresh)handlers.message({data:{type:'SHELL_REFRESH'}});
 let response;
 handlers.fetch({request:{method:'GET',mode:'navigate',url:'https://example.test'+o.path},
   respondWith:p=>{response=p;},waitUntil:p=>{result.background=p;}});
 if(response){try{result.response=await response;}catch(e){result.rejected=true;}}
 result.text=result.response?await result.response.text():null;
 if(result.background)await result.background;      // фоновое обновление досмотрено до конца
 return result;
}
(async()=>{
 // 1. Оболочка в кэше: страницу отдаём сразу, свежую копию тянем фоном и кладём в кэш.
 const swr=await run({net:FRESH});assert.equal(swr.text,WHOLE);assert.equal(swr.fetches,1);assert.equal(swr.writes,1);
 // 2. Сеть молчит или ошибается — страница всё равно открыта, в кэше остаётся рабочая копия.
 for(const mode of ['hang','failure','server-error']){const r=await run({mode});assert.equal(r.text,WHOLE);assert.equal(r.writes,0);}
 // 3. Сеть отдала оборванный поток или чужую страницу — кэш не меняется.
 for(const net of [TRUNC,PORTAL]){const r=await run({net});assert.equal(r.text,WHOLE);assert.equal(r.writes,0);}
 // 4. В кэше лежит обрывок — это не кэш: идём в сеть и отдаём целое.
 const broken=await run({cached:TRUNC,net:FRESH});assert.equal(broken.text,FRESH);assert.equal(broken.writes,1);
 // 5. «Обновить» (SHELL_REFRESH): эта навигация идёт через сеть; оборванный поток странице не отдаём.
 const upd=await run({refresh:true,net:FRESH});assert.equal(upd.text,FRESH);assert.equal(upd.writes,1);
 const updBroken=await run({refresh:true,net:TRUNC});assert.equal(updBroken.text,WHOLE);assert.equal(updBroken.writes,0);
 // 6. Оболочки в кэше нет — сеть, как без service worker; в кэш кладём только целую копию.
 const cold=await run({cached:null,net:FRESH});assert.equal(cold.text,FRESH);assert.equal(cold.writes,1);
 for(const net of [TRUNC,PORTAL]){const r=await run({cached:null,net});assert.equal(r.text,net);assert.equal(r.writes,0);}
 // 7. Ни кэша, ни сети — честный отказ; таймеров короче 5 с нет (тело больше не рвётся).
 const dead=await run({cached:null,mode:'failure'});assert.equal(dead.rejected,true);
 for(const r of [swr,cold]){assert.ok(r.timers.every(ms=>ms>5000),'short timer '+r.timers);}
 // 8. Оба адреса приложения; данные и админ-API service worker не трогает.
 for(const path of ['/mobile','/mobile/'])assert.equal((await run({mode:'failure',path})).text,WHOLE);
 for(const path of ['/api/bootstrap','/admin/accounts.json','/version.json','/tiles/raster/10/1/1.png'])
  assert.equal((await run({path})).fetches,0);
 console.log(JSON.stringify({ok:true}));
})().catch(e=>{console.error(e);process.exit(1)});
'''


def test_navigation_serves_the_cached_shell_and_caches_only_a_whole_one():
    result = subprocess.run(['node', '-e', SCRIPT, str(MINIAPP / 'sw.js')],
                            capture_output=True, text=True, encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['ok']


def test_the_mobile_scope_worker_is_the_same_script():
    """Рабочий шлюз отдаёт PWA на / и на /mobile/; вторая область — своя копия sw.js.
    Копии расходились молча: проверка одного файла не покрывала вторую."""
    assert (MINIAPP / 'sw.js').read_bytes() == (MINIAPP / 'sw-fe98593ccfd73db7.js').read_bytes()
