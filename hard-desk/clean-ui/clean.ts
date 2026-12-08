type Product = { id: string; name: string; appId: string };
type State = { products: readonly Product[]; detected: string[]; version: string; busy: boolean; completed: boolean; progress: string; receipt: string };
declare global { interface Window { clean: {
  state(): Promise<State>;
  start(selected: string[], confirmed: boolean): Promise<{ ok: boolean; message?: string; receipt?: string }>;
  window(action: string): void;
  progress(fn: (text: string) => void): void;
} } }
const main = document.querySelector<HTMLElement>("#main")!;
const esc = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
let state: State;
let running = false;

function draw() {
  document.querySelector<HTMLElement>("#version")!.textContent = state.version;
  if (state.completed) {
    main.innerHTML = `<h1>Чистая установка завершена</h1><p class="lead">Старые программы и их данные удалены. Выбранные программы установлены заново. Войдите с логином и паролем.</p><div class="receipt"><div class="path">Квитанция: ${esc(state.receipt)}</div></div><div class="actions"><button class="primary" id="finish">Готово</button></div>`;
    document.querySelector("#finish")?.addEventListener("click", () => window.clean.window("close"));
    return;
  }
  const detected = state.detected.length ? state.detected.join(", ") : "Зарегистрированные программы пока не найдены";
  main.innerHTML = `<h1>Чистая установка</h1><p class="lead">Удалить найденные программы Rimborso и <b>все их данные</b>, затем установить выбранные программы заново.</p>
    <div class="receipt"><div class="path">Найдено: ${esc(detected)}</div></div>
    <p class="error"><b>Очереди, черновики, входы и ключи будут удалены без резервных копий. Восстановить их нельзя.</b></p>
    <div class="list">${state.products.map(product => `<label class="candidate"><input type="checkbox" value="${esc(product.id)}" ${state.detected.includes(product.id) ? "checked" : ""}><span><b>${esc(product.name)}</b></span></label>`).join("")}</div>
    <label class="candidate"><input type="checkbox" id="confirm"><span>Я понимаю, что все старые данные будут удалены без восстановления.</span></label>
    <div class="actions"><button class="primary" id="start">Удалить всё и установить</button><button class="quiet" id="cancel">Отмена</button></div>`;
  document.querySelector("#cancel")?.addEventListener("click", () => window.clean.window("close"));
  document.querySelector("#start")?.addEventListener("click", async () => {
    if (running) return;
    const selected = [...document.querySelectorAll<HTMLInputElement>('.list input[type=checkbox]:checked')].map(input => input.value);
    const confirmed = document.querySelector<HTMLInputElement>("#confirm")!.checked;
    if (!selected.length || !confirmed) return;
    running = true;
    main.innerHTML = `<h1>Чистая установка</h1><p class="lead" id="progress" role="status">Начинаем полное удаление…</p><div class="progress-line"></div>`;
    const result = await window.clean.start(selected, confirmed);
    running = false;
    if (!result.ok) {
      main.innerHTML = `<h1>Операция не завершена</h1><p class="lead error" role="alert">${esc(result.message || "Неизвестная ошибка")}</p><div class="actions"><button class="primary" id="retry">Повторить</button><button class="quiet" id="back">Назад</button></div>`;
      document.querySelector("#retry")?.addEventListener("click", async () => {
        const again = await window.clean.start(selected, confirmed);
        if (again.ok) state = await window.clean.state();
        draw();
      });
      document.querySelector("#back")?.addEventListener("click", async () => { state = await window.clean.state(); draw(); });
    }
    state = await window.clean.state(); draw();
  });
}

document.querySelector("#min")?.addEventListener("click", () => window.clean.window("minimize"));
document.querySelector("#close")?.addEventListener("click", () => window.clean.window("close"));
window.clean.progress(text => { const element = document.querySelector("#progress"); if (element) element.textContent = text; });
window.clean.state().then(value => { state = value; draw(); });
