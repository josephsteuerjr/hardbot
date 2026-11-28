export type PollMode = 'paused' | 'idle' | 'active';
export type PollResult = {ok:boolean; status?:number; pending?:boolean; blocked?:boolean; retryAt?:number};

const ACTIVE_MS = 2000;
const IDLE_MS = 9750;
const MAX_RETRY_MS = 60_000;

/** Runs one check at a time, including while a workspace is being replaced. */
export class WorkspacePoll {
  private timer:ReturnType<typeof setTimeout>|undefined;
  private task:((current:()=>boolean)=>Promise<PollResult>)|undefined;
  private revision=0;
  private running=false;
  private failures=0;
  private denied=false;

  constructor(private mode:()=>PollMode) {}

  start(task:(current:()=>boolean)=>Promise<PollResult>) {
    this.revision++;
    this.task=task;
    this.failures=0;
    this.denied=false;
    this.wake();
  }

  stop() {
    this.revision++;
    this.task=undefined;
    clearTimeout(this.timer);
  }

  wake() {
    this.denied=false;
    clearTimeout(this.timer);
    this.schedule(0);
  }

  get blocked() { return this.denied; }

  private schedule(delay:number) {
    if (!this.task || this.running || this.denied || this.mode()==='paused') return;
    this.timer=setTimeout(()=>void this.check(),delay);
  }

  private async check() {
    const task=this.task;
    if (!task || this.mode()==='paused' || this.running || this.denied) return;
    const revision=this.revision;
    const current=()=>revision===this.revision;
    this.running=true;
    let result:PollResult;
    try { result=await task(current); }
    catch { result={ok:false,status:0}; }
    this.running=false;
    if(!current()) { this.schedule(0); return; }
    this.denied=result.blocked===true || [401,403,404,410].includes(result.status ?? 0);
    this.failures=result.ok ? 0 : this.failures+1;
    const normal=result.pending||this.mode()==='active' ? ACTIVE_MS : IDLE_MS;
    const retry=this.failures ? Math.min(MAX_RETRY_MS,ACTIVE_MS*2**Math.min(this.failures,5)) : 0;
    this.schedule(Math.max(normal,retry,(result.retryAt ?? 0)-Date.now())+Math.floor(Math.random()*250));
  }
}