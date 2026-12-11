"use strict";

const STAGES = {
  rumor: { label: "Слух", color: "#6b7280", group: "future" },
  land_sale: { label: "Продажа участка", color: "#b45309", group: "future" },
  concept: { label: "Концепция", color: "#7c3aed", group: "future" },
  permits: { label: "Согласования", color: "#1f5fbf", group: "future" },
  construction: { label: "Стройка", color: "#0e7490", group: "now" },
  sales: { label: "Продажи", color: "#15803d", group: "now" },
  commissioned: { label: "Сдан", color: "#374151", group: "done" },
};
const TYPE_LABELS = {
  flats: "Квартиры",
  apartments: "Апартаменты",
  hotels: "Апарт-отели и гостиницы",
  offices: "Офисы",
  retail: "Торговля",
  venues: "Площадки и конференц-залы",
  other_commercial: "Другая коммерция",
  land: "Земельные участки",
};
const TYPE_TREE = [
  { label: "Жилая", children: ["flats", "apartments"] },
  { label: "Коммерческая", children: ["hotels", "offices", "retail", "venues", "other_commercial"] },
  { label: null, children: ["land"] },
];
let GEOS = {
  moscow: { label: "Москва и МО", center: [37.62, 55.75], zoom: 9 },
  spb: { label: "Санкт-Петербург и ЛО", center: [30.31, 59.94], zoom: 9 },
  ekb: { label: "Екатеринбург", center: [60.60, 56.84], zoom: 10 },
  nsk: { label: "Новосибирск и НСО", center: [82.92, 55.03], zoom: 9 },
  kzn: { label: "Казань и Татарстан", center: [49.12, 55.79], zoom: 9 },
  nn: { label: "Нижний Новгород и область", center: [44.01, 56.33], zoom: 9 },
};
const CLUSTER_MAX_ZOOM = 12;
const NAME_LABELS = { named: "Есть название", working: "Рабочее название", none: "Названия нет" };
const FIELD_LABELS = {
  area: "Площадь", flats: "Квартиры", floors: "Этажность", height: "Высота", land_area: "Участок",
  market: "На рынке", lots: "Лоты в продаже", price: "Цена", architect: "Архитектор", deadline: "Срок", class: "Класс", parking: "Паркинг", other: "Другое",
  avg_price: "Средняя цена м²", pace: "Темп продаж", installment: "Рассрочка", mortgage: "Ипотека", promo: "Акции",
  metro: "Метро", status: "Формат",
};
const PRECISION_LABELS = {
  house: "Точно по адресу", cian: "Точно, данные ЦИАН", domrf: "Точно, данные ДОМ.РФ", near: "Рядом, тот же номер дома", street: "Примерно, по улице", manual: "Поставлено вручную", none: "Нет координат",
};

const state = {
  plots: [],
  types: new Set(Object.keys(TYPE_LABELS)),
  stages: new Set(Object.keys(STAGES)),
  developers: new Set(),
  geo: null,
  city: null,
  plotsTotal: 0,
  loadedGeos: new Set(),
  objects: new Set(),
  sort: { key: "last_seen", direction: -1 },
  query: "",
  onlyReview: false,
  selectedId: null,
  markers: new Map(),
  editMarker: null,
};
let map;

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

// Ошибки карты уходят в журнал портала (его видит суперадмин). Без портала запрос просто не дойдёт.
function report(message, detail) {
  try {
    fetch("/api/log/client", {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: ("Карта: " + message).slice(0, 200), detail: String(detail || "").slice(0, 2000),
        page: location.pathname + location.search + location.hash }),
    }).catch(() => {});
  } catch (e) {}
}
addEventListener("error", (e) => report("сбой скрипта: " + e.message, `${e.filename || ""}:${e.lineno || ""}`));
addEventListener("unhandledrejection", (e) => report("сбой скрипта: " + (e.reason?.message || e.reason)));

async function api(path, options) {
  // Полный адрес без логина и пароля: fetch не принимает URL с ними.
  const response = await fetch(location.origin + location.pathname + path, options);
  if (!response.ok) {
    report(`ошибка ${response.status}`, `${options?.method || "GET"} ${path}`);
    throw new Error(`Ошибка ${response.status}`);
  }
  return response.json();
}

const title = (p) => p.object_name || `ЗУ «${p.zu_name}»`;
const needsReview = (p) => !p.verified;
const formatDate = (iso) => (iso ? new Date(iso).toLocaleDateString("ru-RU") : "—");

