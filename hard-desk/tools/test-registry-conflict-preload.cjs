// Synthetic python side for test-registry-conflict.cjs: one call went to two contracts of a client with
// different office corrections; the preview refuses until the request names the value to write.
window.__errors=[];window.__requests=[];
window.addEventListener('error',e=>window.__errors.push(String(e.error||e.message)));
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
const book={caption:'Synthetic registry',profile:'both',employees:[{key:'synthetic',name:'Synthetic employee',note:'Synthetic counts',file_count:3,db_count:2,in_db:true}],selected:['synthetic']};
// The server names a call by a JSON string (db.office_call_key); the screen carries it back untouched.
const call=JSON.stringify(['Synthetic employee','2026-12-05 10:00',['synthetic-person']]);
const conflict={error:'В файле разные офисные исправления одного звонка у договоров одного клиента: разберите конфликт до импорта.',apply:'Применить импорт',
  conflicts:[{call,field:'status',title:'Статус звонка СОФТ',client:'Synthetic client',birth_date:'',call_at:'05.12 10:00',
    variants:[{contract_id:'K-1',value:'Договорился'},{contract_id:'K-2',value:'Отказ'}]}]};
const resolved=body=>(body.office_choices||[]).some(x=>JSON.stringify(x.call)===JSON.stringify(call)&&x.field==='status'&&x.winner==='K-2');
window.hard={win(){},on(){},pick:async()=> 'C:/synthetic/registry.xlsb',local:async(path,body={})=>{
 window.__requests.push({path,body});
 if(path==='/reg/pick'){window.__lastResult={...book};return {ok:true,data:{job:'synthetic-pick'}};}
 if(path==='/reg/state')return {ok:true,data:book};
 if(path==='/reg/select')return {ok:true,data:{...book}};
 if(path==='/reg/preview'){const result=resolved(body)?{pairs:[['Строк',3]],notes:[],apply:'Применить импорт',unassigned:0}:conflict;window.__lastResult=result;return {ok:true,data:{job:'synthetic-preview'}};}
 if(path==='/reg/apply'){const result=resolved(body)?{pairs:[['Синтетических строк записано',3]],notes:[],toast:'Импорт выполнен'}:{error:'Проверьте конфликты (без записи)'};window.__lastResult=result;return {ok:true,data:{job:'synthetic-apply'}};}
 if(path==='/job')return {ok:true,data:{state:'done',log:[],result:window.__lastResult||null,error:null}};
 throw Error('Unexpected fixture route '+path);
}};
