# -*- coding: utf-8 -*-
"""Портал: вход по почте, роли, профиль, админка пользователей.

Слушает только 127.0.0.1. nginx спрашивает /auth/check перед каждым запросом
к инструментам и передаёт им X-User-Id, X-User-Role, X-User-Grants.

Роли: viewer — смотрит фиды, к которым дали доступ; editor — создаёт и правит
свои фиды; admin — всё, включая пользователей и правку карты.

Первый админ: python3 app.py adduser почта admin
"""
import base64
import struct
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, 'web')
DATA = os.environ.get('PORTAL_DATA', os.path.join(HERE, 'data'))
SITE = os.environ.get('PORTAL_URL', 'https://example.invalid').rstrip('/')
FEEDGEN = os.environ.get('FEEDGEN_INTERNAL', 'http://127.0.0.1:8095')
COOKIE = 'sm_session'
SESSION_DAYS = 30
# pending — зарегистрировался сам, ждёт подтверждения;
# admin — «куцый» админ: видит пользователей, меняет им пароли, сбрасывает, удаляет (только сотрудников);
# owner — суперадмин: всё, включая журнал, настройки, доступы, роли и правку карты.
ROLES = ('pending', 'viewer', 'editor', 'admin', 'owner')
STAFF = ('pending', 'viewer', 'editor')       # с кем может работать обычный админ


def tool_role(role):
    """Роль для инструментов: всё видит только суперадмин, обычный админ там — как сотрудник."""
    return 'admin' if role == 'owner' else 'editor' if role == 'admin' else role
EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?=.{4,190}$)([A-Za-z0-9а-яё](?:[A-Za-z0-9а-яё-]{0,61}[A-Za-z0-9а-яё])?\.)+[A-Za-zа-яё]{2,24}$", re.I)
NAME = re.compile(r'^[A-Za-zА-Яа-яЁё]+(?:-[A-Za-zА-Яа-яЁё]+)?$')   # только буквы, двойное имя через дефис
LOCK = threading.Lock()


def db():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA, 'portal.db'), timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript('''
    create table if not exists users(id integer primary key, email text unique not null, name text default '',
      surname text default '', role text not null default 'viewer', pass text not null default '',
      avatar text default '', created integer not null);
    create table if not exists sessions(token text primary key, user_id integer not null, expires integer not null);
    create table if not exists resets(token text primary key, user_id integer not null, expires integer not null);
    create table if not exists grants(user_id integer not null, slug text not null, primary key(user_id, slug));
    create table if not exists settings(key text primary key, value text not null);
    create table if not exists attempts(key text not null, at integer not null);
    create table if not exists events(id integer primary key, at integer not null, user_id integer, email text default '',
      kind text not null, what text not null, detail text default '', page text default '', ip text default '', ua text default '');
    create index if not exists events_at on events(at);
    ''')
    # миграции: колонки, которых не было в первых версиях
    have = {r['name'] for r in con.execute('pragma table_info(sessions)')}
    for col, kind in (('created', 'integer default 0'), ('seen', 'integer default 0'), ('ip', "text default ''"), ('ua', "text default ''")):
        if col not in have:
            con.execute(f'alter table sessions add column {col} {kind}')
    if not con.execute("select 1 from users where role='owner'").fetchone():
        con.execute("update users set role='owner' where id=(select min(id) from users where role='admin')")
        con.commit()
    have = {r['name'] for r in con.execute('pragma table_info(users)')}
    for col, kind in (('totp', "text default ''"), ('totp_pending', "text default ''"), ('totp_step', 'integer default 0'),
                      ('recovery', "text default ''"), ('failed_logins', 'integer default 0'),
                      ('lock_until', 'integer default 0')):
        if col not in have:
            con.execute(f'alter table users add column {col} {kind}')
    return con


