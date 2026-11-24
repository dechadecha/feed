# Feed Platform: фиды и инструменты

Генератор фидов для рекламы недвижимости и портал инструментов https://example.invalid.

## Что где работает

Всё живёт на сервере `YOUR_SERVER` (example.invalid, Serverspace, Нью-Джерси). Из России он доступен, отдельный сервер example.invalid пробовали и удалили: из России до него не было связи.

| Что | Адрес | Где на сервере |
|---|---|---|
| Генератор фидов | https://example.invalid/feedgen/ | `/opt/feed-platform/tools/feedgen/` |
| Карта проектов | https://example.invalid/map/ | `/opt/feed-platform/tools/map/` (код: репозиторий competitor-map) |
| Главная, вход, кабинет | https://example.invalid/ , /login , /app/ | `/opt/feed-platform/portal/` (сервис `portal`, порт 8096) |

Вход по почте и паролю, сессия в cookie на 30 дней. nginx перед `/feedgen/` и `/map/` спрашивает портал (`auth_request /auth/check`) и передаёт инструментам `X-User-Id`, `X-User-Role`, `X-User-Grants`. Карте nginx сам подставляет её старый общий пароль, менять её код не пришлось. Фиды `/feeds/g/` открыты. Секреты лежат в `/etc/feed-platform/`, доступ админа в `ACCESS-feed-platform.txt` (в репозиторий не попадает).

Фиды лежат в проектах (застройщик или клиент: AFI, Capital Group и т. п.), список в `tools/feedgen/data/projects.json`. Фид создаётся только внутри проекта, его можно перенести в другой. Доступ на просмотр даётся на фид или на весь проект (`p:<id>` в списке доступа), во втором случае видны и будущие фиды проекта. Фиды отдельных скриптов описаны в `data/external.json` (только на сервере) и тоже привязаны к проектам.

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

Почта (приглашения, «Забыли пароль?», уведомления о регистрации) уходит через Yandex Cloud Postbox: API как у Amazon SES, по https, потому что хостинг YOUR_SERVER закрыл почтовые порты. Ключ сервисного аккаунта `portal-mail` (роль `postbox.sender`) лежит в `/etc/feed-platform/portal.env` (`POSTBOX_KEY_ID`, `POSTBOX_SECRET`, `MAIL_FROM`). Домен подписан DKIM (две CNAME-записи в Cloud DNS сделал Postbox). Квота Postbox по умолчанию 200 писем в сутки. Проверка: `python3 app.py testmail почта`. Запасной путь — SMTP (`SMTP_HOST` и т. д.), если хостинг откроет порты.

Отдельные клиентские фиды на сервере собираются своими скриптами вне этого репозитория, их ссылки не менять без договорённости.

## Папки

