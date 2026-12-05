/* Service worker миниаппа выездника.
 *
 * Цель — оффлайн «с холода»: приложение должно подниматься без сети, если хоть раз
 * было открыто при интернете. Кэшируем оболочку (index.html), локальный Telegram SDK
 * и иконки. Данные (/api/*) через SW НЕ кэшируем — их оффлайн-кэш держит сам миниапп в
 * IndexedDB, а исходящие POST'ы (визит/фото/метка) идут в свою очередь. Карты грузятся
 * лениво с CDN и кэшируются оппортунистически (для заполнения визита карта не нужна).
 *
 * ВАЖНО при обновлении оболочки на сервере: поднимите версию CACHE (v1→v2), иначе у уже
 * открывавших приложение выездников останется старый index.html из кэша до смены версии.
 *
 * Страница сама стирает Cache Storage целиком при выходе и при отзыве входа (wipeDevice
 * в index.html): там лежит и персональный manifest.webmanifest?t=<токен>. Ничего чинить
 * после этого не нужно: открытие по сети кладёт оболочку обратно (ниже), свои ассеты —
 * при первом запросе (caches.open создаёт кэш заново).
 *
 * Версия здесь — единственная для сервера: web.py читает её ПЕРВЫМ совпадением
 * `hard-shell-v<N>` в этом файле. Поэтому номер записан литералом и стоит раньше
 * любых других упоминаний имени кэша.
 */
