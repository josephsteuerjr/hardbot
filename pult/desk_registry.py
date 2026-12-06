"""«Реестр» пульта аналитика на движке Hélène: колонки реестра, импорт,
обогащение личных книг живым Excel, выгрузки, отозванные.

Логика — та же, что у Qt-пульта (`pult/ui/registry.py`, `core/import_flow.py`),
перенесена сюда без окна: состояние выбора живёт в этом процессе, окно зовёт
маршруты `/reg/*`, `/enr/*`, `/exp/*`. Долгое (чтение книги, предпросмотр,
импорт, Excel) идёт задачей: окно спрашивает `/job` раз в секунду и показывает
журнал по ходу.
"""

from __future__ import annotations

import threading
from pathlib import Path

from pult.core import bootstrap

bootstrap.ensure_paths()

import enrich  # noqa: E402 — модуль верхнего уровня pult/, путь выше
from pult.core import enrichment as en  # noqa: E402
from pult.core import enrichment_wait as ew  # noqa: E402
from pult.core import header_map as hm  # noqa: E402
import exchange_contract as _xc  # noqa: E402 — контракт обмена (server/)
from pult.core import exchange_state as xs  # noqa: E402
from pult.core import registry_import as ri  # noqa: E402
from pult.core.constants import (  # noqa: E402
    LIMITED_TEST_ENRICH_DISABLED_MESSAGE,
    LIMITED_TEST_ENRICH_WRITES_ENABLED,
    LIMITED_TEST_MASTER_IMPORT_DISABLED_MESSAGE,
    LIMITED_TEST_MASTER_IMPORT_UI_ENABLED,
)
from pult.core.dashboard import period_text  # noqa: E402
from pult.core.export import (export_confirm_text, export_request,  # noqa: E402
                              write_markers_xlsx, write_registry_xlsx)
from pult.core.text import fmt_n  # noqa: E402

_lock = threading.RLock()
def _empty_state() -> dict:
    return {
    "col_path": "", "col_analysis": None,
    "book": None, "preview": None, "office_conflicts": [], "office_decisions": {},
    "enr_fields": None, "enr_matched": [], "enr_check": None, "enr_decisions": {},
    "exp_data": None, "exp_request": None, "last_receipt": None,
    }


S: dict = _empty_state()


def reset_context() -> None:
    """Предпросмотр, решения и выгрузки относятся только к своему контуру."""
    with _lock:
        S.clear()
        S.update(_empty_state())


def route(path: str, body: dict, *, admin, start_job, settings):
    h = _ROUTES.get(path)
    if h is None:
        raise KeyError(f"нет такого маршрута: {path}")
    return h(body, admin=admin, start_job=start_job, settings=settings)


# --- колонки реестра ---------------------------------------------------------------
def _columns_view() -> dict:
    a = S["col_analysis"] or {}
    return {"caption": ri.columns_caption(S["col_path"], a) if S["col_path"] else "",
            "state": ri.columns_state_text(a) if a else "",
            "rows": hm.decisions_from_map(a.get("unknown") or []),
            "options": hm.decision_options(a.get("missing") or []),
            "summary": hm.map_summary(hm.current_map())}


def columns_reload(body, *, admin, **_):
    try:
        hm.remember(admin("GET", "/admin/registry_columns.json"))
    except RuntimeError as exc:
        return {"summary": f"Карта колонок недоступна: {exc}"}
    return _columns_view()


def columns_check(body, *, admin, start_job, **_):
    path = str(body.get("path") or "")

    def work(say):
        say("Читаю шапку " + Path(path).name + "…")
        hm.remember(admin("GET", "/admin/registry_columns.json"))
        S["col_path"] = path
        S["col_analysis"] = hm.analyze(hm.read_header_grid(path))
        return _columns_view()
    return {"job": start_job("columns", work)}


def columns_save(body, *, admin, **_):
    if not S["col_analysis"]:
        raise RuntimeError("Сначала проверь книгу")
    new_map = hm.apply_decisions(hm.current_map(), list(body.get("decisions") or []))
    answer = admin("POST", "/admin/registry_columns.json", {"map": new_map})
    if isinstance(answer, dict) and answer.get("error"):
        raise RuntimeError(answer["error"])
    hm.update_map(answer.get("map"))
    if S["col_path"]:
        S["col_analysis"] = hm.analyze(hm.read_header_grid(S["col_path"]))
    return _columns_view()


# --- импорт --------------------------------------------------------------------------
def _book_view(selected=None) -> dict:
    book = S["book"] or {}
    sel = set(selected if selected is not None else book.get("_selected") or [])
    return {"caption": ri.file_caption(book) if book else "",
            "profile": book.get("import_profile", "hard"),
            "employees": [{"key": e["key"], "name": e["name"], "note": ri.employee_note(e),
                           "file_count": e.get("file_count", 0), "db_count": e.get("db_count", 0),
                           "in_db": bool(e.get("db_count"))}
                          for e in book.get("employees") or []],
            "selected": sorted(sel)}


