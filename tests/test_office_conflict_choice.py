"""Спорные офисные правки одного звонка (у договоров одного клиента разные значения поля).

06.12.2026: раньше сервер знал, какой клиент и какие значения спорят, но возвращал
одну общую фразу и один номер договора — показать и выбрать было нечего, импорт
оставался заблокированным. Теперь отчёт несёт все споры с вариантами, пульт
показывает выбор, а apply приходит с ``office_choices``.
"""
from datetime import datetime, time, timedelta, timezone

import pytest

import db
from test_review_soft_integrity import world, call, grid
from test_enrichment_hotfix import _deliver_current


def _two_corrections(world, monkeypatch, first="First correction", second="Second correction", delivered=("A", "B")):
    """Один завершённый звонок по двум договорам человека; в файле — разные правки."""
    yesterday = db.workday.today() - timedelta(days=1)
    call(monkeypatch, "current", occurred_at=datetime.combine(yesterday, time(8), tzinfo=timezone.utc).timestamp() * 1000,
         values={"soft_comment": "Original"})
    current = None
    for cid in delivered:
        current = _deliver_current(cid)
    today = db.workday.today().isoformat()
    world[0].update(soft_call_status="Нет контакта", soft_comm_date=current["_call_day"], soft_comment=first,
                    excel_call_edited_on=today)
    world[1].update(soft_call_status="Нет контакта", soft_comm_date=current["_call_day"], soft_comment=second,
                    excel_call_edited_on=today)
    return {"source_kind": db.IMPORT_SOURCE_PUBLISHED_MASTER, "allow_soft_office_edits": True}


def test_conflict_report_names_client_contracts_and_both_values(world, monkeypatch):
    args = _two_corrections(world, monkeypatch)
    report = db.import_grid(grid(world), preview_only=True, **args)
    assert report["blocked"] and report["office_conflicts"]
    [item] = report["office_conflicts"]
    assert item["client"] == "Синтетический клиент" and item["field"] == "soft_comment"
    assert item["contracts"] == ["A", "B"]
    assert [(v["contract_id"], v["value"]) for v in item["variants"]] == [("A", "First correction"), ("B", "Second correction")]
    assert item["call"] == db.office_call_key(db.get_client("A"))
    assert report["error"] == db.OFFICE_CONFLICT_TEXT
    # Ничего не записано: у обоих договоров остался результат звонка.
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Original"


def test_choice_applies_the_winning_value_to_the_whole_call(world, monkeypatch):
    args = _two_corrections(world, monkeypatch)
    first = db.import_grid(grid(world), preview_only=True, **args)
    choice = {"call": first["office_conflicts"][0]["call"], "field": "soft_comment", "winner": "B"}
    preview = db.import_grid(grid(world), preview_only=True, office_choices=[choice], **args)
    assert not preview["blocked"] and preview["office_conflicts"] == []
    for cid in ("A", "B"):
        assert preview["soft_office_applied"][cid]["soft_comment"]["after"] == "Second correction"
    applied = db.import_grid(grid(world), office_choices=[choice],
                             expected_soft_office_effect_digest=preview["soft_office_effect_digest"], **args)
    assert not applied["blocked"]
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Second correction"


def test_choice_survives_both_row_orders(world, monkeypatch):
    args = _two_corrections(world, monkeypatch, second="Same text")
    world[0]["soft_comment"] = "Same text"
    for cid in ("A", "B"):
        world_by = {row["contract_id"]: row for row in world}
        world_by[cid]["soft_comment"] = "Different" if cid == "A" else "Same text"
    choice = {"call": db.office_call_key(db.get_client("A")), "field": "soft_comment", "winner": "A"}
    orders = [list(world), [world[1], world[0]]]
    results = []
    for rows in orders:
        preview = db.import_grid(grid(rows), preview_only=True, office_choices=[choice], **args)
        # Предпросмотр ничего не пишет — смотрим объявленные замены, а не базу.
        results.append((preview["blocked"], {cid: (preview["soft_office_applied"].get(cid, {}).get("soft_comment") or {}).get("after")
                                             for cid in ("A", "B")}))
    assert results == [(False, {"A": "Different", "B": "Different"}), (False, {"A": "Different", "B": "Different"})], results


def test_bad_choice_is_refused_before_any_write(world, monkeypatch):
    args = _two_corrections(world, monkeypatch)
    for choices in ("x", [{"call": "c", "field": "not-a-field", "winner": "A"}], [{"call": "", "field": "soft_comment", "winner": "A"}]):
        report = db.import_grid(grid(world), preview_only=True, office_choices=choices, **args)
        assert report["blocked"] and "office_choices" in report["error"]
        assert report["office_cells"] == 0 and report["soft_office_applied"] == {}
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Original"


