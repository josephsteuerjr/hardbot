"""Спорные офисные правки одного звонка на пульте «Аналитика» (06.12.2026).

Сервер при споре отвечает 409 с отчётом, где перечислены споры: клиент, договоры и
значения. Пульт раньше превращал это в одну общую фразу; теперь отдаёт список
споров на экран и посылает выбор оператора обратно с предпросмотром и записью.
"""
import pytest

from pult import desk_registry
from pult.core import registry_import as ri

CONFLICT = {
    "call": '["S1","2026-12-04T08:00:00",["Синтетический клиент","1980-01-01"]]', "client": "Синтетический клиент",
    "birth_date": "1980-01-01", "call_at": "2026-12-04T08:00:00", "field": "soft_comment", "contracts": ["A", "B"],
    "variants": [{"contract_id": "A", "value": "First correction"}, {"contract_id": "B", "value": "Second correction"}],
}
REPORT = {"blocked": True, "error": "Разные офисные исправления одного звонка у договоров одного клиента: разберите конфликт до импорта",
          "office_conflicts": [CONFLICT]}


def test_conflict_view_names_client_field_and_variants():
    [item] = ri.office_conflict_view(REPORT)
    assert item["client"] == "Синтетический клиент" and item["call_at"] == "2026-12-04 08:00"
    assert item["title"]                      # название поля — как в реестре, не внутренний ключ
    assert item["variants"] == CONFLICT["variants"]
    assert item["call"] == CONFLICT["call"]
    assert ri.office_conflict_view({"blocked": True, "error": "другая причина"}) == []
    assert ri.office_conflict_view({"office_conflicts": [{"client": "без вариантов", "variants": []}]}) == []


def test_choices_are_bound_to_the_preview_signature():
    book = {"file_sha256": "f" * 64, "import_profile": "soft"}
    none = desk_registry._signature(book, ["s1"], True, True, False)
    first = desk_registry._signature(book, ["s1"], True, True, False, decisions={("c", "soft_comment"): "A"})
    second = desk_registry._signature(book, ["s1"], True, True, False, decisions={("c", "soft_comment"): "B"})
    same = desk_registry._signature(book, ["s1"], True, True, False, decisions={("c", "soft_comment"): "A"})
    both = desk_registry._signature(book, ["s1"], True, True, False, decisions={("c", "soft_comment"): "A", ("d", "forecast"): "9"})
    both_reordered = desk_registry._signature(book, ["s1"], True, True, False, decisions={("d", "forecast"): "9", ("c", "soft_comment"): "A"})
    assert none != first and first != second and first == same and both == both_reordered and both != first


def test_preview_body_carries_the_choices_only_when_given():
    prepared = {"source_kind": "published_master", "source_proof": {"schema": "x"}, "sheets": [], "import_profile": "hard",
                "authoritative_employees": []}
    plain = ri.preview_body(prepared, full_registry=True, restore_manual=True, replace_current_comments=False,
                            allow_soft_office_edits=True)
    assert "office_choices" not in plain
    with_choices = ri.preview_body(prepared, full_registry=True, restore_manual=True, replace_current_comments=False,
                                   allow_soft_office_edits=True, office_choices=ri.office_choices({("c", "soft_comment"): "B"}))
    assert with_choices["office_choices"] == [{"call": "c", "field": "soft_comment", "winner": "B"}]
    assert {k: v for k, v in with_choices.items() if k != "office_choices"} == plain


def _run(monkeypatch, tmp_path, answers, body_extra=None):
    """Предпросмотр через настоящий маршрут пульта с подсунутым сервером."""
    from pult.core import exchange_state as xs

    calls = []

    def admin(method, path, payload=None, timeout=30, key=""):
        calls.append((method, path, payload))
        return {}

    def post_import(_admin, path, body, *, sheet, timeout=180, log=lambda s: None):
        calls.append(("POST", path, body))
        return answers.pop(0)

    monkeypatch.setattr(xs, "post_import", post_import)
    monkeypatch.setattr(ri, "prepare_import", lambda *a, **k: ({"source_kind": "published_master", "source_proof": {},
                                                                 "sheets": [{"name": "Лист", "grid": [["заголовок"]]}],
                                                                 "import_profile": "soft", "authoritative_employees": [],
                                                                 "proof_digest": "d" * 64, "source_kind": "published_master"}, str(tmp_path / "proof.json")))
    monkeypatch.setattr(ri, "expected_from_preview", lambda d, body: {"expected_soft_office_effect_digest": "e" * 64})
    monkeypatch.setattr(ri, "import_notes", lambda d: ["заметка"])
    monkeypatch.setattr(ri, "preview_headline", lambda d, full: "заголовок")
    monkeypatch.setattr(ri, "import_pairs", lambda d: [("строк", 3)])
    monkeypatch.setattr(ri, "apply_button_label", lambda d: "Применить импорт")
    monkeypatch.setattr(ri, "import_error_text", lambda d, proof, **k: d["error"])
    monkeypatch.setattr(desk_registry, "LIMITED_TEST_MASTER_IMPORT_UI_ENABLED", True)
    desk_registry.S.clear()
    desk_registry.S.update(desk_registry._empty_state())
    desk_registry.S["book"] = {"path": str(tmp_path / "реестр.xlsb"), "file_sha256": "f" * 64, "import_profile": "soft", "employees": []}
    monkeypatch.setattr(ri, "exclude_contracts", lambda book, ids: (book, 0))

    class Job:
        def __init__(self, kind, work):
            self.lines = []
            self.result = work(self.lines.append)

    made = []
    def start_job(kind, work):
        made.append(Job(kind, work))
        return "job-1"

    body = {"selected": ["s1"], "full": True, "restore_manual": True, "replace_comments": False, "soft_edits": True,
            "exclude_contracts": [], **(body_extra or {})}
    desk_registry.route("/reg/preview", body, admin=admin, start_job=start_job, settings=None)
    return made[-1].result, calls


def test_conflict_answer_reaches_the_screen_and_the_choice_returns_to_the_server(monkeypatch, tmp_path):
    resolved = {"blocked": False, "soft_office_applied": {}, "auto_unassigned": 0}
    answers = [REPORT, resolved]
    first, calls = _run(monkeypatch, tmp_path, answers)
    assert first["error"] and "Выберите для каждого спора" in first["error"]
    assert [c["call"] for c in first["conflicts"]] == [CONFLICT["call"]]
    assert [v["value"] for c in first["conflicts"] for v in c["variants"]] == ["First correction", "Second correction"]
    assert desk_registry.S["preview"] is None and desk_registry.S["office_conflicts"] == first["conflicts"]
    sent = [c for c in calls if c[1] == "/admin/import/preview.json"][0][2]
    assert "office_choices" not in sent
    second, calls = _run(monkeypatch, tmp_path, answers, {"office_choices": [{"call": CONFLICT["call"], "field": "soft_comment", "winner": "B"}]})
    assert not second.get("error") and second["pairs"] == [("строк", 3)]
    sent = [c for c in calls if c[1] == "/admin/import/preview.json"][0][2]
    assert sent["office_choices"] == [{"call": CONFLICT["call"], "field": "soft_comment", "winner": "B"}]


def test_choice_is_part_of_what_apply_checks(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="свежий предпросмотр"):
        desk_registry.imp_apply({"selected": ["s1"], "full": True, "restore_manual": True, "replace_comments": False,
                                 "soft_edits": True, "exclude_contracts": [],
                                 "office_choices": [{"call": "c", "field": "soft_comment", "winner": "A"}]},
                                admin=None, start_job=None)
