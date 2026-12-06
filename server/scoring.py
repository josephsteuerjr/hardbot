"""
Движок приоритета выезда — «куда выгоднее ехать». ЕДИНЫЙ ИСТОЧНИК ИСТИНЫ скоринга
(импортируется и ботом, и движком engine/ — раньше логика дублировалась в
engine/build_demo.score, что давало «две правды о том, кого везти»).

Реальность портфеля СНГ: он ХОЛОДНЫЙ. По большинству должников известны только
долг и адрес (см. SPEC + анализ реального реестра). Поэтому скоринг в два режима:

  A. РАЗВЕДКА (умолчание, нет исходов): лог(долг) + кластер по городу + свежесть
     (штраф за число прошлых выездов). Цель визита — нагенерить данные.
  B. ДОЖИМ (есть исход выезда): к базе добавляются сигналы — «Обещает оплатить»,
     «проживает клиент» (плюс); «Нет контакта», «Передана инф 3 лицу» (минус).

Killer-фильтры (зеркало выездник/курьер): для аудитории courier (Таджикистан)
«Клиент в РФ / в другой стране» — недосягаем → вниз; «на родине» → плюс. «Адрес не
существует», «Оплачен/Смерть/Тюрьма/Кредит не брал» — снимаем из очереди.

Веса (долг / кластер / свежесть) задаются снаружи и крутятся в пульте. Числовые
«магические» коэффициенты сигналов/killer-фильтров вынесены в scoring_config.py.
Города-центроиды — в едином gazetteer.py. Разбор чисел — в едином util.py.

Архитектура: score_items() — ЧИСТОЕ ядро (город уже определён вызывающим, вход не
мутирует). compute_priority() — обёртка для бота: разрешает город через parse_city,
зовёт ядро, формирует выход со списком кластеров. Движок зовёт score_items() напрямую.
"""

from __future__ import annotations
import math
import sqlite3
from collections import Counter
from datetime import date, datetime

from debt import contract_debt                     # «долг на сегодня», иначе «долг всего»
from gazetteer import parse_city, sughd_centroid   # единый газеттир (был _CITIES)
from util import num as _num                       # единый разбор чисел (был локальный _num)
import scoring_model                                 # модель ожидаемого сбора
from scoring_config import (
    SIGNALS, KILLER_RESULTS, CLAMP_MAX, COURIER_UNREACHABLE,
    COURIER_DROP_UNREACHABLE, VISIT_PURPOSE_RELATIVES,
    RESPECT_PROMISE_DATE, MIN_DAYS_BETWEEN_VISITS,
)

_int = _num
_money = _num


def _fmt_debt(d: int) -> str:
    return f"{d:,} ₽".replace(",", " ")


def _norm_weights(w: dict) -> dict:
    d = max(float(w.get("debt", 0)), 0)
    c = max(float(w.get("cluster", 0)), 0)
    f = max(float(w.get("fresh", 0)), 0)
    s = d + c + f
    if s <= 0:
        return {"debt": 0.5, "cluster": 0.3, "fresh": 0.2}
    return {"debt": d / s, "cluster": c / s, "fresh": f / s}


# --- Сигналы и killer-фильтры (числа — в scoring_config.py, прозрачно для ИБ/директора) ---
def _drop_reason(res: str, loc: str, audience: str) -> str | None:
    """Killer-фильтр: причина снятия из очереди (или None). res/loc — уже lower()."""
    if "не существ" in res:
        return "адрес не существует"
    if res in KILLER_RESULTS:
        return res
    if (COURIER_DROP_UNREACHABLE and audience == "courier"
            and any(k in loc for k in COURIER_UNREACHABLE)):
        return "клиент не в Таджикистане"
    return None


def _visit_purpose(loc: str, audience: str) -> str | None:
    """Цель визита, если самого должника по адресу не застать.

    Раньше такие договоры просто снимались из очереди. На реальном портфеле это
    12.7% договоров, давших 28.4% сбора: уехавший на заработки платит ЛУЧШЕ, а по
    адресу живут родственники — сильнейший из известных предикторов оплаты.
    Ехать надо, меняется не адрес, а с кем там разговаривать."""
    if audience == "courier" and any(k in loc for k in COURIER_UNREACHABLE):
        return VISIT_PURPOSE_RELATIVES
    return None