const CACHE = "hard-shell-v118";
const matchShell = req => caches.open(CACHE).then(cache => cache.match(req));
// До этого момента навигация идёт через сеть, даже если оболочка уже в кэше: так
// «Обновить» (reloadForUpdate в index.html) не получает из кэша ту же старую копию,
// пока фон её не докачал.
let cacheEnabled=true,cacheEpoch=0,networkFirstUntil=0;
const cacheWrites=new Set();
function remember(key,response){
  if(!cacheEnabled)return Promise.resolve();
  const epoch=cacheEpoch;
  const write=caches.open(CACHE).then(c=>{if(cacheEnabled&&epoch===cacheEpoch)return c.put(key,response);}).catch(()=>{});
  cacheWrites.add(write);write.finally(()=>cacheWrites.delete(write));return write;
}
// Целая страница оболочки? Так узнаём свой index.html (страница чужой сети — captive
// portal — в кэш не попадает) и отсекаем оборванный поток: неполный текст не
// кончается закрывающим </html>.
const shellText = text => typeof text==="string" && text.includes("async function boot(") && /<\/html>\s*$/.test(text);
async function cachedShell(response){
  try{ return shellText(await response.clone().text()); }catch(e){ return false; }
}
// Свежая оболочка с сервера. Тело читаем ЦЕЛИКОМ, прежде чем что-то хранить: ответ
// с оборванным потоком в кэш не попадает, кэш меняется только на целую копию.
// В кэше тело лежит уже без сетевого сжатия, поэтому content-encoding и
// content-length переносить нельзя — они описывали сжатые байты, которых больше нет.
async function fetchShell(req,signal){
  const response=await fetch(req,{cache:"no-store",signal});
  if(!response.ok) return null;
  const text=await response.text();
  if(!shellText(text)) return null;
  const headers=new Headers(response.headers);
  headers.delete("content-encoding"); headers.delete("content-length");
  return new Response(text,{status:200,statusText:"OK",headers});
}
async function refreshShell(req){
  const ctl=new AbortController(), timer=setTimeout(()=>ctl.abort(),30000);
  try{
    const fresh=await fetchShell(req,ctl.signal);
    if(fresh) await remember("/",fresh);      // сеть молчит/ошибка — в кэше остаётся рабочая копия
  }catch(error){}finally{clearTimeout(timer);}
}
self.addEventListener("message",event=>{
  if(event.data?.type==="GET_VERSION"){
    event.ports[0]?.postMessage({version:"9164a69ca9aa002f"});
    return;
  }
  if(event.data?.type==="ERASE_PROFILE"){
    cacheEnabled=false;cacheEpoch++;
    event.waitUntil(Promise.all([...cacheWrites]).then(()=>event.ports[0]?.postMessage("erased")));
  }else if(event.data?.type==="PROFILE_ACTIVE"){cacheEnabled=true;}
  else if(event.data?.type==="SHELL_REFRESH"){networkFirstUntil=Date.now()+20000;}
});
const PRECACHE = [
  "/sqlite-mobile-device-beaa6f43eb746470.js",
  "/crm-courier/assets/courier.js",
  "/crm-courier/assets/courier.css",
  "/",
  "/vendor/telegram-web-app.js",
  "/manifest.webmanifest",
  "/vendor/icon-192.png",
  "/vendor/icon-512.png",
  "/vendor/maplibre-gl-4.7.1.css",
  "/vendor/maplibre-gl-4.7.1.js",
  "/vendor/pmtiles-3.2.1.js",
  "/vendor/protomaps-themes-base-4.4.0.js",
  // Шрифты облика «Почерк» (~135 КБ на все): без них офлайн-старт рисовал бы
  // системным шрифтом.
  "/fonts/golos-cyr.woff2",
  "/fonts/golos-ext.woff2",
  "/fonts/golos-lat.woff2",
  "/fonts/hand-cyr.woff2",
  "/fonts/hand-lat.woff2",
  "/fonts/mono-cyr.woff2",
  "/fonts/mono-lat.woff2",
];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  // Уходит всё, что не текущая версия: и перечисленные в index.html (SHELL_CACHES),
  // и любые другие hard-shell-v* — по префиксу, не по списку.
  e.waitUntil(
    caches.keys()
      .then((ks) => Promise.all(ks.filter(k => /^hard-shell-v/.test(k) && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;                     // POST'ы (save/photo/marker) — мимо SW
  const url = new URL(req.url);
  const sameOrigin = url.origin === self.location.origin;

  // Маленький version handshake всегда идёт в сеть и никогда не становится
  // частью shell-кэша. Иначе именно старая PWA могла бы "подтвердить" себе
  // старую версию из собственного cache-first.
  if (sameOrigin && url.pathname === "/version.json") return;
  // A credential-bearing manifest must never become a persistent cache key.
  if(sameOrigin&&url.pathname==="/manifest.webmanifest"&&url.searchParams.has("t"))return;

  // Данные, админ-API и тайлы — всегда из сети (оффлайн-данные держит IndexedDB миниаппа).
  if (sameOrigin && (url.pathname.startsWith("/api/") ||
                     url.pathname.startsWith("/admin/") ||
                     url.pathname.startsWith("/tiles/"))) return;

  // Открытие приложения. Оболочки в кэше нет — СЕТЬ, как без service worker. Есть —
  // сразу отдаём кэшированную, а свежую копию забираем фоном (stale-while-revalidate):
  // тёплый запуск не ждёт, пока по медленной сети доедет 529 КБ того же index.html.
  // Кэш меняется только на ЦЕЛУЮ копию (fetchShell). Вышло обновление — страница
  // узнаёт от /version.json и предложит «Обновить»; то перезагружается через сеть
  // (SHELL_REFRESH), даже если фон ещё не докачал. Раньше здесь был network-first
  // с обрывом через 5 с: на медленной сети страница получала оборванный поток
  // (did-fail-load -2), хотя целая копия лежала в кэше.
  if (req.mode === "navigate") {
    if(!sameOrigin || !["/","/mobile","/mobile/"].includes(url.pathname))return;
    e.respondWith((async()=>{
      let hit=await matchShell("/");
      if(hit&&!await cachedShell(hit))hit=null;       // обрывок или чужая страница — не кэш
      if(hit&&Date.now()>=networkFirstUntil){
        e.waitUntil(refreshShell(req));
        return hit;
      }
      if(hit){
        // Перезагрузка ради обновления: тело читаем целиком — оборванный поток странице
        // не отдаём; пришло не то — остаётся кэш.
        const ctl=new AbortController(), timer=setTimeout(()=>ctl.abort(),30000);
        try{
          const fresh=await fetchShell(req,ctl.signal);
          if(fresh){await remember("/",fresh.clone());return fresh;}
          return hit;
        }catch(error){return hit;}
        finally{clearTimeout(timer);}
      }
      const ctl=new AbortController(), timer=setTimeout(()=>ctl.abort(),15000);
      try{
        const resp=await fetch(req,{cache:"no-store",signal:ctl.signal});
        clearTimeout(timer);                          // таймер — только на соединение: тело не рвём
        if(resp.ok){
          // Копию пишем в фоне: страница получает поток сразу, не после всей записи.
          const copy=resp.clone(), headers=new Headers(resp.headers);
          headers.delete("content-encoding"); headers.delete("content-length");
          // И только ЦЕЛУЮ оболочку: чужая страница (captive-сеть) или оборванный поток,
          // пришедшие на первом запуске, не должны потом подаваться как приложение.
          e.waitUntil(copy.text().then(text=>shellText(text)
            ?remember("/",new Response(text,{status:resp.status,statusText:resp.statusText,headers}))
            :null).catch(()=>{}));
        }
        return resp;
      }catch(error){throw error;}
      finally{clearTimeout(timer);}
    })());
    return;
  }

  if (sameOrigin) {
    // Свои ассеты (SDK, иконки, манифест) — cache-first с фоновым обновлением.
    e.respondWith(
      matchShell(req).then((hit) => {
        const net = fetch(req).then((resp) => {
          if (resp && resp.ok) remember(req,resp.clone());
          return resp;
        }).catch(() => hit);
        return hit || net;
      })
    );
    return;
  }

  // Кросс-ориджин (карты/шрифты с CDN) — из кэша, иначе сеть; удачный ответ кладём в кэш
  // на будущее (в т.ч. opaque-ответы no-cors — тогда и карта заработает оффлайн повторно).
  e.respondWith(
    matchShell(req).then((hit) =>
      hit || fetch(req).then((resp) => {
        remember(req,resp.clone());
        return resp;
      }).catch(() => hit)
    )
  );
});
