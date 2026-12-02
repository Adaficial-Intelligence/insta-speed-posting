#!/usr/bin/env python3
"""Local server for the Insta Speed Posting UI.

- GET  /                 -> ui/index.html
- GET  /ui/*             -> static UI assets
- POST /api/upload       -> save one image (raw body) to slides/, returns {"name": "slide_01.jpg"}
- POST /api/manifest     -> save {"slides":[{"image","text"}...]} to slides/manifest.json
- GET  /api/status       -> {"zipExists": bool}
- GET  /slides/*         -> serve a saved image (used by the cloudflared tunnel during MCP upload)
- GET  /download/result.zip -> serve output/result.zip
"""
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(ROOT, 'ui')
SLIDES_DIR = os.path.join(ROOT, 'slides')
OUTPUT_DIR = os.path.join(ROOT, 'output')
PORT = int(os.environ.get('PORT', '8000'))

os.makedirs(SLIDES_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

EXT_BY_TYPE = {
    'image/jpeg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
    'image/gif': 'gif',
    'image/avif': 'avif',
}
CTYPE_BY_EXT = {
    'html': 'text/html; charset=utf-8',
    'js': 'text/javascript; charset=utf-8',
    'css': 'text/css; charset=utf-8',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'png': 'image/png',
    'webp': 'image/webp',
    'gif': 'image/gif',
    'zip': 'application/zip',
    'json': 'application/json',
}


class Handler(BaseHTTPRequestHandler):
    server_version = 'InstaSpeedPosting/1.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('[server] ' + (fmt % args) + '\n')

    def _send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        return self.rfile.read(length) if length else b''

    def _serve_file(self, path, ctype=None):
        if not os.path.isfile(path):
            self._send(404, json.dumps({'error': 'not found'}))
            return
        with open(path, 'rb') as fh:
            data = fh.read()
        if ctype is None:
            ctype = CTYPE_BY_EXT.get(os.path.splitext(path)[1].lstrip('.'), 'application/octet-stream')
        self._send(200, data, ctype)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ('/', '/index.html'):
            return self._serve_file(os.path.join(UI_DIR, 'index.html'))
        if path.startswith('/ui/'):
            return self._serve_file(self._within(UI_DIR, path[len('/ui/'):]))
        if path.startswith('/slides/'):
            name = os.path.basename(path[len('/slides/'):])
            return self._serve_file(self._within(SLIDES_DIR, name))
        if path == '/api/status':
            return self._send(200, json.dumps({
                'zipExists': os.path.isfile(os.path.join(OUTPUT_DIR, 'result.zip'))
            }))
        if path == '/download/result.zip':
            return self._serve_file(os.path.join(OUTPUT_DIR, 'result.zip'))
        self._send(404, json.dumps({'error': 'not found'}))

    def do_POST(self):
        path = urlparse(self.path).path
        if path == '/api/upload':
            body = self._read_body()
            ext = EXT_BY_TYPE.get(self.headers.get('Content-Type', ''), 'jpg')
            nxt = self._next_slide_number()
            name = f'slide_{nxt:02d}.{ext}'
            with open(os.path.join(SLIDES_DIR, name), 'wb') as fh:
                fh.write(body)
            return self._send(200, json.dumps({'name': name}))
        if path == '/api/manifest':
            try:
                data = json.loads(self._read_body())
                slides = data.get('slides')
                if not isinstance(slides, list) or any(
                    not isinstance(s.get('image'), str) or not isinstance(s.get('text'), (str, type(None)))
                    for s in slides
                ):
                    raise ValueError('invalid slides')
            except (json.JSONDecodeError, ValueError) as e:
                return self._send(400, json.dumps({'error': f'invalid manifest: {e}'}))
            with open(os.path.join(SLIDES_DIR, 'manifest.json'), 'w', encoding='utf-8') as fh:
                json.dump({'slides': slides}, fh, ensure_ascii=False, indent=2)
            return self._send(200, json.dumps({'ok': True, 'count': len(slides)}))
        self._send(404, json.dumps({'error': 'not found'}))

    def _within(self, base, rel):
        target = os.path.realpath(os.path.join(base, rel.replace('\\', '/')))
        return target if target == base or target.startswith(base + os.sep) else os.path.join(base, '')

    def _next_slide_number(self):
        nxt = 1
        for name in os.listdir(SLIDES_DIR):
            m = re.match(r'slide_(\d+)\.', name)
            if m:
                nxt = max(nxt, int(m.group(1)) + 1)
        return nxt


if __name__ == '__main__':
    httpd = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    print(f'[server] http://127.0.0.1:{PORT}')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('[server] stopped')
