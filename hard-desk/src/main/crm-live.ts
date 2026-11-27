import {WorkspacePoll,type PollMode} from '../workspace-poll';

/** Poll with the saved cursor for the confirmed workspace. Credentials stay in main. */
export class CrmLive {
  private readonly poll:WorkspacePoll;

  constructor(private send:(query:any)=>Promise<any>,private current:()=>string,
    private load:(owner:string)=>any,private save:(owner:string,cursor:any)=>void,
    private notify:(data:any)=>void,mode:()=>PollMode=()=> 'active') {
    this.poll=new WorkspacePoll(mode);
  }

  start(){
    const owner=this.current();
    if(!owner){this.stop();return;}
    let cursor=this.load(owner) || {assignments:0,facts:0};
    this.poll.start(async(current)=>{
      const result=await this.send(cursor);
      if(!current() || owner!==this.current())return {ok:false};
      if(!result.ok || result.stale){
        this.notify({type:'live',dirty:false,connected:false,reason:result.status===0?'offline':result.data?.error});
        return {ok:false,status:result.status,blocked:result.data?.error==='grant_required'};
      }
      const next=result.data.cursor;
      const scopeChanged=!!cursor.scope && next.scope!==cursor.scope;
      if(JSON.stringify(next)!==JSON.stringify(cursor))this.save(owner,next);
      cursor=next;
      this.notify({type:'live',dirty:!!result.data.dirty,resync:!!result.data.resync,scopeChanged,
        pending:!!result.data.pending,as_of:result.data.as_of,connected:true});
      return {ok:true,status:result.status,pending:result.data.pending===true};
    });
  }

  wake(){this.poll.wake();}
  stop(){this.poll.stop();}
}