def imp_pick(body, *, admin, start_job, settings, **_):
    path = str(body.get("path") or "")

    def work(say):
        say("Читаю " + Path(path).name + "…")
        try:
            hm.remember(admin("GET", "/admin/registry_columns.json"))
        except Exception:  # noqa: BLE001 — старый сервер: читаем по контракту
            pass
        book = ri.read_registry(path)
        stats = admin("GET", "/admin/stats")
        book["db_employees"] = list(stats.get("employees") or [])
        book["db_soft_employees"] = list(stats.get("soft_employees") or [])
        profile = ri.import_preferences(settings).get("profile", "hard")
        try:
            ri.select_profile(book, profile, book["db_employees"], book["db_soft_employees"])
        except ValueError:
            ri.select_profile(book, "hard", book["db_employees"], book["db_soft_employees"])
        head, first, c_id, c_who = ri.grid_layout(book["grid"])
        book.update(head=head, first=first, c_id=c_id, c_who=c_who)
        ri.restore_import_selection(book, settings)
        with _lock:
            S["book"], S["preview"] = book, None
            S["office_conflicts"], S["office_decisions"] = [], {}
        return _book_view()
    return {"job": start_job("pick", work)}


def imp_selection(body, *, settings, **_):
    """«снять / есть в БД / все» и подпись кнопки предпросмотра."""
    book = S["book"] or {}
    if body.get("profile") and body["profile"] != book.get("import_profile", "hard"):
        ri.select_profile(book, body["profile"], book.get("db_employees"), book.get("db_soft_employees"))
        ri.restore_import_selection(book, settings)
        ri.remember_import_selection(book, book["_selected"], settings)
        settings.save()
        S["preview"] = None
        return _book_view()
    mode = body.get("mode")
    if mode == "all":
        sel = {e["key"] for e in book.get("employees") or []}
    elif mode == "none":
        sel = set()
    elif mode == "existing":
        sel = ri.existing_import_selection(book.get("employees") or [])
    else:
        sel = set(body.get("selected") or [])
    ri.remember_import_selection(book, sel, settings)
    settings.save()
    S["preview"] = None
    return {"selected": sorted(sel),
            "button": ri.preview_button_text(book, sel, True)}


def _signature(book, sel, full, restore, comments, soft_edits=False, excluded=(), decisions=()):
    # Решения передаются картой {(ключ звонка, поле): договор}; порядок в подписи не важен — важен состав.
    chosen = sorted((str(call), str(field), str(winner)) for (call, field), winner in (decisions or {}).items())
    return (book.get("file_sha256"), book.get("import_profile", "hard"),
            tuple(sorted(sel)), True, True, bool(comments), True, tuple(sorted(set(excluded))),
            tuple(chosen))


def imp_preview(body, *, admin, start_job, **_):
    if not LIMITED_TEST_MASTER_IMPORT_UI_ENABLED:
        raise RuntimeError(LIMITED_TEST_MASTER_IMPORT_DISABLED_MESSAGE)
    book = S["book"]
    if not book:
        raise RuntimeError("Сначала выбери реестр")
    picked = sorted(set(body.get("selected") or []))
    if not picked:
        raise RuntimeError("Отметь хотя бы одного сотрудника")
    # Mandatory import policy, including requests from older saved UI state.
    full, restore, comments = True, True, bool(body.get("replace_comments"))
    soft_edits = True
    excluded=body.get('exclude_contracts') or []
    filtered,excluded_rows=ri.exclude_contracts(book,excluded)
    # Выбор по спорным правкам звонка приходит из экрана: {(ключ звонка, поле): договор-победитель}.
    decisions = {(str(c.get("call")), str(c.get("field"))): str(c.get("winner"))
                 for c in (body.get("office_choices") or [])
                 if isinstance(c, dict) and c.get("call") and c.get("field") and c.get("winner")}
    sig = _signature(book, picked, full, restore, comments, soft_edits, excluded, decisions)

    def work(say):
        say(f"Проверяю импорт {Path(book['path']).name}: {len(picked)} сотр…")
        prepared, proof_path = ri.prepare_import(filtered, picked, full_registry=full,
                                                 force_test_subset=restore)
        pbody = ri.preview_body(prepared, full_registry=full, restore_manual=restore,
                                replace_current_comments=comments, allow_soft_office_edits=soft_edits,
                                office_choices=ri.office_choices(decisions))
        d = xs.post_import(admin, "/admin/import/preview.json", pbody,
                           sheet=_xc.WORKBOOK_SHEET_NAME, timeout=180, log=say)
        conflicts = ri.office_conflict_view(d)
        if d.get("error"):
            S["preview"] = None
            # Спорные правки — не отказ, а вопрос оператору: покажем выбор, а не одну фразу.
            if conflicts:
                S["office_conflicts"] = conflicts
                S["office_decisions"] = {}
                return {"error": "В файле разные офисные исправления одного звонка у договоров одного клиента. "
                                 "Выберите для каждого спора, какое значение записать, и снова нажмите «Предпросмотр».",
                        "conflicts": conflicts}
            return {"error": ri.import_error_text(d, proof_path, registration_hint_wanted=False)}
        expected = ri.expected_from_preview(d, pbody)
        if isinstance(expected, str):
            S["preview"] = None
            return {"error": expected}
        S["preview"] = {"body": {**pbody, **expected}, "meta": prepared, "sig": sig, "proof": proof_path}
        notes = ri.import_notes(d)
        if excluded_rows:notes.insert(0,f'По выбранным номерам договоров исключено строк: {excluded_rows}.')
        notes.insert(0, ri.preview_headline(d, full))
        return {"pairs": ri.import_pairs(d), "notes": notes, "apply": ri.apply_button_label(d),
                "unassigned": int(d.get("auto_unassigned") or 0)}
    return {"job": start_job("preview", work)}


