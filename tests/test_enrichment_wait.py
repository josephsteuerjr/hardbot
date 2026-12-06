"""Лист ожидания занятых книг при обогащении (06.12.2026).

Занятая книга (открыта в Excel) раньше оставалась в отчёте с текстом «прогони
заново, когда книгу закроют». Теперь её задание встаёт в лист ожидания и
дописывается само, как только книга освободится. Синтетика, без Excel.
"""
import json
from pathlib import Path

import pytest

from pult import desk_backend, desk_registry
from pult.core import enrichment_wait as ew


class FakeJournal:
    """Журнал задач пульта без DPAPI: SQLite во временной папке, JSON как есть."""

    def __init__(self, tmp_path):
        import sqlite3

        self.path = tmp_path / "jobs.sqlite"
        self.sqlite3 = sqlite3

    def connect(self):
        return self.sqlite3.connect(self.path, timeout=10)

    def seal(self, data):
        return json.dumps(data, ensure_ascii=False, default=str)

    def open(self, text):
        return json.loads(text)


BOOK = {"employee": "Синтетический", "path": "U:/Синтетический.xlsb", "rows": [{"contract_id": "A"}],
        "since": "01.12.2026", "until": "02.12.2026", "base": "U:/", "decisions": [[["A", "promise"], "server"]]}


def test_waits_survive_a_restart_and_stay_with_their_profile(tmp_path):
    journal = FakeJournal(tmp_path)
    first = ew.Waits(journal)
    one = first.add("p", dict(BOOK))
    two = first.add("p", {**BOOK, "employee": "Второй"})
    first.add("other", {**BOOK, "employee": "Чужой вход"})
    again = ew.Waits(journal)                      # «перезапуск пульта»: новый объект над тем же журналом
    listed = again.list("p")
    assert [w["id"] for w in listed] == [one, two]
    assert listed[0]["rows"] == [{"contract_id": "A"}] and listed[0]["since"] == "01.12.2026"
    assert listed[0]["decisions"] == [[["A", "promise"], "server"]]
    assert [w["id"] for w in again.list("other")] == [3]
    assert again.get("p", one)["employee"] == "Синтетический" and again.get("p", 999) is None


def test_attempts_and_outcomes_are_recorded(tmp_path):
    waits = ew.Waits(FakeJournal(tmp_path))
    one = waits.add("p", dict(BOOK))
    waits.mark_attempt(one, "a.xlsb: книга занята")
    waits.mark_attempt(one, "a.xlsb: книга занята")
    assert waits.get("p", one)["attempts"] == 2 and "занята" in waits.get("p", one)["last_reason"]
    waits.finish("p", one, {"ok": True})
    assert waits.list("p") == [] and waits.recent("p")[0]["outcome"] == {"ok": True}
    two = waits.add("p", dict(BOOK))
    waits.finish("p", two, None)                   # «не записывать» — просто убрать
    assert waits.list("p") == [] and len(waits.recent("p")) == 1


def test_old_waits_expire_and_the_list_stays_bounded(tmp_path):
    waits = ew.Waits(FakeJournal(tmp_path))
    for index in range(ew.MAX_WAITS + 5):
        waits.add("p", {**BOOK, "path": f"U:/{index}.xlsb"})
    assert len(waits.list("p")) == ew.MAX_WAITS
    with waits.connect() as conn:
        conn.execute("UPDATE enrichment_waits SET created=?", (0,))
    assert waits.list("p") == []


def test_busy_reason_separates_busy_from_other_errors():
    """Три настоящих отказа писателя книг означают «книга не записана, потому что занята или её
    изменили за время прогона» — такое задание можно ждать. Адверсарное ревью 06.12.2026: второй
    шаблон не совпадал с текстом писателя (книгу, изменённую за время прогона, лист не ждал)."""
    assert ew.busy_reason("a.xlsb: книга занята — её держит открытой Иванов")
    assert ew.busy_reason("a.xlsb: книгу изменили, пока шло обогащение — ничего не записано; прогони заново")
    assert ew.busy_reason("a.xlsb: книгу открыли, пока шло обогащение — ничего не записано; прогони заново")
    assert not ew.busy_reason("a.xlsb: файл помечен «только для чтения» — прав на запись нет")
    assert not ew.busy_reason("a.xlsb: zero-write contract нарушен")
    assert not ew.busy_reason(None) and not ew.busy_reason("")