function initials(p) {
  const source = p.brand || p.developer || p.object_name || p.zu_name;
  const words = source.replace(/[^\p{L}\p{N} ]/gu, "").split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : (words[0] || "?").slice(0, 2)).toUpperCase();
}

const NO_DEVELOPER = "Застройщик неизвестен";
// фильтр по бренду: «Брусника» и «Брусника / СЗ Брусника-Москва» — один застройщик
const developerOf = (p) => p.brand || p.developer || NO_DEVELOPER;

function matches(p) {
  if (state.geo && (p.geo || "moscow") !== state.geo) return false;
  if (state.city && p.fields.city !== state.city) return false;
  if (state.developers.size && !state.developers.has(developerOf(p))) return false;
  if (state.objects.size && !state.objects.has(p.id)) return false;
  if (!p.types.some((t) => state.types.has(t))) return false;
  if (!state.stages.has(p.stage)) return false;
  if (state.onlyReview && !needsReview(p)) return false;
  if (!state.query) return true;
  const haystack = [
    p.zu_name, p.object_name, p.developer, p.address, p.district, p.summary, p.notes,
    ...Object.values(p.fields),
  ].join(" ").toLowerCase().replaceAll("ё", "е");
  return state.query.split(/\s+/).every((word) => haystack.includes(word));
}

