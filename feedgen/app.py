# -*- coding: utf-8 -*-
"""Веб-обёртка над engine.py. Слушает только 127.0.0.1.

Кто пришёл, говорит nginx: заголовки X-User-* ставит портал после проверки входа,
nginx перезаписывает их у каждого запроса, подделать снаружи нельзя.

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
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('FEEDGEN_DATA', '/var/lib/feedgen')
PUBLIC_DIR = os.environ.get('FEEDGEN_PUBLIC', '/var/www/html/feeds/g')
PUBLIC_URL = os.environ.get('FEEDGEN_PUBLIC_URL', 'http://example.invalid/feeds/g').rstrip('/')
PUBLIC_URL_IP = os.environ.get('FEEDGEN_PUBLIC_URL_IP', '').rstrip('/')   # та же папка по голому IP
JOBS = os.path.join(DATA, 'jobs')
ENGINE = os.path.join(HERE, 'engine.py')
SLUG = re.compile(r'^[a-z0-9\-]{1,60}$')
INCIDENTS = os.path.join(DATA, 'incidents.jsonl')
INCIDENT_LOCK = threading.Lock()


def add_incident(kind, what, user_id='', detail='', slug=''):
    """Отдельный журнал генератора: не смешиваем технические сбои с общим журналом портала."""
    item = {'at': int(time.time()), 'kind': kind, 'what': str(what)[:300],
            'detail': str(detail)[:2000], 'user_id': str(user_id), 'slug': str(slug)[:60]}
    os.makedirs(DATA, exist_ok=True)
    with INCIDENT_LOCK:
        with open(INCIDENTS, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(item, ensure_ascii=False) + '\n')


def start(args, meta=None):
    """Запускаем задачу в фоне; статус — файлы <id>.log и <id>.json."""
    os.makedirs(JOBS, exist_ok=True)
    job = uuid.uuid4().hex
    logf = open(os.path.join(JOBS, job + '.log'), 'w')
    out = os.path.join(JOBS, job + '.json')
    proc = subprocess.Popen([sys.executable, ENGINE, *args, out], stdout=logf, stderr=logf)
    def finish():
        proc.wait()
        if not meta or not os.path.exists(out):
            return
        try:
            with open(out, encoding='utf-8') as fh:
                result = json.load(fh)
            if not result.get('ok'):
                add_incident('feed_error', meta.get('what') or 'Ошибка создания фида',
                             meta.get('user_id'), result.get('error'), meta.get('slug'))
        except (OSError, ValueError):
            pass
    threading.Thread(target=finish, daemon=True).start()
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


ROLES = {'viewer': 0, 'editor': 1, 'admin': 2}


def who(headers):
    return {'id': headers.get('X-User-Id') or '', 'role': headers.get('X-User-Role') or '',
            'grants': {g for g in (headers.get('X-User-Grants') or '').split(',') if g}}


def can_see(user, spec):
    # доступ дают на фид или сразу на проект (в списке доступа p:<проект>)
    return (user['role'] == 'admin' or spec.get('owner') == user['id'] or spec['slug'] in user['grants']
            or ('p:' + (spec.get('project') or '')) in user['grants'])


# --- проекты: папки для фидов (застройщик или клиент), data/projects.json ---
PROJECTS = os.path.join(DATA, 'projects.json')
PROJECT_LOCK = threading.Lock()


def projects():
    if not os.path.exists(PROJECTS):
        return []
    with open(PROJECTS, encoding='utf-8') as fh:
        return json.load(fh)


def save_projects(items):
    with open(PROJECTS + '.tmp', 'w', encoding='utf-8') as fh:
        json.dump(items, fh, ensure_ascii=False, indent=1)
    os.replace(PROJECTS + '.tmp', PROJECTS)


TR = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя', ['a','b','v','g','d','e','e','zh','z','i','i','k','l','m','n','o','p','r','s','t','u','f','h','c','ch','sh','sch','','y','','e','yu','ya']))


def translit(text):
    return ''.join(TR.get(c, c) for c in text.lower())


def can_use_project(user, project):
    return user['role'] == 'admin' or project.get('owner') == user['id']


def can_edit(user, spec):
    return user['role'] == 'admin' or (user['role'] == 'editor' and spec.get('owner') == user['id'])


def external():
    """Фиды, которые собирают отдельные скрипты вне генератора. Список только на сервере
    (data/external.json): [{"slug","name","page","path","url","url_ip","label"}]. Видят админы и те, кому админ дал доступ; править нельзя."""
    path = os.path.join(DATA, 'external.json')
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as fh:
        items = json.load(fh)
    out = []
    for it in items:
        count, ok = None, '—'
        try:
            st = os.stat(it['path'])
            ok = time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))
            with open(it['path'], 'rb') as fh:
                count = fh.read().count(b'<offer ')
        except OSError:
            pass
        out.append({'slug': it['slug'], 'name': it['name'], 'page': it.get('page', ''), 'owner': '', 'mine': False,
                    'project': it.get('project', ''),
                    'external': True, 'status': {'count': count, 'ok': ok},
                    'files': [{'fmt': 'yml', 'file': os.path.basename(it['path']), 'label': it.get('label', 'Директ: YML'),
                               'count': count, 'url': it['url'], 'url_ip': it.get('url_ip', ''), 'check': None}]})
    return out


def sample_plan(project):
    """Любая готовая планировка из фидов проекта — для превью шаблона."""
    folder = os.path.join(DATA, 'feeds')
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        with open(os.path.join(folder, name), encoding='utf-8') as fh:
            s = json.load(fh)
        if s.get('project') != project:
            continue
        img = os.path.join(PUBLIC_DIR, s['slug'], 'img')
        for f in sorted(os.listdir(img)) if os.path.isdir(img) else []:
            if f.endswith('.jpg') and not f.startswith('b_'):
                return os.path.join(img, f)
    return os.path.join(HERE, 'sample-plan.png')


def feeds(user=None):
    folder = os.path.join(DATA, 'feeds')
    out = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith('.json'):
            continue
        with open(os.path.join(folder, name), encoding='utf-8') as fh:
            s = json.load(fh)
        if user and not can_see(user, s):
            continue
        status = s.get('status') or {}
        files = status.get('files') or [{'fmt': 'yml', 'file': 'feed.xml', 'label': 'Директ: YML',
                                         'count': status.get('count')}]
        out.append({'slug': s['slug'], 'name': s['name'], 'page': s['page'], 'status': status,
                    'source_info': s.get('source_info') or {}, 'brand_for': s.get('brand_for') or [],
                    'owner': s.get('owner') or '', 'project': s.get('project') or '', 'mine': bool(user and can_edit(user, s)),
                    'files': [{**f, 'url': f'{PUBLIC_URL}/{s["slug"]}/{f["file"]}',
                               'url_ip': f'{PUBLIC_URL_IP}/{s["slug"]}/{f["file"]}' if PUBLIC_URL_IP else '',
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
        if path in ('/', '/enrich'):
            with open(os.path.join(HERE, 'index.html' if path == '/' else 'enrich.html'), 'rb') as fh:
                return self.send(200, fh.read(), 'text/html; charset=utf-8')
        user = who(self.headers)
        if path in ('/api/brand', '/api/brand/asset'):
            q = dict(x.split('=', 1) for x in (self.path.split('?', 1) + [''])[1].split('&') if '=' in x)
            project = next((p for p in projects() if p['id'] == q.get('project')), None)
            if not project or not can_use_project(user, project):
                return self.send(404, {'error': 'нет такого проекта'})
            import brand
            if path == '/api/brand/asset':
                kind = q.get('kind')
                file = brand.asset_path(DATA, project['id'], kind) if kind in ('render', 'logo') else ''
                if not file or not os.path.exists(file):
                    return self.send(404, {'error': 'нет картинки'})
                with open(file, 'rb') as fh:
                    return self.send(200, fh.read(), 'image/png')
            inside = [{'slug': f['slug'], 'name': f['name'], 'mine': f['mine'], 'brand_for': f.get('brand_for') or [],
                       'files': [{'fmt': x['fmt'], 'label': x['label']} for x in f['files'] if x['fmt'] not in ('csv', 'direct_campaign')]}
                      for f in feeds(user) if f['project'] == project['id']]
            return self.send(200, {'template': brand.load(DATA, project['id']), 'feeds': inside})
        if path == '/api/me':
            return self.send(200, {'role': user['role']})
        if path == '/api/projects':
            visible = {f['project'] for f in feeds(user) + external()
                       if user['role'] == 'admin' or f['slug'] in user['grants'] or 'p:' + f['project'] in user['grants']
                       or f.get('mine')}
            out = [{**p, 'mine': can_use_project(user, p)} for p in projects()
                   if user['role'] == 'admin' or p.get('owner') == user['id'] or p['id'] in visible
                   or 'p:' + p['id'] in user['grants']]
            return self.send(200, out)
        if path == '/api/feeds':
            return self.send(200, feeds(user) + [f for f in external() if user['role'] == 'admin' or f['slug'] in user['grants']
                                                   or 'p:' + f['project'] in user['grants']])
        if path == '/api/incidents':
            if user['role'] != 'admin':
                return self.send(403, {'error': 'только для суперадмина'})
            items = []
            if os.path.exists(INCIDENTS):
                with open(INCIDENTS, encoding='utf-8') as fh:
                    for line in fh:
                        try: items.append(json.loads(line))
                        except ValueError: pass
            return self.send(200, list(reversed(items[-500:])))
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
        if size > (16_000_000 if self.path.startswith('/api/brand/') else 200000):
            return self.send(413, {'error': 'слишком большой запрос'})
        try:
            body = json.loads(self.rfile.read(size) or b'{}')
        except ValueError:
            return self.send(400, {'error': 'плохой JSON'})
        path = self.path.split('?')[0]
        user = who(self.headers)
        if path == '/api/admin/reassign':    # пользователя удалили: его фиды переходят админу
            if user['role'] != 'admin':
                return self.send(403, {'error': 'только для админа'})
            folder, moved = os.path.join(DATA, 'feeds'), 0
            for name in os.listdir(folder) if os.path.isdir(folder) else []:
                p = os.path.join(folder, name)
                with open(p, encoding='utf-8') as fh:
                    s = json.load(fh)
                if s.get('owner') == str(body.get('old')):
                    s['owner'] = str(body.get('new'))
                    with open(p + '.tmp', 'w', encoding='utf-8') as fh:
                        json.dump(s, fh, ensure_ascii=False)
                    os.replace(p + '.tmp', p)
                    moved += 1
            return self.send(200, {'moved': moved})
        if ROLES.get(user['role'], -1) < ROLES['editor']:
            return self.send(403, {'error': 'Только просмотр: создавать и менять фиды нельзя'})

        if path.startswith('/api/brand/'):
            import base64
            import brand
            project = next((p for p in projects() if p['id'] == str(body.get('project') or '')), None)
            if not project or not can_use_project(user, project):
                return self.send(403, {'error': 'Это не твой проект'})
            pid = project['id']
            try:
                if path == '/api/brand/save':
                    return self.send(200, {'template': brand.save(DATA, pid, body)})
                if path == '/api/brand/upload':
                    kind = body.get('kind')
                    if kind not in brand.EXT:
                        return self.send(400, {'error': 'что загружаем?'})
                    if body.get('remove'):
                        return self.send(200, {'template': brand.drop_asset(DATA, pid, kind)})
                    raw = base64.b64decode(str(body.get('data') or '').split(',', 1)[-1])
                    return self.send(200, {'template': brand.save_asset(DATA, pid, kind, raw)})
                if path == '/api/brand/preview':
                    from PIL import Image
                    tpl = {**brand.load(DATA, pid), **brand.clean(body)}
                    plan = sample_plan(pid)
                    lot = {'rooms': 2, 'area': 55.3, 'price': 39180977, 'oldprice': 43534419, 'floor': '2', 'kind': 'flat', 'finishing': 'с отделкой', 'due': '3 кв. 2027'}
                    img = brand.card(tpl, Image.open(plan) if plan else None, lot, project['name'], DATA, pid)
                    return self.send(200, {'image': 'data:image/jpeg;base64,' + base64.b64encode(img).decode()})
            except (OSError, ValueError) as exc:
                return self.send(400, {'error': f'Не получилось: {exc if isinstance(exc, ValueError) and str(exc) == "это не SVG" else type(exc).__name__}. '
                                                f'Нужен файл нужного типа: картинка JPG/PNG, SVG-макет или шрифт TTF/OTF'})
            m = re.fullmatch(r'/api/brand/feed/([a-z0-9\-]+)', path)
            if m and SLUG.match(m.group(1)):
                spec_path = os.path.join(DATA, 'feeds', m.group(1) + '.json')
                if not os.path.exists(spec_path):
                    return self.send(404, {'error': 'нет такого фида'})
                with open(spec_path, encoding='utf-8') as fh:
                    s = json.load(fh)
                if not can_edit(user, s) or s.get('project') != pid:
                    return self.send(403, {'error': 'Это не твой фид'})
                s['brand_for'] = [f for f in body.get('fmts') or [] if f in (s.get('outputs') or ['yml'])]
                with open(spec_path + '.tmp', 'w', encoding='utf-8') as fh:
                    json.dump(s, fh, ensure_ascii=False)
                os.replace(spec_path + '.tmp', spec_path)
                return self.send(200, {'job': start(['refresh', s['slug']])})
            return self.send(404, {'error': 'нет такого адреса'})

        if path == '/api/projects/create':
            name = re.sub(r'[<>"]', '', str(body.get('name') or '')).strip()[:60]
            if not name:
                return self.send(400, {'error': 'Назови проект'})
            with PROJECT_LOCK:
                items = projects()
                if any(p['name'].lower() == name.lower() and can_use_project(user, p) for p in items):
                    return self.send(400, {'error': 'Такой проект уже есть'})
                base = pid = re.sub(r'[^a-z0-9]+', '-', translit(name)).strip('-')[:40] or 'project'
                n = 2
                while any(p['id'] == pid for p in items):
                    pid, n = f'{base}-{n}', n + 1
                item = {'id': pid, 'name': name, 'owner': user['id']}
                save_projects(items + [item])
            return self.send(200, {**item, 'mine': True})
        m = re.fullmatch(r'/api/projects/([a-z0-9\-]+)/(rename|delete)', path)
        if m:
            with PROJECT_LOCK:
                items = projects()
                p = next((x for x in items if x['id'] == m.group(1)), None)
                if not p:
                    return self.send(404, {'error': 'нет такого проекта'})
                if not can_use_project(user, p):
                    return self.send(403, {'error': 'Это не твой проект'})
                if m.group(2) == 'rename':
                    name = re.sub(r'[<>"]', '', str(body.get('name') or '')).strip()[:60]
                    if not name:
                        return self.send(400, {'error': 'Назови проект'})
                    p['name'] = name
                else:
                    # проект удаляется вместе со своими фидами, если все они твои
                    if any(f['project'] == p['id'] for f in external()):
                        return self.send(400, {'error': 'В проекте есть фиды отдельных скриптов, его удалить нельзя'})
                    inside = []
                    for name in os.listdir(os.path.join(DATA, 'feeds')) if os.path.isdir(os.path.join(DATA, 'feeds')) else []:
                        with open(os.path.join(DATA, 'feeds', name), encoding='utf-8') as fh:
                            spec = json.load(fh)
                        if spec.get('project') == p['id']:
                            inside.append(spec)
                    if any(not can_edit(user, f) for f in inside):
                        return self.send(400, {'error': 'В проекте есть чужие фиды: удалить его может только их владелец или админ'})
                    for f in inside:
                        os.remove(os.path.join(DATA, 'feeds', f['slug'] + '.json'))
                        shutil.rmtree(os.path.join(PUBLIC_DIR, f['slug']), ignore_errors=True)
                    items = [x for x in items if x['id'] != p['id']]
                save_projects(items)
            return self.send(200, {'ok': True})

        if path == '/api/analyze':
            url = str(body.get('url') or '').strip()
            if not url or len(url) > 1000:
                return self.send(400, {'error': 'нужен адрес'})
            return self.send(200, {'job': start(['analyze', url])})

        if path == '/api/create':
            draft = str(body.get('draft') or '')
            if not re.fullmatch(r'[0-9a-f]{16}', draft):
                return self.send(400, {'error': 'неверный черновик'})
            project = next((p for p in projects() if p['id'] == str(body.get('project') or '')), None)
            if not project or not can_use_project(user, project):
                return self.send(400, {'error': 'Выбери проект, в который положить фид'})
            os.makedirs(JOBS, exist_ok=True)
            opts = os.path.join(JOBS, uuid.uuid4().hex + '.opts')
            with open(opts, 'w', encoding='utf-8') as fh:
                json.dump({**{k: body.get(k) for k in ('name', 'group', 'outputs', 'csv', 'params', 'ids', 'kinds', 'url_template')},
                           'owner': user['id'], 'project': project['id']}, fh, ensure_ascii=False)
            return self.send(200, {'job': start(['create', draft, opts],
                {'what': 'Ошибка создания фида', 'user_id': user['id']})})

        if path == '/api/match':
            os.makedirs(JOBS, exist_ok=True)
            opts = os.path.join(JOBS, uuid.uuid4().hex + '.opts')
            with open(opts, 'w', encoding='utf-8') as fh:
                json.dump({k: body.get(k) for k in ('draft', 'name', 'city')}, fh, ensure_ascii=False)
            return self.send(200, {'job': start(['match', opts])})

        m = re.fullmatch(r'/api/feeds/([a-z0-9\-]+)/(refresh|approve|delete|move)', path)
        if m and SLUG.match(m.group(1)):
            slug, action = m.groups()
            spec = os.path.join(DATA, 'feeds', slug + '.json')
            if not os.path.exists(spec):
                return self.send(404, {'error': 'нет такого фида'})
            with open(spec, encoding='utf-8') as fh:
                if not can_edit(user, json.load(fh)):
                    return self.send(403, {'error': 'Это не твой фид'})
            if action == 'move':           # перенести фид в другой проект
                project = next((p for p in projects() if p['id'] == str(body.get('project') or '')), None)
                if not project or not can_use_project(user, project):
                    return self.send(400, {'error': 'Нет такого проекта'})
                with open(spec, encoding='utf-8') as fh:
                    s = json.load(fh)
                s['project'] = project['id']
                with open(spec + '.tmp', 'w', encoding='utf-8') as fh:
                    json.dump(s, fh, ensure_ascii=False)
                os.replace(spec + '.tmp', spec)
                return self.send(200, {'ok': True})
            if action == 'refresh':
                return self.send(200, {'job': start(['refresh', slug])})
            if action == 'approve':
                pending = os.path.join(DATA, 'pending', slug + '.json')
                if not os.path.exists(pending):
                    return self.send(409, {'error': 'Нет изменений, ожидающих подтверждения'})
                return self.send(200, {'job': start(['approve', slug])})
            os.remove(spec)
            pending = os.path.join(DATA, 'pending', slug + '.json')
            if os.path.exists(pending):
                os.remove(pending)
            shutil.rmtree(os.path.join(PUBLIC_DIR, slug), ignore_errors=True)
            return self.send(200, {'ok': True})
        self.send(404, {'error': 'нет такого адреса'})


if __name__ == '__main__':
    port = int(os.environ.get('FEEDGEN_PORT', '8095'))
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