- `feedgen/`: генератор фидов по ссылке.
  - `engine.py`: поиск лотов на сайте, сборка, обновление раз в сутки (`feedgen-refresh.timer`, 03:10 UTC).
  - `catalogs.py`: дополнительный поиск JSON-каталогов в конфигурации страницы и подключенных скриптах; массивы и словари лотов, пагинация `next`, `links.next`, `pagination`/`meta`, `total` с `page` или `offset`. Старые пути через HTML, стандартные API, готовые фиды и `data/sources.json` сохранены. Профиль Hydra определяется по структуре данных, без списка доменов: отбирает `st=1`, нормализует цены и поля, подтверждает маршрут карточки по ссылкам или скрипту. Адрес источника и профиль сохраняются для обновлений. Неполная/зацикленная пагинация дает ошибку; HTML без найденного каталога — предупреждение о неподтвержденной полноте. Поиск скриптов ограничен родственными доменами сайта, 24 файлами, 20 МБ и бюджетом около 40 секунд; чужой JavaScript не исполняется.
  - `modern.py`: статический разбор современных витрин без запуска JavaScript. Поддержаны `__NEXT_DATA__` и `/_next/data/` Next.js, безопасный literal/IIFE `window.__NUXT__` Nuxt 2, flattened payload и `_payload.json` Nuxt 3/4, рекурсивные импорты route/data chunks, а также публичные GraphQL-запросы, явно записанные как литеральный `fetch` с `JSON.stringify`. GraphQL загружается страницами по `offset`/`skip`/`page` или Relay cursor, сверяет `totalCount`, повторы и окончание выдачи. Мутации, вычисляемые запросы и токены не исполняются и не сохраняются. Если hydration содержит только первые карточки и признак следующей страницы, такая выборка не принимается за полный каталог.
  - `browser_catalog.py`: последний fallback для динамических JS-витрин. Headless Chromium запускается при создании фида, если быстрые способы не нашли полный каталог; картинки, видео и шрифты блокируются. Разрешены публичные API самой страницы и доказанных ею внешних iframe-каталогов. GET и POST затем повторяются обычным безопасным клиентом; POST поддерживает JSON, form-urlencoded, multipart без файлов, `application/graphql`, Apollo persisted queries и batch GraphQL. Поддержаны JSON с вложенным HTML, Bitrix AJAX с HTML-ответом, SSE/EventSource, WebSocket/Socket.IO и бинарные JSON/MessagePack-кадры, включая снятие незашифрованной gRPC-web рамки. Если публичный каталог существует только в DOM, браузер ограниченно прокручивает страницу и нажимает кнопки «Показать/Загрузить ещё», после чего читает повторяющиеся карточки; такой источник использует браузер и при обновлении. Неизвестный protobuf без схемы не декодируется. GraphQL mutations отклоняются, Cookie, Authorization и заголовки с токенами не сохраняются. Внутренние адреса блокируются и при навигации страницы, и при обработке ответа.
  - `html_catalog.py`: безопасный структурный разбор повторяющихся карточек квартир из HTML-фрагментов и отрисованного DOM без выполнения скриптов и обработчиков страницы.
  - `test_catalogs.py`: регрессия старых и новых способов загрузки, `python -m unittest discover -s feedgen -p test_catalogs.py` из корня репозитория.
  - Каталоги Idalite `/flats`: платформа определяется по CDN, идентификатор проекта — по данным страницы; загружаются свободные квартиры с пагинацией `offset` и `X-Total-Count`, нормализуются название ЖК, цены, параметры и CDN-планировки. Для неоднозначного проекта или URL с фильтрами анализ сообщает об ограничении вместо смешивания лотов.
  - `profitbase.py`: публичный Смарт-каталог Profitbase — обнаружение `ProfitbaseWidget` в странице/скриптах того же сайта, iframe и прямых ссылок `smart-catalog.profitbase.ru/eco`. Доступ с областью `SITE_WIDGET` получается заново при обновлении; ключи CRM и токены в схему не сохраняются. Пагинация по 100 записей сверяется с `filteredCount`, повторы и неполный ответ дают ошибку. В этой версии выгружается доступное жильё, без проданных/забронированных лотов, коммерции и парковок. Название ЖК, основная цена, планировка и параметры берутся из публичных данных; условные акции не заменяют цену. Поддержаны явные фильтры проекта/дома в ссылках; другие фильтры ссылки и несколько аккаунтов на странице требуют уточнения источника. Используются прямые карточки публичного каталога без `/eco`, с предупреждением о другом домене посадочной страницы: сайты могут переопределять начальный маршрут виджета и игнорировать ссылку на лот. Регрессия: `python -m unittest discover -s feedgen -p 'test_*.py'`.
  - `macro_catalog.py`: публичный каталог MACRO определяется по официальному `estate/embedjs` на поддерживаемых серверах MACRO. На каждое обновление создаётся новая публичная сессия виджета; временный URL не сохраняется. Учитывается особая пагинация MACRO (первая выдача содержит две страницы), сверяются `count` и `isLastPage`, отклоняются дубли и неполные ответы. Выгружаются только доступные квартиры или апартаменты в продаже; проданные и забронированные объекты исключаются. Поддержаны ссылки на весь каталог, отдельный ЖК и дом; дополнительные пользовательские фильтры отклоняются, чтобы не сохранить неполную выборку как полный фид.
  - `formats.py`: форматы Директ YML и YRL, кампании «Недвижимость» (объекты и ставки), Яндекс Недвижимость, Циан, Авито, CSV для Excel.
  - Типы лотов: квартиры, апартаменты, машиноместа, кладовые, коммерция (тип определяется по полям записи и ссылке, `engine.lot_kind`). При создании фида человек отмечает, какие типы выгружать. Куда что уходит (`formats.SUPPORTS`): YML — всё; Директ YRL — жильё и машиноместа; кампании «Недвижимость» — только квартиры; Яндекс Недвижимость — жильё, машиноместа (категория «гараж»), коммерция; Циан и Авито — квартиры и апартаменты (шаблоны для остального не подключены).
  - `directories.py`: справочники ЖК и корпусов Яндекса, Циана и Авито; сами качаются раз в сутки, ЖК и корпуса подбираются автоматически.
  - `schemas/`: XSD Циана (в оригинале ошибка на строке 354, исправлена) для проверки фида при сборке.
  - ИНН застройщика ищется в открытом ЕГРЮЛ по названию из справочника Авито.