def test_waitable_texts_are_the_real_words_of_the_book_writer():
    """Шаблоны сверяются с исходником писателя книг: формулировка изменилась — тест краснеет,
    а не лист ожидания молча перестаёт ждать книги."""
    source = Path(desk_registry.enrich.__file__).read_text(encoding="utf-8").lower()
    for part in ew.WAITABLE_TEXTS:
        assert part in source, part


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Пульт с одной книгой на экране обогащения и листом ожидания во временной папке."""
    enrich = desk_registry.enrich           # тот самый объект модуля, который зовут маршруты

    journal = FakeJournal(tmp_path)
    waits = ew.Waits(journal)
    book = str(tmp_path / "Синтетический.xlsb")
    monkeypatch.setattr(desk_backend, "job_journal", lambda: journal)
    monkeypatch.setattr(desk_backend, "job_profile", lambda: "p")
    monkeypatch.setattr(desk_registry, "S", desk_registry._empty_state())
    monkeypatch.setattr(desk_registry, "LIMITED_TEST_ENRICH_WRITES_ENABLED", True)
    monkeypatch.setattr(desk_registry, "_BUSY_SEEN", {})
    monkeypatch.setattr(desk_registry, "_ACTIVE_WAITS", set())
    monkeypatch.setattr(desk_registry.en, "ledger_query", lambda employees: "/admin/enrichment/ledger.json")
    desk_registry.S["enr_fields"] = [{"key": "contract_id", "title": "КД"}]
    desk_registry.S["enr_matched"] = [{"key": "s1", "employee": "Синтетический", "profile": "hard", "files": [Path(book)], "rows": [{"contract_id": "A"}]}]
    started = []

    def start_job(kind, work):
        started.append((kind, work))
        return "job"

    def apply():
        desk_registry.route("/enr/apply", {"keys": ["s1"], "since": "01.12.2026", "until": "02.12.2026", "decisions": []},
                            admin=lambda *a, **k: {}, start_job=start_job, settings={})
        lines = []
        return started[-1][1](lines.append), lines

    return {"waits": waits, "journal": journal, "book": book, "started": started, "start_job": start_job,
            "apply": apply, "enrich": enrich}


def test_busy_book_is_parked_and_the_report_says_so(world, monkeypatch):
    busy = f"Синтетический.xlsb: книга занята — её держит открытой Иванов. Excel отдаёт занятую книгу только для чтения"
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "error": busy}])
    result, lines = world["apply"]()
    [parked] = world["waits"].list("p")
    assert Path(parked["path"]).name == "Синтетический.xlsb" and parked["rows"] == [{"contract_id": "A"}]
    assert parked["since"] == "01.12.2026" and parked["until"] == "02.12.2026"
    assert any("стоит в листе ожидания" in line for line in lines)
    assert result["parked"] and "листе ожидания" in result["parked"][0]
    assert result["toast_err"] is True             # честно: в этот раз не записано


def test_other_errors_are_not_parked(world, monkeypatch):
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический",
                                                                          "error": "Синтетический.xlsb: файл помечен «только для чтения» — прав на запись нет"}])
    result, _ = world["apply"]()
    assert world["waits"].list("p") == [] and result["parked"] == []


def test_free_book_is_written_by_the_background_pass(world, monkeypatch):
    written = []

    def fake(jobs, fields, log=lambda s: None, **kwargs):
        written.append((kwargs["since"], kwargs["until"], kwargs["decisions"]))
        return [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "cells_written": 3}]

    monkeypatch.setattr(world["enrich"], "enrich_many", fake)
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    out = desk_registry.wait_auto(world["waits"].list("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p")
    assert out == {"job": "job"} and world["started"][-1][0] == "enr_wait"
    result = world["started"][-1][1](lambda line: None)
    assert result["ok"] is True
    assert written == [("01.12.2026", "02.12.2026", {("A", "promise"): "server"})]
    assert world["waits"].list("p") == [] and world["waits"].recent("p")[0]["outcome"]["ok"] is True


def test_busy_book_waits_until_released(world, monkeypatch):
    busy = "Синтетический.xlsb: книга занята — её держит открытой Иванов"
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "error": busy}])
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    item = world["waits"].list("p")[0]
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: "Иванов")
    assert desk_registry.wait_auto(item, lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") is None
    assert world["started"] == []                  # занята — задачу не запускали
    # Книгу открыли в момент записи: запись снова сказала «занята» — остаётся в листе.
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    assert desk_registry.wait_auto(item, lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    result = world["started"][-1][1](lambda line: None)
    assert result["waiting"] is True
    assert [w["id"] for w in world["waits"].list("p")] == [item["id"]]
    assert world["waits"].get("p", item["id"])["attempts"] == 1


def test_a_non_busy_failure_closes_the_wait_with_its_outcome(world, monkeypatch):
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический",
                                                                          "error": "Синтетический.xlsb: файл помечен «только для чтения» — прав на запись нет"}])
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    item = world["waits"].list("p")[0]
    assert desk_registry.wait_auto(item, lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    result = world["started"][-1][1](lambda line: None)
    assert result["error"] and world["waits"].list("p") == []
    assert world["waits"].recent("p")[0]["outcome"]["ok"] is False


def test_routes_list_forget_and_write_now(world, monkeypatch):
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: "Иванов")
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    listed = desk_registry.route("/enr/waits", {}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert [(w["id"], w["employee"], w["file"], w["busy"], w["owner"]) for w in listed["waits"]] == [
        (wait_id, "Синтетический", "Синтетический.xlsb", True, "Иванов")]
    with pytest.raises(RuntimeError, match="всё ещё занята"):
        desk_registry.route("/enr/wait-now", {"id": wait_id}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический"}])
    assert desk_registry.route("/enr/wait-now", {"id": wait_id}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={}) == {"job": "job"}
    assert world["started"][-1][1](lambda line: None)["ok"] is True
    two = world["waits"].add("p", {**BOOK, "path": world["book"]})
    assert desk_registry.route("/enr/wait-forget", {"id": two}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={}) == {"ok": True}
    assert desk_registry.route("/enr/wait-forget", {"id": two}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={}) == {"ok": False}
    assert world["waits"].list("p") == []


# --- адверсарное ревью 06.12.2026 -------------------------------------------------------------

BUSY = "Синтетический.xlsb: книга занята — её держит открытой Иванов"


def test_after_a_restart_the_waiting_book_is_written_with_the_field_map_it_was_parked_with(world, monkeypatch):
    """Перезапуск пульта: в памяти пусто, а дописыванию нужна карта полей той же выгрузки, что и строки.
    Раньше дописывание после перезапуска падало («NoneType is not iterable») и книга молча выбывала из листа."""
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "error": BUSY}])
    world["apply"]()
    monkeypatch.setattr(desk_registry, "S", desk_registry._empty_state())          # память пульта после перезапуска
    seen = []

    def fake(jobs, fields, log=lambda s: None, **kwargs):
        seen.append(fields)
        return [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "cells_written": 3}]

    monkeypatch.setattr(world["enrich"], "enrich_many", fake)
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    assert world["started"][-1][1](lambda line: None)["ok"] is True
    assert seen == [[{"key": "contract_id", "title": "КД"}]]


def test_a_wait_without_any_field_map_asks_the_server_and_is_not_closed_when_it_fails(world, monkeypatch):
    """Ожидание без карты полей (и в памяти её нет): карта берётся с сервера; сервер недоступен —
    книга остаётся в листе, а не выбывает с ошибкой."""
    asked = []

    def admin(method, path, *args, **kwargs):
        asked.append((method, path))
        raise RuntimeError("Сервер недоступен")

    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: pytest.fail(f"запись началась с картой {fields!r}"))
    monkeypatch.setattr(desk_registry, "S", desk_registry._empty_state())
    wait_id = world["waits"].add("p", {k: v for k, v in BOOK.items()} | {"path": world["book"]})
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], admin, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    result = world["started"][-1][1](lambda line: None)
    assert result["waiting"] is True and "карта полей" in result["error"].lower(), result
    assert [w["id"] for w in world["waits"].list("p")] == [wait_id]
    assert asked == [("GET", "/admin/export.json")]


def test_one_book_is_not_attempted_more_often_than_once_a_minute(world, monkeypatch):
    """Настоящая попытка открывает Excel: чаще раза в минуту одну и ту же книгу не пробуем."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    world["waits"].mark_attempt(wait_id, BUSY, counted=False)
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") is None
    assert world["started"] == []
    import time
    with world["waits"].connect() as conn:
        conn.execute("UPDATE enrichment_waits SET last_attempt=? WHERE id=?", (time.time() - 61, wait_id))
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}


