const api = "/api/admin/catalog/imports";
const button = document.querySelector("#import");
const error = document.querySelector("#error");
const status = document.querySelector("#status");
const activeTable = document.querySelector("#active-table");
const journal = document.querySelector("#events");
const summary = document.querySelector("#summary");
const labels = {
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

function node(tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

function render(job) {
  status.textContent = job ? `${labels[job.status]} · Задание №${job.id}` : "Импорт ещё не запускался";
  journal.replaceChildren(...((job && job.events) || []).map(event => {
    const time = new Date(event.time).toLocaleTimeString("ru-RU");
    return node("li", `${time} · ${event.message}`);
  }));
  summary.hidden = !(job && job.summary);
  if (summary.hidden) return;

  document.querySelector("#metrics").replaceChildren(...Object.entries(metrics).flatMap(([key, label]) => [
    node("dt", label), node("dd", job.summary[key].toLocaleString("ru-RU")),
  ]));
  document.querySelector("#offers").replaceChildren(...job.summary.items_per_offer.map(offer => {
    const row = document.createElement("tr");
    row.append(node("td", offer.id), node("td", offer.name), node("td", offer.items));
    return row;
  }));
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

async function refresh() {
  let busy = false;
  try {
    const {job, active_table} = await request(`${api}/latest`);
    activeTable.textContent = active_table || "—";
    if (JSON.stringify(job) !== JSON.stringify(lastJob)) render(job);
    lastJob = job;
    busy = Boolean(job && ["queued", "running"].includes(job.status));
    const message = (job && job.error) || "";
    error.hidden = !message;
    error.textContent = message;
    button.disabled = busy;
  } catch (problem) {
    error.textContent = problem.message;
    error.hidden = false;
  }
  return busy;
}

async function poll() {
  const busy = await refresh();
  window.setTimeout(poll, busy ? 1000 : 3000);
}

button.addEventListener("click", async () => {
  button.disabled = true;
  try {
    const job = await request(api, {method: "POST", headers: {"X-Catalog-Action": "import"}});
    render(job);
    await refresh();
  } catch (problem) {
    error.textContent = problem.message;
    error.hidden = false;
    button.disabled = false;
  }
});

poll();
