import {esc} from './kit/dom';
import type {ModuleContext} from './workspace';

const workKinds = [
  ['visit', 'Выезды'],
  ['call', 'Звонки'],
  ['promise', 'Обещания'],
  ['reported_payment', 'Заявленные оплаты'],
  ['delivery', 'Передачи'],
] as const;
const auditKinds = [
  ['login', 'Входы'],
  ['view', 'Карточки'],
  ['photo', 'Запросы фото'],
  ['mark', 'Метки'],
] as const;
const kinds = [...workKinds, ...auditKinds];
const periods = [
  ['today', 'Сегодня'], ['yesterday', 'Вчера'], ['week', '7 дней'], ['custom', 'Период'],
] as const;

type Filters = {
  period: string;
  office: string;
  employee: string;
  kinds: string[];
  dateFrom: string;
  dateTo: string;
  search: string;
};
type ActivityRow = {
  event_id: string; kind: string; at: string | null; day: string;
  employee: string; offices: string[]; title: string; status: string; detail: string;
  person_uuid: string | null; client: string | null; external_id: string | null;
  history_event_id?: string | null;
};
type Activity = {
  timezone: string;
  offices: { office: string; count: number }[];
  staff: { employee_uuid: string; name: string; call: number; visit: number }[];
  events: ActivityRow[];
  next_cursor: string | null;
  legacy_audit_available?: boolean;
};
type ActivityApi = {
  api(method: string, action: string, body?: unknown, query?: Record<string, string>):
    Promise<{ok: boolean; status?: number; text?: string; data: Activity}>;
};

