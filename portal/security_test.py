# -*- coding: utf-8 -*-
"""Проверки безопасности портала. Запуск против локального портала с тестовой базой:

    PORTAL_DATA=<временная папка> py portal/app.py      # в одном окне
    py -I portal/security_test.py http://localhost:8096  # в другом

Внешний блок (флаг --site) бьёт в боевой домен без пароля: только то, что видно снаружи.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://localhost:8096').rstrip('/')
FAILS = []


class CookieJar(dict):
    """Простая банка cookie: urllib не шлёт Secure-cookie на локальный http, а портал ставит Secure всегда."""


def req(path, body=None, ctype='application/json', jar=None, headers=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {'Content-Type': ctype, **(headers or {})}
    if jar:
        h['Cookie'] = '; '.join(f'{k}={v}' for k, v in jar.items())
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    opener = urllib.request.build_opener(NoRedirect)
    try:
        resp = opener.open(r, timeout=20)
        out = resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as e:
        try:
            text = e.read()
        except OSError:
            text = b''
        out = e.code, text, e.headers
    except OSError:                      # сервер оборвал соединение, не дочитав: запрос отклонён
        return 0, b'', {}
    if jar is not None:
        for c in out[2].get_all('Set-Cookie') or []:
            k, v = c.split(';')[0].split('=', 1)
            jar[k] = v
    return out


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def check(name, ok, info=''):
    print(('OK   ' if ok else 'FAIL ') + name + (f'  [{info}]' if info and not ok else ''))
    if not ok:
        FAILS.append(name)


def session(email, password):
    jar = CookieJar()
    code, _, _ = req('/api/login', {'email': email, 'password': password}, jar=jar)
    return jar if code == 200 else None


def local(admin_email, admin_pw):
    tag = uuid.uuid4().hex[:6]
    # 1. SQL-инъекции во всех полях входа и регистрации
    for payload in ["' OR '1'='1", "admin@test.localhost'--", "x@x.ru'; DROP TABLE users;--", '" OR ""="']:
        code, _, _ = req('/api/login', {'email': payload, 'password': payload})
        check(f'вход с инъекцией {payload[:20]!r} не пускает', code in (400, 401, 429), code)
        code, _, _ = req('/api/register', {'t': 5000, 'email': payload, 'password': 'Aa123456', 'name': payload, 'surname': 'X'})
        check(f'регистрация с инъекцией {payload[:20]!r} отклонена', code in (400, 429), code)
    admin = session(admin_email, admin_pw)
    check('админ входит', admin is not None)
    code, body, _ = req('/api/users', jar=admin)
    check('таблица пользователей цела после инъекций', code == 200 and json.loads(body), code)

    # 2. регистрация: нельзя назначить себе роль, ждёт подтверждения
    jar = CookieJar()
    email = f'self{tag}@test.localhost'
    code, _, hdr = req('/api/register', {'t': 5000, 'email': email, 'password': 'Aa123456', 'name': 'Иван', 'surname': 'Тест',
                                         'role': 'admin'}, jar=jar)
    check('регистрация проходит', code == 200, code)
    cookie = hdr.get('Set-Cookie') or ''
    check('cookie сессии HttpOnly, Secure, SameSite', all(x in cookie for x in ('HttpOnly', 'Secure', 'SameSite=Lax')), cookie)
    code, body, _ = req('/api/me', jar=jar)
    check('роль из запроса игнорируется: pending', json.loads(body).get('role') == 'pending', body[:80])
    code, _, _ = req('/auth/check', jar=jar)
    check('pending не пускается к сервисам', code == 403, code)
    for path, body in (('/api/users/create', {'email': f'x{tag}@t.ru'}), ('/api/settings', {'analysis_url': 'https://x.ru'}),
                       ('/api/users/1/role', {'role': 'viewer'}), ('/api/users/1/delete', {}), ('/api/password', {'old': 'x', 'password': 'Aa123456'})):
        code, _, _ = req(path, body, jar=jar)
        check(f'pending не может {path}', code == 403, code)

    # 3. viewer не может админские действия, даже подставив заголовки
    code, body, _ = req('/api/users', jar=admin)
    uid = next(u['id'] for u in json.loads(body) if u['email'] == email)
    req(f'/api/users/{uid}/role', {'role': 'viewer'}, jar=admin)
    for path, body in (('/api/users/create', {'email': f'y{tag}@t.ru'}), (f'/api/users/{uid}/role', {'role': 'admin'}),
                       ('/api/users/1/password', {'password': 'Aa123456'}), ('/api/settings', {'analysis_url': 'https://x.ru'})):
        code, _, _ = req(path, body, jar=jar, headers={'X-User-Role': 'admin', 'X-User-Id': '1'})
        check(f'viewer с поддельными заголовками не может {path}', code == 403, code)
    code, _, _ = req('/api/users', jar=jar)
    check('viewer не видит список пользователей', code == 403, code)
    code, body, _ = req('/api/profile', {'name': 'Иван', 'surname': 'Тест', 'role': 'admin', 'email': 'admin@x.ru'}, jar=jar)
    check('профиль не меняет роль и почту', json.loads(body).get('role') == 'viewer' and json.loads(body).get('email') == email, body[:100])

    # 4. XSS и мусор в именах
    for name in ('<script>alert(1)</script>', '<img src=x onerror=alert(1)>', 'Иван1', "O'Neil"):
        code, _, _ = req('/api/profile', {'name': name, 'surname': 'Тест'}, jar=jar)
        check(f'имя {name[:18]!r} отклонено', code == 400, code)

    # 5. пароли
    for pw in ('short1A', 'alllower1', 'ALLUPPER1', 'NoDigitsHere'):
        code, _, _ = req('/api/register', {'t': 5000, 'email': f'p{tag}{pw}@t.ru', 'password': pw, 'name': 'Иван', 'surname': 'Тест'})
        check(f'слабый пароль {pw!r} отклонён', code in (400, 429), code)

    # 6. обход путей, формат запроса
    for path in ('/static/../app.py', '/static/..%2fapp.py', '/static/%2e%2e/app.py', '/static/....//app.py', '/api/avatar/../../app.py'):
        code, body, _ = req(path)
        check(f'путь {path} не отдаёт код', code in (400, 401, 404) and b'import' not in body, code)
    code, _, _ = req('/api/login', raw=b'email=a&password=b', ctype='application/x-www-form-urlencoded')
    check('форма не-JSON отклонена (защита от CSRF)', code == 415, code)
    code, _, _ = req('/api/login', raw=b'[1,2]')
    check('JSON-массив вместо объекта: 400, не падение', code == 400, code)
    code, _, _ = req('/api/login', raw=b'{bad')
    check('битый JSON: 400', code == 400, code)
    code, _, _ = req('/api/login', raw=b'{"email":"' + b'a' * 3_100_000 + b'"}')
    check('огромный запрос отклонён', code in (0, 413), code)
    code, _, _ = req('/api/avatar', raw=b'<svg onload=alert(1)>', ctype='image/jpeg', jar=jar)
    check('аватар не-JPEG отклонён', code == 400, code)
    code, _, _ = req('/api/avatar/1')
    check('чужой аватар без входа не отдаётся', code == 401, code)

    # 7. сессия: выход убивает cookie, подделанная cookie не работает
    code, _, _ = req('/auth/check', headers={'Cookie': 'sm_session=' + 'A' * 43})
    check('поддельная сессия не пускает', code == 401, code)
    req('/api/logout', {}, jar=jar)
    code, _, _ = req('/api/me', jar=jar)
    check('после выхода сессия недействительна', code == 401, code)
    # уборка
    req(f'/api/users/{uid}/delete', {}, jar=admin)

    # 8. двухфакторный вход и устройства (на отдельном пользователе)
    import base64, hashlib as hl, hmac as hm, struct, time
    def code_for(secret, shift=0):
        key = base64.b32decode(secret + '=' * (-len(secret) % 8))
        h = hm.new(key, struct.pack('>Q', int(time.time()) // 30 + shift), hl.sha1).digest()
        o = h[-1] & 15
        return '%06d' % ((struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 1000000)
    email2, pw2 = f'tfa{tag}@test.localhost', 'Aa123456'
    code, body, _ = req('/api/users/create', {'email': email2, 'password': pw2, 'role': 'viewer'}, jar=admin)
    uid2 = json.loads(body).get('id')
    u = CookieJar()
    req('/api/login', {'email': email2, 'password': pw2}, jar=u)
    other = CookieJar()
    req('/api/login', {'email': email2, 'password': pw2}, jar=other)
    code, body, _ = req('/api/sessions', jar=u)
    lst = json.loads(body)
    check('список устройств: 2 сессии, текущая отмечена', len(lst) == 2 and sum(x['current'] for x in lst) == 1, body[:120])
    code, body, _ = req('/api/2fa/setup', {}, jar=u)
    secret = json.loads(body)['secret']
    code, _, _ = req('/api/2fa/enable', {'code': '000000'}, jar=u)
    check('2FA: неверный код не включает', code == 400, code)
    code, body, _ = req('/api/2fa/enable', {'code': code_for(secret)}, jar=u)
    recovery = json.loads(body).get('recovery') or []
    check('2FA включается, выдано 8 запасных кодов', code == 200 and len(recovery) == 8, code)
    code, _, _ = req('/api/me', jar=other)
    check('включение 2FA выкидывает другие устройства', code == 401, code)
    code, body, _ = req('/api/login', {'email': email2, 'password': pw2}, jar=CookieJar())
    check('вход без кода не даёт сессию', code == 200 and json.loads(body).get('need_code') and 'id' not in json.loads(body), body[:80])
    code, _, _ = req('/api/login', {'email': email2, 'password': pw2, 'code': '123456'})
    check('вход с неверным кодом не пускает', code == 401, code)
    code, _, _ = req('/api/login', {'email': email2, 'password': 'Wrong1aa', 'code': code_for(secret)})
    check('верный код без верного пароля не пускает', code == 401, code)
    j3 = CookieJar()
    code, _, _ = req('/api/login', {'email': email2, 'password': pw2, 'code': recovery[0]}, jar=j3)
    check('запасной код пускает', code == 200 and j3, code)
    code, _, _ = req('/api/login', {'email': email2, 'password': pw2, 'code': recovery[0]})
    check('запасной код второй раз не срабатывает', code == 401, code)
    code, body, _ = req('/api/sessions', jar=u)
    sid = next(x['id'] for x in json.loads(body) if not x['current'])
    code, _, _ = req('/api/sessions/revoke', {'id': sid}, jar=CookieJar())
    check('чужую сессию без входа не завершить', code == 401, code)
    req('/api/sessions/revoke', {'id': sid}, jar=u)
    code, _, _ = req('/api/me', jar=j3)
    check('завершённая сессия больше не работает', code == 401, code)
    code, _, _ = req(f'/api/users/{uid2}/reset2fa', {}, jar=u)
    check('не-админ не может сбросить 2FA', code == 403, code)
    code, _, _ = req(f'/api/users/{uid2}/reset2fa', {}, jar=admin)
    code2, body, _ = req('/api/login', {'email': email2, 'password': pw2}, jar=CookieJar())
    check('админ сбросил 2FA: вход снова по паролю', code == 200 and 'need_code' not in json.loads(body), body[:80])
    req(f'/api/users/{uid2}/delete', {}, jar=admin)

    # 9. три неверных пароля блокируют существующий аккаунт на 5 минут; админ снимает блокировку
    lock_email, lock_pw = f'lock{tag}@test.localhost', 'Aa123456'
    code, body, _ = req('/api/users/create', {'email': lock_email, 'password': lock_pw, 'role': 'viewer'}, jar=admin)
    lock_uid = json.loads(body).get('id')
    lock_ip = {'X-Real-IP': '203.0.113.77'}
    wrong = [req('/api/login', {'email': lock_email, 'password': 'Wrong1aa'}, headers=lock_ip)[0] for _ in range(3)]
    code, body, _ = req('/api/login', {'email': lock_email, 'password': lock_pw}, headers=lock_ip)
    check('три неверных пароля блокируют существующего пользователя', wrong == [401, 401, 401] and code == 429, (wrong, code))
    code, body, _ = req('/api/users', jar=admin)
    locked = next(x for x in json.loads(body) if x['id'] == lock_uid)
    check('блокировка и счётчик видны администратору', locked['lock_until'] > 0 and locked['failed_logins'] == 0, locked)
    code, _, _ = req(f'/api/users/{lock_uid}/lock', {'seconds': 0}, jar=admin)
    code2, _, _ = req('/api/login', {'email': lock_email, 'password': lock_pw}, headers=lock_ip)
    check('администратор снимает блокировку входа', code == 200 and code2 == 200, (code, code2))
    req(f'/api/users/{lock_uid}/delete', {}, jar=admin)

    # 10. неизвестные почты попадают в отдельный ботский журнал
    bot_email = f'robot{tag}@example.net'
    req('/api/login', {'email': bot_email, 'password': 'Wrong1aa'}, headers={'X-Real-IP': '203.0.113.88'})
    code, body, _ = req('/api/admin/events?scope=bots&q=' + bot_email, jar=admin)
    bots = json.loads(body)
    code2, body2, _ = req('/api/admin/events?scope=main&q=' + bot_email, jar=admin)
    check('неизвестная почта видна только в ботском журнале', code == 200 and bots and json.loads(body2) == [], (code, len(bots)))

    # 11. общий перебор по IP всё ещё упирается в 429
    codes = [req('/api/login', {'email': f'brute{tag}@test.localhost', 'password': f'Wrong{i}aa'})[0] for i in range(10)]
    check('перебор пароля упирается в 429', 429 in codes, codes)


def site():
    """Снаружи, без пароля: закрыто ли то, что должно быть закрыто."""
    for path in ('/app/', '/feedgen/', '/feedgen/api/feeds', '/map/', '/map/api/plots'):
        code, _, hdr = req(path, headers={'X-User-Role': 'admin', 'X-User-Id': '1', 'X-User-Grants': 'afi-sp'})
        check(f'{path} без входа с поддельными заголовками закрыт', code in (302, 401, 403) and 'login' in (hdr.get('Location') or 'login'), code)
    code, _, _ = req('/auth/check')
    check('/auth/check снаружи недоступен', code == 404, code)
    for path in ('/static/../app.py', '/static/..%2fapp.py', '/.git/config', '/portal.db', '/data/portal.db'):
        code, body, _ = req(path)
        check(f'{path} не отдаёт файлы', code in (400, 404) and b'import' not in body and b'SQLite' not in body, code)
    code, _, hdr = req('/')
    for h in ('X-Frame-Options', 'X-Content-Type-Options', 'Referrer-Policy', 'Strict-Transport-Security'):
        check(f'заголовок {h}', h in hdr, '')
    code, _, _ = req('/api/login', {'email': "' OR 1=1--", 'password': 'x'})
    check('инъекция во вход на боевом: 400', code == 400, code)


if __name__ == '__main__':
    if '--site' in sys.argv:
        site()
    else:
        local(sys.argv[2], sys.argv[3])
    print(f'\nПровалено: {len(FAILS)}' if FAILS else '\nВсё прошло')
    sys.exit(1 if FAILS else 0)