def test_expired_and_evicted_waits_do_not_vanish_without_a_trace(tmp_path):
    """Устаревшее и вытесненное ожидание закрывается с исходом: оператор видит, что книга не записана."""
    waits = ew.Waits(FakeJournal(tmp_path))
    for index in range(ew.MAX_WAITS + 5):
        waits.add("p", {**BOOK, "path": f"U:/{index}.xlsb"})
    assert len(waits.list("p")) == ew.MAX_WAITS
    evicted = waits.recent("p")
    assert len(evicted) == 5 and all(w["outcome"]["ok"] is False and w["outcome"]["evicted"] for w in evicted)
    with waits.connect() as conn:
        conn.execute("UPDATE enrichment_waits SET created=0 WHERE done IS NULL")
    assert waits.list("p") == []
    expired = [w for w in waits.recent("p", limit=ew.MAX_WAITS + 10) if w["outcome"].get("expired")]
    assert len(expired) == ew.MAX_WAITS and all("не была записана" in w["outcome"]["error"] for w in expired)


def test_summary_does_not_unpack_every_waiting_book(tmp_path):
    """Обходу и экрану нужны только сведения обо всех книгах; содержимое разбирается у одной —
    той, что идёт в запись."""
    waits = ew.Waits(FakeJournal(tmp_path))
    class Counting(FakeJournal):
        opened = 0
        def open(self, text):
            type(self).opened += 1
            return super().open(text)
    counting = Counting(tmp_path)
    counted = ew.Waits(counting)
    for index in range(5):
        counted.add("p", {**BOOK, "path": f"U:/{index}.xlsb"})
    Counting.opened = 0
    summary = counted.summary("p")
    assert [w["id"] for w in summary] == [1, 2, 3, 4, 5] and summary[2]["path"] == "U:/2.xlsb"
    assert Counting.opened == 0
    assert all("rows" not in w for w in summary)
    Counting.opened = 0
    one = counted.get("p", 3)
    assert one["path"] == "U:/2.xlsb" and one["rows"] == [{"contract_id": "A"}] and Counting.opened == 1
    assert counted.get("p", 999) is None


