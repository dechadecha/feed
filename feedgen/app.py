# -*- coding: utf-8 -*-
"""Веб-обёртка над engine.py. Слушает только 127.0.0.1, пароль ставит nginx.

Тяжёлая работа идёт отдельным процессом engine.py: сам сервер почти не ест
памяти, а падение разбора чужого сайта его не задевает.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('FEEDGEN_DATA', '/var/lib/feedgen')
PUBLIC_DIR = os.environ.get('FEEDGEN_PUBLIC', '/var/www/html/feeds/g')
PUBLIC_URL = os.environ.get('FEEDGEN_PUBLIC_URL', 'http://example.invalid/feeds/g').rstrip('/')
JOBS = os.path.join(DATA, 'jobs')
ENGINE = os.path.join(HERE, 'engine.py')
SLUG = re.compile(r'^[a-z0-9\-]{1,60}$')


def start(args):
    """Запускаем задачу в фоне; статус — файлы <id>.log и <id>.json."""
    os.makedirs(JOBS, exist_ok=True)
    job = uuid.uuid4().hex
    logf = open(os.path.join(JOBS, job + '.log'), 'w')
    out = os.path.join(JOBS, job + '.json')
    proc = subprocess.Popen([sys.executable, ENGINE, *args, out], stdout=logf, stderr=logf)
    threading.Thread(target=proc.wait, daemon=True).start()
    return job


def job_state(job):
    if not re.fullmatch(r'[0-9a-f]{32}', job):
        return None
    path = os.path.join(JOBS, job)
    if not os.path.exists(path + '.log'):
        return None
    with open(path + '.log', encoding='utf-8', errors='replace') as fh:
        lines = fh.read().strip().splitlines()
    if os.path.exists(path + '.json'):
        with open(path + '.json', encoding='utf-8') as fh:
            return {'done': True, **json.load(fh)}
    return {'done': False, 'log': lines[-1][9:] if lines else 'в очереди'}


def feeds():
    folder = os.path.join(DATA, 'feeds')
    out = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith('.json'):
            continue
        with open(os.path.join(folder, name), encoding='utf-8') as fh:
            s = json.load(fh)
        status = s.get('status') or {}
        files = status.get('files') or [{'fmt': 'yml', 'file': 'feed.xml', 'label': 'Директ: YML',
                                         'count': status.get('count')}]
        out.append({'slug': s['slug'], 'name': s['name'], 'page': s['page'], 'status': status,
                    'files': [{**f, 'url': f'{PUBLIC_URL}/{s["slug"]}/{f["file"]}',
                               'check': (status.get('checks') or {}).get(f['fmt'])} for f in files]})
    return out


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype='application/json; charset=utf-8'):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/':
            with open(os.path.join(HERE, 'index.html'), 'rb') as fh:
                return self.send(200, fh.read(), 'text/html; charset=utf-8')
        if path == '/api/feeds':
            return self.send(200, feeds())
        m = re.fullmatch(r'/api/job/(\w+)', path)
        if m:
            state = job_state(m.group(1))
            return self.send(200 if state else 404, state or {'error': 'нет задачи'})
        self.send(404, {'error': 'нет такого адреса'})

    def do_POST(self):
        # Обязательный JSON: чужая страница не сможет молча отправить форму
        # с браузера, где уже введён пароль.
        if 'application/json' not in self.headers.get('Content-Type', ''):
            return self.send(415, {'error': 'нужен JSON'})
        size = int(self.headers.get('Content-Length') or 0)
        if size > 200000:
            return self.send(413, {'error': 'слишком большой запрос'})
        try:
            body = json.loads(self.rfile.read(size) or b'{}')
        except ValueError:
            return self.send(400, {'error': 'плохой JSON'})
        path = self.path.split('?')[0]

        if path == '/api/analyze':
            url = str(body.get('url') or '').strip()
            if not url or len(url) > 1000:
                return self.send(400, {'error': 'нужен адрес'})
            return self.send(200, {'job': start(['analyze', url])})

        if path == '/api/create':
            draft = str(body.get('draft') or '')
            if not re.fullmatch(r'[0-9a-f]{16}', draft):
                return self.send(400, {'error': 'неверный черновик'})
            os.makedirs(JOBS, exist_ok=True)
            opts = os.path.join(JOBS, uuid.uuid4().hex + '.opts')
            with open(opts, 'w', encoding='utf-8') as fh:
                json.dump({k: body.get(k) for k in ('name', 'group', 'outputs', 'csv', 'params', 'ids')},
                          fh, ensure_ascii=False)
            return self.send(200, {'job': start(['create', draft, opts])})

        if path == '/api/match':
            os.makedirs(JOBS, exist_ok=True)
            opts = os.path.join(JOBS, uuid.uuid4().hex + '.opts')
            with open(opts, 'w', encoding='utf-8') as fh:
                json.dump({k: body.get(k) for k in ('draft', 'name', 'city')}, fh, ensure_ascii=False)
            return self.send(200, {'job': start(['match', opts])})

        m = re.fullmatch(r'/api/feeds/([a-z0-9\-]+)/(refresh|delete)', path)
        if m and SLUG.match(m.group(1)):
            slug, action = m.groups()
            spec = os.path.join(DATA, 'feeds', slug + '.json')
            if not os.path.exists(spec):
                return self.send(404, {'error': 'нет такого фида'})
            if action == 'refresh':
                return self.send(200, {'job': start(['refresh', slug])})
            os.remove(spec)
            shutil.rmtree(os.path.join(PUBLIC_DIR, slug), ignore_errors=True)
            return self.send(200, {'ok': True})
        self.send(404, {'error': 'нет такого адреса'})


if __name__ == '__main__':
    port = int(os.environ.get('FEEDGEN_PORT', '8095'))
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