def _parse_date(v) -> date | None:
    """Дата из реестра — ОДНИМ правилом с остальной системой.

    Здесь жил третий по счёту парсер дат, и самый узкий: он не знал ни «01/08/2026»,
    ни хвостовых точек после копипаста. Из-за этого один и тот же договор мог
    считаться «с обещанием» в дайджесте и «без обещания» в скоринге — очередь и
    контроль обещаний расходились на ровном месте. Делегируем в db._as_date, он
    же обслуживает импорт, фильтр периода и просроченные обещания.
    """
    import db
    return db._as_date(v)


def _regulatory_drop(it: dict, today: date) -> str | None:
    """ЖЁСТКИЕ лимиты 230-ФЗ как killer-фильтры (см. scoring_config):
    обещанная дата в будущем → отложить; ≤1 визита в неделю на должника."""
    if RESPECT_PROMISE_DATE:
        pd = _parse_date(it.get("promise_date"))
        if pd and pd > today:
            return f"обещание {pd.strftime('%d.%m')}"
    if MIN_DAYS_BETWEEN_VISITS > 0:
        vd = _parse_date(it.get("visit_date"))
        if vd and 0 <= (today - vd).days < MIN_DAYS_BETWEEN_VISITS:
            return "недавно выезжали (≤1/нед)"
    return None


def _signal_adjust(res: str, loc: str, who: str, audience: str) -> tuple[int, list[str]]:
    """Сумма поправок сигналов дожима + теги-причины. res/loc/who — уже lower()."""
    adj, sig = 0, []
    for s in SIGNALS:
        if s["audience"] and audience != s["audience"]:
            continue
        haystack = {"result": res, "location": loc, "who": who}[s["field"]]
        if s["needle"] in haystack:
            adj += s["points"]
            sig.append(s["tag"])
    return adj, sig


def _reason(drop: str | None, debt: int, city: str | None, cn: int,
            visits: int, sig: list[str]) -> str:
    if drop:
        return f"⛔ {drop}"
    tags = [_fmt_debt(debt)]
    if cn >= 4 and city and city != "—":
        tags.append(f"кластер {city} ({cn})")
    if visits == 0:
        tags.append("не выезжали")
    elif visits >= 2:
        tags.append(f"{visits} выезда")
    tags += sig
    return " · ".join(tags[:4])


def _money(value: float) -> str:
    return f"≈{round(value):,} ₽".replace(",", " ")


def _score_expected(items: list[dict], weights: dict, audience: str,
                    today: date, model) -> list[dict]:
    """РЕЖИМ «ОЖИДАЕМЫЙ СБОР». Приоритет = сколько денег принесёт выезд:
    P(заплатит) × сумма(если заплатит), обе части — из модели, обученной на реальном
    портфеле. Проверка на отложенной выборке: верхние 10% очереди дают 61% сбора
    против 31% при сортировке по долгу.

    Кластер остаётся множителем, а не слагаемым: он не про деньги, а про стоимость
    объезда — рядом стоящий должник дешевле в дороге при том же ожидании. Ползунок
    «кластер» в пульте этим множителем и управляет; ползунки «долг» и «свежесть»
    в этом режиме не действуют — их знание теперь внутри модели."""
    if not items:
        return []          # пустой портфель — штатное состояние сразу после сброса
    city_counts = Counter(c for c in (it.get("city") for it in items) if c and c != "—")
    max_cluster = max(city_counts.values()) if city_counts else 1
    cluster_w = _norm_weights(weights)["cluster"]

    raw, out = [], []
    # Признаки и ожидаемый сбор считаются ОДИН раз на договор: раньше ожидание
    # считалось дважды (для нормы и для строки), а признаки — трижды (ещё и для
    # объяснения), и на 12 тысячах договоров это была треть экрана.
    fast = isinstance(model, scoring_model.Model)
    feats = [scoring_model.features(it, today) for it in items] if fast else [None] * len(items)
    # У тысяч договоров признаки совпадают полностью (категорий мало), а ожидание и
    # его объяснение зависят только от признаков — произведение лифтов и текст причин
    # считаются один раз на набор значений.
    products: dict[tuple, tuple[float, float]] = {}
    explanations: dict[tuple, list[str]] = {}

    def expectation(it, f):
        if not fast:
            return model.expected(it, today)
        key = tuple(f.values())
        if key not in products:
            products[key] = model.product(f)
        return model.capped(products[key], it.get("debt"))

    def reasons(it, f):
        if not fast:
            return scoring_model.explain(model, it, top=2, today=today)
        key = tuple(f.values())
        if key not in explanations:
            explanations[key] = scoring_model.explain(model, it, top=2, today=today, feats=f)
        return explanations[key]

    expected = [expectation(it, f) for it, f in zip(items, feats)]
    for it, exp in zip(items, expected):
        cn = city_counts.get(it.get("city"), 0)
        cluster_s = (cn / max_cluster) if max_cluster else 0.0
        raw.append(exp * (1.0 + cluster_w * cluster_s))
    top = max(raw, default=0.0) or 1.0

    for it, value, f, exp in zip(items, raw, feats, expected):
        res = (it.get("result") or "").strip().lower()
        loc = (it.get("location") or "").strip().lower()
        cn = city_counts.get(it.get("city"), 0)
        drop = _drop_reason(res, loc, audience) or _regulatory_drop(it, today)
        purpose = _visit_purpose(loc, audience)
        score = 0.0 if drop else round(value / top * 100.0, 1)

        tags = [_money(exp)]
        if purpose:
            tags.append(purpose)
        tags += reasons(it, f)
        if cn >= 4 and it.get("city") and it["city"] != "—":
            tags.append(f"кластер {it['city']} ({cn})")

        # «Разведка/дожим» остаётся: выездник по этой подписи понимает, едет он
        # за данными или закрывать. Считается ровно как раньше.
        scouted = bool(res and res != "не обработан") or ("не установ" not in loc and loc)

        out.append({
            **it,
            "debt": _num(it.get("debt")), "visits": _num(it.get("visits")),
            "expected": round(exp, 1),
            "cluster_s": round((cn / max_cluster) if max_cluster else 0.0, 4),
            "score": score, "mode": "дожим" if scouted else "разведка",
            "purpose": purpose,
            "dropped": bool(drop), "drop_reason": drop,
            "reason": f"⛔ {drop}" if drop else " · ".join(tags[:4]),
        })
    return out


