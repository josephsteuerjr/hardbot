// Synthetic bridge for the analyst window review (05.12.2026). No network, no python side, no
// profile. Records local calls; /job answers are scripted per job; the 20 s pulse timer and the
// "revoked" callback are kept for the test.
const today = '2026-12-05';
const range = { preset: '7d', from: '2026-11-29', to: today, today, label: '29 ноября — 5 декабря', days: 7, next: false };
const book = { caption: 'Synthetic registry', profile: 'both', employees: [{ key: 'synthetic', name: 'Synthetic employee', note: 'Synthetic counts', file_count: 3, db_count: 2, in_db: true }], selected: ['synthetic'] };
const preview = { pairs: [['Строк', 3]], notes: ['Синтетическая заметка предпросмотра'], apply: 'Применить импорт', unassigned: 0 };
const managers = [
  { telegram_id: 101, name: 'Владелец Синтетики', role: 'full', owner_root: true, account_username: 'owner', office_cities: [], employees: [], cities: [] },
  { telegram_id: 102, name: 'Руководитель Синтетиков', role: 'manager', account_username: 'synthetic.leader', office_cities: [], employees: [], cities: [] },
  { telegram_id: 103, name: 'Руководитель Без Аккаунта', role: 'manager', office_cities: [], employees: [], cities: [] },
];
const review = window.__review = { requests: [], adminCalls: [], errors: [], revoked: null, pulseStarts: 0, pulseBeat: null, beats: 0,
  // ?review=bound opens the window of a pult that is already bound; the default one is unbound.
  bound: new URLSearchParams(location.search).get('review') === 'bound', session: false, expectedBase: 'synthetic-base', jobs: [], pickAnswer: null,
  book, preview };
window.addEventListener('error', e => window.__review.errors.push(String(e.error?.message || e.message)));
window.addEventListener('unhandledrejection', e => window.__review.errors.push(String(e.reason)));
const realSetInterval = window.setInterval.bind(window);
window.setInterval = (fn, ms, ...rest) => { if (ms === 20000) { review.pulseStarts++; review.pulseBeat = fn; return 20000; } return realSetInterval(fn, ms, ...rest); };
const shot = 'data:image/svg+xml;base64,' + btoa('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="#888"/></svg>');
const done = result => { review.jobs.push({ ok: true, data: { state: 'done', log: ['Готово'], result, error: null } }); };