def imp_apply(body, *, admin, start_job, **_):
    pv = S["preview"]
    book = S["book"] or {}
    decisions = {(str(c.get("call")), str(c.get("field"))): str(c.get("winner"))
                 for c in (body.get("office_choices") or [])
                 if isinstance(c, dict) and c.get("call") and c.get("field") and c.get("winner")}
    sig = _signature(book, body.get("selected") or [], body.get("full"), body.get("restore_manual"),
                     body.get("replace_comments"), body.get("soft_edits"), body.get('exclude_contracts') or [], decisions)
    if not pv or pv["sig"] != sig:
        S["preview"] = None
        raise RuntimeError("Сначала сделай свежий предпросмотр импорта")

    def work(say):
        say("Применяю проверенный импорт…")
        meta = pv["meta"]
        registered = None
        try:
            registered = admin("POST", "/admin/import/authorize.json",
                               {"source_kind": meta["source_kind"], "source_proof": meta["source_proof"]},
                               timeout=60)
        except Exception:  # noqa: BLE001 — регистратор закрыт: подскажем команду
            registered = None
        d = xs.post_import(admin, "/admin/import.json", pv["body"],
                           sheet=_xc.WORKBOOK_SHEET_NAME, timeout=180, log=say)
        if isinstance(d, dict) and d.get("error"):
            d = {**d, "_proof_digest": meta["proof_digest"], "_source_kind": meta["source_kind"],
                 "_registered": bool(registered and registered.get("ok"))}
            if d.get("preview_stale"):
                S["preview"] = None
            return {"error": ri.import_error_text(d, pv["proof"], registration_hint_wanted=True)}
        S["preview"] = None
        text, err = ri.apply_toast(d)
        return {"pairs": ri.import_pairs(d), "notes": ri.import_notes(d), "toast": text, "toast_err": err}
    return {"job": start_job("apply", work)}


def imp_state(body, **_):
    return {**_book_view(), "has_preview": bool(S["preview"])}


# --- обогащение ------------------------------------------------------------------------
def _base(settings) -> str:
    return str(settings.get("scatterBase") or "")


def enr_state(body, *, settings, **_):
    base = _base(settings)
    since, until = en.suggest_window(en.receipt_dir(base)) if base else ("", "")
    return {"base": base, "since": since, "until": until,
            "writes": LIMITED_TEST_ENRICH_WRITES_ENABLED,
            "whole_title": en.WHOLE_HISTORY_TITLE, "whole_text": en.WHOLE_HISTORY_TEXT,
            "decision_hint": en.DECISION_HINT, "decision_labels": en.DECISION_LABELS,
            "conflict_columns": en.CONFLICT_COLUMNS}


def enr_base(body, *, settings, **_):
    settings["scatterBase"] = str(body.get("path") or "")
    settings.save()
    return enr_state({}, settings=settings)


def enr_preview(body, *, admin, start_job, settings, **_):
    base = _base(settings)
    if not base:
        raise RuntimeError("Сначала выбери папку с республиками")

    def work(say):
        say("Проверяю: данные сервера + папки сотрудников…")
        d = admin("GET", "/admin/export.json", timeout=120)
        enrich.validate_server_export(d)
        by_emp = enrich.split_by_employee(d["rows"])
        fmap = en.folder_map(base)
        matched, nofolder, nofile = en.match_employees(by_emp, fmap)
        S["enr_fields"], S["enr_matched"], S["enr_check"] = d["fields"], matched, None
        return {"pairs": en.preview_pairs(by_emp, matched),
                "warning": en.preview_warning(by_emp, matched, nofolder, nofile),
                "matched": [{"key": m["key"], "employee": m["employee"], "profile": m["profile"], "note": en.pick_note(m)}
                            for m in matched]}
    return {"job": start_job("enr_preview", work)}


def _picked(keys) -> list[dict]:
    keys = set(keys or [])
    return [m for m in S["enr_matched"] if m["key"] in keys]