def score_items(items: list[dict], weights: dict, audience: str = "courier",
                today: date | None = None, model=None) -> list[dict]:
    """ЧИСТОЕ ядро скоринга. items: [{city, debt, visits, result, location, who, ...}],
    где city уже определён вызывающим (бот — parse_city; движок — из синтетики/БД).
    Возвращает НОВЫЙ список: исходные поля + компоненты (debt_s/cluster_s/fresh_s/adj)
    + score/mode/dropped/reason. Вход НЕ мутирует, НЕ сортирует (порядок — забота caller).
    today — для регуляторных killer-фильтров (даты), по умолчанию date.today().

    Если обученная модель доступна — считаем ОЖИДАЕМЫЙ СБОР (см. _score_expected).
    Старый балльный режим остаётся: он работает без модели и служит фолбэком,
    если файл коэффициентов не доехал до сервера."""
    today = today or date.today()
    model = model if model is not None else scoring_model.load()
    if getattr(model, "is_trained", False):
        return _score_expected(items, weights, audience, today, model)

    w = _norm_weights(weights)
    city_counts = Counter(c for c in (it.get("city") for it in items) if c and c != "—")
    max_cluster = max(city_counts.values()) if city_counts else 1
    max_debt = max((_num(it.get("debt")) for it in items), default=0) or 1
    log_max = math.log10(1 + max_debt)

    out = []
    for it in items:
        debt = _num(it.get("debt"))
        debt_s = (math.log10(1 + debt) / log_max) if log_max else 0.0
        city = it.get("city")
        cn = city_counts.get(city, 0)
        cluster_s = (cn / max_cluster) if max_cluster else 0.0
        visits = _num(it.get("visits"))
        fresh_s = 1.0 / (1.0 + visits)

        base = w["debt"] * debt_s + w["cluster"] * cluster_s + w["fresh"] * fresh_s
        score = base * 100.0

        res = (it.get("result") or "").strip().lower()
        loc = (it.get("location") or "").strip().lower()
        who = (it.get("who") or "").strip().lower()
        drop = _drop_reason(res, loc, audience) or _regulatory_drop(it, today)
        adj, sig = _signal_adjust(res, loc, who, audience)
        final = 0.0 if drop else max(0.0, min(CLAMP_MAX, score + adj))
        scouted = bool(res and res != "не обработан") or ("не установ" not in loc and loc)

        out.append({
            **it,
            "debt": debt, "visits": visits, "city": city,
            "debt_s": round(debt_s, 4), "cluster_s": round(cluster_s, 4),
            "fresh_s": round(fresh_s, 4), "adj": adj,
            "score": round(final, 1), "mode": "дожим" if scouted else "разведка",
            "dropped": bool(drop), "drop_reason": drop,
            "reason": _reason(drop, debt, city, cn, visits, sig),
        })
    return out