function admin(call) {
  const method = String(call.method || 'GET'), p = String(call.path || '').split('?')[0], body = call.body;
  review.adminCalls.push({ method, path: call.path, body });
  if (p === '/admin/devices.json') { review.beats++; return { ok: true, data: { devices: [] } }; }
  if (p === '/admin/managers') return { ok: true, data: { managers, employees: [{ employee: 'Сотрудник А', contracts: 3 }], next_local_id: 200 } };
  if (p === '/admin/employee_cities.json') return { ok: true, data: { cities: {} } };
  if (p === '/admin/accounts.json') return { ok: true, data: { accounts: [], approver: 'synthetic', cutover_active: true } };
  if (p === '/admin/staff_roster.json') {
    if (method === 'GET') return { ok: true, data: { employees: [], managers: [{ telegram_id: 101, name: 'Владелец Синтетики', role: 'full' }] } };
    if (body?.apply) // the server compares the roster state with the one the preview was made against
      return body.base_sha256 === review.expectedBase ? { ok: true, data: { ok: true } } : { ok: false, error: 'Справочник изменился с момента предпросмотра. Проверьте заново.' };
    return { ok: true, data: { rows: body.items.length, current_rows: 0, sha256: 'synthetic-preview', base_sha256: 'synthetic-base' } };
  }
  // The owner row: the server refuses. Its 403/409 with JSON {"error"} reaches the window
  // either as {ok:false,error} or as the body itself — both must be shown in its words.
  if (p === '/admin/manager') return Number(body?.telegram_id) === 101
    ? { ok: true, data: { error: 'Первичный профиль владельца не редактируется.' } } : { ok: true, data: { ok: true, manager: {}, account: null } };
  if (p === '/admin/manager_delete') return Number(body?.telegram_id) === 102
    ? { ok: false, error: 'У руководителя есть аккаунт: сначала удалите аккаунт или передайте его другому профилю.' } : { ok: true, data: { ok: true } };
  if (p === '/admin/control/overview') return { ok: true, data: { range, rows: [{ employee: 'Сотрудник А', office: 'north', visits: 1, verifiable: 1, counts: {}, checks: { no_visit: 0, cash: 0 } }], offices: [], how: [], legend: [] } };
  if (p === '/admin/control/flags') return { ok: true, data: { range, visits: [{ rep: 'TEST-01', day: today, time: '10:21', debtor: 'Синтетический клиент', title: 'Обещает оплатить', flags: ['far'], evidence: 'far' }] } };
  if (p === '/admin/control/geo_days') return { ok: true, data: { days: [] } };
  if (p === '/admin/control/person') return { ok: true, data: { client: 'Синтетический клиент', n: 1, profile: 'hard' } };
  if (p === '/admin/control/photos') return { ok: true, data: { items: [{ file: 'synthetic-shot', shot_at: today + 'T10:00:00' }] } };
  if (p === '/admin/today') return { ok: true, data: {} };
  throw new Error('Unexpected admin call ' + p);
}
function fn(call) {
  const name = call.name, args = call.args || [];
  if (name === 'managers.manager_row') return { employees: '—', cities: '—' };
  if (name === 'managers.manager_body') return { telegram_id: Number(args[0]), name: args[1] };
  if (name === 'managers.delete_text') return 'Строка руководителя.';
  return [];
}
window.hard = {
  state: async () => ({ mode: 'analyst', fixedProduct: true, productId: 'analyst', product: 'Взыскание СНГ — Аналитик', theme: 'light', version: '3.4.18', kit: false, enrolled: true }),
  local: async (path, body = {}) => {
    const r = review;
    r.requests.push({ path, body });
    if (path === '/state') return { ok: true, data: { active: 'Synthetic', profiles: ['Synthetic'], url: 'https://synthetic.invalid', account_session: r.session, bound: r.bound,
      device_name: 'Стенд', key_state: '', settings_path: 'C:\\synthetic\\backend-settings.json' } };
    if (path === '/jobs' || path === '/busy') return { ok: true, data: path === '/busy' ? { busy: false } : [] };
    if (path === '/account/login') { r.session = true; r.bound = true; return { ok: true, data: { username: body.username } }; }
    if (path === '/job') return r.jobs.length ? r.jobs.shift() : { ok: false, error: 'нет такой задачи' };   // as the python side answers an unknown id
    if (path === '/reg/pick') return r.pickAnswer || { ok: true, data: { job: 'synthetic-pick' } };
    if (path === '/reg/preview') return { ok: true, data: { job: 'synthetic-preview' } };
    if (path === '/reg/select') return { ok: true, data: { ...book, profile: body.profile || book.profile, selected: body.selected || book.selected } };
    if (path === '/reg/state') return { ok: true, data: book };
    if (path === '/reg/period') return { ok: true, data: { from: '', to: '' } };
    if (path === '/enr/state') return { ok: true, data: { base: '', since: '', until: '', writes: false, conflict_columns: [] } };
    if (path === '/admin') return admin(body);
    if (path === '/fn') return { ok: true, data: fn(body) };
    if (path === '/admin_image') return { ok: true, data: { src: shot } };
    return { ok: false, error: 'Unexpected local call ' + path };
  },
  edit: () => {}, update: async () => ({ phase: 'idle', text: 'Установлена актуальная версия' }),
  copy: async () => true, xlsx: async () => ({ ok: true }), download: async () => ({ ok: true }), open: async () => '',
  pick: async () => 'C:\\synthetic\\registry.xlsb', saveText: async () => ({ ok: true }), autostart: async () => false,
  migrate: async () => ({ ok: false, text: 'Перенос отменён' }), setMode: async () => ({ ok: false }), logout: async () => true, win() {},
  on: (name, cb) => { if (name === 'revoked') review.revoked = cb; },
};
