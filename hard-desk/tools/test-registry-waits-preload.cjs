// Synthetic python side for test-registry-waits.cjs: two books wait — one is still open in Excel,
// the other is free; «write now» and «do not write» remove their book from the list. The «not written»
// block holds an evicted book and a book written without its delivery ledger (the server was down).
window.__errors=[];window.__requests=[];
window.addEventListener('error',e=>window.__errors.push(String(e.error||e.message)));
window.addEventListener('unhandledrejection',e=>window.__errors.push(String(e.reason)));
const book={caption:'Synthetic registry',profile:'both',employees:[{key:'synthetic',name:'Synthetic employee',note:'Synthetic counts',file_count:3,db_count:2,in_db:true}],selected:['synthetic']};
let waits=[{id:7,employee:'Synthetic employee',file:'Synthetic employee.xlsb',busy:true,owner:'SYNTHETIC-OWNER',attempts:3,retry_in:0,last_reason:'',at:'2026-12-06T10:00:00'},
           {id:8,employee:'Synthetic employee',file:'Synthetic employee (2).xlsb',busy:false,owner:'',attempts:1,retry_in:0,last_reason:'',at:'2026-12-06T10:05:00'}];
let lost=[{id:10,employee:'Synthetic employee',file:'Synthetic lost.xlsb',reason:'Лист ожидания переполнен: книга не была записана',advice:'',at:1},
          {id:11,employee:'Synthetic employee',file:'Synthetic unsent.xlsb',reason:'Книга дописана, но реестр доставленного на сервер не отправлен — историю доставки на сервере не видно. Отправьте его кнопкой «Отправить реестр доставки». (Сервер недоступен)',advice:'replay',at:2}];
let jobResult=null;
window.__addWait=(w)=>{waits.push(w)};
window.hard={win(){},on(){},pick:async()=>'',local:async(path,body={})=>{
 window.__requests.push({path,body});
 if(path==='/reg/state')return {ok:true,data:book};
 if(path==='/reg/period')return {ok:true,data:{from:'',to:''}};
 if(path==='/enr/state')return {ok:true,data:{base:'C:/synthetic',since:'',until:'',writes:true,conflict_columns:[],decision_hint:'',decision_labels:{file:'Как в книге',server:'Сервер'},whole_title:'',whole_text:''}};
 if(path==='/enr/waits')return {ok:true,data:{waits:waits.map(x=>({...x})),lost:lost.map(x=>({...x}))}};
 if(path==='/enr/wait-now'){if(!waits.some(x=>x.id===body.id&&x.busy))waits=waits.filter(x=>x.id!==body.id);return {ok:true,data:{ok:true}};}
 if(path==='/enr/wait-forget'){waits=waits.filter(x=>x.id!==body.id);return {ok:true,data:{ok:true}};}
 if(path==='/enr/replay'){lost=lost.filter(x=>x.id!==body.id);jobResult={toast:'Реестр доставленного отправлен: записано 3'};return {ok:true,data:{job:'synthetic-replay'}};}
 if(path==='/enr/lost-forget'){lost=[];return {ok:true,data:{ok:true,hidden:2}};}
 if(path==='/job')return {ok:true,data:{state:'done',log:[],result:jobResult,error:null}};
 throw Error('Unexpected fixture route '+path);
}};
