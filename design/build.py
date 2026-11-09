# -*- coding: utf-8 -*-
"""Архив концепций главной: собирает галерею в site/ для просмотра локально.
Выбрана «Ядро», она живёт в portal/web/index.html. Запуск: py -I build.py"""
import os, json, re
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'site')
os.makedirs(os.path.join(OUT, 'v'), exist_ok=True)

BASE = 'html,body{margin:0}*{box-sizing:border-box}a{color:inherit}img{max-width:100%}[hidden]{display:none!important}body{padding-bottom:76px;overflow-x:hidden}@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}'


def page(title, fonts, css, body, js=''):
    link = f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?{fonts}&display=swap">' if fonts else ''
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}</title>{link}<style>{BASE}{css}</style></head><body>{body}<script src="../tools.js"></script><script>{js}</script></body></html>')


V = []


def add(slug, title, style, fonts, css, body, js=''):
    V.append({'slug': slug, 'title': title, 'style': style})
    with open(os.path.join(OUT, 'v', slug + '.html'), 'w', encoding='utf8') as fh:
        fh.write(page(title, fonts, css, body, js))


# готовые варианты
for slug, title, style in (('shahmatka', 'Шахматка', 'Строгая сетка и подсветка ячеек'),
                           ('core', 'Ядро', '3D-облако частиц меняет форму'),
                           ('conveyor', 'Конвейер', 'Точки и наезжающие карточки')):
    path = os.path.join(HERE, f'home-{slug}.html')
    if not os.path.exists(path):           # остальные концепции лежат в архиве
        path = os.path.join(HERE, 'archive', f'home-{slug}.html')
    src = open(path, encoding='utf8').read()
    html = ('<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<style>html,body{{margin:0}}body{{padding-bottom:76px}}[hidden]{{display:none!important}}</style></head><body>{src}<script src="../tools.js"></script></body></html>')
    with open(os.path.join(OUT, 'v', slug + '.html'), 'w', encoding='utf8') as fh:
        fh.write(html)
    V.append({'slug': slug, 'title': title, 'style': style})

add('glass', 'Стекло', 'Матовые панели над живым светом', 'family=Manrope:wght@400;700;800',
    'body{background:#0f1430;color:#eef1ff;font:400 16px/1.5 Manrope,sans-serif;min-height:100vh}.o{position:fixed;border-radius:50%;filter:blur(70px);opacity:.75;animation:f 16s ease-in-out infinite alternate}.a{width:46vw;height:46vw;background:#3c5bff;left:-8vw;top:-8vw}.c{width:38vw;height:38vw;background:#8a5cff;right:-6vw;bottom:0;animation-delay:-6s}@keyframes f{to{transform:translate(9vw,7vw) scale(1.15)}}main{position:relative;max-width:1100px;margin:auto;padding:48px 20px}h1{font-size:clamp(36px,6vw,74px);font-weight:800;letter-spacing:-.03em;line-height:1.04;margin:0 0 34px;max-width:15ch}.g{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}.c1{background:rgba(255,255,255,.1);backdrop-filter:blur(18px);border:1px solid rgba(255,255,255,.2);border-radius:18px;padding:20px;min-height:170px;transition:transform .25s}.c1:hover{transform:translateY(-5px)}.c1:nth-child(1){grid-column:span 2;grid-row:span 2}.c1 h2{margin:0 0 6px;font-size:20px}.c1 p{margin:0;opacity:.8}@media(max-width:800px){.g{grid-template-columns:1fr}.c1:nth-child(1){grid-column:auto}}',
    '<i class="o a"></i><i class="o c"></i><main><h1>Вся реклама под рукой</h1><div class="g" id="g"></div></main>',
    "TOOLS.forEach(t=>g.insertAdjacentHTML('beforeend',`<div class=c1><h2>${t.n}</h2><p>${t.d}</p></div>`))")

add('funnel', 'Воронка', 'Сервисы по этапам маркетинга', 'family=Golos+Text:wght@400;700;900',
    'body{background:#eef0f3;color:#14171f;font:400 16px/1.45 "Golos Text",sans-serif;padding:32px 16px 90px;text-align:center}h1{font-size:clamp(34px,6vw,72px);font-weight:900;letter-spacing:-.04em;margin:0 0 26px}.f{display:flex;flex-direction:column;align-items:center;gap:5px}.s{background:color-mix(in srgb,#1f46e0 calc(var(--k)*1%),#c9d3f7);color:var(--c);width:calc(var(--w)*1%);min-width:290px;padding:18px;clip-path:polygon(0 0,100% 0,97% 100%,3% 100%);transition:transform .2s}.s:hover{transform:scale(1.03)}.s b{font-size:20px;display:block}',
    '<h1>От запроса до сделки</h1><div class="f" id="f"></div>',
    "const st=[['Спрос',[5,6]],['Реклама',[7,0]],['Рынок',[1,2]],['Заявки',[4]],['Разговор',[3]]];st.forEach(([n,ix],i)=>f.insertAdjacentHTML('beforeend',`<div class=s style='--w:${94-i*14};--k:${25+i*19};--c:${i>1?'#fff':'#14171f'}'><b>${n}</b>${ix.map(k=>TOOLS[k].n).join(', ')}</div>`))")