- `portal/`: портал. `app.py` (вход, роли, профиль, админка; только стандартная библиотека Python и SQLite), `web/` (главная, вход, сброс пароля, кабинет, общий `theme.css` и `theme.js` со светлой и тёмной темой).
- `design/`: `home-core.html` — исходник выбранной главной, `archive/` — остальные концепции, на сервер не выкладываются.

## Сеть

Генератор ходит на сайты напрямую, при сбое через SOCKS-туннель на Яндекс-сервер (`socks-yandex`, 127.0.0.1:1081; пользователь `feedproxy` на example.invalid). Пользователь `tunnel` на YOUR_SERVER нужен Яндекс-серверу для его задач по ЦИАН, его не трогать.

## Развёртывание с нуля на Ubuntu/Debian

Ниже — самостоятельная установка портала и генератора. Карта проектов живёт в отдельном репозитории и в эти команды не входит. Нужны домен с A/AAAA-записью на сервер, Ubuntu 22.04+/Debian 12+, минимум 1 ГБ RAM (лучше 2 ГБ на время Chromium), root/sudo и открытые 80/443.

### 1. Пакеты, пользователи и код

```bash
sudo apt update
sudo apt install -y git nginx certbot python3-certbot-nginx python3 python3-venv python3-pip sqlite3 ca-certificates
sudo useradd --system --home /opt/feed-platform/tools/feedgen --shell /usr/sbin/nologin feedgen
sudo useradd --system --home /opt/feed-platform/portal --shell /usr/sbin/nologin portal
sudo mkdir -p /opt/feed-platform /etc/feed-platform
sudo git clone https://github.com/OWNER/REPOSITORY.git /opt/feed-platform/source
sudo mkdir -p /opt/feed-platform/tools/feedgen /opt/feed-platform/portal
sudo cp -a /opt/feed-platform/source/feedgen/. /opt/feed-platform/tools/feedgen/
sudo cp -a /opt/feed-platform/source/portal/. /opt/feed-platform/portal/
sudo python3 -m venv /opt/feed-platform/tools/feedgen/venv
sudo /opt/feed-platform/tools/feedgen/venv/bin/pip install -r /opt/feed-platform/source/deploy/requirements.txt
sudo PLAYWRIGHT_BROWSERS_PATH=/opt/feed-platform/tools/feedgen/browsers \
  /opt/feed-platform/tools/feedgen/venv/bin/playwright install --with-deps chromium
sudo mkdir -p /opt/feed-platform/tools/feedgen/data/{drafts,feeds,jobs,pending} \
  /opt/feed-platform/tools/feedgen/public/g /opt/feed-platform/portal/data
sudo chown -R feedgen:feedgen /opt/feed-platform/tools/feedgen
sudo chown -R portal:portal /opt/feed-platform/portal
```

Заменить `OWNER/REPOSITORY` на адрес репозитория. Для приватного репозитория использовать deploy key или GitHub token с read-only доступом, не вставлять токен в README или unit-файлы.

