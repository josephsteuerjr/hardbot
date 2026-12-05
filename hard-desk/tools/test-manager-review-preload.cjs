// Synthetic bridge for the manager window review (05.12.2026). No network, no profile.
// Records requests; the 45 s activity timer and the "revoked" callback are kept for the test.
const today = '2026-12-05';
const range = { preset: 'today', from: today, to: today, today, label: '5 декабря', days: 1, next: false };
const people = [
  { employee: 'Сотрудник Иванов', office: 'north', country: 'TJ', profile: 'hard', visits: 12, persons: 10, portfolio: 150, paid: 2, promised: 4, confirmed: 9, overdue: 1, plan_per_day: 10 },
  { employee: 'Сотрудник Петров', office: 'south', country: 'UZ', profile: 'hard', visits: 3, persons: 2, portfolio: 80, paid: 0, promised: 0, confirmed: 2, overdue: 0, plan_per_day: 10 },
];
const offices = [{ code: 'north', name: 'Северный офис', label: 'Северный офис', employees: 1 }, { code: 'south', name: 'Южный офис', label: 'Южный офис', employees: 1 }];
const event = (id, extra = {}) => ({ id, employee: people[0].employee, office: 'north', kind: 'visit', title: 'Обещает оплатить', debtor: 'Синтетический клиент', rep: 'TEST-01', day: today, time: '10:21', ...extra });
const review = window.__review = { requests: [], errors: [], revoked: null, logout: 0, tick45000: null, releaseLate: null, lateWaiting: false, activityAnswers: 0 };
window.addEventListener('error', e => window.__review.errors.push(String(e.error?.message || e.message)));
window.addEventListener('unhandledrejection', e => window.__review.errors.push(String(e.reason)));
// The window of the test is never shown: the 45 s activity timer would always see it hidden.
Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get() { return false; } });
Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true, get() { return 'visible'; } });
const realSetInterval = window.setInterval.bind(window);
window.setInterval = (fn, ms, ...rest) => { if (ms === 45000) { window.__review.tick45000 = fn; return 45000; } return realSetInterval(fn, ms, ...rest); };
const shot = 'data:image/svg+xml;base64,' + btoa('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="#888"/></svg>');
const stats = preset => ({ range: { ...range, preset: preset || 'today', label: preset === '7d' ? '7 дней' : preset === '30d' ? '30 дней' : range.label }, scope: 'Доступные офисы', pay_asof: today, employees: people, soft: { employees: [] }, countries: [],
  totals: { visits: preset === '7d' ? 111 : preset === '30d' ? 33 : 5, persons: 3, paid: 0, promised: 0, overdue: 0 },
  by_day: [{ date: today, day: 5, weekend: false, visits: 1 }],
  offices: [{ code: 'north', name: 'Северный офис', employees: 1 }, { code: 'south', name: 'Южный офис', employees: 1 }] });
window.hard = {
  state: async () => ({ mode: 'manager', productId: 'manager', fixedProduct: true, product: 'Хард — Руководитель', version: '3.4.18', enrolled: true,
    theme: 'light', deviceName: 'Стенд', kit: false, server: 'https://synthetic.invalid', device: { name: 'Стенд', username: 'synthetic', role: 'manager' } }),
  api: async (method, path, query, body) => {
    window.__review.requests.push({ method, path, query, body });
    let data;
    if (path.endsWith('/device/me')) data = { caps: { control: false, team_links: true }, me: { name: 'Руководитель стенда', role: 'manager', scope: 'Доступные офисы' } };
    else if (path === '/api/manager/stats') {
      // The answer for «7 дней» is late on purpose; the numbers name the period that was ASKED for,
      // so a late answer is recognisable on screen.
      if (query?.preset === '7d') { review.lateWaiting = true; await new Promise(resolve => { review.releaseLate = () => { review.lateWaiting = false; resolve(); }; }); }
      data = stats(query?.preset);
    }
    else if (path === '/api/manager/stats_employee') data = { range, profile: 'hard', visits: 3, portfolio: 150, cases: [{ date: today, day_label: '5 декабря', client: 'Синтетический клиент', rep: 'TEST-01', outcome: 'Обещает оплатить', evidence_level: 'confirmed' }] };
    else if (path === '/api/manager/promises') data = { totals: {}, employees: [] };
    else if (path === '/api/manager/activity') {
      // Every quiet reload brings one more event: the reload itself is visible on screen.
      const extra = review.activityAnswers++;
      data = { range, employees: people.map(p => ({ ...p, calls: 0 })), offices, events: [event('ev1'), event('ev2', { time: '11:05' }), ...[...Array(extra).keys()].map(i => event('late-' + i, { time: '12:0' + i }))] };
    }
    else if (path === '/api/manager/portfolio') data = { asof: today, items: [{ employee: people[0].employee, rep: 'TEST-01', client: 'Синтетический клиент', n: 1, totals: [], status: '', ids: [], tels: [], partners: [], office: '' }] };
    else if (path === '/api/manager/person') data = { client: 'Синтетический клиент', employee: query?.employee, rep: query?.rep, profile: 'hard', n: 1, outcome: 'Обещает оплатить', contracts: [], dates: {}, photos: [],
      receipts: [{ amount: 100, currency: 'TJS', paid_at: today + 'T10:00:00', employee: people[0].employee, file: 'synthetic-receipt' }] };
    else if (path === '/api/manager/photos') data = { items: [] };
    else if (path === '/api/account/sessions') data = { logins: [] };
    else return { ok: false, status: 404, text: 'Не предусмотрено стендом: ' + path };
    return { ok: true, status: 200, data };
  },
  image: async () => shot,
  edit: () => {}, update: async () => ({ phase: 'idle', text: 'Установлена актуальная версия' }),
  copy: async () => true, xlsx: async () => ({ ok: true }), download: async () => ({ ok: true }), open: async () => '', pick: async () => '',
  saveText: async () => ({ ok: true }), autostart: async () => false, win() {}, logout: async () => { review.logout++; return true; },
  on: (name, cb) => { if (name === 'revoked') review.revoked = cb; },
};