def _ledger(admin, employees):
    answer = admin("GET", en.ledger_query(employees) + "&books=1", timeout=120) or {}
    return {**dict(answer.get("ledger") or {}), "_books": dict(answer.get("books") or {})}


def _conf(c: list[dict]) -> list[dict]:
    return [{"contract_id": str(x.get("contract_id") or ""), "key": str(x.get("key") or ""),
             "book_path": str(x.get("book_path") or ""),
             "row": en.conflict_row(x)} for x in c]


def enr_check(body, *, admin, start_job, **_):
    picked = _picked(body.get("keys"))
    if not picked:
        raise RuntimeError("Никто не выбран")
    since, until = str(body.get("since") or ""), str(body.get("until") or "")

    def work(say):
        ledger = _ledger(admin, [m["employee"] for m in picked])
        kwargs = en.preview_kwargs(since=since, until=until, ledger=ledger)
        results = enrich.preview_many(en.build_jobs(picked), S["enr_fields"], say, **kwargs)
        conflicts, office = en.collect_conflicts(results)
        S["enr_check"] = {"keys": sorted(m["key"] for m in picked), "since": since, "until": until,
                          "conflict_count":len(conflicts)+len(office)}
        return {"lines": en.preview_lines(results), "conflicts": _conf(conflicts), "office": _conf(office)}
    return {"job": start_job("enr_check", work)}


def enr_confirm(body, **_):
    picked = _picked(body.get("keys"))
    since, until = str(body.get("since") or ""), str(body.get("until") or "")
    decisions = _decisions(body, picked, since, until)
    checked=S['enr_check']
    valid=bool(checked and checked['keys']==sorted(m['key'] for m in picked)
               and (checked['since'],checked['until'])==(since,until))
    note=(en.confirm_decisions_note(decisions,max(0,int(checked.get('conflict_count',0))-len(decisions)))
          or 'Проверка конфликтов для выбранного набора выполнена.') if valid else en.NO_CHECK_NOTE
    return {"text": en.confirm_text(len(picked), len(en.build_jobs(picked)), since, until)
            + (("\n\n" + note) if note else ""), "whole": not (since or until)}


def _decisions(body, picked, since, until) -> dict:
    pv = S["enr_check"]
    if not pv or pv["keys"] != sorted(m["key"] for m in picked) or (pv["since"], pv["until"]) != (since, until):
        return {}
    return {en.conflict_key(d): str(d["decision"]) for d in body.get("decisions") or []}


def enr_apply(body, *, admin, start_job, settings, **_):
    if not LIMITED_TEST_ENRICH_WRITES_ENABLED:
        raise RuntimeError(LIMITED_TEST_ENRICH_DISABLED_MESSAGE)
    picked = _picked(body.get("keys"))
    if not picked:
        raise RuntimeError("Никто не выбран")
    since, until = str(body.get("since") or ""), str(body.get("until") or "")
    decisions = _decisions(body, picked, since, until)
    base = _base(settings)

    def on_delivered(payload: dict):
        return admin("POST", "/admin/enrichment/ledger.json", payload, timeout=120)

    def work(say):
        ledger = _ledger(admin, [m["employee"] for m in picked])
        kwargs = en.enrich_many_kwargs(since=since, until=until, backup_root=en.backup_root(base),
                                       receipt_dir=en.receipt_dir(base), ledger=ledger,
                                       on_delivered=on_delivered, server_authoritative=False,
                                       decisions=decisions)
        # Книга едет на шару только проверенной: Excel работает с локальной копией
        # (опыт 30.09–01.10.2026: те же книги, в 2–6 раз быстрее, занятую или
        # изменённую за время прогона книгу не трогает). Переключателя нет.
        results = enrich.enrich_many(en.build_jobs(picked), S["enr_fields"], say,
                                     engine="local", **kwargs)
        S["last_receipt"] = next((r.get("receipt") for r in results if r.get("receipt")), None)
        S["enr_check"] = None
        conflicts, office = en.collect_conflicts(results)
        # Книги, которые оператор только что прогнал руками, с листа ожидания снимаются: их прежнее
        # ожидание несло бы старый слепок строк и могло бы записать старое поверх свежего. Занятые
        # тут же встают в лист заново — со свежими строками (адверсарное ревью 06.12.2026).
        _drop_waited(results)
        # Занятые книги — в лист ожидания: допишутся сами, когда их закроют.
        parked = _park_busy_books(picked, results, since, until, decisions, base, say)
        text, err = en.toast_text(results)
        return {"lines": en.report_lines(results), "ledger_error": en.ledger_error(results),
                "conflicts": _conf(conflicts), "office": _conf(office), "toast": text, "toast_err": err,
                "parked": parked["notes"]}
    return {"job": start_job("enr_apply", work)}


def _resolved(path) -> str:
    # Результат несёт разрешённый путь, задание — сырой из настроек пульта.
    return str(Path(path).resolve())