function buildDropdown(root, label, groups, selected) {
  const button = el("button", { type: "button" });
  const menu = el("div", { className: "menu", hidden: true });
  button.setAttribute("aria-expanded", "false");
  const all = groups.flatMap((g) => g.items.map((i) => i.value));
  const inputs = new Map();
  const groupInputs = [];

  const refresh = () => {
    const count = all.filter((v) => selected.has(v)).length;
    button.textContent = count === all.length ? label : `${label}: ${count}`;
    button.classList.toggle("active", count !== all.length);
    inputs.forEach((input, value) => { input.checked = selected.has(value); });
    groupInputs.forEach(({ input, values }) => {
      const on = values.filter((v) => selected.has(v)).length;
      input.checked = on === values.length;
      input.indeterminate = on > 0 && on < values.length;
    });
  };
  const changed = () => { refresh(); render(); };

  groups.forEach((group) => {
    const values = group.items.map((i) => i.value);
    if (group.label) {
      const input = el("input", { type: "checkbox" });
      input.addEventListener("change", () => {
        values.forEach((v) => (input.checked ? selected.add(v) : selected.delete(v)));
        changed();
      });
      groupInputs.push({ input, values });
      menu.append(el("label", { className: "group" }, input, group.label));
    }
    group.items.forEach((item) => {
      const input = el("input", { type: "checkbox" });
      input.addEventListener("change", () => {
        input.checked ? selected.add(item.value) : selected.delete(item.value);
        changed();
      });
      inputs.set(item.value, input);
      const dot = item.color ? el("span", { className: "dot" }) : null;
      if (dot) dot.style.background = item.color;
      menu.append(el("label", { className: group.label ? "child" : "" }, input, dot, item.label));
    });
  });

  const toggle = (open) => {
    menu.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  };
  button.addEventListener("click", () => toggle(menu.hidden));
  document.addEventListener("click", (e) => { if (!root.contains(e.target)) toggle(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") toggle(false); });
  root.append(button, menu);
  refresh();
}

// Список с галочками и поиском. Пустой выбор значит «показывать всё».
function buildPicker(root, label, placeholder, getOptions, selected, onChange) {
  const button = el("button", { type: "button" });
  button.setAttribute("aria-expanded", "false");
  const search = el("input", { type: "search", placeholder });
  search.setAttribute("aria-label", placeholder);
  const list = el("div", { className: "options" });
  const clear = el("button", { type: "button", className: "link", textContent: "Сбросить" });
  const menu = el("div", { className: "menu picker", hidden: true }, search, list, clear);

  const refresh = () => {
    button.textContent = selected.size ? `${label}: ${selected.size}` : label;
    button.classList.toggle("active", selected.size > 0);
  };
  const fill = () => {
    const query = search.value.trim().toLowerCase().replaceAll("ё", "е");
    const options = getOptions().filter((o) => o.label.toLowerCase().replaceAll("ё", "е").includes(query));
    list.replaceChildren(...options.map((option) => {
      const input = el("input", { type: "checkbox", checked: selected.has(option.value) });
      input.addEventListener("change", () => {
        input.checked ? selected.add(option.value) : selected.delete(option.value);
        refresh();
        onChange();
      });
      return el("label", {}, input, el("span", { textContent: option.label }),
        option.count ? el("small", { textContent: option.count }) : null);
    }));
    if (!options.length) list.append(el("p", { className: "none", textContent: "Ничего не нашлось" }));
  };
  const toggle = (open) => {
    menu.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    if (open) {
      search.value = "";
      fill();
      search.focus();
    }
  };

  search.addEventListener("input", fill);
  clear.addEventListener("click", () => {
    selected.clear();
    refresh();
    fill();
    onChange();
  });
  button.addEventListener("click", () => toggle(menu.hidden));
  document.addEventListener("click", (e) => { if (!root.contains(e.target)) toggle(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") toggle(false); });
  root.append(button, menu);
  refresh();
  return refresh;
}

function developerOptions() {
  const counts = new Map();
  state.plots.forEach((p) => counts.set(developerOf(p), (counts.get(developerOf(p)) || 0) + 1));
  return [...counts].map(([value, count]) => ({ value, label: value, count }))
    .sort((a, b) => compareText(a.label, b.label));
}

function objectOptions() {
  return state.plots
    .filter((p) => !state.developers.size || state.developers.has(developerOf(p)))
    .map((p) => ({ value: p.id, label: title(p) }))
    .sort((a, b) => compareText(a.label, b.label));
}

function fitToVisible() {
  const points = state.plots.filter(matches).filter((p) => p.lat !== null);
  if (!points.length || (!state.developers.size && !state.objects.size)) return;
  const bounds = new maplibregl.LngLatBounds();
  points.forEach((p) => bounds.extend([p.lon, p.lat]));
  map.fitBounds(bounds, { padding: 70, maxZoom: 14, duration: 500 });
}

// Одна карта на всю страну. География только фильтрует точки и переносит
// камеру к выбранному городу; после этого карту можно двигать как обычно.
function buildGeoFilter(root) {
  const button = el("button", { type: "button", textContent: "География" });
  const menu = el("div", { className: "menu", hidden: true });
  const choose = async (geoValue, city) => {
    state.geo = geoValue || null;
    state.city = city?.value || null;
    if (state.geo) await ensureGeoLoaded(state.geo);
    render();
    const target = city || (state.geo ? GEOS[state.geo] : null);
    if (target) map.easeTo({ center: target.center, zoom: target.zoom, duration: 700 });
    rebuild();
    if (city || !state.geo) {
      menu.hidden = true;
      button.setAttribute("aria-expanded", "false");
    }
  };
  const option = (value, label, checked, action) => {
    const input = el("input", { type: "radio", name: "geo-filter", value, checked });
    input.addEventListener("change", action);
    return el("label", {}, input, label);
  };
  const rebuild = () => {
    button.textContent = state.city || (state.geo ? GEOS[state.geo].label : "География");
    button.classList.toggle("active", Boolean(state.geo));
    const rows = [option("", "Вся карта", !state.geo, () => choose(null, null))];
    Object.entries(GEOS).forEach(([value, geo]) => rows.push(option(
      value, `${geo.label}${geo.count ? ` (${geo.count})` : ""}`,
      state.geo === value && !state.city, () => choose(value, null),
    )));
    const cities = state.geo ? (GEOS[state.geo].cities || []) : [];
    if (cities.length) {
      rows.push(el("div", { className: "menu-section", textContent: "Населённые пункты региона" }));
      cities.forEach((city) => rows.push(option(
        `${state.geo}:${city.value}`, `${city.label} (${city.count})`, state.city === city.value,
        () => choose(state.geo, city),
      )));
    }
    menu.replaceChildren(...rows);
  };
  button.setAttribute("aria-expanded", "false");
  button.addEventListener("click", () => {
    menu.hidden = !menu.hidden;
    button.setAttribute("aria-expanded", String(!menu.hidden));
  });
  document.addEventListener("click", (event) => {
    if (!root.contains(event.target)) {
      menu.hidden = true;
      button.setAttribute("aria-expanded", "false");
    }
  });
  root.append(button, menu);
  rebuild();
}

function buildFilters() {
  const refreshObjects = { run: () => {} };
  buildGeoFilter($("geo-filter"));
  buildPicker($("developers-filter"), "Застройщик", "Найти застройщика", developerOptions, state.developers, () => {
    // Объекты других застройщиков из выбора убираем, иначе список окажется пустым.
    state.plots.forEach((p) => {
      if (state.developers.size && !state.developers.has(developerOf(p))) state.objects.delete(p.id);
    });
    refreshObjects.run();
    render();
    fitToVisible();
  });
  refreshObjects.run = buildPicker($("objects-filter"), "Объект", "Найти объект", objectOptions, state.objects, () => {
    render();
    fitToVisible();
  });

  document.querySelectorAll("#sort-row th").forEach((th) => {
    const button = el("button", { type: "button", className: "sort", textContent: th.textContent });
    th.replaceChildren(button);
    button.addEventListener("click", () => {
      const { key, direction } = state.sort;
      state.sort = { key: th.dataset.sort, direction: key === th.dataset.sort ? -direction : 1 };
      render();
    });
  });

  buildDropdown($("types-filter"), "Тип объекта", TYPE_TREE.map((g) => ({
    label: g.label,
    items: g.children.map((value) => ({ value, label: TYPE_LABELS[value] })),
  })), state.types);

  const stageItems = (group) => Object.entries(STAGES)
    .filter(([, s]) => s.group === group)
    .map(([value, s]) => ({ value, label: s.label, color: s.color }));
  buildDropdown($("stages-filter"), "Стадия", [
    { label: "Будущие", items: stageItems("future") },
    { label: "Текущие", items: stageItems("now") },
    { label: "Сданы", items: stageItems("done") },
  ], state.stages);

  $("search").addEventListener("input", (e) => {
    state.query = e.target.value.trim().toLowerCase().replaceAll("ё", "е");
    render();
  });
  $("only-review").addEventListener("change", (e) => {
    state.onlyReview = e.target.checked;
    render();
  });
  $("legend").append(...Object.values(STAGES).map((s) => {
    const dot = el("i");
    dot.style.background = s.color;
    return el("div", {}, dot, s.label);
  }));
}

function plotPin(p) {
  const pin = el("button", {
    type: "button",
    className: `pin${["street", "near"].includes(p.precision) ? " rough" : ""}${p.id === state.selectedId ? " selected" : ""}`,
    title: [title(p), p.developer].filter(Boolean).join(" · "),
  });
  pin.style.borderColor = STAGES[p.stage].color;
  if (p.logo) {
    pin.classList.add("with-logo");
    pin.append(el("img", { src: p.logo, alt: "", loading: "lazy" }));
  } else {
    pin.style.background = STAGES[p.stage].color;
    pin.style.borderColor = "#fff";
    pin.textContent = initials(p);
  }
  pin.setAttribute("aria-label", title(p));
  pin.addEventListener("click", (e) => { e.stopPropagation(); select(p.id); });
  return pin;
}

function clusterPin(cluster) {
  const count = cluster.properties.point_count;
  const size = Math.min(66, 34 + Math.log2(count) * 5);
  const pin = el("button", { type: "button", className: "cluster", textContent: count });
  pin.style.width = pin.style.height = `${size}px`;
  pin.setAttribute("aria-label", `Объектов рядом: ${count}. Приблизить`);
  pin.addEventListener("click", (e) => {
    e.stopPropagation();
    map.easeTo({
      center: cluster.geometry.coordinates,
      zoom: state.clusters.getClusterExpansionZoom(cluster.properties.cluster_id),
    });
  });
  return pin;
}

// Участки с одинаковыми координатами чуть разводим, иначе нажать можно только на верхний.
function toPoints(plots) {
  const seen = new Map();
  return plots.filter((p) => p.lat !== null).map((p) => {
    const key = `${p.lat},${p.lon}`;
    const n = seen.get(key) || 0;
    seen.set(key, n + 1);
    const radius = 0.00018 * Math.sqrt(n);
    const coordinates = [p.lon + radius * 1.7 * Math.cos(n * 2.4), p.lat + radius * Math.sin(n * 2.4)];
    return { type: "Feature", geometry: { type: "Point", coordinates }, properties: { plot: p } };
  });
}

function drawMarkers() {
  state.markers.forEach((marker) => marker.remove());
  state.markers.clear();
  const bounds = map.getBounds();
  const box = [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()];
  state.clusters.getClusters(box, Math.floor(map.getZoom())).forEach((item) => {
    const { plot, cluster_id: clusterId } = item.properties;
    const element = plot ? plotPin(plot) : clusterPin(item);
    const marker = new maplibregl.Marker({ element }).setLngLat(item.geometry.coordinates).addTo(map);
    state.markers.set(plot ? plot.id : `cluster-${clusterId}`, marker);
  });
}

function renderMarkers(visible) {
  state.clusters = new Supercluster({ radius: 44, minPoints: 4, maxZoom: CLUSTER_MAX_ZOOM }).load(toPoints(visible));
  drawMarkers();
}

function renderList(visible) {
  const rows = visible.slice(0, 300);
  $("rows").replaceChildren(...rows.map((p) => {
    const dot = el("i");
    dot.style.background = STAGES[p.stage].color;
    const row = el("tr", { className: p.id === state.selectedId ? "selected" : "" },
      el("td", {},
        el("span", { className: "name", textContent: title(p) }),
        p.object_name ? el("span", { className: "small", textContent: `ЗУ «${p.zu_name}»` }) : null,
        p.lat === null ? el("span", { className: "small", textContent: "Нет на карте" }) : null),
      el("td", {}, el("span", { className: "dev" },
        p.logo ? el("img", { src: p.logo, alt: "", loading: "lazy" }) : null, p.developer || "—")),
      el("td", { textContent: p.district || "—" }),
      el("td", { textContent: p.types.map((t) => TYPE_LABELS[t]).join(", ") }),
      el("td", {}, el("span", { className: "stage-cell" }, dot, STAGES[p.stage].label)),
      el("td", { textContent: formatDate(p.last_seen) }));
    row.addEventListener("click", () => {
      select(p.id);
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    return row;
  }));
  $("empty").hidden = visible.length > 0;
}

function compareText(a, b) {
  return a.localeCompare(b, "ru", { numeric: true, sensitivity: "base" });
}

const SORT_VALUES = {
  name: title,
  developer: (p) => p.developer,
  district: (p) => p.district,
  types: (p) => p.types.map((t) => TYPE_LABELS[t]).join(", "),
  stage: (p) => Object.keys(STAGES).indexOf(p.stage),
  last_seen: (p) => p.last_seen,
};

function sorted(plots) {
  const { key, direction } = state.sort;
  const value = SORT_VALUES[key];
  return [...plots].sort((a, b) => {
    const left = value(a);
    const right = value(b);
    // Пустые значения всегда внизу, в какую бы сторону ни шла сортировка.
    if (!left && left !== 0) return right || right === 0 ? 1 : 0;
    if (!right && right !== 0) return -1;
    return direction * (typeof left === "number" ? left - right : compareText(left, right));
  });
}

function renderSortHeaders() {
  document.querySelectorAll("#sort-row th").forEach((th) => {
    const active = th.dataset.sort === state.sort.key;
    th.classList.toggle("sorted", active);
    th.dataset.arrow = active ? (state.sort.direction > 0 ? "↑" : "↓") : "";
    th.setAttribute("aria-sort", active ? (state.sort.direction > 0 ? "ascending" : "descending") : "none");
  });
}

function render() {
  const visible = sorted(state.plots.filter(matches));
  // В счётчике карты учитываем только объекты с координатами: именно они
  // попадают в кластеры. Записи без точки остаются доступны в списке ниже.
  const mapped = visible.filter((p) => p.lat !== null && p.lon !== null);
  const withoutCoordinates = visible.length - mapped.length;
  const loading = state.plots.length < state.plotsTotal ? ` · загружено ${state.plots.length} из ${state.plotsTotal}` : "";
  $("counter").textContent = (withoutCoordinates
    ? `На карте ${mapped.length} из ${visible.length} · без координат ${withoutCoordinates}`
    : `На карте ${mapped.length} из ${visible.length}`) + loading;
  renderSortHeaders();
  renderMarkers(visible);
  renderList(visible);
}

function fact(list, label, value) {
  if (value) list.append(el("dt", { textContent: label }), el("dd", { textContent: value }));
}

function yandexUrl(p) {
  const text = encodeURIComponent(`${GEOS[p.geo || "moscow"].label}, ${p.address || p.zu_name}`);
  return p.lat !== null
    ? `https://yandex.ru/maps/?pt=${p.lon},${p.lat}&z=17&l=map`
    : `https://yandex.ru/maps/?text=${text}`;
}

function renderCard(p) {
  const panel = $("panel");
  const stage = el("span", { className: "badge stage", textContent: STAGES[p.stage].label });
  stage.style.background = STAGES[p.stage].color;
  const facts = el("dl", { className: "facts" });
  if (p.source !== "cian") fact(facts, "Участок", `ЗУ «${p.zu_name}»`);
  fact(facts, "Название", p.object_name || NAME_LABELS.none);
  fact(facts, "География", GEOS[p.geo || "moscow"].label);
  fact(facts, "Застройщик", p.developer);
  fact(facts, "Адрес", p.address);
  fact(facts, "Район", p.district);
  fact(facts, "Координаты", p.lat !== null ? `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}` : null);
  Object.entries(FIELD_LABELS).forEach(([key, label]) => fact(facts, label, p.fields[key]));
  if (p.fields.domrf) {
    const d = p.fields.domrf;
    fact(facts, "ДОМ.РФ · проект", d.name);
    fact(facts, "ДОМ.РФ · застройщик", d.developer || d.developers?.join("; "));
    fact(facts, "ДОМ.РФ · адрес", d.address || d.addresses?.join("; "));
    fact(facts, "ДОМ.РФ · дома", d.buildings ? String(d.buildings) : null);
    fact(facts, "ДОМ.РФ · квартир", d.flats ? String(d.flats) : null);
    fact(facts, "ДОМ.РФ · этажность", d.floors ? String(d.floors) : null);
    fact(facts, "ДОМ.РФ · срок", d.deadline);
    fact(facts, "ДОМ.РФ · данные на", d.asof);
  }
  if (p.fields.verification?.reason) fact(facts, "Проверка", p.fields.verification.reason);
  fact(facts, "Заметки", p.notes);

  const events = el("ol", { className: "timeline" }, ...p.events.map((e) => el("li", {},
    el("time", { textContent: `${formatDate(e.date)} · ${STAGES[e.stage]?.label || ""}` }),
    el("p", { textContent: e.summary || "Упоминание в канале" }),
    el("a", { href: e.url, target: "_blank", rel: "noopener", textContent: "Пост в канале" }))));

  // править может только админ портала; остальным nginx всё равно не пропустит PATCH
  const edit = state.canEdit ? el("button", { type: "button", className: "btn", textContent: "Изменить" }) : null;
  if (edit) edit.addEventListener("click", () => renderForm(p));
  const confirm = el("button", { type: "button", className: "btn primary", textContent: "Подтвердить" });
  confirm.addEventListener("click", () => save(p.id, { verified: true }));

  panel.replaceChildren(
    closeButton(),
    el("h2", { textContent: title(p) }),
    el("p", { className: "sub dev" },
      p.logo ? el("img", { src: p.logo, alt: "" }) : null, p.developer || "Застройщик неизвестен"),
    el("div", { className: "badges" },
      stage,
      ...p.types.map((t) => el("span", { className: "badge", textContent: TYPE_LABELS[t] })),
      el("span", {
        className: `badge${["house", "manual", "cian", "domrf"].includes(p.precision) ? "" : " warn"}`,
        textContent: PRECISION_LABELS[p.precision],
      }),
      p.verified ? null : el("span", { className: "badge warn", textContent: "Не проверено" })),
    p.summary ? el("p", { textContent: p.summary }) : null,
    facts,
    el("div", { className: "actions" },
      p.verified || !state.canEdit ? null : confirm,
      edit,
      el("a", { className: "btn", href: yandexUrl(p), target: "_blank", rel: "noopener", textContent: "В Яндекс.Картах" }),
      p.fields.cian_url
        ? el("a", { className: "btn", href: p.fields.cian_url, target: "_blank", rel: "noopener", textContent: "На ЦИАН" })
        : null,
      p.fields.site_url
        ? el("a", { className: "btn", href: p.fields.site_url, target: "_blank", rel: "noopener", textContent: "Сайт ЖК" })
        : null),
    settlementListings(p.fields.settlement_listings),
    el("h3", { textContent: `Хронология (${p.events.length})` }),
    events,
  );
  panel.hidden = false;
  panel.scrollTop = 0;
}

function settlementListings(listings) {
  if (!Array.isArray(listings)) return null;
  const entries = new Map();
  for (const listing of listings) {
    const match = /^https:\/\/(?:[a-z0-9-]+\.)?cian\.ru\/sale\/[a-z_]+\/(\d+)\/?$/.exec(listing?.url);
    if (match && listing.title) entries.set(match[1], listing);
  }
  const section = el("details", {}, el("summary", {
    textContent: `Объявления в посёлке (${entries.size})`,
  }));
  section.addEventListener("toggle", () => {
    if (!section.open || section.children.length > 1 || !entries.size) return;
    const items = el("ul", { className: "settlement-listings" });
    for (const listing of entries.values()) {
      const link = el("a", {
        href: listing.url, target: "_blank", rel: "noopener", textContent: listing.title,
      });
      const item = el("li", {});
      if (/^[a-f0-9]{64}\.(?:jpg|png|webp)$/.test(listing.photo)) {
        const src = `static/listing-photos/${listing.photo}`;
        const button = el("button", { type: "button", className: "btn" },
          el("img", { src, alt: `Увеличить фото: ${listing.title}`, loading: "lazy", width: 120 }));
        button.addEventListener("click", () => {
          const close = el("button", { type: "button", className: "btn", textContent: "Закрыть фото" });
          const photo = el("img", { src, alt: listing.title });
          photo.style.maxWidth = "85vw";
          photo.style.maxHeight = "75vh";
          const dialog = el("dialog", {}, el("div", {}, close), photo);
          close.addEventListener("click", () => dialog.close());
          dialog.addEventListener("close", () => dialog.remove(), { once: true });
          document.body.append(dialog);
          dialog.showModal();
        });
        item.append(button, el("br", {}));
      }
      item.append(link);
      items.append(item);
    }
    section.append(items);
  });
  return section;
}

function closeButton() {
  const button = el("button", { type: "button", className: "close", textContent: "✕" });
  button.setAttribute("aria-label", "Закрыть");
  button.addEventListener("click", closePanel);
  return button;
}

function closePanel() {
  stopDragging();
  state.selectedId = null;
  $("panel").hidden = true;
  render();
}

function stopDragging() {
  if (state.editMarker) state.editMarker.remove();
  state.editMarker = null;
}

function renderForm(p) {
  const field = (label, name, value) => {
    const input = el("input", { type: "text", name, value: value || "" });
    return el("label", {}, label, input);
  };
  const select_ = (label, name, options, value) => {
    const box = el("select", { name }, ...Object.entries(options).map(([v, text]) =>
      el("option", { value: v, textContent: text, selected: v === value })));
    return el("label", {}, label, box);
  };
  const types = Object.entries(TYPE_LABELS).map(([value, label]) => el("label", {},
    el("input", { type: "checkbox", name: "types", value, checked: p.types.includes(value) }), label));

  const stageOptions = Object.fromEntries(Object.entries(STAGES).map(([k, s]) => [k, s.label]));
  const form = el("form", { className: "form" },
    field("Название участка", "zu_name", p.zu_name),
    field("Название объекта", "object_name", p.object_name),
    select_("Статус названия", "name_status", NAME_LABELS, p.name_status),
    select_("География", "geo", Object.fromEntries(
      Object.entries(GEOS).map(([value, geo]) => [value, geo.label])), p.geo || "moscow"),
    field("Застройщик", "developer", p.developer),
    field("Адрес", "address", p.address),
    field("Район", "district", p.district),
    select_("Стадия", "stage", stageOptions, p.stage),
    el("div", { className: "types" }, ...types),
    ...Object.entries(FIELD_LABELS).map(([key, label]) => field(label, `f_${key}`, p.fields[key])),
    el("label", {}, "Заметки", el("textarea", { name: "notes", rows: 3, value: p.notes || "" })),
    el("p", { className: "hint", textContent: "Перетащи чёрный пин на карте, чтобы поправить место." }),
    el("div", { className: "actions" },
      el("button", { type: "submit", className: "btn primary", textContent: "Сохранить" }),
      cancelButton(p),
      hideButton(p)));

  stopDragging();
  const center = p.lat !== null ? [p.lon, p.lat] : map.getCenter();
  state.editMarker = new maplibregl.Marker({ draggable: true, color: "#111" }).setLngLat(center).addTo(map);
  let moved = false;
  state.editMarker.on("dragend", () => { moved = true; });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const data = new FormData(form);
    const fields = {};
    Object.keys(FIELD_LABELS).forEach((key) => {
      const value = data.get(`f_${key}`).trim();
      if (value) fields[key] = value;
    });
    const patch = { fields, types: data.getAll("types"), verified: true };
    ["zu_name", "name_status", "geo", "stage"].forEach((key) => { patch[key] = data.get(key); });
    ["object_name", "developer", "address", "district", "notes"].forEach((key) => {
      patch[key] = data.get(key).trim() || null;
    });
    if (!patch.types.length) patch.types = p.types;
    if (moved) {
      const { lat, lng } = state.editMarker.getLngLat();
      patch.lat = lat;
      patch.lon = lng;
    }
    save(p.id, patch);
  });

  $("panel").replaceChildren(closeButton(), el("h2", { textContent: "Правка объекта" }), form);
  $("panel").scrollTop = 0;
}

function cancelButton(p) {
  const button = el("button", { type: "button", className: "btn", textContent: "Отмена" });
  button.addEventListener("click", () => { stopDragging(); renderCard(p); });
  return button;
}

function hideButton(p) {
  const button = el("button", { type: "button", className: "btn danger", textContent: "Скрыть с карты" });
  button.addEventListener("click", async () => {
    await save(p.id, { hidden: true });
    closePanel();
  });
  return button;
}

async function save(id, patch) {
  try {
    const plot = await api(`api/plots/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    stopDragging();
    if (plot.hidden) {
      state.plots = state.plots.filter((p) => p.id !== id);
    } else {
      state.plots = state.plots.map((p) => (p.id === id ? { ...p, ...plot } : p));
      renderCard(plot);
    }
    render();
  } catch (error) {
    alert(`Не удалось сохранить: ${error.message}`);
  }
}

async function select(id) {
  stopDragging();
  state.selectedId = id;
  render();
  const plot = await api(`api/plots/${id}`);
  if (state.selectedId !== id) return;
  renderCard(plot);
  if (plot.lat !== null) {
    const narrow = window.innerWidth <= 760;
    map.easeTo({
      center: [plot.lon, plot.lat],
      // Если пин спрятан в группе или за экраном, приближаем до уровня без групп.
      zoom: Math.max(map.getZoom(), state.markers.has(id) ? 13 : CLUSTER_MAX_ZOOM + 1),
      padding: narrow ? { bottom: 260 } : { left: 400 },
    });
  }
}

// В стиле карты подписи двуязычные, оставляем только русское название.
function russianLabels() {
  map.getStyle().layers.filter((l) => l.type === "symbol" && l.layout?.["text-field"]).forEach((l) => {
    map.setLayoutProperty(l.id, "text-field", ["coalesce", ["get", "name:ru"], ["get", "name"]]);
  });
}

const currentTheme = () => document.documentElement.dataset.theme;

// Тема общая с порталом: ключ sm-theme. В кабинете карта открыта во фрейме и
// переключается вместе с ним через событие storage.
function setupThemeToggle(meta) {
  const button = $("theme-toggle");
  const styleUrl = () => (currentTheme() === "dark" ? meta.map_style_dark : meta.map_style);
  const label = () => { button.textContent = currentTheme() === "dark" ? "Светлая тема" : "Тёмная тема"; };
  const apply = (next) => {
    if (next === currentTheme()) return;
    document.documentElement.dataset.theme = next;
    label();
    map.setStyle(styleUrl(), { diff: false }); // без diff событие style.load вернёт русские подписи
  };
  button.addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    try { localStorage.setItem("sm-theme", next); localStorage.setItem("theme", next); } catch (error) { /* не запомнится */ }
    apply(next);
  });
  window.addEventListener("storage", (e) => { if (e.key === "sm-theme" && e.newValue) apply(e.newValue); });
  label();
  return styleUrl();
}

// Роль из портала. Отдельный запуск без портала (свой пароль) — правка разрешена, как раньше.
async function loadRole() {
  try {
    const r = await fetch("/api/me", { credentials: "same-origin" });
    if (r.status === 404) return true;
    if (!r.ok) return false;
    return (await r.json()).role === "admin";
  } catch (error) {
    return true;
  }
}

async function start() {
  const [meta, page, canEdit] = await Promise.all([api("api/meta"), api("api/plots?offset=0&limit=500"), loadRole()]);
  GEOS = Object.fromEntries((meta.geos || []).map((geo) => [geo.value, geo]));
  state.plots = page.items;
  state.plotsTotal = page.total;
  state.canEdit = canEdit;
  if (!canEdit) $("only-review").closest("label").hidden = true;
  map = new maplibregl.Map({ container: "map", style: setupThemeToggle(meta), center: [37.62, 55.75], zoom: 10.3 });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  map.on("style.load", russianLabels);
  map.on("moveend", drawMarkers);
  buildFilters();
  render();
  loadRemaining(page.items.length);
}

function mergePlots(items) {
  const known = new Set(state.plots.map((plot) => plot.id));
  state.plots.push(...items.filter((plot) => !known.has(plot.id)));
}

async function ensureGeoLoaded(geo) {
  if (state.loadedGeos.has(geo)) return;
  let offset = 0;
  while (true) {
    const page = await api(`api/plots?geo=${encodeURIComponent(geo)}&offset=${offset}&limit=1000`);
    mergePlots(page.items);
    offset += page.items.length;
    if (!page.items.length || offset >= page.total) break;
  }
  state.loadedGeos.add(geo);
}

async function loadRemaining(offset) {
  while (offset < state.plotsTotal) {
    const page = await api(`api/plots?offset=${offset}&limit=500`);
    if (!page.items.length) break;
    mergePlots(page.items);
    offset += page.items.length;
    render();
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
}

start().catch((error) => {
  $("counter").textContent = `Не удалось загрузить данные: ${error.message}`;
});