### 2. Переменные и секреты

```bash
sudo cp /opt/feed-platform/source/deploy/feedgen.env.example /etc/feed-platform/feedgen.env
sudo cp /opt/feed-platform/source/deploy/portal.env.example /etc/feed-platform/portal.env
sudo chmod 600 /etc/feed-platform/*.env
sudoedit /etc/feed-platform/feedgen.env
sudoedit /etc/feed-platform/portal.env
```

В `feedgen.env` обязательны публичный URL фидов и `GROQ_API_KEY` для распознавания нестандартных полей. `FEEDGEN_PROXIES` можно оставить пустым; синтаксис при нескольких прокси описан в `engine.py`. `PLAYWRIGHT_BROWSERS_PATH` должен совпадать с каталогом установки Chromium. В `portal.env` заменить домен и выбрать один почтовый вариант ниже. Файлы `.env`, база, каталоги `data`, браузеры и готовые фиды не коммитятся.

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
sudo cp /opt/feed-platform/source/deploy/nginx.conf.example /etc/nginx/sites-available/feed-platform
sudo sed -i 's/example\.ru/ВАШ-ДОМЕН/g' /etc/nginx/sites-available/feed-platform
sudo ln -s /etc/nginx/sites-available/feed-platform /etc/nginx/sites-enabled/feed-platform
sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now portal feedgen feedgen-refresh.timer nginx
sudo certbot --nginx -d ВАШ-ДОМЕН -d www.ВАШ-ДОМЕН
```

Если `www` не используется, убрать его из nginx и certbot. После Certbot снова выполнить `sudo nginx -t && sudo systemctl reload nginx`. Публичным остаётся только `/feeds/g/`; `/feedgen/` защищён сессией через `auth_request`. Нельзя проксировать 8095 и 8096 напрямую наружу: приложения слушают localhost и доверяют пользовательским заголовкам только от nginx.

### 5. Первый суперадмин и проверка

```bash
sudo -u portal env PORTAL_DATA=/opt/feed-platform/portal/data \
  python3 /opt/feed-platform/portal/app.py adduser admin@example.ru owner
sudo systemctl status portal feedgen feedgen-refresh.timer --no-pager
curl -I https://ВАШ-ДОМЕН/
curl -I https://ВАШ-ДОМЕН/feedgen/
sudo journalctl -u portal -u feedgen -n 100 --no-pager
cd /opt/feed-platform/source/feedgen && \
  /opt/feed-platform/tools/feedgen/venv/bin/python -m unittest -v test_catalogs test_modern test_profitbase test_macro_catalog
python3 /opt/feed-platform/source/portal/security_test.py https://ВАШ-ДОМЕН --site
```

Ожидается: главная отвечает, `/feedgen/` без сессии отправляет на вход, сервисы active, 65 тестов проходят. Затем войти, создать тестовый проект, проанализировать публичный каталог, собрать один YML и открыть его URL без авторизации.

### 6. Обновление, резервная копия и перенос

Перед обновлением сохранить данные, затем копировать только код и перезапускать сервисы:

```bash
sudo tar -C /opt/feed-platform -czf /root/feed-platform-backup-$(date +%F).tgz \
  portal/data tools/feedgen/data tools/feedgen/public
cd /opt/feed-platform/source && sudo git pull --ff-only
sudo rsync -a --delete --exclude data --exclude public --exclude venv --exclude browsers \
  feedgen/ /opt/feed-platform/tools/feedgen/
