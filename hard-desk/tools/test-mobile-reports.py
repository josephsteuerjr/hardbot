"""Verify real PWA Excel downloads through the server workbook executor."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import threading

from aiohttp import web
from playwright.sync_api import expect, sync_playwright
from python_calamine import CalamineWorkbook

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root), str(root / 'server')]
from crm import mobile_server
from crm.mobile_backend import ServerExecutor, SyntheticBackend


class ReportBackend(SyntheticBackend):
    async def start(self):
        await super().start()
        self.xlsx = ServerExecutor(self.home / 'xlsx', 'https://hard.rimborso.ru', None)

    async def file_action(self, session, action, body):
        return await self.xlsx.file_action(session, action, body)


def verify_download(page, control, path, prefix, sheets):
    with page.expect_download(timeout=45000) as pending:
        control.click()
    download = pending.value
    assert download.suggested_filename.startswith(prefix), download.suggested_filename
    assert download.suggested_filename.endswith('.xlsx'), download.suggested_filename
    download.save_as(path)
    with CalamineWorkbook.from_path(str(path)) as book:
        assert set(sheets) <= set(book.sheet_names), book.sheet_names
        for name in sheets:
            assert book.get_sheet_by_name(name).to_python()
    return dict(filename=download.suggested_filename, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--engine', choices=('chromium', 'webkit'), required=True)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    mobile_server.ASSETS = args.assets.resolve()
    ready, stop = threading.Event(), threading.Event()
    state = {}

    async def serve():
        backend = ReportBackend(output / 'synthetic')
        app = mobile_server.create_app(backend, output / 'mobile')
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        state['url'] = f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/mobile/'
        ready.set()
        try:
            await asyncio.to_thread(stop.wait)
        finally:
            await runner.cleanup()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    try:
        assert ready.wait(25), 'Isolated mobile server did not start'
        results = {}
        with sync_playwright() as playwright:
            with getattr(playwright, args.engine).launch() as browser:
                for role in ('manager', 'analyst'):
                    context = browser.new_context(viewport={'width':393, 'height':852},
                                                  is_mobile=True, has_touch=True, accept_downloads=True)
                    context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(state['url']) else route.abort())
                    page = context.new_page()
                    page.goto(state['url'])
                    page.locator(f'[data-mobile-role={role}]').click()
                    section = 'manager-statistics' if role == 'manager' else 'statistics'
                    page.locator(f'[data-section={section}]').click()
                    if role == 'manager':
                        page.locator('[data-manager-report=soft]').click()
                    export = page.locator('#report-export')
                    expect(export).to_be_enabled(timeout=25000)
                    calls = ['Статистика звонки', 'Статистика sms']
                    results[role] = {}
                    results[role]['three-hour'] = verify_download(page, export, output / f'{role}-three-hour.xlsx',
                                                                  'Трёхчасовой отчёт', calls)
                    link = page.get_by_role('link', name='Скачать Excel')
                    replay = verify_download(page, link, output / f'{role}-same-file.xlsx', 'Трёхчасовой отчёт', calls)
                    assert replay == results[role]['three-hour']
                    page.locator('[data-report-tab=dynamics]').click()
                    expect(export).to_be_enabled(timeout=25000)
                    results[role]['dynamics'] = verify_download(page, export, output / f'{role}-dynamics.xlsx',
                                                                 'Динамика', ['Динамика звонков', 'Динамика SMS'])
                    page.locator('[data-report-tab=month]').click()
                    expect(export).to_be_enabled(timeout=25000)
                    results[role]['month'] = verify_download(page, export, output / f'{role}-month.xlsx',
                                                              'Итоги месяца', ['Сотрудники', 'Портфель'])
                    if role == 'manager':
                        page.locator('[data-report-tab=report]').click()
                        day = page.locator('[data-preset=daily]')
                        results[role]['daily'] = verify_download(page, day, output / 'manager-daily.xlsx',
                                                                  'Дневной отчёт', ['Сводка', 'Выезды', 'Период'])
                        page.locator('[data-manager-report=hard]').click()
                        visits = page.locator('#results-visits-export')
                        expect(visits).to_be_enabled(timeout=25000)
                        results[role]['visits'] = verify_download(page, visits, output / 'manager-visits.xlsx',
                                                                  'Выезды', ['Сводка', 'Выезды', 'По дням'])
                    page.screenshot(path=output / f'{role}-pwa.png')
                    context.close()
        (output / 'RESULT.json').write_text(json.dumps(dict(passed=True, engine=args.engine, files=results),
                                                        ensure_ascii=False, indent=2), encoding='utf-8')
    finally:
        stop.set()
        thread.join(20)


if __name__ == '__main__':
    main()