def compute_priority(items: list[dict], weights: dict, audience: str = "courier") -> dict:
    """Бот: разрешает город (parse_city), зовёт чистое ядро, формирует выход со списком
    кластеров. Вход НЕ мутирует. items: [{client, debt, address, city, visits, result,
    location, who, partners, rep}]. → {weights, audience, total, items, cities}."""
    resolved = []
    for it in items:
        # Готовая точка из БД сильнее любого угадывания: её поставил геокодер по
        # полному адресу (или сам выездник меткой). parse_city — только фолбэк для
        # входа без координат (бот на синтетике, тесты), и он знает лишь Согд.
        disp, lat, lon = parse_city(it.get("address"), it.get("city"))
        if it.get("lat") is not None and it.get("lon") is not None:
            lat, lon = it["lat"], it["lon"]
        resolved.append({**it, "city": disp or (it.get("city") or "").strip() or "—",
                         "lat": lat, "lon": lon})

    scored = score_items(resolved, weights, audience)
    scored.sort(key=lambda x: x["score"], reverse=True)

    out = [{
        "rep": it.get("rep"), "client": it.get("client") or "—",
        "birth": it.get("birth"),
        "city": it["city"], "lat": it.get("lat"), "lon": it.get("lon"),
        "debt": it["debt"], "visits": it["visits"], "n": it.get("n", 1),
        "score": it["score"], "mode": it["mode"], "reason": it["reason"],
        "dropped": it["dropped"],
        # Ожидаемый сбор в деньгах и цель визита — то, ради чего затевался
        # новый скоринг: выездник видит не абстрактный балл, а «≈8 500 ₽,
        # работа с родственниками».
        "expected": it.get("expected"), "purpose": it.get("purpose"),
    } for it in scored]

    city_counts = Counter(it["city"] for it in resolved if it["city"] != "—")
    # Города вне курируемого Согда: центр кластера — среднее его же точек. Точки
    # собираются за один проход по договорам (прежде — отдельный проход на каждый
    # город), а среднее считается той же sum() по тому же списку — до последнего знака.
    points: dict[str, list] = {}
    for it in resolved:
        if it["city"] != "—" and it.get("lat") is not None:
            points.setdefault(it["city"], []).append((it["lat"], it["lon"]))
    cities = []
    for name, count in city_counts.most_common():
        c = sughd_centroid(name)
        if c:
            lat, lon = c[0], c[1]
        else:
            pts = points.get(name, [])
            lat = sum(p[0] for p in pts) / len(pts) if pts else None
            lon = sum(p[1] for p in pts) / len(pts) if pts else None
        cities.append({"name": name, "count": count, "lat": lat, "lon": lon})
    return {"weights": _norm_weights(weights), "audience": audience, "total": len(out),
            "items": out, "cities": cities}


def _visit_snapshot(row) -> dict:
    """Подтверждённый результат СОБСТВЕННОГО визита бота по строке (или пусто)."""
    import db
    try:
        return db.bot_visit_snapshot(row) or {}
    except Exception:                                    # noqa: BLE001
        return {}


_ITEM_FIRST_KEYS = ("address", "city", "client_location", "who_at_address", "promise_date", "bot_visit_at",
                    "partner", "product_type", "contact_with", "assign_date", "kd_date", "country",
                    "paid_months", "geo_lat", "geo_lon", "geo_precision")


_PRIORITY_SQL = ("SELECT %s FROM clients WHERE COALESCE(unassigned_reason,'') = '' "
                 "AND COALESCE(unassigned_from,'') = ''")
# Колонки реестра, которые читает список приоритета: по исходникам всех функций пути и по
# настоящему портфелю. Прежде читались все 94 колонки каждой строки — это была треть экрана.
_PRIORITY_COLUMNS = ("address", "assign_date", "birth_date", "bot_visit_at", "bot_visit_data", "city", "client",
                     "client_location", "contact_with", "contract_id", "country", "debt_today", "debt_total", "geo_lat",
                     "geo_lon", "geo_precision", "kd_date", "office_edit_data", "overall_result", "paid_months", "partner",
                     "phone", "product_type", "promise_date", "unassigned_from", "unassigned_reason", "visit_comment",
                     "visit_date", "visits_count", "who_at_address")