data = json.dumps(V, ensure_ascii=False)
tools = '''const TOOLS=[
{n:'Генератор фидов',d:'Ссылка на сайт превращается в готовые фиды для рекламы.',live:1},
{n:'Карта проектов',d:'Проекты конкурентов на одной карте.',live:1},
{n:'Конкурентный анализ',d:'Кто рекламируется рядом и что предлагает.'},
{n:'Транскрибация звонков',d:'Запись разговора становится текстом.'},
{n:'Разбор заявок',d:'Какие заявки целевые и откуда пришли.'},
{n:'Сбор семантики',d:'Запросы из Вордстата, собранные и очищенные.'},
{n:'Скрины выдачи',d:'Что показывает поиск в нужном городе.'},
{n:'Медиаплан',d:'Бюджет и прогноз по кампаниям.'}];
const VARIANTS=''' + data + ''';
(function(){const s=location.pathname.split('/').pop().replace('.html',''),i=VARIANTS.findIndex(v=>v.slug===s);if(i<0)return;
const n=VARIANTS.length,p=VARIANTS[(i+n-1)%n],x=VARIANTS[(i+1)%n],b=document.createElement('div');
b.style.cssText='position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:9999;display:flex;gap:6px;align-items:center;background:#14171f;color:#fff;padding:6px;border-radius:10px;font:500 14px/1 system-ui,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.35);white-space:nowrap;max-width:calc(100vw - 16px)';
const a=(h,t)=>`<a href="${h}" style="color:#fff;text-decoration:none;padding:9px 12px;background:#2d3345;border-radius:7px">${t}</a>`;
b.innerHTML=a(p.slug+'.html','Назад')+`<span style="padding:0 8px;overflow:hidden;text-overflow:ellipsis">${i+1}/${n} ${VARIANTS[i].title}</span>`+a('../index.html','Все')+a(x.slug+'.html','Дальше');document.body.append(b);
addEventListener('keydown',e=>{if(e.target.matches('input,textarea'))return;if(e.key==='ArrowRight')location.href=x.slug+'.html';if(e.key==='ArrowLeft')location.href=p.slug+'.html'})})();
'''
open(os.path.join(OUT, 'tools.js'), 'w', encoding='utf8').write(tools)

cards = ''.join(f'<a href="v/{v["slug"]}.html"><span>{i + 1}</span><b>{v["title"]}</b><small>{v["style"]}</small></a>' for i, v in enumerate(V))
index = f'''<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Концепции главной</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Onest:wght@400;700;800&display=swap">
<style>:root{{--bg:#eef0f3;--s:#fff;--i:#14171f;--m:#5a6272;--a:#1f46e0}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{--bg:#10131a;--s:#191d27;--i:#eceff5;--m:#9aa3b5;--a:#6f8bff;color-scheme:dark}}}}
:root[data-theme="dark"]{{--bg:#10131a;--s:#191d27;--i:#eceff5;--m:#9aa3b5;--a:#6f8bff;color-scheme:dark}}
body{{background:var(--bg);color:var(--i);font:400 16px/1.4 Onest,system-ui,sans-serif;padding-block:32px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}}
main{{max-width:1100px;margin:auto}}h1{{font-size:clamp(32px,5vw,56px);font-weight:800;letter-spacing:-.03em;margin:0 0 8px}}p{{color:var(--m);margin:0 0 24px}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:8px}}a{{background:var(--s);color:inherit;text-decoration:none;padding:16px;border-radius:6px;display:grid;grid-template-columns:32px minmax(0,1fr);gap:2px 8px;transition:transform .15s}}a:hover{{transform:translateY(-3px)}}a:focus-visible{{outline:2px solid var(--a)}}a span{{color:var(--a);font-weight:800;grid-row:span 2}}small{{color:var(--m)}}</style>
<main><h1>Концепции главной</h1><p>Вариантов: {len(V)}. Внутри можно листать кнопками внизу или стрелками на клавиатуре.</p><div class="g">{cards}</div></main>
'''
open(os.path.join(OUT, 'index.html'), 'w', encoding='utf8').write(index)
print(len(V), 'вариантов')