def test_routes_report_the_lost_books_with_their_reason(world, monkeypatch):
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: "Иванов")
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    world["waits"].finish("p", world["waits"].add("p", {**BOOK, "path": "U:/Неудача.xlsb"}),
                          {"ok": False, "error": "Неудача.xlsb: файл помечен «только для чтения»"})
    listed = desk_registry.route("/enr/waits", {}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert [(w["id"], w["employee"], w["file"], w["busy"], w["owner"]) for w in listed["waits"]] == [
        (wait_id, "Синтетический", "Синтетический.xlsb", True, "Иванов")]
    assert all("rows" not in w for w in listed["waits"])
    assert [(w["employee"], w["file"], w["reason"]) for w in listed["lost"]] == [
        ("Синтетический", "Неудача.xlsb", "Неудача.xlsb: файл помечен «только для чтения»")]


def test_the_background_pass_survives_a_failure_and_goes_on(world, monkeypatch):
    """Фоновый поток не умирает от первой же ошибки: следующая книга листа всё равно будет проверена."""
    import threading
    import time
    calls = []

    def flaky(item, admin, start_job, settings, waits, profile):
        calls.append(item["id"])
        if len(calls) == 1:
            raise RuntimeError("внезапная ошибка обхода")
        return None

    monkeypatch.setattr(desk_registry, "wait_auto", flaky)
    monkeypatch.setattr(ew, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    # Поток демон: тест заканчивается, не дожидаясь его бесконечного цикла.
    threading.Thread(target=desk_backend._wait_loop, daemon=True).start()
    deadline = time.time() + 5
    while len(calls) < 3 and time.time() < deadline:
        time.sleep(0.02)
    assert len(calls) >= 3, calls


# --- адверсарное ревью 06.12.2026, срез независимого читателя -----------------------------------

def test_a_written_book_whose_ledger_did_not_reach_the_server_is_not_a_success(world, monkeypatch):
    """Книга дописана, а реестр доставленного на сервер не ушёл (сеть). Закрыть ожидание «удачей» —
    молча потерять историю доставки. Исход — «реестр не отправлен», с квитанцией этой книги."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический",
                                                                         "cells_written": 3, "receipt": "U:/квитанции/обогащение-1.json",
                                                                         "ledger_error": "Сервер недоступен"}])
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    lines = []
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    result = world["started"][-1][1](lines.append)
    assert result["error"] and result["ledger_error"] == "Сервер недоступен" and any("реестр" in line for line in lines)
    assert world["waits"].list("p") == []
    [lost] = world["waits"].recent("p")
    assert lost["outcome"]["ok"] is False and lost["outcome"]["ledger_error"] is True
    assert lost["outcome"]["receipt"] == "U:/квитанции/обогащение-1.json"
    listed = desk_registry.route("/enr/waits", {}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert [(w["id"], w["advice"]) for w in listed["lost"]] == [(wait_id, "replay")]
    assert "реестр доставленного" in listed["lost"][0]["reason"].lower()
    # Кнопка «Отправить реестр доставки» отправляет квитанцию именно этой книги и снимает её с блока.
    sent = []
    monkeypatch.setattr(desk_registry.en, "replay_receipt",
                        lambda receipt, send: (sent.append(receipt), {"recorded": 3})[1])
    routed = lambda path, body: desk_registry.route(path, body, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert routed("/enr/replay", {"id": wait_id}) == {"job": "job"}
    assert "отправлен" in world["started"][-1][1](lambda line: None)["toast"]
    assert sent == ["U:/квитанции/обогащение-1.json"] and world["waits"].recent("p") == []
    with pytest.raises(RuntimeError, match="Квитанция"):
        routed("/enr/replay", {"id": wait_id})


def test_a_new_wait_of_the_same_book_replaces_the_old_one(tmp_path):
    """Одна книга — одно ожидание: повторный прогон того же файла не плодит двойников в листе."""
    waits = ew.Waits(FakeJournal(tmp_path))
    one = waits.add("p", {**BOOK, "since": "01.12.2026"})
    two = waits.add("p", {**BOOK, "since": "02.12.2026"})
    other = waits.add("p", {**BOOK, "path": "U:/Другая.xlsb"})
    assert (one, two, other) == (1, 2, 3)
    listed = waits.list("p")
    assert [w["id"] for w in listed] == [two, other] and listed[0]["since"] == "02.12.2026"
    # Чужой вход не трогаем.
    assert waits.add("q", {**BOOK, "since": "03.12.2026"}) == 4 and len(waits.list("q")) == 1


def test_one_book_is_parked_once_by_two_runs(world, monkeypatch):
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "error": BUSY}])
    world["apply"]()
    world["apply"]()
    listed = world["waits"].list("p")
    assert len(listed) == 1 and Path(listed[0]["path"]).name == "Синтетический.xlsb"


def test_a_manual_run_removes_the_old_wait_of_the_book_it_wrote(world, monkeypatch):
    """Ручной прогон записал книгу — её прежнее ожидание (со старым слепком строк) снято: иначе
    фоновый обход дописал бы старое поверх свежего."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    world["waits"].add("p", {**BOOK, "path": "U:/Не трогать.xlsb", "employee": "Другой"})
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "cells_written": 3}])
    result, _ = world["apply"]()
    assert result["parked"] == []
    assert [w["path"] for w in world["waits"].list("p")] == ["U:/Не трогать.xlsb"]


