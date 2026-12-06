"""Ускорение экрана «Приоритет» (06.12.2026) с теми же ответами: список читает только свои колонки
реестра (прежде — все 94), ожидание и объяснение считаются один раз на набор признаков, центры
городов собираются за один проход по договорам. Здесь проверяется, что ответы от этого не изменились.
"""
import json

import db
import scoring
import scoring_model

W = {"debt": 50, "cluster": 30, "fresh": 20}
PREFIX = "PS-"


def _dump(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _person(name, debt):
    return {"client": name, "rep": PREFIX + name, "debt": debt, "visits": 0, "city": "", "address": "",
            "result": "", "location": "", "who": "", "country": "Таджикистан", "paid_months": 1}


def test_equal_feature_sets_get_the_expectation_and_explanation_of_their_own_contract():
    """Ожидание и причины считаются один раз на набор признаков, но ограничение долгом и
    подпись — у каждого договора свои, как если бы он считался отдельно."""
    items = [_person("Одинцов А.", 20_000), _person("Двоецов Б.", 30_000), _person("Троецов В.", 400_000)]
    feats = scoring_model.features(items[0])
    model = scoring_model.Model({"base_p": 0.3, "base_a": 900_000.0, "calibration": 0.9, "lifts": {
        "debt": {feats["debt"]: [1.5, 1.4]}, "country": {feats["country"]: [1.2, 3.0]}}})
    assert model.is_trained
    rows = scoring.score_items(items, W, "courier", model=model)
    for item, row in zip(items, rows):
        expected = model.expected(item)
        assert row["expected"] == round(expected, 1)
        assert row["reason"] == " · ".join(([scoring._money(expected)] + scoring_model.explain(model, item, top=2))[:4])
    assert rows[0]["expected"] == 20_000 and rows[2]["expected"] > 20_000      # не больше долга своего договора


def test_another_model_is_asked_for_each_contract_as_before():
    class OtherModel:
        is_trained = True

        def expected(self, item, today=None):
            return 1000.0

        def contributions(self, item, today=None, feats=None):
            return [("debt", "много", 2.0)]

    rows = scoring.score_items([_person("Иностранный А.", 500_000)], W, "courier", model=OtherModel())
    assert rows[0]["expected"] == 1000.0 and "много ×2.0" in rows[0]["reason"]


def test_city_centre_is_the_mean_of_its_points_as_before():
    points = [(41.11, 69.13), (41.29, 69.21), (41.3, 69.31)]
    items = [dict(_person("Точечный %d" % n, 1000 + n), city="Ташкент", lat=lat, lon=lon) for n, (lat, lon) in enumerate(points)]
    items.append(dict(_person("Безточечный", 1000), city="Самарканд"))
    res = scoring.compute_priority(items, W, "courier")
    cities = {c["name"]: c for c in res["cities"]}
    assert cities["Ташкент"] == {"name": "Ташкент", "count": 3, "lat": sum(p[0] for p in points) / 3,
                                 "lon": sum(p[1] for p in points) / 3}
    assert cities["Самарканд"]["lat"] is None and cities["Самарканд"]["lon"] is None


def _row(cid, **values):
    row = dict(contract_id=PREFIX + cid, client="", responsible="", birth_date="", partner="", debt_today=0, debt_total=0,
               address="", city="", geo_lat=None, geo_lon=None, geo_precision=None, visits_count=0, overall_result="",
               bot_visit_at="", bot_visit_data="", office_edit_data="", visit_comment="", promise_date="", client_location="",
               who_at_address="", phone="", product_type="", contact_with="", assign_date="", kd_date="", country="", paid_months=0)
    row.update(values)
    return row


def _seed():
    db.init_db()
    snapshot = json.dumps({"visit_date": "2026-12-01", "call_status": "Обещает оплатить"})
    common = dict(client="Списочников А.", responsible="Отсводов О.", birth_date="1985-03-04", partner="ЗК",
                  address="Худжанд, ул. 1", city="Худжанд")
    rows = [
        _row("1", debt_today=12_000, debt_total=15_000, geo_lat=40.33, geo_lon=69.6, geo_precision="address", visits_count=2,
             bot_visit_at="2026-12-01", bot_visit_data=snapshot, visit_comment="был", promise_date="2026-12-10",
             client_location="с родственниками", who_at_address="жена", phone="900", product_type="кредит", contact_with="есть",
             assign_date="2026-01-05", kd_date="2025-11-01", country="Таджикистан", paid_months=2, **common),
        _row("2", debt_today=0, debt_total=15_000, visits_count=3, overall_result="Нет контакта", **common),
        _row("3", client="Бездатовый Б.", partner="ДМ", debt_today=7_000, debt_total=7_000, address="Душанбе, ул. 2",
             city="Душанбе", phone="920", country="Таджикистан"),
        _row("4", client="Откреплённый В.", responsible="Отсводов О.", birth_date="1990-01-01", partner="ЗК", debt_today=99_000,
             debt_total=99_000, address="Куляб, ул. 3", city="Куляб", country="Таджикистан", unassigned_reason="recalled"),
    ]
    with db.connect() as conn:
        conn.execute("DELETE FROM clients WHERE contract_id LIKE ?", (PREFIX + "%",))
        for row in rows:
            conn.execute("INSERT INTO clients (%s) VALUES (%s)" % (",".join(row), ",".join(":" + name for name in row)), row)
        conn.commit()


def _cleanup():
    with db.connect() as conn:
        conn.execute("DELETE FROM clients WHERE contract_id LIKE ?", (PREFIX + "%",))
        conn.commit()


def _list_with(monkeypatch, columns):
    monkeypatch.setattr(scoring, "_PRIORITY_COLUMNS", columns)
    return scoring._items_from_db()


def test_priority_list_reads_only_its_columns_and_is_the_same_list(monkeypatch):
    """Список из своих колонок, из всей строки и после потери колонки (запасной путь) — один и тот же."""
    _seed()
    try:
        narrow = scoring._items_from_db()
        wide = _list_with(monkeypatch, ("*",))
        fallback = _list_with(monkeypatch, ("no_such_column",))
        assert _dump(narrow) == _dump(wide) == _dump(fallback)
        by_name = {it["client"]: it for it in narrow}
        assert by_name["Списочников А."]["debt"] == 12_000 and by_name["Списочников А."]["visits"] == 3   # явный ноль — договор погашен
        assert by_name["Списочников А."]["result"] == "Обещает оплатить"      # доказанный визит бота сильнее реестра
        assert by_name["Бездатовый Б."]["city"] == "Душанбе" and "Откреплённый В." not in by_name
        assert len(scoring._PRIORITY_COLUMNS) < 94
    finally:
        _cleanup()
