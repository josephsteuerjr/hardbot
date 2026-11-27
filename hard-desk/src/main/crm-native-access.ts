export type NativeCapability =
  | 'workbook-exchange'
  | 'workbook-logistics'
  | 'workbook-manager-report'
  | 'workbook-table'
  | 'admin'
  | 'manager-access'
  | 'manager-plan';

type Rule = {
  modules: readonly string[];
  roles: readonly string[];
  capability?: string;
  legacy(context: any): boolean;
};

const rules: Record<NativeCapability, Rule> = {
  'workbook-exchange': {
    modules: ['exchange'], roles: ['manager', 'analyst'], capability: 'exchange',
    legacy: context => ['manager', 'analyst'].includes(context.role),
  },
  'workbook-logistics': {
    modules: ['logistics'], roles: ['logistic', 'manager'], capability: 'logistics',
    legacy: context => context.role === 'logistic',
  },
  'workbook-manager-report': {
    modules: ['manager-statistics'], roles: ['manager'],
    legacy: context => context.role === 'manager',
  },
  'workbook-table': {
    modules: ['manager-statistics', 'statistics'], roles: ['manager', 'analyst'],
    legacy: context => ['manager', 'analyst'].includes(context.role),
  },
  admin: {
    modules: ['exchange'], roles: ['analyst'], capability: 'exchange',
    legacy: context => context.role === 'analyst',
  },
  'manager-access': {
    modules: ['team'], roles: ['manager', 'analyst'],
    legacy: context => context.role === 'manager',
  },
  'manager-plan': {
    modules: ['team'], roles: ['manager'], capability: 'assign',
    legacy: context => context.role === 'manager',
  },
};

function workspaceModules(workspace: any): Set<string> | null {
  if (!workspace || !Array.isArray(workspace.tree)) return null;
  const result = new Set<string>();
  const visit = (nodes: any[]): boolean => {
    for (const node of nodes) {
      if (!node || typeof node.id !== 'string' || node.children !== undefined && !Array.isArray(node.children)) return false;
      result.add(node.id);
      if (node.children && !visit(node.children)) return false;
    }
    return true;
  };
  return visit(workspace.tree) ? result : null;
}

export function legacyAdministrationAllowed(context: any): boolean {
  return context?.access_model !== 2 || context.owner === true;
}