NO_FIELDS_TEXT = "Карта полей не получена: книга остаётся в листе ожидания"
LEDGER_NOT_SENT_TEXT = ("Книга дописана, но реестр доставленного на сервер не отправлен — историю "
                        "доставки на сервере не видно. Отправьте его кнопкой «Отправить реестр доставки».")
# Ожидания, чья книга дописывается прямо сейчас (задача идёт): «Не записывать» их не снимает.
_ACTIVE_WAITS: set = set()
_BUSY_SEEN: dict = {}          # путь → (момент, владелец): экрану хватает состояния не старее пары секунд
BUSY_CACHE_SECONDS = 2.0


def _drop_waited(results: list[dict]) -> None:
    """После ручного прогона: снять с листа ожидания книги, до которых он дошёл (их прежнее ожидание
    несло бы старый слепок строк), а записанные — убрать из «не записано» (предупреждение исполнено)."""
    from pult import desk_backend

    reached = [r for r in results if not r.get("not_attempted")]
    attempted = {_resolved(r.get("path") or r.get("file")) for r in reached}
    written = {_resolved(r.get("path") or r.get("file")) for r in reached if "error" not in r}
    if not attempted:
        return
    try:
        waits = ew.Waits(desk_backend.job_journal())
        profile = desk_backend.job_profile()
        waits.drop_open(profile, attempted, active=_ACTIVE_WAITS)
        if written:
            waits.resolve_lost(profile, written)
    except Exception:  # noqa: BLE001 — лист ожидания не важнее отчёта о прогоне
        pass


def _park_busy_books(picked: list[dict], results: list[dict], since: str, until: str,
                     decisions: dict, base: str, say=lambda s: None) -> dict:
    """Книги, которые не записались, потому что заняты, — в лист ожидания.

    В отчёте они остаются со своей причиной (ошибкой), но с пометкой ``waiting``:
    счётчики честно говорят «не записано», а оператор видит, что прогонять
    книгу заново руками не нужно."""
    from pult import desk_backend

    by_path = {_resolved(r.get("path") or r.get("file")): r for r in results
               if r.get("error") and not r.get("not_attempted") and not r.get("written_unverified")}
    notes, failed = [], []
    for job in en.build_jobs(picked):
        result = by_path.get(_resolved(job["path"]))
        if not result or not ew.busy_reason(result.get("error")):
            continue
        try:
            ew.Waits(desk_backend.job_journal()).add(desk_backend.job_profile(), {
                "employee": job["employee"], "path": job["path"], "rows": job["rows"], "since": since, "until": until,
                "base": base, "decisions": [[list(k), v] for k, v in decisions.items()],
                # Карта полей той же выгрузки, что и строки: после перезапуска пульта память пуста,
                # а дописыванию без карты не обойтись (ревью 06.12: книга выбывала из листа с ошибкой).
                "fields": S.get("enr_fields")})
        except Exception as exc:  # noqa: BLE001 — лист ожидания не важнее отчёта о прогоне
            failed.append(f"{job['employee']} — {Path(job['path']).name}: книга занята, поставить в лист ожидания не удалось ({exc})")
            continue
        result["waiting"] = True
        notes.append(f"{job['employee']} — {Path(job['path']).name}: книга занята — стоит в листе ожидания, "
                     "допишется сама, когда её закроют")
    for line in notes + failed:
        say(line)
    return {"notes": notes + failed, "done": len(notes)}


def _wait_fields(item: dict, admin, say) -> list | None:
    """Карта полей для дописывания: та, с которой книгу поставили в лист (она согласована
    со строками задания), иначе карта в памяти пульта, иначе — свежая с сервера.
    None — сервер не ответил: книгу не трогаем, она остаётся в листе."""
    fields = item.get("fields") or S.get("enr_fields")
    if fields:
        return fields
    try:
        say("Запрашиваю у сервера карту полей…")
        data = admin("GET", "/admin/export.json", timeout=180)
        enrich.validate_server_export(data)
        fields = data["fields"]
    except Exception as exc:  # noqa: BLE001 — любая неудача запроса оставляет книгу в листе
        say(f"Карта полей не получена ({str(exc)[:200]}); книга остаётся в листе ожидания")
        return None
    S["enr_fields"] = fields
    return fields


def _write_waited(item: dict, admin, settings, say=lambda s: None) -> dict:
    """Дописать одну книгу из листа ожидания той же записью, что и обычный прогон.

    Любой отказ — в том числе до Excel (сервер недоступен, не выбрана папка) — возвращается
    результатом с ошибкой: иначе он минует отметку попытки, и обход повторял бы его
    каждые RETRY_SECONDS (адверсарное ревью 06.12.2026)."""
    try:
        return _write_waited_inner(item, admin, settings, say)
    except Exception as exc:  # noqa: BLE001 — причина уходит в лист, книга остаётся в нём
        text = f"Попытка дописать не состоялась: {str(exc)[:300]}"
        say(f"{Path(item['path']).name}: {text}")
        return {"error": text, "waiting": True, "not_attempted": True}