def test_choice_without_conflict_changes_nothing(world, monkeypatch):
    """Одинаковые правки обоих строк спора не образуют — выбор не нужен и не мешает."""
    args = _two_corrections(world, monkeypatch, second="One correction")
    world[0]["soft_comment"] = "One correction"
    report = db.import_grid(grid(world), preview_only=True, **args)
    assert not report["blocked"] and report["office_conflicts"] == []
    for cid in ("A", "B"):
        assert report["soft_office_applied"][cid]["soft_comment"]["after"] == "One correction"


def test_http_preview_returns_the_conflict_and_apply_needs_the_choice(world, monkeypatch):
    """Настоящие маршруты: спор приходит с отчётом (409), выбор уходит теми же маршрутами."""
    import asyncio

    import web
    from test_client_review_fixes_http import strict_policy_env, post  # noqa: F401  (fixture, helpers)

    strict_policy_env.__wrapped__(monkeypatch)
    monkeypatch.setattr(web, "_admin", lambda _request: None)
    args = _two_corrections(world, monkeypatch)
    import exchange_contract as contract

    sheets = [{"name": db.WORKBOOK_SHEET_NAME, "grid": grid(world)}]
    finished = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    publication = {"run_id": "office-conflict-test", "source_id": contract.PUBLISHED_MASTER_SOURCE_ID,
                   "publication_seq": contract.publication_sequence(finished), "plan_digest": "0" * 64,
                   "finished_at": finished, "publish_receipt_sha256": "1" * 64, "stage_receipt_sha256": "2" * 64,
                   "journal_sha256": "3" * 64, "baseline_sha256": "4" * 64, "master_sha256": "5" * 64}
    proof = contract.build_published_master_source_proof(sheets[0]["grid"], file_sha256="5" * 64, publication=publication)
    body = {"source_kind": args["source_kind"], "full_registry": False, "restore_manual_unassigned": True,
            "replace_current_visit_comments": False, "allow_soft_office_edits": True,
            "data_exchange_contract": contract.contract_binding(), "source_proof": proof, "sheets": sheets}
    status, _, refused = post("/admin/import/preview.json", body)
    assert status == 409 and refused["blocked"]
    [item] = refused["office_conflicts"]
    assert item["client"] == "Синтетический клиент" and [v["contract_id"] for v in item["variants"]] == ["A", "B"]
    body["office_choices"] = [{"call": item["call"], "field": item["field"], "winner": "B"}]
    status, _, preview = post("/admin/import/preview.json", body)
    assert status == 200 and not preview["blocked"] and preview["office_conflicts"] == []
    for cid in ("A", "B"):
        assert preview["soft_office_applied"][cid]["soft_comment"]["after"] == "Second correction"
    bad = dict(body, office_choices="B")
    status, _, refused = post("/admin/import/preview.json", bad)
    assert status == 409 and "office_choices" in refused["error"]
    # Расписка реестра зарегистрирована — как это делает оператор перед записью.
    db.register_import_authorization(proof, source_kind=args["source_kind"])
    # Запись с точными множествами успешного предпросмотра, но без самого выбора
    # (так уходило, когда экран терял выбор) — отказывает тем же спором, а не
    # отсутствием множеств, и ничего не меняет.
    # Точные множества — тем же готовальцем пульта, что и в настоящей записи.
    from pult.core import registry_import as ri

    expected = ri.expected_from_preview(preview, body)
    assert isinstance(expected, dict), expected
    without = {**{key: value for key, value in body.items() if key != "office_choices"}, **expected}
    status, _, no_choice = post("/admin/import.json", without)
    assert status == 409 and no_choice["blocked"] and no_choice["office_conflicts"], no_choice.get("error")
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Original"
    # Запись с выбором и точными множествами предпросмотра проходит настоящим маршрутом.
    apply_body = {**body, **expected}
    status, _, applied = post("/admin/import.json", apply_body)
    assert status == 200 and not applied["blocked"], applied.get("error")
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Second correction"


# --- адверсарное ревью 06.12.2026, срез независимого читателя -----------------------------------