def test_a_wait_survives_a_manual_run_that_never_reached_its_book(world, monkeypatch):
    """Ручной прогон оборвался, не дойдя до книги: её ожидание остаётся — книга всё так же допишется сама."""
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический",
                                                                        "not_attempted": True, "error": "Сессия Excel оборвалась"}])
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    world["apply"]()
    assert [w["id"] for w in world["waits"].list("p")] == [wait_id]


def test_the_background_pass_skips_a_busy_book_and_takes_the_next_free_one(world, monkeypatch):
    """Самая старая книга листа занята — остальные свободные всё равно дописываются: одна занятая
    книга не останавливала весь лист (адверсарное ревью 06.12.2026)."""
    busy_path, free_path = "U:/Занята.xlsb", world["book"]
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": jobs[0]["path"], "path": jobs[0]["path"], "employee": "Синтетический", "cells_written": 3}])
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: "Иванов" if str(path) == busy_path else None)
    first = world["waits"].add("p", {**BOOK, "path": busy_path})
    second = world["waits"].add("p", {**BOOK, "path": free_path})
    assert desk_registry.wait_pass(lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    assert world["started"][-1][0] == "enr_wait" and world["started"][-1][1](lambda line: None)["ok"] is True
    assert [w["id"] for w in world["waits"].list("p")] == [first]
    # Недавно пробованная книга тоже не задерживает другие: сама свободна, но пробовали только что.
    world["waits"].mark_attempt(first, "Попытка дописать не состоялась: Сервер недоступен")
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    third = world["waits"].add("p", {**BOOK, "path": world["book"]})
    assert desk_registry.wait_pass(lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    assert world["started"][-1][1](lambda line: None)["ok"] is True
    assert [w["id"] for w in world["waits"].list("p")] == [first]


def test_do_not_write_is_refused_while_the_book_is_being_written(world, monkeypatch):
    """«Не записывать» во время записи сняло бы ожидание, но не отменило бы саму запись — оператор
    решил бы, что отменил. Пока задача идёт — отказ; после неё снимает как обычно."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "error": BUSY}])
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    run = world["started"][-1][1]

    def during(line):
        if "дописываю" in str(line or ""):
            for path in ("/enr/wait-forget", "/enr/wait-now"):
                with pytest.raises(RuntimeError, match="дописывается прямо сейчас"):
                    desk_registry.route(path, {"id": wait_id}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
        return line

    assert run(during)["waiting"] is True
    assert [w["id"] for w in world["waits"].list("p")] == [wait_id]
    assert desk_registry.route("/enr/wait-forget", {"id": wait_id}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={}) == {"ok": True}


def test_a_failure_before_excel_keeps_the_book_waiting_and_slows_the_passes_down(world, monkeypatch):
    """Сервер не ответил до открытия Excel (реестр доставленного). Раньше ошибка вылетала из задачи,
    попытка не отмечалась — и обход стучался к серверу каждые 10 секунд, без конца."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: pytest.fail("Excel не должен открываться"))
    calls = []

    def admin(method, path, *args, **kwargs):
        calls.append(path)
        raise RuntimeError("Сервер недоступен")

    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], admin, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    lines = []
    assert world["started"][-1][1](lines.append)["waiting"] is True
    assert any("не состоялась" in line for line in lines)
    item = world["waits"].get("p", wait_id)
    assert item["attempts"] == 1 and item["failures"] == 1 and "Сервер недоступен" in item["last_reason"]
    # Сразу не повторяем: пауза растёт с рядом таких неудач — минута, две, четыре… до часа.
    assert [ew.retry_delay({"failures": n}) for n in range(8)] == [60, 120, 240, 480, 960, 1920, 3600, 3600]
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], admin, world["start_job"], {}, world["waits"], "p") is None
    assert calls == ["/admin/enrichment/ledger.json&books=1"] and len(world["started"]) == 1
    # «Всё ещё занята» ряда неудач не считает: книга, которую открыли в момент записи, пробуется через минуту.
    world["waits"].mark_attempt(wait_id, BUSY, counted=False)
    assert world["waits"].get("p", wait_id)["failures"] == 0 and ew.retry_delay(world["waits"].get("p", wait_id)) == 60