def _write_waited_inner(item: dict, admin, settings, say=lambda s: None) -> dict:
    fields = _wait_fields(item, admin, say)
    if fields is None:
        return {"error": NO_FIELDS_TEXT, "waiting": True}
    base = _base(settings)
    job = {"employee": item["employee"], "path": item["path"], "rows": item["rows"]}
    decisions = {tuple(k): v for k, v in (item.get("decisions") or [])}

    def on_delivered(payload: dict):
        return admin("POST", "/admin/enrichment/ledger.json", payload, timeout=120)

    ledger = _ledger(admin, [item["employee"]])
    kwargs = en.enrich_many_kwargs(since=item.get("since") or "", until=item.get("until") or "",
                                   backup_root=en.backup_root(base), receipt_dir=en.receipt_dir(base),
                                   ledger=ledger, on_delivered=on_delivered, server_authoritative=False,
                                   decisions=decisions)
    results = enrich.enrich_many([job], fields, engine="local", **kwargs)
    S["last_receipt"] = next((r.get("receipt") for r in results if r.get("receipt")), None)
    return results[0] if results else {"error": "не дошла очередь"}


def _wait_finished(item: dict, result: dict, waits, profile: str, say) -> dict:
    """Исход дописывания: ещё занята (или попытка не состоялась — нет карты полей, сервер
    недоступен) — остаётся в листе; другая ошибка — закрывается с исходом (повторять её
    бессмысленно); записано — закрывается удачно. Книга записана, а реестр доставленного
    на сервер не ушёл — удачей не считается: закрытое ожидание несёт квитанцию, и экран
    предлагает отправить реестр повторно (адверсарное ревью 06.12.2026)."""
    import time

    wait_id = item["id"]
    name = str(Path(item["path"]).name)
    if result.get("error"):
        # «Всё ещё занята» — обычное дело для листа, ряда неудач не считает; отказ до Excel — считает.
        busy = ew.busy_reason(result["error"])
        waits.mark_attempt(wait_id, result["error"], counted=not busy)
        if busy:
            say(f"{name}: книга всё ещё занята — остаётся в листе ожидания")
            return {"waiting": True, "error": result["error"]}
        if result.get("waiting"):
            return {"waiting": True, "error": result["error"]}
        waits.finish(profile, wait_id, {"ok": False, "error": result["error"], "at": time.time(),
                                        "employee": item["employee"], "file": name})
        return {"error": result["error"]}
    if result.get("ledger_error"):
        text = f"{LEDGER_NOT_SENT_TEXT} ({str(result['ledger_error'])[:300]})"
        waits.finish(profile, wait_id, {"ok": False, "ledger_error": True, "error": text,
                                        "receipt": str(result.get("receipt") or ""), "at": time.time(),
                                        "employee": item["employee"], "file": name})
        say(f"{name}: дописана, но реестр доставленного на сервер не отправлён — отправьте его кнопкой в «Не записано»")
        return {"error": text, "ledger_error": result["ledger_error"], "lines": en.report_lines([result]),
                "toast": en.toast_text([result])[0]}
    waits.finish(profile, wait_id, {"ok": True, "at": time.time(), "employee": item["employee"],
                                    "file": name})     # записанная книга снимает и прежнее «не записано» о себе
    say(f"{name}: дописано")
    return {"ok": True, "lines": en.report_lines([result]), "toast": en.toast_text([result])[0]}


def _wait_start(item: dict, admin, start_job, settings, waits, profile: str):
    """Запустить задачу дописывания книги из листа ожидания; False — пульт занят."""
    from pult import desk_backend

    def work(say):
        _ACTIVE_WAITS.add(item["id"])
        try:
            say(f"{item['employee']} — {Path(item['path']).name}: дописываю после закрытия книги…")
            return _wait_finished(item, _write_waited(item, admin, settings, say), waits, profile, say)
        finally:
            _ACTIVE_WAITS.discard(item["id"])

    try:
        return {"job": start_job("enr_wait", work)}
    except desk_backend.JobBusyError:
        return False


def wait_auto(item: dict, admin, start_job, settings, waits, profile: str):
    """Готова ли эта книга листа к попытке. Занятой не занимаемся — ждём; недавно пробовали —
    тоже ждём (настоящая попытка открывает Excel, пауза — ew.retry_delay); пульт занят другой
    задачей — ждём (не ошибка, и другие книги тоже ждут его). Содержимое задания разбирается
    только у книги, до которой дошла очередь."""
    import time

    if enrich.workbook_busy_owner(item["path"]) is not None:
        return None
    if time.time() - (item.get("last_attempt") or 0) < ew.retry_delay(item):
        return None
    full = waits.get(profile, item["id"])
    if not full:
        return None
    return _wait_start(full, admin, start_job, settings, waits, profile)


