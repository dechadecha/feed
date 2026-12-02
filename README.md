# Feed Platform: фиды и инструменты

Единая платформа инструментов недвижимости: генератор рекламных фидов, портал с авторизацией и карта проектов. В примерах развёртывания используется условный домен https://example.ru.

## Развёртывание с нуля на Ubuntu/Debian

Ниже — самостоятельная установка всей платформы из одного репозитория: портала, генератора фидов и карты проектов. Репозиторий `competitor-map` остаётся зеркалом карты и отдельной точкой её разработки, но для обычного развёртывания не нужен. Нужны домен с A/AAAA-записью на сервер, Ubuntu 22.04+/Debian 12+, минимум 1 ГБ RAM (лучше 2 ГБ на время Chromium), root/sudo и открытые 80/443.

### 1. Пакеты, пользователи и код

```bash
sudo apt update
sudo apt install -y git nginx certbot python3-certbot-nginx python3 python3-venv python3-pip sqlite3 rsync ca-certificates
sudo useradd --system --home /opt/feed-platform/feedgen --shell /usr/sbin/nologin feedgen
sudo useradd --system --home /opt/feed-platform/portal --shell /usr/sbin/nologin portal
sudo useradd --system --home /opt/feed-platform/map --shell /usr/sbin/nologin competitor-map
sudo mkdir -p /opt/feed-platform /etc/feed-platform
sudo git clone https://github.com/OWNER/REPOSITORY.git /opt/feed-platform/source
sudo mkdir -p /opt/feed-platform/feedgen /opt/feed-platform/portal /opt/feed-platform/map
sudo cp -a /opt/feed-platform/source/feedgen/. /opt/feed-platform/feedgen/
sudo cp -a /opt/feed-platform/source/portal/. /opt/feed-platform/portal/
sudo cp -a /opt/feed-platform/source/map/. /opt/feed-platform/map/
sudo python3 -m venv /opt/feed-platform/feedgen/venv
sudo /opt/feed-platform/feedgen/venv/bin/pip install -r /opt/feed-platform/source/deploy/requirements.txt
sudo python3 -m venv /opt/feed-platform/map/venv
sudo /opt/feed-platform/map/venv/bin/pip install -r /opt/feed-platform/map/requirements.txt
sudo PLAYWRIGHT_BROWSERS_PATH=/opt/feed-platform/feedgen/browsers \
  /opt/feed-platform/feedgen/venv/bin/playwright install --with-deps chromium
sudo mkdir -p /opt/feed-platform/feedgen/data/{drafts,feeds,jobs,pending} \
  /opt/feed-platform/feedgen/public/g /opt/feed-platform/portal/data /opt/feed-platform/map/data
sudo chown -R feedgen:feedgen /opt/feed-platform/feedgen
sudo chown -R portal:portal /opt/feed-platform/portal
sudo chown -R competitor-map:competitor-map /opt/feed-platform/map
```

Заменить `OWNER/REPOSITORY` на адрес репозитория. Для приватного репозитория использовать deploy key или GitHub token с read-only доступом, не вставлять токен в README или unit-файлы.

### 2. Переменные и секреты

```bash
sudo cp /opt/feed-platform/source/deploy/feedgen.env.example /etc/feed-platform/feedgen.env
sudo cp /opt/feed-platform/source/deploy/portal.env.example /etc/feed-platform/portal.env
sudo cp /opt/feed-platform/source/map/.env.example /etc/feed-platform/map.env
sudo chmod 600 /etc/feed-platform/*.env
sudoedit /etc/feed-platform/feedgen.env
sudoedit /etc/feed-platform/portal.env
sudoedit /etc/feed-platform/map.env
```

В `feedgen.env` обязательны публичный URL фидов и `GROQ_API_KEY` для распознавания нестандартных полей. `FEEDGEN_PROXIES` можно оставить пустым; синтаксис при нескольких прокси описан в `engine.py`. `PLAYWRIGHT_BROWSERS_PATH` должен совпадать с каталогом установки Chromium. В `portal.env` заменить домен и выбрать один почтовый вариант ниже. В `map.env` обязательно задать `APP_PASSWORD`; `LLM_API_KEY` нужен для разбора свободного текста, а `PARSER_*` — только если подключается мастер-таблица. Файлы `.env`, ключ сервисного аккаунта, рабочие базы, браузеры и готовые фиды не коммитятся.