def hash_pw(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return 'scrypt$' + base64.b64encode(salt).decode() + '$' + base64.b64encode(h).decode()


def check_pw(password, stored):
    try:
        _, salt, h = stored.split('$')
        return hmac.compare_digest(hash_pw(password, base64.b64decode(salt)).split('$')[2], h)
    except ValueError:
        return False


def weak(password):
    p = password if isinstance(password, str) else ''
    if not 8 <= len(p) <= 128:
        return 'Пароль от 8 до 128 символов'
    if not (re.search(r'[a-zа-яё]', p) and re.search(r'[A-ZА-ЯЁ]', p) and re.search(r'\d', p)):
        return 'В пароле нужны большая и маленькая буквы и цифра'
    return ''


def bad_name(name, required=False):
    if not name:
        return 'Укажи имя и фамилию' if required else ''
    return '' if len(name) <= 40 and NAME.match(name) else 'Имя и фамилия: только русские или английские буквы'


def gibberish(name):
    """Боты подставляют случайные буквы: «KrOkVaXsEbMCfufEVj». У имён заглавная только первая (и после дефиса)."""
    inner = sum(1 for w in re.split(r'[\s\-]+', name) for ch in w[1:] if ch.isupper())
    return inner >= 3 or bool(re.search(r'[бвгджзклмнпрстфхцчшщbcdfghjklmnpqrstvwxz]{7,}', name, re.I))


def clean_email(value):
    email = value.strip().lower() if isinstance(value, str) else ''
    return email if EMAIL.match(email) and '..' not in email else ''




# --- двухфакторный вход: TOTP (RFC 6238), как в Яндекс Ключе и Google Authenticator ---
def totp_at(secret, step):
    key = base64.b32decode(secret + '=' * (-len(secret) % 8))
    h = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    o = h[-1] & 15
    return '%06d' % ((struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 1000000)


def totp_check(secret, code, last_step=0):
    """Код совпал: шаг, на котором совпал (±30 секунд на расхождение часов). Повтор того же кода не принимается."""
    code = re.sub(r'\s', '', str(code or ''))
    if not secret or not re.fullmatch(r'\d{6}', code):
        return 0
    now = int(time.time()) // 30
    for step in (now - 1, now, now + 1):
        if step > last_step and hmac.compare_digest(totp_at(secret, step), code):
            return step
    return 0


def use_recovery(con, u, code):
    """Запасной код: одноразовый, на случай потерянного телефона."""
    code = re.sub(r'[\s-]', '', str(code or '')).lower()
    if not re.fullmatch(r'[a-f0-9]{10}', code):
        return False
    hashes = [h for h in (u['recovery'] or '').split(',') if h]
    h = hashlib.sha256(code.encode()).hexdigest()
    if h not in hashes:
        return False
    hashes.remove(h)
    con.execute('update users set recovery=? where id=?', (','.join(hashes), u['id']))
    return True


# --- журнал: кто что делал и где ловил ошибки. Хранится 90 дней ---
EVENT_DAYS = 90
# адреса инструментов -> понятное действие
ACTIONS = [
    (re.compile(r'^/feedgen/api/analyze'), 'Генератор: поиск квартир по ссылке'),
    (re.compile(r'^/feedgen/api/match'), 'Генератор: подбор ЖК в справочниках'),
    (re.compile(r'^/feedgen/api/create'), 'Генератор: сборка нового фида'),
    (re.compile(r'^/feedgen/api/feeds/([\w-]+)/refresh'), 'Генератор: обновление фида {0}'),
    (re.compile(r'^/feedgen/api/feeds/([\w-]+)/delete'), 'Генератор: удаление фида {0}'),
    (re.compile(r'^/feedgen/api/feeds/([\w-]+)/move'), 'Генератор: перенос фида {0} в другой проект'),
    (re.compile(r'^/feedgen/api/projects/create'), 'Генератор: новый проект'),
    (re.compile(r'^/feedgen/api/projects/([\w-]+)/delete'), 'Генератор: удаление проекта {0}'),
    (re.compile(r'^/feedgen/api/projects/([\w-]+)/rename'), 'Генератор: переименование проекта {0}'),
    (re.compile(r'^/map/api/plots/(\d+)'), 'Карта: правка объекта {0}'),
]
OPENS = [(re.compile(r'^/feedgen/(\?view=create)'), 'Открыл «Создать фид»'), (re.compile(r'^/feedgen/(\?view=feeds)?$'), 'Открыл «Мои фиды»'),
         (re.compile(r'^/map/$'), 'Открыл карту проектов')]


def log_event(con, kind, what, user=None, email='', detail='', page='', ip='', ua=''):
    con.execute('insert into events(at, user_id, email, kind, what, detail, page, ip, ua) values(?,?,?,?,?,?,?,?,?)',
                (int(time.time()), user['id'] if user else None, (user['email'] if user else email)[:200], kind,
                 what[:200], str(detail)[:2000], page[:300], ip[:45], ua[:300]))
    if secrets.randbelow(100) == 0:
        con.execute('delete from events where at<?', (int(time.time()) - EVENT_DAYS * 86400,))
    con.commit()


def public(u):
    return {'twofa': bool(u['totp']), 'id': u['id'], 'email': u['email'], 'name': u['name'], 'surname': u['surname'],
            'role': u['role'], 'avatar': f'/api/avatar/{u["id"]}?v={u["avatar"]}' if u['avatar'] else ''}


def setting(con, key, default=''):
    row = con.execute('select value from settings where key=?', (key,)).fetchone()
    return row['value'] if row else default


def too_many(con, key, limit=8, window=900):
    """Перебор паролей: не больше limit попыток за 15 минут с одного адреса и на одну почту."""
    now = int(time.time())
    con.execute('delete from attempts where at<?', (now - window,))
    n = con.execute('select count(*) from attempts where key=?', (key,)).fetchone()[0]
    con.execute('insert into attempts values(?,?)', (key, now))
    con.commit()
    return n >= limit


def attempt_limited(con, key, limit=8, window=900):
    """Check failed-login history without counting a successful login as an attempt."""
    now = int(time.time())
    con.execute('delete from attempts where at<?', (now - window,))
    return con.execute('select count(*) from attempts where key=?', (key,)).fetchone()[0] >= limit


def record_attempt(con, *keys):
    now = int(time.time())
    con.executemany('insert into attempts values(?,?)', [(key, now) for key in keys])
    con.commit()


# --- письма: одна вёрстка на все. Таблицы и стили в атрибутах: так письмо одинаково выглядит
# в Яндексе, Gmail, Mail.ru и Outlook. Светлый фон: тёмную тему почтовики включают сами.
def letter(heading, paragraphs, button=None, note=None):
    """Возвращает (текст, html). paragraphs — строки, button — (подпись, ссылка)."""
    from html import escape
    text = '\n\n'.join([heading, *paragraphs] + ([f'{button[0]}: {button[1]}'] if button else []) + ([note] if note else []))
    text += '\n\n—\nFeed Platform · example.invalid\nПисьмо отправлено автоматически, отвечать на него не нужно.'
    paras = ''.join(f'<p style="margin:0 0 14px;font-size:15px;line-height:1.55;color:#3a4152">{escape(x)}</p>' for x in paragraphs)
    btn = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:22px 0 6px"><tr><td style="border-radius:8px;background:#e2451b">'
           f'<a href="{escape(button[1])}" style="display:inline-block;padding:13px 26px;font-size:15px;font-weight:bold;color:#ffffff;text-decoration:none;border-radius:8px">{escape(button[0])}</a>'
           f'</td></tr></table><p style="margin:10px 0 0;font-size:12px;line-height:1.5;color:#8a91a1">Если кнопка не нажимается, скопируй ссылку в браузер:<br>'
           f'<a href="{escape(button[1])}" style="color:#8a91a1;word-break:break-all">{escape(button[1])}</a></p>') if button else ''
    tail = f'<p style="margin:22px 0 0;padding:12px 14px;background:#f4f5f8;border-radius:8px;font-size:13px;line-height:1.5;color:#5d6578">{escape(note)}</p>' if note else ''
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>{escape(heading)}</title></head>
<body style="margin:0;padding:0;background:#f4f5f8;font-family:Arial,Helvetica,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f8"><tr><td align="center" style="padding:32px 16px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">
<tr><td style="padding:0 4px 18px;font-size:15px;font-weight:bold;color:#10131b;letter-spacing:.2px"><span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:#e2451b;margin-right:8px;vertical-align:middle"></span>Feed Platform</td></tr>
<tr><td style="background:#ffffff;border-radius:12px;padding:32px 32px 28px;border:1px solid #e6e8ee">
<h1 style="margin:0 0 16px;font-size:22px;line-height:1.3;color:#10131b">{escape(heading)}</h1>{paras}{btn}{tail}
</td></tr>
<tr><td style="padding:18px 4px 0;font-size:12px;line-height:1.5;color:#8a91a1">Письмо отправлено автоматически, отвечать на него не нужно.<br><a href="{SITE}" style="color:#8a91a1">example.invalid</a></td></tr>
</table></td></tr></table></body></html>"""
    return text, html


def mail_ready():
    return bool(os.environ.get('POSTBOX_KEY_ID') or os.environ.get('SMTP_HOST'))


def postbox_send(to, subject, text, html=None):
    """Yandex Cloud Postbox: API как у Amazon SES v2, запрос подписан AWS SigV4. Идёт по https,
    поэтому работает и там, где хостинг закрыл почтовые порты."""
    import datetime
    key, secret = os.environ['POSTBOX_KEY_ID'], os.environ['POSTBOX_SECRET']
    host, region, service = 'postbox.cloud.yandex.net', 'ru-central1', 'ses'
    path = '/v2/email/outbound-emails'
    body = json.dumps({
        'FromEmailAddress': os.environ.get('MAIL_FROM', 'Feed Platform <noreply@example.invalid>'),
        'Destination': {'ToAddresses': [to]},
        'Content': {'Simple': {'Subject': {'Data': subject, 'Charset': 'UTF-8'},
                               'Body': {'Text': {'Data': text, 'Charset': 'UTF-8'},
                                        **({'Html': {'Data': html, 'Charset': 'UTF-8'}} if html else {})}}},
    }, ensure_ascii=False).encode()
    now = datetime.datetime.now(datetime.timezone.utc)
    amz, day = now.strftime('%Y%m%dT%H%M%SZ'), now.strftime('%Y%m%d')
    payload = hashlib.sha256(body).hexdigest()
    headers = {'content-type': 'application/json', 'host': host, 'x-amz-content-sha256': payload, 'x-amz-date': amz}
    signed = ';'.join(sorted(headers))
    canonical = '\n'.join(['POST', path, '', ''.join(f'{k}:{headers[k]}\n' for k in sorted(headers)), signed, payload])
    scope = f'{day}/{region}/{service}/aws4_request'
    to_sign = '\n'.join(['AWS4-HMAC-SHA256', amz, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = ('AWS4' + secret).encode()
    for part in (day, region, service, 'aws4_request'):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    req = urllib.request.Request(f'https://{host}{path}', data=body, method='POST', headers={
        **{k_: v for k_, v in headers.items() if k_ != 'host'},
        'Authorization': f'AWS4-HMAC-SHA256 Credential={key}/{scope}, SignedHeaders={signed}, Signature={signature}'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return 200 <= r.status < 300


def send_mail(to, subject, text, html=None):
    if isinstance(text, tuple):              # пришёл готовый letter(): (текст, html)
        text, html = text
    if os.environ.get('POSTBOX_KEY_ID'):
        return postbox_send(to, subject, text, html)
    host = os.environ.get('SMTP_HOST')
    if not host:
        return False
    msg = EmailMessage()
    msg['From'] = os.environ.get('SMTP_FROM') or os.environ.get('SMTP_USER')
    msg['To'], msg['Subject'] = to, subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype='html')
    port = int(os.environ.get('SMTP_PORT', '465'))
    cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with cls(host, port, timeout=20) as s:
        if port != 465:
            s.starttls()
        if os.environ.get('SMTP_USER'):
            s.login(os.environ['SMTP_USER'], os.environ.get('SMTP_PASS', ''))
        s.send_message(msg)
    return True


def reset_link(con, user_id, hours=24):
    token = secrets.token_urlsafe(32)
    con.execute('insert into resets values(?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), user_id,
                                                     int(time.time()) + hours * 3600))
    con.commit()
    return f'{SITE}/reset?t={token}'


def feedgen(path, body, user):
    req = urllib.request.Request(FEEDGEN + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json', 'X-User-Id': str(user['id']),
                                          'X-User-Role': 'admin', 'X-User-Grants': ''})   # портал спрашивает от имени системы
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


# Что требует какой роли сверх «вошёл». Остальное — любой вошедший.
RULES = [
    (re.compile(r'^/map/'), lambda method: 'owner' if method not in ('GET', 'HEAD') else None),
]


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype='application/json; charset=utf-8', headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def log_message(self, *args):
        pass

    def ip(self):
        return self.headers.get('X-Real-IP') or self.client_address[0]

    def session(self, con):
        c = SimpleCookie(self.headers.get('Cookie') or '')
        token = c[COOKIE].value if COOKIE in c else ''
        if not token:
            return None, ''
        key = hashlib.sha256(token.encode()).hexdigest()
        row = con.execute('select u.* from sessions s join users u on u.id=s.user_id where s.token=? and s.expires>?',
                          (key, int(time.time()))).fetchone()
        if row:      # «последняя активность» для списка устройств, не чаще раза в 5 минут
            now = int(time.time())
            con.execute('update sessions set seen=?, ip=? where token=? and seen<?', (now, self.ip()[:45], key, now - 300))
            con.commit()
        return row, key

    def event(self, con, kind, what, user=None, email='', detail='', page=''):
        log_event(con, kind, what, user, email, detail, page, self.ip(), self.headers.get('User-Agent') or '')

    def new_session(self, con, user_id):
        token, now = secrets.token_urlsafe(32), int(time.time())
        con.execute('insert into sessions(token, user_id, expires, created, seen, ip, ua) values(?,?,?,?,?,?,?)',
                    (hashlib.sha256(token.encode()).hexdigest(), user_id, now + SESSION_DAYS * 86400, now, now,
                     self.ip()[:45], (self.headers.get('User-Agent') or '')[:300]))
        return token

    def cookie(self, token, age):
        return ('Set-Cookie', f'{COOKIE}={token}; Path=/; Max-Age={age}; HttpOnly; Secure; SameSite=Lax')

    def static(self, name):
        path = os.path.join(WEB, name)
        if not os.path.isfile(path):
            return self.send(404, {'error': 'нет такой страницы'})
        ctype = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
                 '.js': 'application/javascript; charset=utf-8', '.svg': 'image/svg+xml',
                 '.png': 'image/png'}.get(os.path.splitext(name)[1], 'application/octet-stream')
        with open(path, 'rb') as fh:
            self.send(200, fh.read(), ctype)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split('?')[0]
        con = db()
        try:
            user, key = self.session(con)
            if path == '/auth/check':
                if not user:
                    return self.send(401, {'error': 'нужен вход'})
                if user['role'] == 'pending':
                    return self.send(403, {'error': 'ждёт подтверждения админа'})
                need = None
                for rx, rule in RULES:
                    if rx.match(self.headers.get('X-Original-URI') or ''):
                        need = rule(self.headers.get('X-Original-Method') or 'GET')
                if need and ROLES.index(user['role']) < ROLES.index(need):
                    return self.send(403, {'error': 'не хватает прав'})
                uri, method = self.headers.get('X-Original-URI') or '', self.headers.get('X-Original-Method') or 'GET'
                if method not in ('GET', 'HEAD'):
                    for rx, text in ACTIONS:
                        m = rx.match(uri)
                        if m:
                            self.event(con, 'action', text.format(*m.groups()), user, page=uri.split('?')[0])
                            break
                else:
                    for rx, text in OPENS:
                        if rx.match(uri):
                            self.event(con, 'open', text, user, page=uri)
                            break
                grants = ','.join(r['slug'] for r in con.execute('select slug from grants where user_id=?', (user['id'],)))
                return self.send(200, b'', 'text/plain', [('X-User-Id', str(user['id'])), ('X-User-Role', tool_role(user['role'])),
                                                           ('X-User-Grants', grants)])
            if path == '/api/me':
                if not user:
                    return self.send(401, {'error': 'нужен вход'})
                return self.send(200, {**public(user), 'analysis_url': setting(con, 'analysis_url'),
                                       'mail': mail_ready()})
            m = re.fullmatch(r'/api/avatar/(\d+)', path)
            if m:
                if not user:
                    return self.send(401, {'error': 'нужен вход'})
                p = os.path.join(DATA, 'avatars', m.group(1) + '.jpg')
                if not os.path.exists(p):
                    return self.send(404, {'error': 'нет фото'})
                with open(p, 'rb') as fh:
                    return self.send(200, fh.read(), 'image/jpeg')
            if path == '/api/sessions':
                if not user:
                    return self.send(401, {'error': 'нужен вход'})
                rows = con.execute('select * from sessions where user_id=? and expires>? order by seen desc',
                                   (user['id'], int(time.time())))
                return self.send(200, [{'id': r['token'][:16], 'current': r['token'] == key, 'created': r['created'],
                                        'seen': r['seen'], 'ip': r['ip'], 'ua': r['ua']} for r in rows])
            if path == '/api/users':
                if not user or user['role'] not in ('admin', 'owner'):
                    return self.send(403, {'error': 'только для админа'})
                users = [public(u) for u in con.execute("select * from users order by role<>'pending', created")]
                grants = {}
                for r in con.execute('select user_id, slug from grants'):
                    grants.setdefault(r['user_id'], []).append(r['slug'])
                last_login = dict(con.execute("select user_id, max(at) from events where kind='login' group by user_id").fetchall())
                last_seen = dict(con.execute('select user_id, max(seen) from sessions group by user_id').fetchall())
                for u in users:
                    u['grants'] = grants.get(u['id'], [])
                    u['last_login'], u['last_seen'] = last_login.get(u['id']), last_seen.get(u['id'])
                    row = con.execute('select failed_logins, lock_until from users where id=?', (u['id'],)).fetchone()
                    u['failed_logins'], u['lock_until'] = row['failed_logins'], row['lock_until']
                return self.send(200, users)
            if path == '/api/admin/events':
                if not user or user['role'] != 'owner':
                    return self.send(403, {'error': 'только для суперадмина'})
                from urllib.parse import parse_qs, urlsplit
                q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
                where, args = ['1=1'], []
                if q.get('scope') == 'bots':
                    where.append("kind = 'bot'")
                else:
                    where.append("kind <> 'bot'")
                if q.get('kind'):
                    where.append('kind = ?'); args.append(q['kind'])
                if q.get('user'):
                    where.append('email = ?'); args.append(q['user'])
                if q.get('q'):
                    where.append('(email like ? or ip like ? or what like ? or detail like ? or page like ?)')
                    args += [f'%{q["q"]}%'] * 5
                rows = con.execute(f'select * from events where {" and ".join(where)} order by at desc limit 300', args)
                return self.send(200, [dict(r) for r in rows])
            if path == '/api/admin/projects':
                if not user or user['role'] != 'owner':
                    return self.send(403, {'error': 'только для суперадмина'})
                return self.send(200, feedgen('/api/projects', None, user))
            if path == '/api/admin/feeds':
                if not user or user['role'] != 'owner':
                    return self.send(403, {'error': 'только для суперадмина'})
                return self.send(200, feedgen('/api/feeds', None, user))
            if path == '/api/admin/feed-incidents':
                if not user or user['role'] != 'owner':
                    return self.send(403, {'error': 'только для суперадмина'})
                items = feedgen('/api/incidents', None, user)
                emails = {str(r['id']): r['email'] for r in con.execute('select id,email from users')}
                for item in items:
                    item['email'] = emails.get(str(item.get('user_id') or ''), '')
                return self.send(200, items)
            # страницы
            pages = {'/': 'index.html', '/login': 'login.html', '/reset': 'reset.html', '/register': 'login.html'}
            if path in pages:
                return self.static(pages[path])
            if path in ('/app', '/app/'):
                if not user:
                    return self.send(302, b'', 'text/plain', [('Location', '/login?next=/app/')])
                return self.static('app.html')
            m = re.fullmatch(r'/static/([\w.\-]+)', path)
            if m:
                return self.static(m.group(1))
            self.send(404, {'error': 'нет такого адреса'})
        finally:
            con.close()

    def do_POST(self):
        if 'application/json' not in self.headers.get('Content-Type', '') and not self.path.startswith('/api/avatar'):
            return self.send(415, {'error': 'нужен JSON'})
        size = int(self.headers.get('Content-Length') or 0)
        if size > 3_000_000:
            return self.send(413, {'error': 'слишком большой запрос'})
        raw = self.rfile.read(size)
        path = self.path.split('?')[0]
        con = db()
        try:
            user, key = self.session(con)
            if path == '/api/avatar':
                if not user:
                    return self.send(401, {'error': 'нужен вход'})
                if not raw.startswith(b'\xff\xd8'):
                    return self.send(400, {'error': 'нужна картинка JPEG'})
                os.makedirs(os.path.join(DATA, 'avatars'), exist_ok=True)
                with open(os.path.join(DATA, 'avatars', f'{user["id"]}.jpg'), 'wb') as fh:
                    fh.write(raw)
                con.execute('update users set avatar=? where id=?', (secrets.token_hex(4), user['id']))
                con.commit()
                return self.send(200, public(con.execute('select * from users where id=?', (user['id'],)).fetchone()))
            try:
                body = json.loads(raw or b'{}')
            except ValueError:
                return self.send(400, {'error': 'плохой JSON'})
            if not isinstance(body, dict):
                return self.send(400, {'error': 'плохой JSON'})
            return self.api(con, path, body, user, key)
        finally:
            con.close()

    def api(self, con, path, body, user, key):
        now = int(time.time())
        if path == '/api/login':
            email = clean_email(body.get('email'))
            if not email:
                return self.send(400, {'error': 'Проверь почту: нужен адрес вида имя@домен.ru'})
            if attempt_limited(con, 'ip:' + self.ip()) or attempt_limited(con, 'mail:' + email):
                return self.send(429, {'error': 'Слишком много попыток. Подожди 15 минут'})
            u = con.execute('select * from users where email=?', (email,)).fetchone()
            password = body.get('password') if isinstance(body.get('password'), str) else ''
            # хэш считаем всегда: по времени ответа нельзя понять, есть ли такая почта
            ok = check_pw(password[:128], u['pass'] if u and u['pass'] else hash_pw('x'))
            if u and (u['lock_until'] or 0) > now:
                left = max(1, ((u['lock_until'] - now) + 59) // 60)
                return self.send(429, {'error': f'Вход временно заблокирован. Попробуй через {left} мин.'})
            if not u or not u['pass'] or not ok:
                record_attempt(con, 'ip:' + self.ip(), 'mail:' + email)
                if u:
                    failed = (u['failed_logins'] or 0) + 1
                    locked = failed >= 3
                    con.execute('update users set failed_logins=?, lock_until=? where id=?',
                                (0 if locked else failed, now + 300 if locked else 0, u['id']))
                    self.event(con, 'security',
                               'Вход заблокирован на 5 минут после трёх неверных паролей' if locked
                               else 'Неудачный вход: неверный пароль', u)
                else:
                    self.event(con, 'bot', 'Неудачный вход: неизвестная почта', email=email)
                return self.send(401, {'error': 'Неверная почта или пароль'})
            con.execute('update users set failed_logins=0, lock_until=0 where id=?', (u['id'],))
            con.execute('delete from attempts where key=?', ('mail:' + email,))
            if u['totp']:
                code = body.get('code')
                if not code:
                    return self.send(200, {'need_code': True})       # пароль верный, нужен код из приложения
                step = totp_check(u['totp'], code, u['totp_step'] or 0)
                if step:
                    con.execute('update users set totp_step=? where id=?', (step, u['id']))
                elif not use_recovery(con, u, code):
                    self.event(con, 'security', 'Неудачный вход: неверный код 2FA', u)
                    return self.send(401, {'error': 'Код не подошёл', 'need_code': True})
            token = self.new_session(con, u['id'])
            con.execute('delete from sessions where expires<?', (now,))
            con.commit()
            self.event(con, 'login', 'Вход' + (' с кодом 2FA' if u['totp'] else ''), u)
            return self.send(200, public(u), headers=[self.cookie(token, SESSION_DAYS * 86400)])
        if path == '/api/register':
            email = clean_email(body.get('email'))
            if too_many(con, 'reg:' + self.ip(), limit=20, window=3600):
                return self.send(429, {'error': 'Слишком много регистраций. Попробуй через час'})
            if not email:
                return self.send(400, {'error': 'Проверь почту: нужен адрес вида имя@домен.ru'})
            name, surname = (str(body.get(k) or '').strip() for k in ('name', 'surname'))
            # ловушки для ботов: скрытое поле, которое человек не видит, и форма, отправленная быстрее 3 секунд
            try:
                fast = float(body.get('t') or 0) < 3000
            except (TypeError, ValueError):
                fast = True
            if body.get('website') or fast:
                self.event(con, 'bot', 'Регистрация бота отклонена', email=email, detail=f'{name} {surname}'[:200])
                return self.send(200, {'ok': True})       # боту незачем знать, что его раскусили
            if gibberish(name) or gibberish(surname):
                self.event(con, 'bot', 'Регистрация отклонена: имя из случайных букв', email=email, detail=f'{name} {surname}'[:200])
                return self.send(400, {'error': 'Напиши настоящие имя и фамилию'})
            err = bad_name(name, True) or bad_name(surname, True) or weak(body.get('password'))
            if err:
                return self.send(400, {'error': err})
            if con.execute('select 1 from users where email=?', (email,)).fetchone():
                return self.send(400, {'error': 'Такая почта уже зарегистрирована. Войди или восстанови пароль'})
            cur = con.execute("insert into users(email, name, surname, role, pass, created) values(?,?,?,'pending',?,?)",
                              (email, name, surname, hash_pw(body['password']), now))
            token = self.new_session(con, cur.lastrowid)
            con.commit()
            self.event(con, 'login', 'Регистрация', email=email, detail=f'{name} {surname}')
            who = f'{name} {surname}'.strip()
            self.later(email, 'Заявка в Feed Platform получена', letter(
                f'{name}, заявка получена',
                ['Ты зарегистрировался в кабинете Feed Platform. Сейчас администратор посмотрит заявку и откроет доступ '
                 'к нужным сервисам: генератору фидов, карте проектов и другим.',
                 'Когда доступ откроется, мы пришлём отдельное письмо. Пока можно зайти в кабинет и заполнить профиль.'],
                ('Открыть кабинет', f'{SITE}/app/'),
                'Если ты не регистрировался, просто проигнорируй письмо: без подтверждения админа доступа не будет.'))
            for a in con.execute("select email from users where role in ('admin', 'owner')"):
                self.later(a['email'], f'Новая регистрация: {who}', letter(
                    'Новая регистрация',
                    [f'{who} ({email}) зарегистрировался и ждёт подтверждения.',
                     'Выбери роль в разделе «Пользователи»: «Просмотр», «Создание и правка» или «Администратор». '
                     'Чужих лучше сразу удалить.'],
                    ('Открыть пользователей', f'{SITE}/app/#admin/users')))
            return self.send(200, {'ok': True}, headers=[self.cookie(token, SESSION_DAYS * 86400)])
        if path == '/api/forgot':
            email = clean_email(body.get('email'))
            if not email:
                return self.send(400, {'error': 'Проверь почту: нужен адрес вида имя@домен.ru'})
            if too_many(con, 'forgot:' + self.ip(), limit=5):
                return self.send(429, {'error': 'Слишком много попыток. Подожди 15 минут'})
            if not mail_ready():
                return self.send(503, {'error': 'Почта пока не подключена. Попроси администратора задать новый пароль'})
            u = con.execute('select * from users where email=?', (email,)).fetchone()
            if u:
                link = reset_link(con, u['id'], hours=2)
                self.later(u['email'], 'Восстановление пароля', letter(
                    'Восстановление пароля',
                    ['Кто-то, надеемся ты, запросил сброс пароля для кабинета Feed Platform.',
                     'Нажми кнопку и задай новый пароль. Ссылка работает 2 часа и только один раз.'],
                    ('Задать новый пароль', link),
                    'Если ты не запрашивал сброс, ничего не делай: старый пароль продолжит работать. '
                    'Если такие письма приходят часто, включи в профиле двухфакторный вход.'))
            return self.send(200, {'ok': True})      # одинаковый ответ: не выдаём, есть ли такая почта
        if path == '/api/reset':
            token = hashlib.sha256(str(body.get('token') or '').encode()).hexdigest()
            row = con.execute('select * from resets where token=? and expires>?', (token, now)).fetchone()
            if not row:
                return self.send(400, {'error': 'Ссылка устарела. Запроси новую'})
            err = weak(body.get('password'))
            if err:
                return self.send(400, {'error': err})
            con.execute('update users set pass=? where id=?', (hash_pw(body['password']), row['user_id']))
            con.execute('delete from resets where user_id=?', (row['user_id'],))
            target = con.execute('select * from users where id=?', (row['user_id'],)).fetchone()
            if target:
                self.event(con, 'security', 'Задал пароль по ссылке', target)
                self.later(target['email'], 'Пароль изменён', self.changed_letter())
            con.execute('delete from sessions where user_id=?', (row['user_id'],))
            con.commit()
            return self.send(200, {'ok': True})

        if not user:
            return self.send(401, {'error': 'нужен вход'})
        if path == '/api/log/client':      # ошибка, которую человек увидел в браузере
            if too_many(con, f'clientlog:{user["id"]}', limit=40, window=600):
                return self.send(200, {'ok': True})
            self.event(con, 'error', str(body.get('message') or 'ошибка')[:200], user,
                       detail=str(body.get('detail') or '')[:2000], page=str(body.get('page') or '')[:300])
            return self.send(200, {'ok': True})
        if path == '/api/logout':
            self.event(con, 'login', 'Выход', user)
            con.execute('delete from sessions where token=?', (key,))
            con.commit()
            return self.send(200, {'ok': True}, headers=[self.cookie('', 0)])
        if path == '/api/profile':
            name, surname = (str(body.get(k) or '').strip() for k in ('name', 'surname'))
            err = bad_name(name) or bad_name(surname)
            if err:
                return self.send(400, {'error': err})
            con.execute('update users set name=?, surname=? where id=?', (name, surname, user['id']))
            con.commit()
            return self.send(200, public(con.execute('select * from users where id=?', (user['id'],)).fetchone()))
        if path == '/api/sessions/revoke':
            sid = str(body.get('id') or '')
            if body.get('all') is True:
                con.execute('delete from sessions where user_id=? and token<>?', (user['id'], key))
            elif re.fullmatch(r'[0-9a-f]{16}', sid):
                con.execute('delete from sessions where user_id=? and substr(token,1,16)=? and token<>?', (user['id'], sid, key))
            con.commit()
            return self.send(200, {'ok': True})
        if path == '/api/2fa/setup':
            if user['totp']:
                return self.send(400, {'error': 'Двухфакторный вход уже включён'})
            secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')
            con.execute('update users set totp_pending=? where id=?', (secret, user['id']))
            con.commit()
            uri = f'otpauth://totp/Search%20Marketing:{urllib.parse.quote(user["email"])}?secret={secret}&issuer=Search%20Marketing'
            return self.send(200, {'secret': secret, 'uri': uri})
        if path == '/api/2fa/enable':
            step = totp_check(user['totp_pending'], body.get('code'))
            if not step:
                return self.send(400, {'error': 'Код не подошёл. Проверь время на телефоне и введи свежий код'})
            codes = [secrets.token_hex(5) for _ in range(8)]
            con.execute("update users set totp=totp_pending, totp_pending='', totp_step=?, recovery=? where id=?",
                        (step, ','.join(hashlib.sha256(c.encode()).hexdigest() for c in codes), user['id']))
            con.execute('delete from sessions where user_id=? and token<>?', (user['id'], key))
            con.commit()
            self.event(con, 'security', 'Включил двухфакторный вход', user)
            return self.send(200, {'recovery': [c[:5] + '-' + c[5:] for c in codes]})
        if path == '/api/2fa/disable':
            if not check_pw(str(body.get('password') or '')[:128], user['pass']):
                return self.send(400, {'error': 'Пароль неверный'})
            if not (totp_check(user['totp'], body.get('code'), user['totp_step'] or 0) or use_recovery(con, user, body.get('code'))):
                return self.send(400, {'error': 'Код не подошёл'})
            con.execute("update users set totp='', totp_pending='', recovery='' where id=?", (user['id'],))
            con.commit()
            self.event(con, 'security', 'Отключил двухфакторный вход', user)
            return self.send(200, {'ok': True})
        if user['role'] == 'pending' and path not in ('/api/profile',):
            return self.send(403, {'error': 'Доступ откроется, когда админ подтвердит регистрацию'})
        if path == '/api/password':
            if not check_pw(str(body.get('old') or '')[:128], user['pass']):
                return self.send(400, {'error': 'Текущий пароль неверный'})
            err = weak(body.get('password'))
            if err:
                return self.send(400, {'error': err})
            con.execute('update users set pass=? where id=?', (hash_pw(body['password']), user['id']))
            con.execute('delete from sessions where user_id=? and token<>?', (user['id'], key))
            con.commit()
            self.later(user['email'], 'Пароль изменён', self.changed_letter())
            self.event(con, 'security', 'Сменил пароль', user)
            return self.send(200, {'ok': True})

        if user['role'] not in ('admin', 'owner'):
            return self.send(403, {'error': 'только для админа'})
        owner = user['role'] == 'owner'
        if path in ('/api/settings', '/api/users/create') and not owner:
            return self.send(403, {'error': 'только для суперадмина'})
        if path == '/api/settings':
            url = str(body.get('analysis_url') or '').strip()
            if url and not url.startswith('https://'):
                return self.send(400, {'error': 'Нужна ссылка https://'})
            con.execute('insert or replace into settings values(?,?)', ('analysis_url', url[:500]))
            self.event(con, 'admin', 'Админ: изменил ссылку на конкурентный анализ', user)
            con.commit()
            return self.send(200, {'ok': True})
        if path == '/api/users/create':
            email = clean_email(body.get('email'))
            role = body.get('role') if body.get('role') in ROLES else 'viewer'
            if not email:
                return self.send(400, {'error': 'Проверь почту: нужен адрес вида имя@домен.ru'})
            err = bad_name(str(body.get('name') or '').strip()) or bad_name(str(body.get('surname') or '').strip())
            if err:
                return self.send(400, {'error': err})
            if con.execute('select 1 from users where email=?', (email,)).fetchone():
                return self.send(400, {'error': 'Такой пользователь уже есть'})
            password = str(body.get('password') or '')
            err = weak(password) if password else ''
            if err:
                return self.send(400, {'error': err})
            cur = con.execute('insert into users(email, name, surname, role, pass, created) values(?,?,?,?,?,?)',
                              (email, str(body.get('name') or '').strip(), str(body.get('surname') or '').strip(), role,
                               hash_pw(password) if password else '', now))
            con.commit()
            out = {'id': cur.lastrowid}
            self.event(con, 'admin', f'Админ: добавил {email} ({role})', user)
            if not password:                       # пароль задаст сам по ссылке
                out['link'] = reset_link(con, cur.lastrowid, hours=72)
                out['sent'] = self.mail_invite(email, out['link'])
            return self.send(200, out)
        m = re.fullmatch(r'/api/users/(\d+)/(role|password|link|delete|grants|reset2fa|lock)', path)
        if not m:
            return self.send(404, {'error': 'нет такого адреса'})
        uid, action = int(m.group(1)), m.group(2)
        target = con.execute('select * from users where id=?', (uid,)).fetchone()
        if not target:
            return self.send(404, {'error': 'нет такого пользователя'})
        owners = con.execute("select count(*) from users where role='owner'").fetchone()[0]
        if not owner and (action not in ('password', 'link', 'reset2fa', 'delete', 'lock') or target['role'] not in STAFF):
            return self.send(403, {'error': 'Это может только суперадмин'})
        names = {'role': f'роль: {body.get("role")}', 'password': 'задал пароль', 'link': 'выдал ссылку сброса',
                 'grants': f'доступ: {", ".join(map(str, body.get("slugs") or [])) or "нет"}', 'delete': 'удалил',
                 'reset2fa': 'сбросил 2FA', 'lock': 'изменил блокировку входа'}
        done = lambda: self.event(con, 'admin', f'Админ: {names.get(action, action)} — {target["email"]}', user)
        if action == 'role':
            role = body.get('role')
            if role not in ROLES:
                return self.send(400, {'error': 'нет такой роли'})
            if target['role'] == 'owner' and role != 'owner' and owners <= 1:
                return self.send(400, {'error': 'Должен остаться хотя бы один суперадмин'})
            con.execute('update users set role=? where id=?', (role, uid))
            if target['role'] == 'pending' and role != 'pending':
                what = {'viewer': 'просмотр фидов, к которым тебе дадут доступ, и карту проектов',
                        'editor': 'создание и правку своих фидов и карту проектов',
                        'admin': 'сервисы и управление сотрудниками', 'owner': 'все сервисы и управление'}[role]
                self.later(target['email'], 'Доступ в Feed Platform открыт', letter(
                    'Доступ открыт',
                    [f'{target["name"] or "Привет"}, администратор подтвердил регистрацию.', f'Тебе доступны {what}.'],
                    ('Войти в кабинет', f'{SITE}/app/')))
        elif action == 'password':
            err = weak(body.get('password'))
            if err:
                return self.send(400, {'error': err})
            con.execute('update users set pass=? where id=?', (hash_pw(body['password']), uid))
            con.execute('delete from sessions where user_id=?', (uid,))
        elif action == 'reset2fa':        # потерял телефон и запасные коды: админ снимает 2FA, дальше вход по паролю
            con.execute("update users set totp='', totp_pending='', recovery='' where id=?", (uid,))
            con.execute('delete from sessions where user_id=?', (uid,))
        elif action == 'lock':
            seconds = body.get('seconds')
            if type(seconds) is not int or seconds not in (0, 300, 600, 3600, 7200):
                return self.send(400, {'error': 'Выбери срок блокировки из списка'})
            if uid == user['id'] and seconds:
                return self.send(400, {'error': 'Себя заблокировать нельзя'})
            con.execute('update users set failed_logins=0, lock_until=? where id=?',
                        (now + seconds if seconds else 0, uid))
            if not seconds:
                con.execute('delete from attempts where key=?', ('mail:' + target['email'],))
        elif action == 'link':
            link = reset_link(con, uid, hours=72)
            done()
            return self.send(200, {'link': link, 'sent': self.mail_invite(target['email'], link, reset=True)})
        elif action == 'grants':
            # фид (slug) или целый проект (p:<id>)
            slugs = [s for s in body.get('slugs') or [] if re.fullmatch(r'(p:)?[a-z0-9\-]{1,60}', str(s))]
            con.execute('delete from grants where user_id=?', (uid,))
            con.executemany('insert into grants values(?,?)', [(uid, s) for s in slugs])
        elif action == 'delete':
            if uid == user['id']:
                return self.send(400, {'error': 'Себя удалить нельзя'})
            if target['role'] == 'owner' and owners <= 1:
                return self.send(400, {'error': 'Должен остаться хотя бы один суперадмин'})
            # фиды уволенного не ломаются: они переходят удалившему суперадмину или первому суперадмину
            heir = user['id'] if owner else con.execute("select min(id) from users where role='owner'").fetchone()[0]
            try:
                feedgen('/api/admin/reassign', {'old': str(uid), 'new': str(heir)}, user)
            except OSError as exc:
                return self.send(502, {'error': f'Генератор не ответил, фиды не переданы: {exc}'})
            for t in ('sessions', 'resets', 'grants'):
                con.execute(f'delete from {t} where user_id=?', (uid,))
            con.execute('delete from users where id=?', (uid,))
            try:
                os.remove(os.path.join(DATA, 'avatars', f'{uid}.jpg'))
            except OSError:
                pass
        con.commit()
        done()
        return self.send(200, {'ok': True})

    def quiet_mail(self, to, subject, text):
        try:
            send_mail(to, subject, text)
        except (OSError, smtplib.SMTPException) as exc:
            print(f'письмо {to} не ушло: {exc}', file=sys.stderr, flush=True)

    def later(self, to, subject, content):
        """Письмо в фоне: ответ на запрос не ждёт почтовый сервис."""
        threading.Thread(target=self.quiet_mail, args=(to, subject, content), daemon=True).start()

    @staticmethod
    def changed_letter():
        return letter('Пароль изменён',
                      ['Пароль от кабинета Feed Platform только что изменили. На других устройствах нужно войти заново.'],
                      ('Открыть кабинет', f'{SITE}/app/'),
                      'Если это был не ты, сразу восстанови пароль через «Забыли пароль?» на странице входа '
                      'и напиши администратору.')

    def mail_invite(self, email, link, reset=False):
        content = letter('Сброс пароля', ['Администратор запросил для тебя новый пароль в кабинете Feed Platform.',
                                           'Нажми кнопку и задай пароль. Ссылка работает 3 дня.'], ('Задать пароль', link),
                         'Пока ты не задашь новый пароль, старый продолжит работать.') if reset else \
            letter('Приглашение в Feed Platform',
                   ['Тебя пригласили в кабинет Feed Platform: генератор фидов, карта проектов и другие сервисы команды.',
                    'Нажми кнопку, задай пароль, и можно работать. Ссылка работает 3 дня.'], ('Задать пароль и войти', link),
                   'Если ты не ждал приглашения, просто проигнорируй письмо.')
        try:
            return send_mail(email, 'Сброс пароля' if reset else 'Приглашение в Feed Platform', content)
        except (OSError, smtplib.SMTPException) as exc:
            print(f'письмо {email} не ушло: {exc}', file=sys.stderr, flush=True)
            return False


def cli(args):
    if len(args) == 2 and args[0] == 'testmail':
        print('отправлено' if send_mail(args[1], 'Feed Platform: проверка почты', letter(
            'Почта работает', ['Это проверочное письмо портала Feed Platform.'], ('Открыть кабинет', f'{SITE}/app/'))) else 'почта не настроена')
        return True
    if len(args) >= 2 and args[0] == 'adduser':
        email, role = args[1].lower(), (args[2] if len(args) > 2 else 'owner')
        password = secrets.token_urlsafe(12)
        con = db()
        con.execute('insert or replace into users(email, role, pass, created) values(?,?,?,?)',
                    (email, role, hash_pw(password), int(time.time())))
        con.commit()
        print(f'{email} {role} пароль: {password}')
        return True
    return False


if __name__ == '__main__':
    if not cli(sys.argv[1:]):
        port = int(os.environ.get('PORTAL_PORT', '8096'))
        ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