def wait_pass(admin, start_job, settings, waits, profile: str):
    """Один шаг фонового обхода листа ожидания: первая свободная книга, до которой дошла очередь
    (старые первыми). Занятая или недавно пробованная не задерживает остальные; пульт занят —
    шаг окончен, ни одну книгу сейчас не запустить."""
    for item in waits.summary(profile):
        started = wait_auto(item, admin, start_job, settings, waits, profile)
        if started is not None:
            return started
    return None


def _busy_owner_seen(path: str):
    """Кто держит книгу — для экрана: не чаще раза в BUSY_CACHE_SECONDS на книгу, чтобы каждая
    перерисовка не ходила на шар (недоступная шара отвечает десятки секунд). Решение писать
    принимается настоящей проверкой, не этой."""
    import time

    seen = _BUSY_SEEN.get(path)
    if seen and time.time() - seen[0] < BUSY_CACHE_SECONDS:
        return seen[1]
    owner = enrich.workbook_busy_owner(path)
    _BUSY_SEEN[path] = (time.time(), owner)
    return owner


def enr_waits(body, *, settings, **_):
    """Лист ожидания: что ждёт, кто держит книгу, сколько проб и когда следующая; и какие книги
    из листа так и не были записаны (устарели, вытеснены, ошибка) либо записаны без реестра
    доставленного — с причиной и что делать."""
    import time

    from pult import desk_backend

    waits = ew.Waits(desk_backend.job_journal())
    profile = desk_backend.job_profile()
    now = time.time()
    out = []
    for item in waits.summary(profile):          # без содержимого заданий: экрану нужны только сведения
        try:
            owner = _busy_owner_seen(item["path"])
        except Exception:  # noqa: BLE001 — путь мог исчезнуть; покажем без владельца
            owner = ""
        reason = item.get("last_reason") or ""
        out.append({"id": item["id"], "employee": item["employee"], "file": str(Path(item["path"]).name),
                    "created": item["created"], "attempts": item["attempts"], "busy": owner is not None,
                    "owner": owner or "", "retry_in": round(max(0.0, (item.get("last_attempt") or 0) + ew.retry_delay(item) - now)),
                    # «Всё ещё занята» для ожидающей книги — не новость; показываем прочие причины.
                    "last_reason": "" if ew.busy_reason(reason) else reason})
    lost = []
    for w in waits.recent(profile, limit=ew.MAX_WAITS):
        outcome = w.get("outcome") or {}
        if outcome.get("ok"):
            continue
        lost.append({"id": w["id"], "employee": w["employee"], "file": str(Path(w["path"]).name), "at": w.get("done"),
                     "reason": str(outcome.get("error") or "причина не записана"),
                     # Книга дописана, не ушёл только реестр доставленного: новый прогон не нужен —
                     # нужна повторная отправка (кнопка «Отправить реестр доставки»).
                     "advice": "replay" if outcome.get("ledger_error") else ""})
    return {"waits": out, "lost": lost}


def enr_wait_now(body, *, admin, start_job, settings, **_):
    """Дописать книгу из листа ожидания сейчас."""
    from pult import desk_backend

    profile = desk_backend.job_profile()
    waits = ew.Waits(desk_backend.job_journal())
    wait_id = int(body.get("id") or 0)
    item = waits.get(profile, wait_id)
    if not item:
        raise RuntimeError("Этой книги уже нет в листе ожидания")
    if wait_id in _ACTIVE_WAITS:
        raise RuntimeError(f"{Path(item['path']).name}: книга дописывается прямо сейчас — дождитесь конца операции.")
    owner = enrich.workbook_busy_owner(item["path"])
    if owner is not None:
        raise RuntimeError(f"{Path(item['path']).name}: книга всё ещё занята{(' — её держит открытой ' + owner) if owner else ''}. "
                           "Закройте её в Excel и нажмите ещё раз.")
    started = _wait_start(item, admin, start_job, settings, waits, profile)
    if not started:
        raise RuntimeError("Дождитесь завершения текущей операции.")
    return started


def enr_wait_forget(body, *, settings, **_):
    """Убрать книгу из листа ожидания, не записывая её."""
    from pult import desk_backend

    profile = desk_backend.job_profile()
    wait_id = int(body.get("id") or 0)
    waits = ew.Waits(desk_backend.job_journal())
    item = waits.get(profile, wait_id)
    if not item:
        return {"ok": False}
    if wait_id in _ACTIVE_WAITS:
        # Снять ожидание — не отменить запись, которая идёт: оператор решил бы, что отменил.
        raise RuntimeError(f"{Path(item['path']).name}: книга дописывается прямо сейчас — дождитесь конца операции.")
    waits.finish(profile, wait_id, None)
    return {"ok": True}


def enr_lost_forget(body, *, settings, **_):
    """Скрыть книги из «Не записано» (оператор их видел): без списка — весь блок, со списком — перечисленные."""
    from pult import desk_backend

    ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()]
    hidden = ew.Waits(desk_backend.job_journal()).forget_closed(desk_backend.job_profile(), ids or None)
    return {"ok": True, "hidden": hidden}