export async function mountTeamActivity(
  context: ModuleContext, crm: ActivityApi, valid: () => boolean,
  openCard: (person: string, event?: string) => Promise<void>,
) {
  const host = context.view;
  const state: Filters = context.getState<Filters>() || {
    period:'today', office:'', employee:'', kinds:kinds.map(([kind]) => kind),
    dateFrom:'', dateTo:'', search:'',
  };
  let generation = 0;
  let data: Activity | undefined;
  let rows: ActivityRow[] = [];
  let extended = false;
  host.innerHTML = `
    <section class="crm-activity">
      <div class="activity-toolbar">
        <div class="activity-periods" role="group" aria-label="Период">
          ${periods.map(([key, label]) => `<button type="button" data-activity-period="${key}">${label}</button>`).join('')}
        </div>
        <input id="activity-search" type="search" aria-label="Поиск в ленте" placeholder="Сотрудник, клиент, договор" maxlength="160" value="${esc(state.search)}">
        <button id="activity-reload" type="button">Обновить</button>
      </div>
      <form id="activity-dates" class="activity-toolbar" hidden>
        <label>С <input type="date" name="since" value="${esc(state.dateFrom)}" required></label>
        <label>По <input type="date" name="until" value="${esc(state.dateTo)}" required></label>
        <button type="submit">Показать</button>
      </form>
      <div class="activity-toolbar" id="activity-offices" role="group" aria-label="Офисы"></div>
      <div class="activity-toolbar" id="activity-kinds" role="group" aria-label="Типы событий">
        ${workKinds.map(([key, label]) => `<button type="button" data-activity-kind="${key}">${label}</button>`).join('')}
        ${auditKinds.map(([key, label]) => `<button type="button" data-activity-kind="${key}" data-legacy-audit hidden>${label}</button>`).join('')}
      </div>
      <p id="activity-status" role="status"></p>
      <div class="activity-content">
        <aside aria-label="Сотрудники" id="activity-staff"></aside>
        <div>
          <div id="activity-events"></div>
          <button id="activity-more" type="button" hidden>Ещё события</button>
        </div>
      </div>
    </section>`;

  const pick = <T extends HTMLElement>(selector: string) => host.querySelector<T>(selector)!;
  const dates = pick<HTMLFormElement>('#activity-dates');
  const status = pick('#activity-status');
  const feed = pick('#activity-events');
  const more = pick<HTMLButtonElement>('#activity-more');
  const remember = () => context.setState({...state, kinds:[...state.kinds]});
  const formatDay = (value: string) => value.split('-').reverse().join('.');

  function renderFeed() {
    const term = state.search.trim().toLocaleLowerCase('ru');
    const visible = rows.filter(row => !term ||
      [row.employee, row.client, row.external_id, row.detail].some(value => value?.toLocaleLowerCase('ru').includes(term)));
    const clock = new Intl.DateTimeFormat('ru-RU', {
      hour:'2-digit', minute:'2-digit', timeZone:data?.timezone || 'Europe/Samara',
    });
    if (!visible.length) {
      feed.innerHTML = '<p class="activity-empty">Событий по этому отбору нет.</p>';
      return;
    }
    let day = '';
    const html = visible.map(row => {
      const divider = day !== row.day
        ? `<h2 class="activity-day">${esc(formatDay(row.day))}</h2>`
        : '';
      day = row.day;
      const content = `<time>${row.at ? esc(clock.format(new Date(row.at))) : '·'}</time>
        <span class="activity-dot" aria-hidden="true"></span>
        <span><strong>${esc(row.employee)}</strong> · ${esc(row.title)}
          ${row.client ? ` · <strong>${esc(row.client)}</strong>` : ''}
          ${row.status ? `<span class="activity-detail">${esc(row.status)}</span>` : ''}
          ${row.detail ? `<span class="activity-detail">${esc(row.detail)}</span>` : ''}
        </span><small>${esc([...row.offices, ...(row.history_event_id === null ? ['Старый журнал'] : [])].join(' · '))}</small>`;
      return divider + (row.person_uuid
        ? `<button type="button" class="activity-event" data-activity-event="${esc(row.event_id)}">${content}</button>`
        : `<div class="activity-event">${content}</div>`);
    });
    feed.innerHTML = html.join('');
  }

  function renderFilters() {
    if (!data) return;
    host.querySelectorAll<HTMLButtonElement>('[data-legacy-audit]').forEach(button => {
      button.hidden = !data?.legacy_audit_available;
    });
    const offices = [{office:'', count:0}, ...data.offices];
    pick('#activity-offices').innerHTML = offices.map(({office, count}) =>
      `<button type="button" data-activity-office="${esc(office)}" aria-pressed="${state.office === office}">${esc(office === '!none' ? 'Без офиса' : office || 'Все офисы')}${count ? ` <span>${count}</span>` : ''}</button>`
    ).join('');
    pick('#activity-staff').innerHTML = `<h2>Команда</h2>
      ${data.staff.map(person => `<button type="button" data-activity-employee="${esc(person.employee_uuid)}" aria-pressed="${state.employee === person.employee_uuid}">
        <strong>${esc(person.name)}</strong><small>Звонки ${person.call} · Выезды ${person.visit}</small>
      </button>`).join('')}`;
  }

  function updateControls() {
    dates.hidden = state.period !== 'custom';
    host.querySelectorAll<HTMLButtonElement>('[data-activity-period]').forEach(button =>
      button.setAttribute('aria-pressed', String(button.dataset.activityPeriod === state.period)));
    host.querySelectorAll<HTMLButtonElement>('[data-activity-kind]').forEach(button =>
      button.setAttribute('aria-pressed', String(state.kinds.includes(button.dataset.activityKind!))));
  }

  async function load(before?: string, quiet = false) {
    if (state.period === 'custom' && (!state.dateFrom || !state.dateTo)) return;
    const version = ++generation;
    const query: Record<string, string> = {period:state.period, kinds:state.kinds.join(',')};
    if (state.period === 'custom') Object.assign(query, {date_from:state.dateFrom, date_to:state.dateTo});
    if (state.office) query.office = state.office;
    if (state.employee) query.employee_uuid = state.employee;
    if (before) query.before = before;
    if (!quiet) status.textContent = 'Загрузка…';
    more.disabled = true;
    const response = await crm.api('GET', 'activity', undefined, query);
    if (!valid() || version !== generation) return;
    more.disabled = false;
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) {
        data = undefined;
        rows = [];
        feed.replaceChildren();
        pick('#activity-staff').replaceChildren();
        pick('#activity-offices').replaceChildren();
        more.hidden = true;
      }
      if (!quiet && response.status === 403 && (state.office || state.employee)) {
        state.office = state.employee = '';
        remember();
        await load();
      } else if (!quiet) {
        rows = [];
        feed.replaceChildren();
        status.textContent = response.text || 'Активность команды недоступна.';
      }
      return;
    }
    data = response.data;
    extended = Boolean(before);
    rows = before ? rows.concat(data.events) : data.events;
    status.textContent = '';
    more.hidden = !data.next_cursor;
    renderFilters();
    renderFeed();
  }
  function safely(work: Promise<void>) {
    void work.catch(error => {
      if (valid()) status.textContent = (error as Error).message;
    });
  }

  pick('.crm-activity').addEventListener('click', event => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>('button');
    if (!button) return;
    const {activityPeriod, activityOffice, activityKind, activityEmployee, activityEvent} = button.dataset;
    if (activityEvent) {
      const row = rows.find(item => item.event_id === activityEvent);
      if (row?.person_uuid) safely(openCard(row.person_uuid, row.history_event_id === null ? undefined : row.event_id));
      return;
    }
    if (activityPeriod) state.period = activityPeriod;
    else if (activityOffice !== undefined) {
      state.office = activityOffice;
      state.employee = '';
    } else if (activityEmployee) state.employee = state.employee === activityEmployee ? '' : activityEmployee;
    else if (activityKind) {
      if (!state.kinds.includes(activityKind)) state.kinds.push(activityKind);
      else {
        const available = data?.legacy_audit_available ? kinds : workKinds;
        if (available.some(([key]) => key !== activityKind && state.kinds.includes(key)))
          state.kinds = state.kinds.filter(value => value !== activityKind);
      }
    } else if (button.id === 'activity-more' && data?.next_cursor) {
      safely(load(data.next_cursor));
      return;
    } else if (button.id !== 'activity-reload') {
      return;
    }
    updateControls();
    remember();
    safely(load());
  });
  dates.onsubmit = event => {
    event.preventDefault();
    const form = new FormData(dates);
    state.dateFrom = String(form.get('since'));
    state.dateTo = String(form.get('until'));
    remember();
    safely(load());
  };
  pick<HTMLInputElement>('#activity-search').oninput = event => {
    state.search = (event.currentTarget as HTMLInputElement).value;
    remember();
    renderFeed();
  };
  updateControls();
  const timer = setInterval(() => {
    if (valid() && state.period === 'today' && !extended) safely(load(undefined, true));
  }, 45000);
  context.onDispose(() => clearInterval(timer));
  await load();
}