sudo rsync -a --delete --exclude data portal/ /opt/feed-platform/portal/
sudo systemctl restart portal feedgen
sudo systemctl is-active portal feedgen
```

Для полного переноса нужны три набора: `portal/data` (пользователи, сессии, журнал), `tools/feedgen/data` (проекты, спецификации, черновики, предупреждения) и `tools/feedgen/public` (действующие файлы и картинки). Плюс отдельно перенести `/etc/feed-platform/*.env` защищённым каналом и заново выпустить TLS-сертификат. Восстанавливать архив следует при остановленных сервисах, затем вернуть владельцев `portal:portal` и `feedgen:feedgen` и запустить сервисы.

## Быстрая выкладка на текущий сервер

```bash
scp feedgen/*.py feedgen/index.html YOUR_SERVER:/opt/feed-platform/tools/feedgen/
ssh YOUR_SERVER systemctl restart feedgen
scp portal/app.py YOUR_SERVER:/opt/feed-platform/portal/ && scp portal/web/* YOUR_SERVER:/opt/feed-platform/portal/web/
ssh YOUR_SERVER systemctl restart portal
```

## Последняя живая проверка источников

Проверено с боевого сервера 24 ноября 2026 года. Это снимок состояния чужих сайтов на конкретную дату, а не вечная гарантия: сайт может поменять API без предупреждения.

| Сайт | Результат | Технология | Полнота |
|---|---:|---|---|
| `https://example.invalid/search` | 283 записи вместо 10 карточек в HTML | Hydra JSON API, `/hydra/json/data.json` | подтверждена профильной проверкой Hydra |
| `https://example.invalid/flats` | 93 квартиры | Idalite API с проектом, статусом и пагинацией | подтверждена профильной проверкой Idalite |
| `https://example.invalid/projects/secretgarden#complex-flats` | 237 лотов | сохранённый API-адаптер | подтверждена адаптером |
| `https://example.invalid/apartments/` | каталог не найден | сайт изменился относительно прежнего теста | не подтверждена, не использовать как успешный пример |
| `https://example.invalid/flats-search` | API ответил неполной выборкой, разбор остановлен | динамический API/DOM | намеренно отклонена, чтобы не создать урезанный фид |
| `https://example.invalid/` | список квартир по главной странице не найден | динамический сайт | нужна точная ссылка на каталог; не считать успешной проверкой |

WebSocket, SSE, MessagePack/gRPC-web, DOM-only, Nuxt/Next и GraphQL покрыты регрессионными тестами. Публичных стабильных real-estate URL без авторизации для каждого редкого транспорта на дату проверки нет, поэтому README не выдаёт синтетический тест за живой. DOM-only остаётся экспериментальным и всегда показывает неподтверждённую полноту.

## Дальше

- Карта проектов в общем стиле и с двумя темами (код в отдельном репозитории); скрыть правку для не-админов.
- Машиноместа, кладовые и коммерция для Циана и Авито (нужны их шаблоны); загородные дома; фиды Директа для других ниш; обогащённые планировки.
- Перенос проектов на отдельный российский сервер (не Яндекс), YOUR_SERVER оставить под личное и Telegram.

## TODO / бэклог

- Генератор фидов: составные каталоги, где квартиры, цены, корпуса и изображения приходят из нескольких API и требуют автоматического объединения по ID; общий механизм многошаговых публичных сессий для новых CRM; исследование API мобильных приложений; закрытые WAF/CAPTCHA/авторизованные каталоги подключать только через официальный API или фид владельца.
- DOM-only оставить экспериментальным резервом: технология распознаётся, но полнота каталога не считается подтверждённой, пока отдельно не проверены виртуальные списки, бесконечная прокрутка и скрытая пагинация.
- Транскрибация и анализ звонков (обсуждали 2026-11-09, отложено). Модели на сервере не крутить. Расшифровка: воркер на ПК Дениса (RTX 3060 12 ГБ, Whisper large-v3, сам забирает очередь по https) + облако (SpeechKit/SaluteSpeech, раздельные каналы) как запасной. Анализ через LLM по API: проекты, свои чек-листы и промпты, баллы, «целевой или нет» с цитатами, сводки по менеджерам и каналам. Записи из UIS/Mango по API и загрузкой. Записи звонков — персональные данные: хранить на российском сервере, не на YOUR_SERVER. Открытые вопросы: объём в месяц, источники, ПК или круглосуточно, покупка RU-сервера.
- Остальные сервисы с радара (заявки, семантика, скрины выдачи, медиаплан) добавлять на главную и в меню по мере готовности.
