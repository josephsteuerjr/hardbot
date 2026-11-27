import {esc} from './kit/dom';
import type {ModuleContext} from './workspace';

type Staff = {employee_uuid: string; name: string};
type PromiseRow = {
  client: string; external_id: string; creditor: string; person_uuid: string;
  promise_event_id: string; due: string; days_overdue: number; last_contact: string | null;
  author: string | null; responsible: Staff[]; currency: string; amount: string; remaining: string;
};
type Report = {
  rows: PromiseRow[]; offices: string[]; staff: Staff[];
  totals: {overdue: number; upcoming: number}; next_offset: number | null;
};
type Filters = {state: 'overdue' | 'upcoming'; office: string; employee: string; search: string; offset: number};
type PromiseReportApi = {
  api(method: string, action: string, body?: unknown, query?: Record<string, string>):
    Promise<{ok: boolean; status?: number; text?: string; data: Report}>;
};

const pageSize = 100;
const formatDay = (value: string) => value.split('-').reverse().join('.');
const formatMoney = (value: string, currency: string) => {
  const [integer, fraction] = value.split('.');
  const unit = currency === 'RUB' ? '₽' : currency;
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, '\u00a0') + ',' + fraction + '\u00a0' + unit;
};

export async function mountPromises(
  context: ModuleContext, crm: PromiseReportApi, valid: () => boolean,
  openCard: (person: string, event: string) => Promise<void>,
) {
  const host = context.view;
  const filters: Filters = context.getState<Filters>() || {
    state:'overdue', office:'', employee:'', search:'', offset:0,
  };
  let report: Report | undefined;
  let generation = 0;
  host.innerHTML = `
    <section class="crm-activity crm-promises">
      <div class="activity-toolbar" role="group" aria-label="Срок">
        <button type="button" data-promise-state="overdue">Просрочены</button>
        <button type="button" data-promise-state="upcoming">В сроке</button>
      </div>
      <form class="activity-toolbar" id="promise-filters">
        <label>Офис <select name="office"><option value="">Все офисы</option></select></label>
        <label>Сотрудник <select name="employee"><option value="">Вся команда</option></select></label>
        <input type="search" name="search" aria-label="Поиск обещаний" placeholder="Клиент, договор, сотрудник" maxlength="160" value="${esc(filters.search)}">
        <button type="submit">Найти</button>
        <button type="button" id="promise-reload">Обновить</button>
      </form>
      <p class="muted">Обещания, записанные в CRM</p>
      <p id="promise-status" role="status"></p>
      <div id="promise-results"></div>
      <nav class="activity-toolbar" id="promise-pages" aria-label="Страницы" hidden>
        <button type="button" id="promise-prev">Назад</button>
        <button type="button" id="promise-next">Далее</button>
      </nav>
    </section>`;

  const pick = <T extends HTMLElement>(id: string) => host.querySelector<T>('#' + id)!;
  const form = pick<HTMLFormElement>('promise-filters');
  const office = form.elements.namedItem('office') as HTMLSelectElement;
  const employee = form.elements.namedItem('employee') as HTMLSelectElement;
  const search = form.elements.namedItem('search') as HTMLInputElement;
  const status = pick('promise-status');
  const results = pick('promise-results');
  const pages = pick('promise-pages');
  const prev = pick<HTMLButtonElement>('promise-prev');
  const next = pick<HTMLButtonElement>('promise-next');
  const stateButtons = host.querySelectorAll<HTMLButtonElement>('[data-promise-state]');

  function draw(data: Report) {
    office.replaceChildren(new Option('Все офисы', ''), ...data.offices.map(value =>
      new Option(value === '!none' ? 'Без офиса' : value, value)));
    employee.replaceChildren(new Option('Вся команда', ''), ...data.staff.map(person =>
      new Option(person.name, person.employee_uuid)));
    office.value = filters.office;
    employee.value = filters.employee;
    for (const button of stateButtons) {
      const state = button.dataset.promiseState as Filters['state'];
      button.setAttribute('aria-pressed', String(filters.state === state));
      button.textContent = (state === 'overdue' ? 'Просрочены' : 'В сроке') + ' · ' + data.totals[state];
    }
    prev.disabled = filters.offset === 0;
    next.disabled = data.next_offset === null;
    pages.hidden = prev.disabled && next.disabled;
    results.innerHTML = !data.rows.length ? 'По этому отбору обещаний нет.' : `
      <div class="table-wrap">
        <table>
          <thead><tr><th scope="col">Клиент и договор</th><th scope="col">Ответственный</th>
            <th scope="col">Срок</th><th scope="col" class="amount">Обещано</th><th scope="col" class="amount">Остаток</th><th scope="col">Связь после срока</th>
          </tr></thead>
          <tbody>${data.rows.map((row, index) => `
            <tr data-promise-row>
              <td><button type="button" class="link" data-promise-card="${index}">${esc(row.client)}</button>
                <small>${esc(row.external_id)} · ${esc(row.creditor)}</small></td>
              <td>${esc([...new Set(row.responsible.map(person => person.name))].join(', ') || 'Не назначен')}
                ${row.author ? `<small>Записал ${esc(row.author)}</small>` : ''}</td>
              <td>${formatDay(row.due)}${row.days_overdue ? `<small>${row.days_overdue} дн. просрочки</small>` : ''}</td>
              <td class="amount">${esc(formatMoney(row.amount, row.currency))}</td>
              <td class="amount">${esc(formatMoney(row.remaining, row.currency))}</td>
              <td>${row.last_contact ? formatDay(row.last_contact) : '—'}</td>
            </tr>`).join('')}</tbody>
        </table>
      </div>`;
  }

  async function load() {
    const version = ++generation;
    context.setState({...context.getState<{scroll?: number}>(), ...filters});
    for (const button of stateButtons) {
      button.setAttribute('aria-pressed', String(filters.state === button.dataset.promiseState));
    }
    report = undefined;
    results.replaceChildren();
    pages.hidden = true;
    status.textContent = 'Загрузка…';
    const response = await crm.api('GET', 'promises', undefined, {
      state:filters.state, office:filters.office, employee_uuid:filters.employee,
      search:filters.search, offset:String(filters.offset),
    });
    if (!valid() || version !== generation) return;
    if (!response.ok) {
      if (response.status === 403 && (filters.office || filters.employee)) {
        filters.office = filters.employee = '';
        filters.offset = 0;
        await load();
      } else {
        status.textContent = response.text || 'Не удалось получить обещания.';
      }
      return;
    }
    report = response.data;
    status.textContent = '';
    draw(report);
  }

  function update(work: Promise<void>) {
    void work.catch(error => {
      if (valid()) status.textContent = (error as Error).message;
    });
  }
  function changeFilters() {
    filters.search = search.value;
    filters.offset = 0;
    update(load());
  }
  form.onsubmit = event => { event.preventDefault(); changeFilters(); };
  office.onchange = () => { filters.office = office.value; filters.employee = ''; changeFilters(); };
  employee.onchange = () => { filters.employee = employee.value; changeFilters(); };
  pick('promise-reload').onclick = changeFilters;
  for (const button of stateButtons) {
    button.onclick = () => { filters.state = button.dataset.promiseState as Filters['state']; changeFilters(); };
  }
  prev.onclick = () => { filters.offset = Math.max(0, filters.offset - pageSize); update(load()); };
  next.onclick = () => {
    if (report?.next_offset != null) {
      filters.offset = report.next_offset;
      update(load());
    }
  };
  results.onclick = event => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>('[data-promise-card]');
    const row = button && report?.rows[Number(button.dataset.promiseCard)];
    if (row) update(openCard(row.person_uuid, row.promise_event_id));
  };
  await load();
}