def test_the_choice_survives_a_repeated_import_of_the_same_file(world, monkeypatch):
    """Тот же реестр импортируют снова — другой сеанс, выбора уже нет. Проигравшее значение не становится
    «новой офисной правкой» и не откатывает выбор оператора молча (адверсарное ревью 06.12.2026)."""
    args = _two_corrections(world, monkeypatch)
    first = db.import_grid(grid(world), preview_only=True, **args)
    choice = {"call": first["office_conflicts"][0]["call"], "field": "soft_comment", "winner": "B"}
    preview = db.import_grid(grid(world), preview_only=True, office_choices=[choice], **args)
    applied = db.import_grid(grid(world), office_choices=[choice],
                             expected_soft_office_effect_digest=preview["soft_office_effect_digest"], **args)
    assert not applied["blocked"] and applied["office_choice_dropped"] == 1, applied.get("error")
    again = db.import_grid(grid(world), preview_only=True, **args)
    assert not again["blocked"] and again["office_conflicts"] == [], again.get("error")
    for cid in ("A", "B"):
        assert "soft_comment" not in again["soft_office_applied"].get(cid, {}), again["soft_office_applied"]
    repeated = db.import_grid(grid(world), expected_soft_office_effect_digest=again["soft_office_effect_digest"], **args)
    assert not repeated["blocked"] and repeated["office_cells"] == 0, repeated.get("error")
    for cid in ("A", "B"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Second correction"
    # Проигравшее значение помнится строкой, которая его несла, — ровно один раз.
    assert db._call_value_log(db.get_client("A")).get("soft_comment", []).count("First correction") == 1


@pytest.mark.parametrize("reverse", [False, True], ids=["loser-first", "winner-first"])
def test_every_losing_row_of_a_three_contract_call_is_remembered(world, monkeypatch, reverse):
    """У человека три договора одного звонка: две строки несут одну правку, третья — другую. Выбрана третья;
    повторный импорт того же файла без выбора ничего не меняет — при любом порядке строк."""
    rows = [*world, {"contract_id": "D", "client": "Синтетический клиент", "birth_date": "1980-01-01",
                     "responsible": "H3", "responsible_soft": "S1", "partner": "Тест", "debt_total": "50000"}]
    assert not db.import_grid(grid(rows), source_kind=db.IMPORT_SOURCE_PUBLISHED_MASTER)["blocked"]
    yesterday = db.workday.today() - timedelta(days=1)
    call(monkeypatch, "current", occurred_at=datetime.combine(yesterday, time(8), tzinfo=timezone.utc).timestamp() * 1000,
         values={"soft_comment": "Original"})
    current = None
    for cid in ("A", "B", "D"):
        current = _deliver_current(cid)
    today = db.workday.today().isoformat()
    for row, text in ((rows[0], "First correction"), (rows[1], "First correction"), (rows[3], "Second correction")):
        row.update(soft_call_status="Нет контакта", soft_comm_date=current["_call_day"], soft_comment=text,
                   excel_call_edited_on=today)
    file = [rows[0], rows[1], rows[3]]
    if reverse:
        file.reverse()
    args = {"source_kind": db.IMPORT_SOURCE_PUBLISHED_MASTER, "allow_soft_office_edits": True}
    first = db.import_grid(grid(file), preview_only=True, **args)
    [item] = first["office_conflicts"]
    # В порядке «проигравшие первыми» в отчёте двое (A и D); «победитель первым» — и строка B
    # становится отдельной правкой против уже внесённой. Победитель и проигравший есть всегда.
    named = {v["contract_id"] for v in item["variants"]}
    assert {"A", "D"} <= named <= {"A", "B", "D"}, item
    choice = {"call": item["call"], "field": "soft_comment", "winner": "D"}
    preview = db.import_grid(grid(file), preview_only=True, office_choices=[choice], **args)
    assert not preview["blocked"], preview.get("error")
    applied = db.import_grid(grid(file), office_choices=[choice],
                             expected_soft_office_effect_digest=preview["soft_office_effect_digest"], **args)
    assert not applied["blocked"] and applied["office_choice_dropped"] == 2, (applied.get("error"), applied["office_choice_dropped"])
    again = db.import_grid(grid(file), preview_only=True, **args)
    assert not again["blocked"] and again["office_cells"] == 0, (again.get("error"), again["soft_office_applied"])
    for cid in ("A", "B", "D"):
        assert db.bot_call_snapshot(db.get_client(cid))["soft_comment"] == "Second correction"
    for cid in ("A", "B"):
        assert "First correction" in db._call_value_log(db.get_client(cid))["soft_comment"]


def test_a_choice_naming_a_contract_without_that_edit_is_refused(world, monkeypatch):
    """Победитель по полю правки не принёс: выбор молча отбросил бы правки остальных строк — отказ с объяснением."""
    args = _two_corrections(world, monkeypatch)
    world[1]["soft_comment"] = "Original"        # у договора B правки по комментарию нет
    choice = {"call": db.office_call_key(db.get_client("A")), "field": "soft_comment", "winner": "B"}
    for reverse in (False, True):
        file = [world[1], world[0]] if reverse else list(world)
        report = db.import_grid(grid(file), preview_only=True, office_choices=[choice], **args)
        assert report["blocked"] and report["error"] == db.OFFICE_CHOICE_UNUSED_TEXT, report.get("error")
        assert report["office_cells"] == 0 and report["soft_office_applied"] == {}, report
    # Без выбора правка A проходит как обычно — спора нет.
    plain = db.import_grid(grid(world), preview_only=True, **args)
    assert not plain["blocked"] and plain["soft_office_applied"]["A"]["soft_comment"]["after"] == "First correction"


def test_the_limit_of_choices_is_far_above_a_real_registry():
    """Экран требует решить все споры файла: сервер не должен отказывать файлу с 501 спором."""
    many = [{"call": f'["S1", {i}, ["x", "y"]]', "field": "soft_comment", "winner": "A"} for i in range(600)]
    mapped, error = db._office_choice_map(many)
    assert error is None and len(mapped) == 600
    mapped, error = db._office_choice_map(many * 9)
    assert error and str(db.MAX_OFFICE_CHOICES) in error and mapped == {}
