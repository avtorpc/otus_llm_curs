const api = "/api/admin/catalog/imports";
const button = document.querySelector("#import");
const error = document.querySelector("#error");
const requestError = document.querySelector("#request-error");
const importStatus = document.querySelector("#status");
const activeTable = document.querySelector("#active-table");
const journal = document.querySelector("#events");
const journalStatus = document.querySelector("#journal-status");
const summary = document.querySelector("#summary");
const summaryStatus = document.querySelector("#summary-status");
const summaryMetrics = document.querySelector("#metrics");
const offers = document.querySelector("#offers");
const indexStatus = document.querySelector("#index-status");
const indexError = document.querySelector("#index-error");
const indexMetrics = document.querySelector("#index-metrics");
const retryIndex = document.querySelector("#retry-index");
const labels = {
  starting: "Запускаем импорт…",
  queued: "Импорт в очереди",
  running: "Импорт выполняется",
  succeeded: "Импорт завершён",
  failed: "Не удалось завершить импорт",
};
const metrics = {
  sections: "Разделы",
  offers: "Торговые предложения",
  items_linked: "Товары в торговых предложениях",
  offer_images_missing: "Ненайденные изображения предложений",
  offers_with_placeholder: "Предложения с заглушкой",
  items: "Товары",
  item_images_missing: "Ненайденные изображения товаров",
  items_with_placeholder: "Товары с заглушкой",
  items_unlinked: "Товары без торгового предложения",
};
let lastJob;
let lastSnapshot;
let pollTimer;
let pollGeneration = 0;
let actionPending = false;
let actionError = "";
const indexPhases = {sources: "Читаем каталог и фотографии", parse_book: "Разбираем техническую книгу",
  book: "Индексируем книгу", catalog: "Индексируем товары", images: "Индексируем фотографии",
  publish: "Переключаем поисковый комплект"};
const indexLabels = {queued: "Индексация в очереди", running: "Индексация выполняется",
  succeeded: "Индексация завершена", failed: "Не удалось завершить индексацию", superseded: "Есть более новый каталог"};
const indexMetricLabels = {catalog_points: "Записи каталога", image_points: "Уникальные изображения",
  images_missing: "Привязанные файлы, отсутствующие на диске", book_pages: "Страницы книги",
  book_tables: "Извлечённые таблицы", book_chunks: "Фрагменты книги", embedding_cache_hits: "Векторы из кеша"};

