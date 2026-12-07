"""Надпись в журнале пульта про отправку реестра разницей. Слово владельца 07.12.2026: «там мгновенно
отсылается, но потом применяется, так и надо писать»; прежняя строка читалась как «Шлюз разницы: 0 КБ».
Замечания независимого ревью 07.12.2026: размеры в байтах с обеих сторон (разница считалась знаками, и
кириллица занижала её вдвое), никакого «0 КБ», у предпросмотра своя правда — сервер ничего не применяет.
Синтетические строки."""
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pult"))
sys.path.insert(0, str(ROOT / "server"))

import db  # noqa: E402
import grid_delta as gd  # noqa: E402
from pult.core import exchange_state as xs  # noqa: E402

SHEET = db.WORKBOOK_SHEET_NAME


def _grid(n=300, seed=1):
    r = random.Random(seed)
    head = [["Блок", None, None, None], ["Номер КД / ID", "Клиент", "Сумма", "Сотрудник"]]
    return head + [[str(1000 + i), f"Клиент {i}'", r.randint(1, 10**6), f"Сотр {i % 7}"]
                   for i in range(n)]


def _renamed(g, first=20):
    """A few cells changed: the difference is a tiny part of the whole."""
    g = [list(row) for row in g]
    for row in g[first:first + 5]:
        row[2] = row[2] + 1
    return g


class _Admin:
    """The server: remembers the grids it was shown and names its base back."""

    def __init__(self):
        self.bases, self.sent = {}, []

    def __call__(self, method, path, body, timeout=0):
        self.sent.append("delta" if "sheets_delta" in body else "full")
        if "sheets_delta" in body:
            base = self.bases.get(body["sheets_delta"]["base"])
            assert base is not None, "the server was shown this base a moment ago"
            grid = gd.apply_delta(base, body["sheets_delta"])
        else:
            grid = body["sheets"][0]["grid"]
        self.bases[gd.grid_digest(grid)] = grid
        return {"ok": True, "delta_base": gd.grid_digest(grid)}


def test_difference_line_names_both_sizes_in_bytes_and_what_happens_next():
    assert xs.difference_line(312, 24559 * 1024, preview=False) == (
        "Шлю только разницу с прошлой отправкой: 312 Б вместо 24559 КБ — уходит мгновенно, сервер применяет следом")
    assert xs.difference_line(40 * 1024 + 100, 24559 * 1024, preview=False) == (
        "Шлю только разницу с прошлой отправкой: 40 КБ вместо 24559 КБ — уходит мгновенно, сервер применяет следом")
    assert xs.difference_line(100, 900, preview=True) == (
        "Шлю только разницу с прошлой отправкой: 100 Б вместо 900 Б — уходит мгновенно, предпросмотр считается следом")
    for delta_n, full_n in ((0, 500), (500, 1023), (1023, 1023), (1, 50 * 1024 * 1024)):
        line = xs.difference_line(delta_n, full_n, preview=False)
        assert " 0 КБ" not in line and "меньше 1 КБ вместо" not in line, line


def test_post_import_logs_bytes_on_both_sides(monkeypatch, tmp_path):
    monkeypatch.setenv("HARD_EXCHANGE_DB", str(tmp_path / "x.sqlite"))
    monkeypatch.setenv("HARD_EXCHANGE_DELTA", "1")
    admin, lines = _Admin(), []
    body = lambda grid: {"source": "synthetic", "sheets": [{"name": SHEET, "grid": grid}]}
    xs.post_import(admin, "/admin/import.json", body(_grid()), sheet=SHEET)
    whole, changed = _grid(), _renamed(_grid())
    xs.post_import(admin, "/admin/import.json", body(changed), sheet=SHEET, log=lines.append)
    assert admin.sent == ["full", "delta"] and len(lines) == 1

    delta = gd.make_delta(whole, changed)
    delta_bytes = len(json.dumps(delta, ensure_ascii=False).encode("utf-8"))
    whole_bytes = len(gd.canonical(changed))
    assert delta_bytes < 1024 < whole_bytes, "the example must be a small difference of a large grid"
    assert delta_bytes != len(json.dumps(delta, ensure_ascii=False)), "the example must contain Cyrillic"
    assert lines == [xs.difference_line(delta_bytes, whole_bytes, preview=False)]
    assert " %d Б вместо %d КБ — уходит мгновенно, сервер применяет следом" % (delta_bytes, whole_bytes // 1024) in lines[0]


def test_post_import_tells_the_truth_about_a_preview(monkeypatch, tmp_path):
    monkeypatch.setenv("HARD_EXCHANGE_DB", str(tmp_path / "x.sqlite"))
    monkeypatch.setenv("HARD_EXCHANGE_DELTA", "1")
    admin, lines = _Admin(), []
    body = lambda grid: {"source": "synthetic", "sheets": [{"name": SHEET, "grid": grid}]}
    xs.post_import(admin, "/admin/import/preview.json", body(_grid()), sheet=SHEET, log=lines.append)
    xs.post_import(admin, "/admin/import/preview.json", body(_renamed(_grid())), sheet=SHEET, log=lines.append)
    assert admin.sent == ["full", "delta"] and len(lines) == 1
    assert lines[0].endswith("уходит мгновенно, предпросмотр считается следом"), lines[0]