def _items_from_db() -> list[dict]:
    import db
    from exchange_contract import OFFICE_RESULT_SNAPSHOT_KEY
    with db.connect() as conn:
        # Откреплённый договор не должен тянуть маршрут дня: у человека с двумя
        # КД отозванный складывал долг с рабочим (группировка идёт по ФИО+ДР
        # без responsible), а человек, у которого отозвали всё, оставался в
        # индексе приоритета и перебивал одноимённого. Фильтр — по МЕТКЕ
        # открепления, а не по непустому responsible: строки, у которых
        # ответственного не было никогда, остаются в скоринге как раньше.
        try:
            rows = conn.execute(_PRIORITY_SQL % ", ".join(_PRIORITY_COLUMNS)).fetchall()
        except sqlite3.OperationalError:          # в реестре нет какой-то из колонок — читаем всё, как раньше
            rows = conn.execute(_PRIORITY_SQL % "*").fetchall()
        # Словари вместо sqlite3.Row: доступ по ключу и вопрос «есть ли ключ»
        # делаются десятки тысяч раз, по словарю они в разы быстрее.
        rows = [dict(row) for row in rows]
    persons = db._group_persons(rows)
    items = []
    for p in persons:
        cs = p["contracts"]
        # Долг договора считаем один раз: раньше его пересчитывали на каждый
        # запрошенный ключ каждого договора (88 тысяч раз на боевом портфеле).
        live = [r for r in cs if contract_debt(r) > 0]

        def first_live(key):
            """То же, но ТОЛЬКО по договорам, где долг ещё не погашен.

            У человека с двумя КД `first` брал результат с любого из них: если
            один договор закрыт («Оплачен»), killer-фильтр снимал из очереди
            человека целиком — вместе со вторым, непогашенным долгом. Деньги
            складываются по всем договорам, а исход — нет, поэтому и брать его
            надо там, где ещё есть что взыскивать."""
            for r in live:
                if key in r.keys():
                    v = r[key]
                    if v not in (None, ""):
                        return v
            return None

        # «Первое непустое» значение каждого нужного ключа — одним проходом по
        # договорам человека. Прежде это был проход по договорам на каждый ключ
        # (184 тысячи проходов на боевом портфеле).
        head: dict = {}
        for r in cs:
            keys = r.keys()
            for key in _ITEM_FIRST_KEYS:
                if key not in head and key in keys:
                    v = r[key]
                    if v not in (None, ""):
                        head[key] = v

        def outcome(key, snapshot_key=None):
            """Исход визита: сначала ДОКАЗАННЫЙ снимок собственного визита бота,
            потом значение из реестра.

            Форма выезда пишет результат в call_status, а `overall_result`
            заполняет только импорт мастера. Пока скоринг читал лишь второе, он
            не видел исхода собственного визита: человек, которому вчера
            записали «Оплачен», назавтра снова стоял в очереди."""
            if snapshot_key:
                for r in live:
                    snap = _visit_snapshot(r)
                    v = snap.get(snapshot_key) if snap else None
                    if v not in (None, ""):
                        return v
            return first_live(key) or head.get(key)

        visits = 0
        for r in cs:
            if "visits_count" in r.keys():
                visits = max(visits, _int(r["visits_count"]))
        items.append({
            "rep": p["rep"], "client": p["client"], "birth": p["birth_date"],
            "debt": p["total"],
            "address": head.get("address"), "city": head.get("city"),
            "visits": visits,
            "result": outcome("overall_result", OFFICE_RESULT_SNAPSHOT_KEY),
            "location": first_live("client_location") or head.get("client_location"),
            "who": first_live("who_at_address") or head.get("who_at_address") or "",
            "promise_date": first_live("promise_date") or head.get("promise_date"),
            # Ограничение «не чаще раза в неделю» относится только к реально
            # завершённым визитам, а не к импортному HARD visit_date.
            "visit_date": head.get("bot_visit_at"),
            "partners": p["partners"], "n": p["n"],
            # Признаки модели ожидаемого сбора. Чего нет в реестре — приходит
            # пустым и получает нейтральный лифт, модель от этого не ломается.
            "partner": head.get("partner"), "product_type": head.get("product_type"),
            "contact_with": head.get("contact_with"),
            "assign_date": head.get("assign_date"), "kd_date": head.get("kd_date"),
            "country": head.get("country"), "paid_months": head.get("paid_months"),
            # Готовая точка из БД: её ставит геокодер (или сам выездник меткой).
            # Без неё выдача заново угадывала город через parse_city, а это
            # курируемый список Согда — весь Узбекистан оставался без точек.
            "lat": head.get("geo_lat"), "lon": head.get("geo_lon"),
            "geo_precision": head.get("geo_precision"),
        })
    return items


