"""Экраны под областью чтения — через настоящие маршруты приложения, и журнал запросов.

06.12.2026: после ускорения все восемь страниц «Контроля» отвечали 500. Обёртка
области чтения была надета на общую функцию с вторым аргументом (вид экрана) и
вызывала её без него. Прежние тесты звали ручки напрямую, как функции, — маршрут
они не проверяли, и поломка дошла до рабочего сервера. Здесь страницы спрашиваются
через HTTP, как их спрашивает программа.
"""
import asyncio
import logging

import db
import web
from test_pc_first_accounts import world  # noqa: F401  (fixture)
from test_client_review_fixes_http import get, strict_policy_env  # noqa: F401  (autouse fixture)

CONTROL_PAGES = ("/admin/control/overview", "/admin/control/soft", "/admin/control/flags",
                 "/admin/control/callbacks", "/admin/control/assignments", "/admin/control/access",
                 "/admin/control/day", "/admin/control/geo_days")


def test_every_control_page_answers_over_http(world, monkeypatch):
    """Ни одна страница не падает. Страницам человека без его имени сервер отвечает
    404 — это ответ самой страницы, а не сбой обёртки (она давала 500 на всех)."""
    monkeypatch.setattr(web, '_admin', lambda _r: None)
    for path in CONTROL_PAGES:
        status, headers, body = get(path)
        assert status < 500, (path, status, body)
    for path in ("/admin/control/overview", "/admin/control/soft"):
        status, headers, body = get(path)
        assert status == 200 and 'json' in headers['Content-Type'], (path, status, body)


def test_read_screen_passes_extra_arguments_through():
    """Обёртка области чтения не теряет аргументы общей функции (вид экрана)."""
    @web._read_screen
    async def screen(request, kind, *, limit):
        return request, kind, limit

    assert asyncio.run(screen("req", "overview", limit=60)) == ("req", "overview", 60)


def test_request_journal_has_the_screen_and_seconds_but_not_the_query(world, caplog):
    """Журнал запросов включён: путь без строки запроса, код ответа и секунды."""
    async def run():
        runner = await web.start_site(None, host="127.0.0.1", port=0)
        try:
            port = runner.addresses[0][1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /ready.json?code=SECRET-CODE&q=1 HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                         b"Connection: close\r\n\r\n")
            await writer.drain()
            await reader.read()
            writer.close()
        finally:
            await runner.cleanup()

    with caplog.at_level(logging.INFO, logger="aiohttp.access"):
        asyncio.run(run())
    lines = [record.getMessage() for record in caplog.records if record.name == "aiohttp.access"]
    assert len(lines) == 1, lines
    assert " GET /ready.json 200 " in lines[0], lines[0]
    assert "SECRET-CODE" not in lines[0] and "q=1" not in lines[0], lines[0]
    float(lines[0].rsplit(" ", 1)[1])


def test_scope_is_open_inside_a_wrapped_screen():
    """Внутри обёрнутого экрана область чтения открыта: последовательные блоки
    пользуются одним соединением."""
    opened = []

    @web._read_screen
    async def screen(request):
        with db.connect() as first:
            opened.append(first)
        with db.connect() as second:
            opened.append(second)

    asyncio.run(screen(None))
    assert len(opened) == 2 and opened[0] is opened[1]