def test_closed_waits_do_not_grow_the_journal_forever(tmp_path):
    """Закрытое ожидание больше не несёт содержимого; его можно скрыть кнопкой «Больше не показывать»;
    само оно уходит через 14 дней."""
    import time

    waits = ew.Waits(FakeJournal(tmp_path))
    one = waits.add("p", {**BOOK, "path": "U:/1.xlsb"})
    waits.finish("p", one, {"ok": False, "error": "файл битый"})
    with waits.connect() as conn:
        assert conn.execute("SELECT payload FROM enrichment_waits WHERE id=?", (one,)).fetchone()[0] == ""
    assert len(waits.recent("p")) == 1
    assert waits.forget_closed("p", [one]) == 1 and waits.recent("p") == []
    assert waits.forget_closed("p") == 0
    two = waits.add("p", {**BOOK, "path": "U:/2.xlsb"})
    waits.finish("p", two, {"ok": True})
    with waits.connect() as conn:
        conn.execute("UPDATE enrichment_waits SET done=? WHERE id=?", (time.time() - ew.CLOSED_KEEP_SECONDS - 60, two))
    waits.summary("p")
    assert waits.recent("p") == []


def test_the_screen_does_not_probe_the_share_on_every_redraw(world, monkeypatch):
    """Каждая перерисовка вкладки ходила на шар за каждой ждущей книгой: недоступная шара отвечает
    десятки секунд. Состояние книги для экрана не свежее двух секунд; решение писать принимает
    настоящая проверка."""
    probes = []

    def probe(path):
        probes.append(str(path))
        return "Иванов"

    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", probe)
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    routed = lambda path, body={}: desk_registry.route(path, body, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert routed("/enr/waits")["waits"][0]["busy"] is True and routed("/enr/waits")["waits"][0]["owner"] == "Иванов"
    assert probes == [world["book"]]
    with pytest.raises(RuntimeError, match="всё ещё занята"):
        routed("/enr/wait-now", {"id": wait_id})
    assert probes == [world["book"], world["book"]]


def test_the_screen_tells_when_the_next_attempt_is_due(world, monkeypatch):
    """Экрану — причина последней неудачи (кроме обычного «всё ещё занята») и пауза до следующей попытки."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    wait_id = world["waits"].add("p", {**BOOK, "path": world["book"]})
    world["waits"].mark_attempt(wait_id, "Попытка дописать не состоялась: Сервер недоступен")
    [item] = desk_registry.route("/enr/waits", {}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})["waits"]
    assert item["last_reason"] == "Попытка дописать не состоялась: Сервер недоступен" and 119 <= item["retry_in"] <= 120
    world["waits"].mark_attempt(wait_id, BUSY, counted=False)
    [item] = desk_registry.route("/enr/waits", {}, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})["waits"]
    assert item["last_reason"] == "" and 59 <= item["retry_in"] <= 60


def test_lost_books_can_be_hidden_from_the_screen(world):
    """«Больше не показывать» убирает весь блок «Не записано»; по номерам — перечисленные книги."""
    for index in range(3):
        world["waits"].finish("p", world["waits"].add("p", {**BOOK, "path": f"U:/{index}.xlsb"}), {"ok": False, "error": "файл битый"})
    routed = lambda body: desk_registry.route("/enr/lost-forget", body, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert routed({"ids": [1]}) == {"ok": True, "hidden": 1}
    assert routed({}) == {"ok": True, "hidden": 2}
    assert world["waits"].recent("p") == []


def test_a_book_written_later_leaves_the_not_written_block(world, monkeypatch):
    """Книга выбыла из листа с ошибкой — экран просил записать её новым прогоном. Оператор записал (или её
    дописал сам лист): предупреждение уходит само, а не висит до ручного «Больше не показывать»
    (адверсарное ревью 06.12.2026). Записанная без реестра доставленного остаётся — реестр не отправлен."""
    monkeypatch.setattr(world["enrich"], "workbook_busy_owner", lambda path: None)
    world["waits"].finish("p", world["waits"].add("p", {**BOOK, "path": world["book"]}),
                          {"ok": False, "error": "Синтетический.xlsb: сессия Excel оборвалась"})
    world["waits"].finish("p", world["waits"].add("p", {**BOOK, "path": "U:/Без реестра.xlsb"}),
                          {"ok": False, "ledger_error": True, "error": "реестр не отправлен", "receipt": "U:/r.json"})
    routed = lambda path, body={}: desk_registry.route(path, body, admin=lambda *a, **k: {}, start_job=world["start_job"], settings={})
    assert {w["file"] for w in routed("/enr/waits")["lost"]} == {"Синтетический.xlsb", "Без реестра.xlsb"}
    # Ручной прогон записал книгу.
    monkeypatch.setattr(world["enrich"], "enrich_many",
                        lambda jobs, fields, log=lambda s: None, **k: [{"file": world["book"], "path": world["book"], "employee": "Синтетический", "cells_written": 3}])
    world["apply"]()
    assert [w["file"] for w in routed("/enr/waits")["lost"]] == ["Без реестра.xlsb"]
    # То же — когда книгу дописал сам лист ожидания.
    world["waits"].finish("p", world["waits"].add("p", {**BOOK, "path": world["book"]}), {"ok": False, "expired": True, "error": "устарело"})
    world["waits"].add("p", {**BOOK, "path": world["book"]})
    assert desk_registry.wait_auto(world["waits"].summary("p")[0], lambda *a, **k: {}, world["start_job"], {}, world["waits"], "p") == {"job": "job"}
    assert world["started"][-1][1](lambda line: None)["ok"] is True
    assert [w["file"] for w in routed("/enr/waits")["lost"]] == ["Без реестра.xlsb"]
