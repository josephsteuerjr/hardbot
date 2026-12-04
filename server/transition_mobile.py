"""Serve the pinned shell from the previous HTTPS addresses during cutover."""

import json
import os
from pathlib import Path
import re

from aiohttp import web


def install(app):
    configured = os.environ.get('HARD_ROLLBACK_MOBILE_DIR')
    if not configured:
        return False
    root = Path(configured)
    manifest = json.loads((root/'BUILD.json').read_text(encoding='utf-8'))
    if not re.fullmatch(r'[a-f0-9]{16}',manifest['version']):
        raise ValueError('Expected the pinned mobile build')
    reader, = root.glob('sqlite-mobile-device-*.js')

    def serve(name, headers):
        path = root/name
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(path)

        async def handler(request):
            return web.FileResponse(path,headers=headers)

        return handler

    volatile = {'Cache-Control':'no-store, max-age=0'}
    browser = serve('index.html',volatile)
    for path in ('/','/mobile','/mobile/','/mobile/index.html'):
        app.router.add_get(path,browser)
    root_worker = serve('sw.js',{'Cache-Control':'no-cache','Service-Worker-Allowed':'/'})
    app.router.add_get('/sw.js',root_worker)
    app.router.add_get('/crm-root-mobile-worker-1.js',root_worker)
    app.router.add_get(r'/mobile/sw-{version:[a-z0-9]+}.js',
                       serve('sw.js',{'Cache-Control':'no-cache','Service-Worker-Allowed':'/mobile/'}))
    app.router.add_get('/manifest.webmanifest',serve('manifest.webmanifest',volatile))
    app.router.add_get('/mobile/BUILD.json',serve('BUILD.json',volatile))
    app.router.add_get('/'+reader.name,serve(reader.name,{'Cache-Control':'public, max-age=31536000, immutable'}))
    return True