export function scopedEmployeeAllowed(context:any,name:any):boolean {
  const normalized=String(name||'').trim().toLocaleLowerCase();
  return (context?.staff||[]).some((person:any)=>String(person.name||'').trim().toLocaleLowerCase()===normalized);
}
function scopedAccountAllowed(context:any,account:any):boolean {
  if(!account)return true;
  const actor=account.actor_uid??account.telegram_id;
  if(actor!==undefined&&actor!==null){
    const ids=(context?.staff||[]).flatMap((person:any)=>person.actor_uids||[]);
    if(ids.length)return ids.map(Number).includes(Number(actor));
  }
  return scopedEmployeeAllowed(context,account.employee);
}
export function filterScopedManagerTeam(context:any,result:any):any {
  if(legacyAdministrationAllowed(context)||!result)return result;
  const employees=(result.employees||[]).flatMap((row:any)=>{
    if(scopedEmployeeAllowed(context,row.employee)&&scopedAccountAllowed(context,row.account))return [row];
    if(context.primary_team_review!==true||row.registration_pending!==true)return [];
    return [{...row,registration_only:true,can_reset:false,can_revoke:false,can_remove:false,
      can_delete_profile:false,account:{...row.account,devices:(row.account?.devices||[]).filter((d:any)=>d.status==='pending')}}];
  });
  return {...result,employees};
}
export function filterScopedManagerPlan(context:any,result:any):any {
  if(legacyAdministrationAllowed(context)||!result)return result;
  return {...result,employees:(result.employees||[]).filter((row:any)=>scopedEmployeeAllowed(context,row.employee))};
}
export function requireScopedManagerMutation(context:any,resource:string,payload:any,team:any):void {
  if(legacyAdministrationAllowed(context))return;
  if(resource==='plan'){
    for(const name of Object.keys(payload?.plan||{}))if(!scopedEmployeeAllowed(context,name))throw Error('Сотрудник вне доступной территории.');
    return;
  }
  if(resource==='board'){
    if(!scopedEmployeeAllowed(context,payload?.employee))throw Error('Сотрудник вне доступной территории.');
    return;
  }
  const employees=(filterScopedManagerTeam(context,team)?.employees||[]).filter((row:any)=>
    !row.registration_only || resource==='approve' && payload?.device_id!=null);
  if(resource==='reset'){
    const username=String(payload?.username||'').toLocaleLowerCase();
    if(!employees.some((row:any)=>String(row.account?.username||'').toLocaleLowerCase()===username))throw Error('Аккаунт вне доступной территории.');
    return;
  }
  if(resource==='revoke'||resource==='approve'){
    if(payload?.device_id!==undefined&&payload?.device_id!==null){
      if(!employees.some((row:any)=>(row.account?.devices||[]).some((device:any)=>device.id===payload.device_id)))throw Error('Устройство вне доступной территории.');
    }else{
      const username=String(payload?.username||'').toLocaleLowerCase();
      if(!employees.some((row:any)=>String(row.account?.username||'').toLocaleLowerCase()===username))throw Error('Аккаунт вне доступной территории.');
    }
  }
}
export function scopedAdminActionAllowed(context:any,action:string,args:any[]):boolean {
  if(legacyAdministrationAllowed(context))return true;
  if(action==='state')return true;
  if (analystMailAllowed(context) && (action === 'autostart' || action === 'local' &&
      ['/mail/state', '/mail/set', '/mail/send', '/mail/job'].includes(args[0]))) return true;
  if(action!=='local')return false;
  const path=args[0],body=args[1]||{};
  return path==='/state'||path==='/busy'||path==='/admin'&&body.method==='GET'&&body.path==='/admin/accounts.json';
}

export function analystMailAllowed(context: any): boolean {
  if (!nativeCapability(context, 'admin')) return false;
  if (context.access_model !== 2 || context.owner === true) return true;
  // Outlook uses the primary report for the whole team. An employee/team
  // grant cannot delegate access to that report.
  return context.role === 'analyst' && Array.isArray(context.grants) && context.grants.some((grant: any) =>
    grant.grant_id === context.grant_id && grant.actor_uid === context.actor_uid &&
    grant.role === 'analyst' && grant.territory === 'all' && grant.capabilities?.includes('exchange'));
}
export function filterScopedAdminResult(context:any,action:string,args:any[],result:any):any {
  const body=args[1];
  if(legacyAdministrationAllowed(context)||action!=='local'||args[0]!=='/admin'||body?.method!=='GET'||body.path!=='/admin/accounts.json'||!result?.ok)
    return result;
  const data=result.data;
  if(!Array.isArray(data?.accounts))return {ok:false,error:'Служба входа вернула неполный список аккаунтов.'};
  const actors=new Set<number>((context.staff||[]).flatMap((person:any)=>person.actor_uids||[]));
  return {...result,data:{...data,approver:'',password_review_owner:false,account_read_only:true,
    accounts:data.accounts.filter((account:any)=>actors.has(account?.actor_uid))}};
}

export function nativeCapability(context: any, capability: NativeCapability): boolean {
  if (!context) return false;
  const rule = rules[capability];
  if (context.access_model === 2) {
    const workspace = context.active_workspace;
    if (!context.grant_id || workspace?.schema_version !== 1) return false;
    const available = workspaceModules(workspace);
    return !!available && rule.modules.some(module => available.has(module)) &&
      (context.owner === true || rule.roles.includes(context.role) &&
        (!rule.capability || context.capabilities?.includes(rule.capability) === true));
  }
  if (context.owner === true) return true;
  if (context.workspace === undefined)
    return rule.legacy(context) && (!rule.capability || context.capabilities?.includes(rule.capability));
  const available = workspaceModules(context.workspace);
  return !!available && rule.roles.includes(context.role) && rule.modules.some(module => available.has(module)) &&
    (!rule.capability || context.capabilities?.includes(rule.capability) === true);
}
