type Republic = { code:string; name:string; cities:string[] };

export function mountRegistration(host:HTMLElement,crm:any){
  const panel=document.createElement('details');
  const mobile=crm.platform==='mobile';
  panel.className=mobile?'mobile-diagnostics':'account-entry';
  panel.innerHTML=`<summary>Зарегистрироваться</summary><form class="${mobile?'mobile-login':''}">
    <label class="field">Роль<select name="role"><option value="employee">Сотрудник</option><option value="manager">Руководитель</option><option value="analyst">Аналитик</option></select></label>
    <label class="field" data-registration-name hidden>ФИО<input name="employee" autocomplete="name" maxlength="120" required disabled></label>
    <div data-registration-employee>
      <label class="field" data-registration-code hidden>Личный код регистрации<input name="code" autocapitalize="none" spellcheck="false" autocomplete="one-time-code" maxlength="32" required disabled></label>
      <label class="field" data-registration-search>Фамилия и имя<input name="employee-search" autocomplete="name" maxlength="120"></label>
      <button type="button" data-find-employee disabled>Найти себя</button>
      ${mobile?'<p data-employee-lookup-status role="status" aria-live="polite"></p>':''}
      <label class="field" data-registration-choice>Сотрудник<select name="employee-choice" required${mobile?' disabled':''}><option value="">Выберите своё ФИО</option></select></label>
    </div>
    <div data-registration-area hidden>
      <label class="field">Республика<select name="country" required disabled><option value="">Выберите республику</option></select></label>
      <label class="field">Город<select name="city" disabled></select></label>
    </div>
    <div class="grid"><label class="field">Логин<input name="username" autocomplete="username" autocapitalize="none" spellcheck="false" minlength="3" maxlength="32" required></label>
    <label class="field">Пароль<input name="password" type="password" autocomplete="new-password" minlength="8" required></label></div>
    <button type="submit" class="primary" disabled>Зарегистрироваться</button><p data-registration-status role="status" aria-live="polite"></p>
  </form>`;
  host.append(panel);
  const form=panel.querySelector('form')!;
  const select=(name:string)=>form.querySelector<HTMLSelectElement>(`[name=${name}]`)!;
  const input=(name:string)=>form.querySelector<HTMLInputElement>(`[name=${name}]`)!;
  const role=select('role'),country=select('country'),city=select('city'),code=input('code');
  const employeeChoice=select('employee-choice'),search=input('employee-search');
  const find=form.querySelector<HTMLButtonElement>('[data-find-employee]')!;
  const submit=form.querySelector<HTMLButtonElement>('[type=submit]')!;
  const status=form.querySelector<HTMLElement>('[data-registration-status]')!;
  const lookupStatus=form.querySelector<HTMLElement>('[data-employee-lookup-status]')||status;
  let republics:Republic[]=[],loaded=false,loading=false,paused=false,busy=false;
  let searchVersion=0,searching=false;

  function toggle(selector:string,visible:boolean,...fields:(HTMLInputElement|HTMLSelectElement)[]){
    form.querySelector<HTMLElement>(selector)!.hidden=!visible;
    for(const field of fields)field.disabled=!visible;
  }
  function roleChanged(){
    const employee=role.value==='employee',manager=role.value==='manager';
    toggle('[data-registration-area]',manager,country,city);
    toggle('[data-registration-name]',!employee,input('employee'));
    toggle('[data-registration-employee]',employee,employeeChoice);
    toggle('[data-registration-search]',employee&&!paused,search);
    toggle('[data-registration-code]',employee&&paused,code);
    clearChoices();
    if(loaded){
      status.textContent='';
      lookupStatus.textContent=employee&&paused?'Личный код выдаёт ответственный за подключение CRM.':'';
    }
  }
  function updateButtons(){
    submit.disabled=!loaded||busy||(role.value==='employee'&&!employeeChoice.value);
    find.disabled=!loaded||busy||searching;
    if(mobile){
      const employee=role.value==='employee';
      const hasMatches=employeeChoice.options.length>1;
      const valid=paused?/^[A-Za-z0-9_-]{32}$/.test(code.value.trim()):search.value.trim().length>=2;
      find.disabled||=!employee||!valid;
      employeeChoice.disabled=!employee||!hasMatches||busy;
      form.querySelector<HTMLElement>('[data-registration-choice]')!.hidden=!employee||!hasMatches;
    }
  }
  function clearChoices(){
    searchVersion++;searching=false;
    employeeChoice.replaceChildren(new Option('Выберите своё ФИО',''));
    updateButtons();
  }
  search.oninput=code.oninput=()=>{
    clearChoices();
    if(mobile)lookupStatus.textContent=paused?'Вставьте личный код и нажмите «Найти себя».':'Введите фамилию и имя, затем нажмите «Найти себя».';
  };
  employeeChoice.onchange=updateButtons;
  find.onclick=async()=>{
    clearChoices();
    const version=searchVersion;
    searching=true;updateButtons();lookupStatus.textContent='Ищем сотрудника…';
    try{
      const reply=await crm.connect({action:'account-registration-lookup',query:search.value,code:paused?code.value:''});
      if(version!==searchVersion)return;
      if(!reply.ok)throw Error(reply.text||'Поиск временно недоступен.');
      const names:string[]=reply.data.employees;
      employeeChoice.append(...names.map(name=>new Option(name,name)));
      if(mobile&&names.length===1)employeeChoice.value=names[0];
      lookupStatus.textContent=mobile&&names.length===1?'Проверьте ФИО и заполните логин и пароль.':
        names.length?'Выберите своё ФИО.':'Сотрудник с действующим закреплением и без аккаунта не найден.';
      updateButtons();
      if(names.length>1||(!mobile&&names.length))employeeChoice.focus();
    }catch(error){
      if(version===searchVersion){
        if(!mobile)await loadOptions();
        lookupStatus.textContent=(error as Error).message;
      }
    }
    finally{if(version===searchVersion){searching=false;updateButtons();}}
  };
  for(const field of [search,code])field.onkeydown=event=>{
    if(event.key==='Enter'&&!find.disabled){event.preventDefault();find.click();}
  };
  function updateCities(){
    const choices=republics.find(region=>region.code===country.value)?.cities||[];
    city.replaceChildren(new Option('Вся республика',''),...choices.map(name=>new Option(name,name)));
  }
  role.onchange=roleChanged;
  country.onchange=updateCities;
  const loadOptions=async()=>{
    if(loading)return;
    loading=true;status.textContent='Загружаем настройки регистрации…';
    try{
      const reply=await crm.connect({action:'account-registration-options'});
      if(!reply.ok)throw Error(reply.text||'Регистрация временно недоступна.');
      republics=reply.data.republics;
      paused=reply.data.employee_confirmation_paused;
      country.replaceChildren(...republics.map(region=>new Option(region.name,region.code)));
      updateCities();loaded=true;roleChanged();
    }catch(error){status.textContent=(error as Error).message;}
    finally{loading=false;}
  };
  panel.addEventListener('toggle',()=>{if(panel.open)void loadOptions();});
  form.addEventListener('submit',async event=>{
    event.preventDefault();if(busy||!loaded)return;
    const data=Object.fromEntries(new FormData(form));
    const employee=role.value==='employee';
    const action={action:'account-register',role:data.role,employee:employee?employeeChoice.value:data.employee,
      username:data.username,password:data.password,country:data.country,city:data.city,code:data.code};
    if(!action.employee)return;
    busy=true;updateButtons();status.textContent='Отправляем регистрацию…';
    try{
      const reply=await crm.connect(action);
      if(!reply.ok)throw Error(reply.text||'Не удалось зарегистрироваться.');
      const login=host.closest('.mobile-connection, .connection')?.querySelector<HTMLInputElement>('#account-login [name=username],#mobile-login [name=username]')
        ||host.querySelector<HTMLInputElement>('#account-login [name=username]');
      if(login)login.value=String(data.username||'');
      form.reset();updateCities();busy=false;roleChanged();
      status.textContent=reply.data.pending?`Заявка отправлена. После подтверждения ${employee?'руководителем':'администратором'} войдите с вашим логином и паролем.`:
        'Регистрация завершена. Войдите с вашим логином и паролем.';
    }catch(error){
      if(!mobile)await loadOptions();
      status.textContent=(error as Error).message;
    }
    finally{busy=false;input('password').value='';updateButtons();}
  });
}