def priority_from_db(weights: dict, audience: str = "courier", limit: int | None = None) -> dict:
    res = compute_priority(_items_from_db(), weights, audience)
    if limit:
        res = {**res, "items": res["items"][:limit]}
    return res


_PRIORITY_CACHE: dict = {}   # (data_version, audience, weights) -> индекс приоритета
# Последний посчитанный индекс, даже если он уже устарел. Нужен, чтобы открытие
# приложения никогда не ждало пересчёта: см. priority_index(allow_stale=True).
_PRIORITY_LAST: dict = {}    # (audience, weights) -> индекс предыдущей версии данных


def priority_index_is_fresh(weights: dict | None = None,
                            audience: str = "courier") -> bool:
    """Актуален ли готовый индекс для текущей версии данных."""
    import db
    w = weights or {"debt": 50, "cluster": 30, "fresh": 20}
    key = (db.data_version(), audience, tuple(sorted(w.items())))
    return key in _PRIORITY_CACHE


def priority_index(weights: dict | None = None, audience: str = "courier",
                   *, allow_stale: bool = False) -> dict:
    """{client|birth -> {score, reason, city, mode}} для подсветки списка/карты в миниаппе.

    Кэшируется по версии данных БД. Пересчёт стоит около двух секунд на боевом
    портфеле (14 тысяч договоров), а версия данных поднимается на КАЖДУЮ запись
    в карточку — включая автосохранение черновика раз в 20 секунд у любого
    выездника. Поэтому кэш почти всегда холодный, и синхронный пересчёт в
    обработчике останавливал весь сервер: aiohttp однопоточный, и эти две
    секунды ждали все остальные запросы.

    ``allow_stale=True`` — отдать предыдущий индекс немедленно, если свежего
    ещё нет. Для подсветки списка это честный компромисс: приоритет отстаёт на
    один пересчёт, зато приложение открывается мгновенно. Вызывающий сам решает,
    пересчитать ли свежий в фоне (см. priority_index_is_fresh).
    """
    import db
    w = weights or {"debt": 50, "cluster": 30, "fresh": 20}
    shape = (audience, tuple(sorted(w.items())))
    key = (db.data_version(), *shape)
    cached = _PRIORITY_CACHE.get(key)
    if cached is not None:
        return cached
    if allow_stale:
        stale = _PRIORITY_LAST.get(shape)
        if stale is not None:
            return stale
    res = compute_priority(_items_from_db(), w, audience)
    idx = {f"{it.get('client') or ''}|{it.get('birth') or ''}":
           {"score": it["score"], "reason": it["reason"],
            "city": it["city"], "mode": it["mode"]} for it in res["items"]}
    _PRIORITY_CACHE.clear()         # держим только актуальную версию (ограничиваем память)
    _PRIORITY_CACHE[key] = idx
    _PRIORITY_LAST[shape] = idx
    return idx


# Точность, при которой точка — это центр чего-то большого, а не адрес. Такие
# точки разводим джиттером (иначе весь город слипается в одну кляксу на карте) и
# по ним же гео-контроль не считает расстояние до визита.
_COARSE_PRECISION = ("city", "jamoat", "mahalla", "village", "district", "region", "")