def enr_replay(body, *, admin, start_job, settings, **_):
    """Отправить реестр доставленного повторно: из квитанции книги блока «Не записано» (её номер —
    body.id) либо из квитанции последнего прогона."""
    from pult import desk_backend

    profile = desk_backend.job_profile()
    wait_id = int(body.get("id") or 0)
    receipt = ""
    if wait_id:
        entry = next((w for w in ew.Waits(desk_backend.job_journal()).recent(profile, ew.MAX_WAITS)
                      if w["id"] == wait_id), None)
        receipt = str(((entry or {}).get("outcome") or {}).get("receipt") or "")
        if not receipt:
            raise RuntimeError("Квитанция этой книги не найдена — реестр доставленного отправляется из неё")
    receipt = receipt or S["last_receipt"] or en.last_receipt(en.receipt_dir(_base(settings)))
    if not receipt:
        raise RuntimeError("Квитанция последнего прогона не найдена")

    def work(say):
        d = en.replay_receipt(receipt, lambda p: admin("POST", "/admin/enrichment/ledger.json", p, timeout=120))
        if wait_id:
            # Реестр доставленного ушёл — книга больше не числится в «не записано».
            ew.Waits(desk_backend.job_journal()).forget_closed(profile, [wait_id])
        return {"toast": f"Реестр доставленного отправлен: записано {fmt_n(d.get('recorded'))}"}
    return {"job": start_job("enr_replay", work)}


# --- выгрузки, период, отозванные -----------------------------------------------------------
def exp_employees(body, *, admin, **_):
    stats = admin("GET", "/admin/stats")
    S["exp_db"] = [*list(stats.get("employees") or []),
                   *list(stats.get("soft_employees") or [])]
    rows = ri.merge_import_employees([], S["exp_db"])
    return {"employees": [{"key": e["key"], "name": e["name"], "count": e.get("db_count") or 0} for e in rows]}


def exp_prepare(body, *, admin, start_job, **_):
    employees = ri.merge_import_employees([], S.get("exp_db") or [])
    request = export_request(employees, set(body.get("selected") or []),
                             str(body.get("since") or ""), str(body.get("until") or ""))

    def work(say):
        say("Готовлю точный состав выгрузки…")
        d = admin("GET", request["path"], timeout=120)
        enrich.validate_server_export(d)
        S["exp_data"], S["exp_request"] = d, request
        return {"confirm": export_confirm_text(request, len(d["rows"]))}
    return {"job": start_job("exp_prepare", work)}


def exp_save(body, *, start_job, **_):
    path = str(body.get("path") or "")
    d = S["exp_data"]
    if not d or not path:
        raise RuntimeError("Сначала подготовь выгрузку")

    def work(say):
        write_registry_xlsx(path, d["fields"], d["rows"])
        return {"toast": f"Сохранено: {path} ({fmt_n(len(d['rows']))} строк)", "path": path}
    return {"job": start_job("exp_save", work)}


def exp_markers(body, *, admin, start_job, **_):
    path = str(body.get("path") or "")

    def work(say):
        d = admin("GET", "/admin/markers.json", timeout=120)
        write_markers_xlsx(path, d["rows"])
        return {"toast": f"Сохранено: {path} ({fmt_n(len(d['rows']))} меток)", "path": path}
    return {"job": start_job("exp_markers", work)}


def period(body, *, admin, **_):
    if body.get("set"):
        d = admin("POST", "/admin/period", {"from": body.get("from") or "", "to": body.get("to") or ""})
    else:
        d = admin("GET", "/admin/period")
    return {**d, "text": period_text(d)}


def recalled(body, *, admin, **_):
    d = admin("GET", ri.recalled_query(int(body.get("limit") or 500), str(body.get("employee") or "")))
    return {"pairs": ri.recalled_pairs(d), "columns": ri.RECALLED_COLUMNS,
            "rows": [ri.recalled_row(it) for it in d.get("items") or []],
            "employees": [n for n in (d.get("by_employee") or {}) if n]}


_ROUTES = {
    "/reg/columns_reload": columns_reload, "/reg/columns_check": columns_check,
    "/reg/columns_save": columns_save, "/reg/pick": imp_pick, "/reg/select": imp_selection,
    "/reg/preview": imp_preview, "/reg/apply": imp_apply, "/reg/state": imp_state,
    "/enr/state": enr_state, "/enr/base": enr_base, "/enr/preview": enr_preview,
    "/enr/check": enr_check, "/enr/confirm": enr_confirm, "/enr/apply": enr_apply,
    "/enr/replay": enr_replay,
    "/enr/waits": enr_waits, "/enr/wait-now": enr_wait_now, "/enr/wait-forget": enr_wait_forget,
    "/enr/lost-forget": enr_lost_forget,
    "/exp/employees": exp_employees, "/exp/prepare": exp_prepare,
    "/exp/save": exp_save, "/exp/markers": exp_markers, "/reg/period": period,
    "/reg/recalled": recalled,
}