### 3. Почта

Вариант A — Yandex Cloud Postbox, удобен, если провайдер сервера закрыл SMTP-порты:

1. В Yandex Cloud создать сервисный аккаунт с ролью `postbox.sender` и статический ключ.
2. В Postbox подтвердить домен отправителя и добавить выданные DKIM-записи в DNS. Дождаться статуса подтверждения.
3. Заполнить `POSTBOX_KEY_ID`, `POSTBOX_SECRET`, `MAIL_FROM`; SMTP-переменные оставить закомментированными.

Вариант B — обычный SMTP: заполнить `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, а `POSTBOX_*` не задавать. Порт `465` использует SSL сразу; остальные порты — STARTTLS. Дополнительно настроить SPF, DKIM и DMARC у почтового провайдера.

После запуска проверить реальной доставкой:

```bash
sudo bash -c 'set -a; source /etc/feed-platform/portal.env; \
  exec python3 /opt/feed-platform/portal/app.py testmail you@example.ru'
```

Значения со специальными символами в `EnvironmentFile` нужно заключить в двойные кавычки. Команда загружает тот же файл, поэтому не печатает секреты в аргументах процесса.

### 4. systemd, nginx и HTTPS

```bash
sudo cp /opt/feed-platform/source/deploy/*.service /etc/systemd/system/
sudo cp /opt/feed-platform/source/deploy/feedgen-refresh.timer /etc/systemd/system/
sudo cp /opt/feed-platform/map/deploy/*.service /opt/feed-platform/map/deploy/*.timer /etc/systemd/system/
sudo cp /opt/feed-platform/source/deploy/nginx.conf.example /etc/nginx/sites-available/feed-platform
sudo sed -i 's/example\.ru/ВАШ-ДОМЕН/g' /etc/nginx/sites-available/feed-platform
MAP_AUTH=$(printf '%s' 'ЛОГИН_КАРТЫ:ПАРОЛЬ_КАРТЫ' | base64 -w0)
sudo sed -i "s/MAP_BASIC_AUTH_BASE64/$MAP_AUTH/g" /etc/nginx/sites-available/feed-platform
sudo ln -s /etc/nginx/sites-available/feed-platform /etc/nginx/sites-enabled/feed-platform
sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now portal feedgen feedgen-refresh.timer \
  competitor-map-web competitor-map-collector competitor-map-backup.timer \
  competitor-map-market.timer nginx
# Только если в map.env заполнен PARSER_SHEET_ID:
sudo systemctl enable --now competitor-map-parser.timer
sudo certbot --nginx -d ВАШ-ДОМЕН -d www.ВАШ-ДОМЕН
```

`ЛОГИН_КАРТЫ` и `ПАРОЛЬ_КАРТЫ` должны совпадать с `APP_LOGIN` и `APP_PASSWORD` в `map.env`. Если `www` не используется, убрать его из nginx и certbot. После Certbot снова выполнить `sudo nginx -t && sudo systemctl reload nginx`. Публичным остаётся только `/feeds/g/`; `/feedgen/` и `/map/` защищены сессией через `auth_request`. Нельзя проксировать 8090, 8095 и 8096 напрямую наружу: приложения слушают localhost.

### 5. Первый суперадмин и проверка

```bash
sudo -u portal env PORTAL_DATA=/opt/feed-platform/portal/data \
  python3 /opt/feed-platform/portal/app.py adduser admin@example.ru owner
sudo systemctl status portal feedgen feedgen-refresh.timer competitor-map-web \
  competitor-map-collector competitor-map-backup.timer competitor-map-market.timer \
  competitor-map-parser.timer --no-pager
curl -I https://ВАШ-ДОМЕН/
curl -I https://ВАШ-ДОМЕН/feedgen/
curl -I https://ВАШ-ДОМЕН/map/
sudo journalctl -u portal -u feedgen -u competitor-map-web -n 100 --no-pager
cd /opt/feed-platform/source/feedgen && \
  /opt/feed-platform/feedgen/venv/bin/python -m unittest -v test_catalogs test_modern test_profitbase test_macro_catalog
python3 /opt/feed-platform/source/portal/security_test.py https://ВАШ-ДОМЕН --site
sudo /opt/feed-platform/map/venv/bin/pip install pytest
cd /opt/feed-platform/map && /opt/feed-platform/map/venv/bin/python -m pytest -q
```

Ожидается: главная отвечает, `/feedgen/` и `/map/` без сессии отправляют на вход, сервисы active, тесты проходят. Затем войти, открыть карту, создать тестовый проект генератора, собрать один YML и открыть его публичный URL.

### 6. Обновление, резервная копия и перенос

Перед обновлением сохранить данные, затем копировать только код и перезапускать сервисы:

```bash
sudo tar -C /opt/feed-platform -czf /root/feed-platform-backup-$(date +%F).tgz \
  portal/data feedgen/data feedgen/public map/data map/seed
cd /opt/feed-platform/source && sudo git pull --ff-only
sudo rsync -a --delete --exclude data --exclude public --exclude venv --exclude browsers \
  feedgen/ /opt/feed-platform/feedgen/
sudo rsync -a --delete --exclude data portal/ /opt/feed-platform/portal/
sudo rsync -a --delete --exclude data --exclude venv map/ /opt/feed-platform/map/
sudo systemctl restart portal feedgen competitor-map-web competitor-map-collector
sudo systemctl is-active portal feedgen competitor-map-web competitor-map-collector
```

Для полного переноса нужны `portal/data`, `feedgen/data`, `feedgen/public`, `map/data` и `map/seed`. Плюс отдельно перенести `/etc/feed-platform/*.env` и, если используется мастер-таблица, JSON-ключ сервисного аккаунта. TLS-сертификат выпускается заново. Восстанавливать архив следует при остановленных сервисах, затем вернуть владельцев `portal:portal`, `feedgen:feedgen` и `competitor-map:competitor-map`.

## Повторная выкладка на сервер

```bash
scp feedgen/*.py feedgen/index.html YOUR_SERVER:/opt/feed-platform/feedgen/
ssh YOUR_SERVER systemctl restart feedgen
scp portal/app.py YOUR_SERVER:/opt/feed-platform/portal/ && scp portal/web/* YOUR_SERVER:/opt/feed-platform/portal/web/
ssh YOUR_SERVER systemctl restart portal
rsync -a --delete --exclude data --exclude venv map/ YOUR_SERVER:/opt/feed-platform/map/
ssh YOUR_SERVER systemctl restart competitor-map-web competitor-map-collector
```

После выкладки проверять нужно не только статус виртуальной машины у провайдера, но и приложения внутри неё:

```bash
ssh YOUR_SERVER 'systemctl is-active nginx portal feedgen competitor-map-web competitor-map-collector'
ssh YOUR_SERVER 'systemctl is-active feedgen-refresh.timer competitor-map-parser.timer competitor-map-market.timer competitor-map-backup.timer'
ssh YOUR_SERVER 'systemctl --failed --no-legend'
curl -I https://ВАШ-ДОМЕН/
curl -I https://ВАШ-ДОМЕН/feedgen/
curl -I https://ВАШ-ДОМЕН/map/
```

Для `Type=oneshot` состояние `inactive` после успешного завершения нормально. Если такой unit виден в `systemctl --failed`, сначала прочитать `journalctl -u ИМЯ.service`, устранить причину и повторить `sudo systemctl start ИМЯ.service`; успешный повтор снимает ошибку. Таймаут внешнего API сам по себе не означает, что сервер или постоянный сервис остановлен.

## Синхронизация карты с отдельным репозиторием

Основное развёртывание берёт карту из папки `map/` этого репозитория. `competitor-map` остаётся зеркалом и удобным отдельным репозиторием для разработки карты. Чтобы история не расходилась, изменения карты сначала коммитятся и отправляются в `competitor-map`, затем подтягиваются сюда одним squash-коммитом:

```bash
git remote add competitor-map https://github.com/OWNER/competitor-map.git  # один раз
git subtree pull --prefix=map competitor-map main --squash
git push origin main
```

Если изменение было сделано прямо внутри `map/` общего репозитория, сначала перенеси тот же патч в `competitor-map`, а затем выполни `subtree pull`. Не используй две независимые реализации одного исправления: содержимое `map/` в обеих ветках должно совпадать.

## Что где работает

Компоненты можно разместить на одном Linux-сервере. Ниже используются условный домен `example.ru`, каталог `/opt/feed-platform` и имя SSH-хоста `YOUR_SERVER`: замени их своими значениями.

| Что | Адрес | Где на сервере |
|---|---|---|
| Генератор фидов | https://example.ru/feedgen/ | `/opt/feed-platform/feedgen/` |
| Карта проектов | https://example.ru/map/ | `/opt/feed-platform/map/` (копия также поддерживается в `competitor-map`) |
| Главная, вход, кабинет | https://example.ru/ , /login , /app/ | `/opt/feed-platform/portal/` (сервис `portal`, порт 8096) |

Вход по почте и паролю, сессия в cookie на 30 дней. nginx перед `/feedgen/` и `/map/` спрашивает портал (`auth_request /auth/check`) и передаёт инструментам `X-User-Id`, `X-User-Role`, `X-User-Grants`. Карте nginx сам подставляет её старый общий пароль, менять её код не пришлось. Фиды `/feeds/g/` открыты. Секреты лежат в `/etc/feed-platform/`, доступ админа в `ACCESS-feed-platform.txt` (в репозиторий не попадает).

Фиды лежат в проектах (застройщик или клиент), список в `feedgen/data/projects.json`. Фид создаётся только внутри проекта, его можно перенести в другой. Доступ на просмотр даётся на фид или на весь проект (`p:<id>` в списке доступа), во втором случае видны и будущие фиды проекта. Фиды отдельных скриптов описаны в `feedgen/data/external.json` и тоже привязаны к проектам.

В меню кабинета: «Генератор фидов» раскрывается на «Мои фиды» и «Создать фид»; блок «Другие сервисы» — конкурентный анализ (Google-таблица) и внешние Лот-монитор и NeedFeed, они открываются в новой вкладке.

Роли:
- **Ждёт подтверждения**: зарегистрировался сам, сервисов не видит.
- **Просмотр**: видит фиды, к которым дали доступ, копирует ссылки.
- **Создание и правка**: создаёт фиды и проекты, обновляет и удаляет свои.
- **Админ**: в сервисах как «Создание и правка»; в админке только «Пользователи»: пароли, ссылки сброса, сброс 2FA и удаление — только для сотрудников (не для админов).
- **Суперадмин**: всё — роли (в том числе выдача суперадмина), доступы к фидам, настройки, журнал, правка карты. Последнего суперадмина снять нельзя.

Журнал (`events` в базе портала, 90 дней, видит только суперадмин): входы и неудачные попытки, регистрации, смена паролей и 2FA, открытие разделов и действия в генераторе и на карте (их пишет `/auth/check`), действия админов, ошибки, которые человек увидел в браузере (`theme.js` → `/api/log/client`).

Ошибки сборки фидов вынесены из общего журнала во вкладку «Ошибки создания фидов», а резкие изменения каталога — во вкладку «Изменения каталогов». Если при обновлении число лотов резко падает, рабочие файлы не перезаписываются: новая выборка кладётся в `data/pending`, предупреждение показывается внутри проекта, и владелец должен явно подтвердить замену. После анализа рядом с примерами показываются технология, адрес источника, число записей и статус подтверждения полноты; эта же справка сохраняется в проекте.

Неудачные входы с неизвестными почтами и отклонённые бот-регистрации вынесены во вкладку «Ботские попытки»; основной журнал оставляет события реальных пользователей. Для существующего аккаунта три неверных пароля подряд включают блокировку входа на 5 минут. Администратор видит счётчик и срок в списке пользователей, может снять блокировку либо установить её на 5/10 минут или 1/2 часа. На nginx дополнительно ограничена частота запросов к `/api/login` и `/api/register`; свободная регистрация остаётся открытой.

Новые люди регистрируются сами на `/register` и получают роль «Ждёт подтверждения»: кабинет открывается, сервисы нет, пока админ не выберет роль. Удалённый пользователь сразу теряет вход, его фиды переходят удалившему админу. Первый админ: `sudo -u portal PORTAL_DATA=... python3 app.py adduser почта admin`.

Двухфакторный вход (TOTP: Яндекс Ключ, Google Authenticator) включается в профиле; при включении выдаются 8 одноразовых запасных кодов. Потерял телефон и коды: админ жмёт «Сбросить 2FA». В профиле же список устройств с IP и временем, можно завершить любую сессию или все сразу.

Проверки безопасности: `portal/security_test.py` (локально против тестовой базы и `--site` против боевого домена без пароля).

Почта (приглашения, восстановление пароля и уведомления) может уходить через Yandex Cloud Postbox по HTTPS и не зависит от доступности SMTP-портов. Ключ сервисного аккаунта с ролью `postbox.sender` хранится в `/etc/feed-platform/portal.env`. Домен отправителя нужно подтвердить и подписать DKIM-записями из Postbox. Альтернатива — обычный SMTP по переменным из шаблона.

Отдельные клиентские фиды на сервере собираются своими скриптами вне этого репозитория, их ссылки не менять без договорённости.

## Папки

- `feedgen/`: генератор фидов по ссылке.
  - `engine.py`: поиск лотов на сайте, сборка, обновление раз в сутки (`feedgen-refresh.timer`, 03:10 UTC). Если сохранённый источник перестал работать, генератор один раз заново исследует исходную страницу и принимает новый адрес только при совместимости с подтверждёнными полями, фильтром и ссылками; резкое изменение числа лотов всё равно требует ручного подтверждения. Поддержаны составные каталоги: несколько публичных API объединяются по уникальным `id`/`uuid`/`guid`/`*_id`; существующие значения основного источника не перезаписываются. Если ни один API отдельно не содержит все обязательные поля, итог принимается только после безопасного объединения в полноценный каталог.
  - `catalogs.py`: дополнительный поиск JSON-каталогов в конфигурации страницы и подключенных скриптах; умеет соединять отдельно объявленные корень API (`/api/v3`) и маршрут каталога (`/flats`). Поддержаны массивы и словари лотов, пагинация `next`, `links.next`, `pagination`/`meta`, `total` с `page` или `offset`, Laravel-поля `currentPage`/`lastPage`, camelCase `totalPages`, а также серверный курсор внутри JSON-параметра `pagination`. Массив без `total` подтверждается контрольной пустой страницей `limit/offset` либо совпадением с явным живым счётчиком каталога на странице; расхождение блокирует обновление. Для Nuxt публичный API из bundle связывается с фильтрами из hydration: город и остальные ограничения сохраняются, а размер страницы безопасно увеличивается. Перехваченный браузером курсор сначала возвращается на первую страницу, затем каждый следующий запрос использует точный курсор ответа, включая нестандартный `offset`. Старые пути через HTML, стандартные API, готовые фиды и `data/sources.json` сохранены. Профиль Hydra определяется по структуре данных, без списка доменов: отбирает `st=1`, нормализует цены, поля и относительные SVG-планировки, подтверждает маршрут карточки по ссылкам или скрипту. Адрес источника и профиль сохраняются для обновлений. Неполная/зацикленная пагинация дает ошибку; HTML без найденного каталога — предупреждение о неподтвержденной полноте. Поиск скриптов ограничен родственными доменами сайта, 24 файлами, 20 МБ и бюджетом около 40 секунд; чужой JavaScript не исполняется.
  - `modern.py`: статический разбор современных витрин без запуска JavaScript. Поддержаны `__NEXT_DATA__` и `/_next/data/` Next.js, безопасный literal/IIFE `window.__NUXT__` Nuxt 2, flattened payload и `_payload.json` Nuxt 3/4, рекурсивные импорты route/data chunks, а также публичные GraphQL-запросы, явно записанные как литеральный `fetch` с `JSON.stringify`. GraphQL загружается страницами по `offset`/`skip`/`page` или Relay cursor, сверяет `totalCount`, повторы и окончание выдачи. Мутации, вычисляемые запросы и токены не исполняются и не сохраняются. Если hydration содержит только первые карточки и признак следующей страницы, такая выборка не принимается за полный каталог.
  - `browser_catalog.py`: последний fallback для динамических JS-витрин. Headless Chromium запускается при создании фида, если быстрые способы не нашли полный каталог; картинки, видео и шрифты блокируются. Разрешены публичные API самой страницы и доказанных ею внешних iframe-каталогов. GET и POST затем повторяются обычным безопасным клиентом; POST поддерживает JSON, form-urlencoded, multipart без файлов, `application/graphql`, Apollo persisted queries и batch GraphQL. Если прямой повтор требует свежих публичных cookie/CSRF, при обновлении создаётся новый чистый браузерный контекст, а секреты и временные токены не сохраняются. Поддержаны JSON с вложенным HTML, Bitrix AJAX с HTML-ответом, SSE/EventSource, WebSocket/Socket.IO и бинарные JSON/MessagePack-кадры, включая снятие незашифрованной gRPC-web рамки. DOM-only каталоги прокручиваются небольшими шагами: ограниченные снимки объединяются по устойчивому ID/URL, поэтому виртуальный React/Vue-список не теряет карточки вне текущего экрана. Полнота подтверждается только при устойчивом достижении конца. Неизвестный protobuf без схемы не декодируется. GraphQL mutations отклоняются, Cookie, Authorization и заголовки с токенами не сохраняются. Внутренние адреса блокируются и при навигации страницы, и при обработке ответа.
  - `html_catalog.py`: безопасный структурный разбор повторяющихся карточек квартир из HTML-фрагментов и отрисованного DOM без выполнения скриптов и обработчиков страницы.
  - `test_catalogs.py`: регрессия старых и новых способов загрузки, `python -m unittest discover -s feedgen -p test_catalogs.py` из корня репозитория.
  - Каталоги Idalite `/flats`: платформа определяется по CDN, идентификатор проекта — по данным страницы; загружаются свободные квартиры с пагинацией `offset` и `X-Total-Count`, нормализуются название ЖК, цены, параметры и CDN-планировки. Для неоднозначного проекта или URL с фильтрами анализ сообщает об ограничении вместо смешивания лотов.
  - `profitbase.py`: публичный Смарт-каталог Profitbase — обнаружение `ProfitbaseWidget` в странице/скриптах того же сайта, iframe и прямых ссылок `smart-catalog.profitbase.ru/eco`. Доступ с областью `SITE_WIDGET` получается заново при обновлении; ключи CRM и токены в схему не сохраняются. Пагинация по 100 записей сверяется с `filteredCount`, повторы и неполный ответ дают ошибку. В этой версии выгружается доступное жильё, без проданных/забронированных лотов, коммерции и парковок. Название ЖК, основная цена, планировка и параметры берутся из публичных данных; условные акции не заменяют цену. Явные проект/дом ограничивают API, остальные доказуемые фильтры URL применяются локально уже к полному каталогу. Неоднозначные фильтры не применяются молча и дают предупреждение. Используются прямые карточки публичного каталога без `/eco`, с предупреждением о другом домене посадочной страницы: сайты могут переопределять начальный маршрут виджета и игнорировать ссылку на лот. Регрессия: `python -m unittest discover -s feedgen -p 'test_*.py'`.
  - `macro_catalog.py`: публичный каталог MACRO определяется по официальному `estate/embedjs` на поддерживаемых серверах MACRO. На каждое обновление создаётся новая публичная сессия виджета; временный URL не сохраняется. Учитывается особая пагинация MACRO (первая выдача содержит две страницы), сверяются `count` и `isLastPage`, отклоняются дубли и неполные ответы. Выгружаются только доступные квартиры или апартаменты в продаже; проданные и забронированные объекты исключаются. Поддержаны ссылки на весь каталог, отдельный ЖК и дом; остальные доказуемые фильтры URL применяются локально к полному каталогу, неоднозначные сопровождаются предупреждением.
  - `formats.py`: форматы Директ YML и YRL, кампании «Недвижимость» (объекты и ставки), Яндекс Недвижимость, Циан, Авито, CSV для Excel.
  - Типы лотов: квартиры, апартаменты, машиноместа, кладовые, коммерция (тип определяется по полям записи и ссылке, `engine.lot_kind`). При создании фида человек отмечает, какие типы выгружать. Куда что уходит (`formats.SUPPORTS`): YML — всё; Директ YRL — жильё и машиноместа; кампании «Недвижимость» — только квартиры; Яндекс Недвижимость — жильё, машиноместа (категория «гараж»), коммерция; Циан — жильё, машиноместа и коммерция; Авито — квартиры и апартаменты.
  - `directories.py`: справочники ЖК и корпусов Яндекса, Циана и Авито; сами качаются раз в сутки, ЖК и корпуса подбираются автоматически.
  - `schemas/`: XSD Циана (в оригинале ошибка на строке 354, исправлена) для проверки фида при сборке.
  - ИНН застройщика ищется в открытом ЕГРЮЛ по названию из справочника Авито.
- `portal/`: портал. `app.py` (вход, роли, профиль, админка; только стандартная библиотека Python и SQLite), `web/` (главная, вход, сброс пароля, кабинет, общий `theme.css` и `theme.js` со светлой и тёмной темой).
- `map/`: карта проектов, сборщик Telegram-постов, импорт мастер-таблицы, рыночные справочники, база и собственные systemd-таймеры. Та же папка зеркалируется в репозиторий `competitor-map`.
- `design/`: `home-core.html` — исходник выбранной главной, `archive/` — остальные концепции, на сервер не выкладываются.

## Сеть

Генератор обращается к публичным сайтам напрямую. При необходимости можно задать резервные SOCKS-прокси через `FEEDGEN_PROXIES`; адреса, учётные записи и ключи конкретной инфраструктуры хранятся только в `/etc/feed-platform/feedgen.env` и не коммитятся. Сборщик карты также работает напрямую, пока в `map.env` не задан стандартный `HTTPS_PROXY`.

### Исходящий SSH/SOCKS-туннель

Если часть источников доступна только из другой сети, основной сервер может держать один исходящий SSH-туннель к отдельному релею. Конкретные IP, логины и ключи в репозиторий не добавляются. Туннель слушает только localhost и не открывает публичный прокси:

```ini
# /etc/systemd/system/feed-platform-tunnel.service
[Unit]
Description=Feed Platform outbound SOCKS tunnel
After=network-online.target
Wants=network-online.target

[Service]
User=feed-platform-tunnel
ExecStart=/usr/bin/ssh -N -D 127.0.0.1:1081 \
  -i /var/lib/feed-platform-tunnel/.ssh/id_ed25519 \
  -o UserKnownHostsFile=/var/lib/feed-platform-tunnel/.ssh/known_hosts \
  -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 -o ConnectTimeout=20 -o BatchMode=yes \
  RELAY_USER@RELAY_HOST
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
```

Локального пользователя и закрытый каталог для отдельного ключа можно создать так:

```bash
sudo useradd --system --create-home --home-dir /var/lib/feed-platform-tunnel \
  --shell /usr/sbin/nologin feed-platform-tunnel
sudo install -d -m 700 -o feed-platform-tunnel -g feed-platform-tunnel \
  /var/lib/feed-platform-tunnel/.ssh
sudo install -m 600 -o feed-platform-tunnel -g feed-platform-tunnel \
  /ПУТЬ/К/ОТДЕЛЬНОМУ/КЛЮЧУ /var/lib/feed-platform-tunnel/.ssh/id_ed25519
```

Host key релея нужно сверить по независимому каналу и сохранить в `known_hosts`; не отключать `StrictHostKeyChecking`. На релейном сервере отдельной учётной записи разрешается только TCP-forwarding, интерактивный shell и доступ к файлам ей не нужны. После создания unit:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now feed-platform-tunnel
systemctl is-active feed-platform-tunnel
ss -lnt | grep '127.0.0.1:1081'
curl --socks5-hostname 127.0.0.1:1081 https://api.ipify.org
```

Генератор использует туннель как резервный путь после прямого запроса:

```env
FEEDGEN_PROXIES=127.0.0.1:1081
```

Карта может направлять через него серверные запросы к Telegram, LLM, геокодеру и справочникам:

```env
HTTPS_PROXY=socks5://127.0.0.1:1081
```

После смены адреса релея обновить `RELAY_HOST`, проверить host key, выполнить `systemctl daemon-reload`, перезапустить unit и повторить обе проверки порта и внешнего IP. Сам факт `active` недостаточен: локальный порт должен слушать, а запрос через SOCKS — проходить.

## Карта: что автоматизировано и что осталось

Уже работает:

- сбор новых постов канала — постоянно запущенный collector, период задаёт `COLLECT_EVERY_HOURS`;
- ежедневное чтение мастер-таблицы — `competitor-map-parser.timer`, включается только при заполненном `PARSER_SHEET_ID`;
- обновление рыночных справочников — `competitor-map-market.timer` 1-го и 15-го числа;
- недельный согласованный снимок SQLite — `competitor-map-backup.timer` по воскресеньям;
- автоматическое восстановление новой установки из `map/seed/map.db.gz`;
- защита ручных правок, журнал браузерных ошибок, светлая/тёмная тема и ограничение правки через роли портала.

Осталось:

1. Настроить внешний бэкап. Если `map/` развёрнута как обычная копия без `.git`, недельный снимок остаётся на сервере. Общий архив из инструкции сохраняет его при ручном переносе, но для аварии сервера нужен автоматический off-site/S3-бэкап.
2. Разобрать очередь качества данных: неподтверждённые карточки, объекты без точных координат, строки мастер-таблицы без совпадения и пары из `map/data/market_review.txt`. Это редакторская очередь, а не незавершённое автообновление.
3. Принять решение по четырём парам из `map/спорные совпадения.md`, которые намеренно не склеиваются автоматически без ручного подтверждения.
4. При расширении карты на всю Россию добавить иерархический фильтр: федеральный округ → субъект РФ → город/населённый пункт. Районы, деревни и другие уровни ниже населённого пункта отдельными фильтрами не делать. До этого сбор и автоматическая проверка ограничены Москвой и Московской областью.
5. При желании вывести ошибки фоновых задач карты в отдельную вкладку журнала портала. Сейчас они видны в `journalctl`, а в портал отправляются только ошибки страницы.

## Дальше

- Карта проектов включена в общий репозиторий; отдельный `competitor-map` остаётся зеркалом.
- Машиноместа, кладовые и коммерция для Циана и Авито (нужны их шаблоны); загородные дома; фиды Директа для других ниш.
- При необходимости перенести проекты на отдельный сервер в нужной юрисдикции.

## TODO / бэклог

- Закрытые WAF/CAPTCHA/авторизованные каталоги подключать только через официальный API, разрешённый доступ или фид владельца; автоматический обход защиты не делать.
- Машиноместа и коммерция для Авито, кладовые для специализированных площадок, загородные дома/участки/таунхаусы и фиды других ниш — после получения актуальных официальных шаблонов.
- Каталоги больше 10 000 лотов или 100 страниц потребуют потоковой обработки и отдельного нагрузочного теста; до этого защитные лимиты не повышать.
- API мобильных приложений не исследовать без конкретного застройщика, у которого нет публичного веб-каталога. Неизвестный protobuf без опубликованной схемы оставить неподдерживаемым.
- DOM-only остаётся резервом: виртуальные списки и накопление снимков поддержаны, но источник без устойчивого конца прокрутки или внешнего счётчика по-прежнему помечается как неподтверждённый.
- Транскрибация и анализ звонков отложены в отдельный проект и не входят в развёртывание генератора фидов.
- Остальные сервисы с радара (заявки, семантика, скрины выдачи, медиаплан) добавлять на главную и в меню по мере готовности.