def geocode_city_centroids(overwrite: bool = False) -> int:
    """Офлайн-геокодер по всему реестру. Возвращает число проставленных точек.

    Зовётся после каждого импорта. Раньше спрашивал только `parse_city` — это
    курируемый список городов СОГДА, оставшийся с июня, когда портфель был
    целиком таджикский. Узбекистана он не знает вообще, поэтому весь Ташкент и
    Самарканд оставались без координат: ни карты, ни маршрута дня, ни гео-контроля
    у половины сотрудников. Замерено на реальной выборке: старый путь 21 адрес из
    40, слоёный `geocode_address` — 40 из 40.

    Теперь спрашиваем слоёный геокодер (структурный разбор → GeoNames/OSM), в
    котором `parse_city` остался первым слоем, так что согдийские точки не поехали.

    `use_precise=False` жёстко: адреса должников с сервера наружу не уходят, это
    трансграничная передача ПД (см. GEOCODER_ALLOW_PUBLIC в web.py). Точный
    геокодинг живёт в пульте, на машине владельца.
    """
    import hashlib
    import db
    import geocode
    n = 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT contract_id, address, city, geo_lat, geo_src FROM clients").fetchall()
        for r in rows:
            if r["geo_src"] == "manual":               # точку поставил выездник — свято
                continue
            if r["geo_lat"] is not None and not overwrite:
                continue
            hit = geocode.geocode_address(r["address"], r["city"], use_precise=False)
            if not hit:
                continue
            lat, lon = hit["lat"], hit["lon"]
            precision = hit.get("precision") or ""
            if precision in _COARSE_PRECISION:
                h = int(hashlib.md5((r["contract_id"] or "").encode()).hexdigest(), 16)
                lat += ((h % 1000) / 1000 - 0.5) * 0.04
                lon += ((h // 1000 % 1000) / 1000 - 0.5) * 0.04
            conn.execute(
                "UPDATE clients SET geo_lat=?, geo_lon=?, geo_src=?, geo_precision=? "
                "WHERE contract_id=?",
                (round(lat, 6), round(lon, 6), hit.get("src") or "city", precision,
                 r["contract_id"]))
            n += 1
        conn.commit()
    return n


def _items_from_xlsx(path: str) -> list[dict]:
    """Автономно для __main__: прочитать сырой xlsx без БД."""
    from openpyxl import load_workbook
    from fields import FIELDS
    from db import _norm_title

    title_to_key = {_norm_title(f.title): f.key for f in FIELDS}
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    best_h, col_keys, best_n = 0, [], -1
    for i, row in enumerate(rows[:10]):
        keys = [title_to_key.get(_norm_title(c)) for c in row]
        n = sum(1 for k in keys if k)
        if n > best_n:
            best_n, best_h, col_keys = n, i, keys

    groups: dict[tuple, list] = {}
    for raw in rows[best_h + 1:]:
        if raw is None or all(v is None for v in raw):
            continue
        d = {k: (str(v).strip() if v is not None else None)
             for k, v in zip(col_keys, raw) if k}
        if not d.get("contract_id"):
            continue
        groups.setdefault((d.get("client") or "", d.get("birth_date") or ""), []).append(d)

    items = []
    for (name, _dob), ds in groups.items():
        debt = sum(contract_debt(x) for x in ds)
        visits = max((_int(x.get("visits_count")) for x in ds), default=0)

        def first(key):
            for x in ds:
                if x.get(key):
                    return x[key]
            return None

        items.append({
            "rep": ds[0].get("contract_id"), "client": name, "birth": _dob, "debt": debt,
            "address": first("address"), "city": first("city"), "visits": visits,
            "result": first("overall_result"), "location": first("client_location"),
            "who": first("who_at_address") or "",
            "partners": sorted({x.get("partner") for x in ds if x.get("partner")}),
            "n": len(ds),
        })
    return items


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else \
        r"C:\Users\yegor\Downloads\portfolio_tool\Худжанд\Кейсы на обогащение из Общего.xlsx"
    sys.stdout.reconfigure(encoding="utf-8")
    res = compute_priority(_items_from_xlsx(path),
                           {"debt": 50, "cluster": 30, "fresh": 20}, "courier")
    print(f"людей: {res['total']}   веса(норм): {res['weights']}")
    print("кластеры:", " · ".join(f"{c['name']}({c['count']})" for c in res["cities"]))
    print("\n  #  score  реж.      долг        город        выезд  клиент / почему")
    print("  " + "-" * 96)
    for i, it in enumerate(res["items"][:20], 1):
        print(f"{i:>3} {it['score']:>5}  {it['mode']:<8} {it['debt']:>10,}  "
              f"{it['city']:<12} {it['visits']:>3}    {(it['client'] or '')[:22]:<22} {it['reason']}"
              .replace(",", " "))