function node(tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

function setStatus(element, message, loading) {
  element.textContent = message;
  element.classList.toggle("is-loading", Boolean(loading));
}

function showError(element, message) {
  element.textContent = message || "";
  element.hidden = !message;
}

function showTable(element, name) {
  element.textContent = name || "";
  element.parentElement.hidden = !name;
}

function renderImport(job, busy) {
  const label = job ? labels[job.status] : "Импорт ещё не запускался";
  setStatus(importStatus, job && job.id ? `${label} · Задание №${job.id}` : label, busy);
  showError(error, job && job.error);
  const results = job && job.status === "succeeded" && job.summary;
  showTable(activeTable, results && results.active_table);
  journal.replaceChildren(...((job && job.events) || []).map(event => {
    const time = new Date(event.time).toLocaleTimeString("ru-RU");
    return node("li", `${time} · ${event.message}`);
  }));
  journalStatus.hidden = !busy && journal.childElementCount > 0;
  setStatus(journalStatus, busy ? "Ожидаем следующие записи…" : "В журнале пока нет записей.", busy);
  summary.hidden = !results;
  summaryStatus.hidden = Boolean(results);
  setStatus(summaryStatus, busy ? "Итоги появятся после импорта…" : "Итоги импорта недоступны.", busy);
  if (!results) {
    summaryMetrics.replaceChildren();
    offers.replaceChildren();
    summary.querySelector("details").open = false;
    return;
  }

  summaryMetrics.replaceChildren(...Object.entries(metrics).flatMap(([key, metricLabel]) => [
    node("dt", metricLabel), node("dd", results[key].toLocaleString("ru-RU")),
  ]));
  offers.replaceChildren(...results.items_per_offer.map(offer => {
    const row = document.createElement("tr");
    row.append(node("td", offer.id), node("td", offer.name), node("td", offer.items));
    return row;
  }));
}

function renderIndex(importJob, indexJob, bundle, importing) {
  const job = importJob && indexJob && indexJob.catalog_job_id === importJob.id ? indexJob : null;
  const waiting = importing || Boolean(importJob && importJob.status === "succeeded" && !job);
  const busy = waiting || Boolean(job && ["queued", "running"].includes(job.status));
  let label = "Индексация ещё не запускалась";
  if (job) {
    const phase = job.status === "running" && indexPhases[job.phase];
    const progress = phase && job.total != null ? ` · ${job.processed} из ${job.total}` : "";
    label = `${phase || indexLabels[job.status]}${progress}`;
  } else if (waiting) {
    label = importing ? "Ожидаем завершения импорта…" : "Готовим индексацию…";
  } else if (importJob && importJob.status === "failed") {
    label = "Индексация не запущена из-за ошибки импорта";
  }
  setStatus(indexStatus, label, busy);
  const done = job && job.status === "succeeded";
  showTable(document.querySelector("#search-table"), done && bundle && bundle.catalog_table_name);
  showError(indexError, job && job.error);
  retryIndex.hidden = !job || job.status !== "failed";
  const counters = done && job.summary;
  indexMetrics.hidden = !counters;
  indexMetrics.replaceChildren(...(counters ? Object.entries(indexMetricLabels).flatMap(([key, metricLabel]) => [
    node("dt", metricLabel), node("dd", counters[key].toLocaleString("ru-RU")),
  ]) : []));
  return busy;
}

function renderSnapshot(snapshot) {
  const {job, index_job, search_bundle} = snapshot;
  const importing = Boolean(job && ["starting", "queued", "running"].includes(job.status));
  if (JSON.stringify(job) !== JSON.stringify(lastJob)) renderImport(job, importing);
  lastJob = job;
  lastSnapshot = snapshot;
  button.disabled = importing || actionPending;
  return renderIndex(job, index_job, search_bundle, importing) || importing;
}

async function request(url, options = {}) {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 10000);
  let response;
  try {
    response = await fetch(url, {cache: "no-store", ...options, signal: controller.signal});
  } catch (problem) {
    if (problem.name === "AbortError") throw new Error("Сервер не ответил вовремя. Повторяем проверку состояния.");
    throw problem;
  } finally {
    window.clearTimeout(timeout);
  }
  if (!response.ok) {
    if (response.status === 401) window.location.replace("/admin/");
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || `Ошибка запроса (${response.status})`);
  }
  return response.json();
}

function schedulePoll(delay) {
  window.clearTimeout(pollTimer);
  pollTimer = window.setTimeout(poll, delay);
}

async function poll() {
  const generation = ++pollGeneration;
  let busy = true;
  try {
    const snapshot = await request(`${api}/latest`);
    if (generation !== pollGeneration) return;
    busy = renderSnapshot(snapshot);
    showError(requestError, actionError);
  } catch (problem) {
    if (generation !== pollGeneration) return;
    showError(requestError, problem.message);
  }
  schedulePoll(busy ? 1000 : 3000);
}

async function runAction(url, action, pendingState) {
  if (actionPending) return;
  actionPending = true;
  actionError = "";
  ++pollGeneration;
  window.clearTimeout(pollTimer);
  showError(requestError, "");
  renderSnapshot(pendingState);
  try {
    await request(url, {method: "POST", headers: {"X-Catalog-Action": action}});
  } catch (problem) {
    actionError = problem.message;
    showError(requestError, actionError);
  } finally {
    actionPending = false;
    schedulePoll(0);
  }
}

button.addEventListener("click", () => {
  runAction(api, "import", {job: {status: "starting"}});
});

retryIndex.addEventListener("click", () => {
  runAction("/api/admin/catalog/search/retry", "retry-index", {
    ...lastSnapshot, index_job: {...lastSnapshot.index_job, status: "queued", error: null},
  });
});
poll();
