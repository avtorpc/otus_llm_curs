const chatPanel = document.querySelector("#catalog-chat");
const chatLauncher = document.querySelector("#chat-launcher");
const chatResize = document.querySelector("#chat-resize");
const searchStrategyButton = document.querySelector("#chat-search-strategy");
const toggleAllTurns = document.querySelector("#chat-toggle-all");
const composer = document.querySelector("#composer");
const fields = document.querySelector("#draft-fields");
const textField = document.querySelector("#chat-text");
const sendButton = document.querySelector("#chat-send");
const conversation = document.querySelector("#conversation");
const emptyChat = document.querySelector("#chat-empty");
const draftAttachments = document.querySelector("#attachments");
const statusMessage = document.querySelector("#chat-status");
const attachments = new Map();
const types = {
  image: {label: "Фото", extensions: /\.(avif|gif|heic|heif|jpe?g|png|webp)$/i},
  audio: {label: "Аудио", extensions: /\.(aac|flac|m4a|mp3|ogg|opus|wav|webm)$/i},
};
let sending = false;
let loadingHistory = false;
let historyLoaded = false;
let draftRequestId;
const searchStrategies = [
  ["cascade", "Каскадный поиск"],
  ["parallel", "Параллельный поиск"],
];
const searchStrategyStorageKey = "flooring-chat-search-strategy";
let searchStrategyIndex = 0;
const chatTurns = new Map();
let chatDrag;

try {
  const saved = localStorage.getItem(searchStrategyStorageKey);
  searchStrategyIndex = Math.max(0, searchStrategies.findIndex(([id]) => id === saved));
} catch {
  // Storage may be disabled in the browser.
}
searchStrategyButton.textContent = searchStrategies[searchStrategyIndex][1];
searchStrategyButton.addEventListener("click", () => {
  searchStrategyIndex = (searchStrategyIndex + 1) % searchStrategies.length;
  const [id, label] = searchStrategies[searchStrategyIndex];
  searchStrategyButton.textContent = label;
  try {
    localStorage.setItem(searchStrategyStorageKey, id);
  } catch {
    // The current selection still applies to this page.
  }
  draftRequestId = undefined;
});

function chatHeightBounds() {
  const {minHeight, maxHeight} = getComputedStyle(chatPanel);
  return {min: parseFloat(minHeight), max: parseFloat(maxHeight)};
}

function updateChatResize() {
  if (!chatPanel.open) return;
  const {min, max} = chatHeightBounds();
  const height = Math.round(chatPanel.getBoundingClientRect().height);
  chatResize.setAttribute("aria-valuemin", Math.round(min));
  chatResize.setAttribute("aria-valuemax", Math.round(max));
  chatResize.setAttribute("aria-valuenow", height);
  chatResize.setAttribute("aria-valuetext", `${height} пикселей`);
}

function resizeChat(height) {
  const {min, max} = chatHeightBounds();
  const wasAtBottom = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight <= 2;
  chatPanel.style.height = `${Math.min(max, Math.max(min, height))}px`;
  if (wasAtBottom) conversation.scrollTop = conversation.scrollHeight;
  updateChatResize();
}

chatResize.addEventListener("pointerdown", event => {
  if (!event.isPrimary || event.button !== 0) return;
  chatDrag = {id: event.pointerId, y: event.clientY, height: chatPanel.getBoundingClientRect().height};
  chatResize.setPointerCapture(event.pointerId);
});
chatResize.addEventListener("pointermove", event => {
  if (chatDrag && chatDrag.id === event.pointerId) {
    resizeChat(chatDrag.height + chatDrag.y - event.clientY);
  }
});
chatResize.addEventListener("lostpointercapture", () => { chatDrag = undefined; });
chatResize.addEventListener("keydown", event => {
  const {min, max} = chatHeightBounds();
  const height = chatPanel.getBoundingClientRect().height;
  const heights = {ArrowUp: height + 32, ArrowDown: height - 32, Home: min, End: max};
  if (!Object.hasOwn(heights, event.key)) return;
  event.preventDefault();
  resizeChat(heights[event.key]);
});
window.addEventListener("resize", updateChatResize);

function openChat() {
  if (chatPanel.open) return;
  chatPanel.show();
  updateChatResize();
  chatLauncher.setAttribute("aria-expanded", "true");
  const focusTarget = sending ? document.querySelector("#chat-close") : textField;
  focusTarget.focus({preventScroll: true});
  loadHistory();
}

chatLauncher.addEventListener("click", openChat);
chatPanel.addEventListener("close", () => {
  chatLauncher.setAttribute("aria-expanded", "false");
  if (chatPanel.returnValue !== "catalog") chatLauncher.focus({preventScroll: true});
  chatPanel.returnValue = "";
});
chatPanel.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    event.preventDefault();
    chatPanel.close();
  }
});

const chatUrl = new URL(window.location.href);
if (chatUrl.searchParams.get("chat") === "open") {
  openChat();
  chatUrl.searchParams.delete("chat");
  window.history.replaceState(window.history.state, "", chatUrl);
}

function showStatus(message, error = false) {
  statusMessage.hidden = !message;
  statusMessage.textContent = message;
  statusMessage.classList.toggle("error", error);
}

function updateSend() {
  sendButton.disabled = sending || loadingHistory || (!textField.value.trim() && !attachments.size);
}

function removeFile(kind) {
  const selection = attachments.get(kind);
  if (selection) URL.revokeObjectURL(selection.preview);
  attachments.delete(kind);
}

function attachmentView(kind, selection, editable) {
  const row = document.createElement("div");
  row.className = "attachment";
  const name = document.createElement("span");
  const filename = editable ? selection.file.name : selection.filename;
  const preview = editable ? selection.preview : selection.url;
  name.textContent = `${types[kind].label} · ${filename}`;

  if (kind === "image") {
    const image = document.createElement("img");
    image.alt = "";
    image.src = preview;
    row.append(image, name);
  } else {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "metadata";
    audio.src = preview;
    audio.setAttribute("aria-label", filename);
    row.append(name, audio);
  }

  if (editable) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "×";
    remove.setAttribute("aria-label", `Убрать ${filename}`);
    remove.addEventListener("click", () => {
      removeFile(kind);
      draftRequestId = undefined;
      renderDraft();
      composer.querySelector(`[data-pick="${kind}"]`).focus();
    });
    row.append(remove);
  }
  return row;
}

function renderDraft() {
  draftAttachments.replaceChildren(...Array.from(attachments, ([kind, selection]) => attachmentView(kind, selection, true)));
  draftAttachments.hidden = attachments.size === 0;
  updateSend();
}

function renderMessage({text, attachments: messageAttachments = [], role, sources = []}) {
  const assistant = role === "assistant";
  const message = document.createElement("article");
  message.className = assistant ? "message assistant" : "message";
  message.setAttribute("aria-label", assistant ? "Ответ" : "Ваше сообщение");
  if (text) {
    const paragraph = document.createElement("p");
    paragraph.textContent = text;
    message.append(paragraph);
  }
  if (messageAttachments.length) {
    const group = document.createElement("div");
    group.className = "attachments";
    group.append(...messageAttachments.map(selection => attachmentView(selection.kind, selection, false)));
    message.append(group);
  }
  if (sources.length) {
    const section = document.createElement("details");
    section.className = "message-sources";
    const heading = document.createElement("summary");
    heading.textContent = "Источники";
    const list = document.createElement("ul");
    const shownSources = new Set();
    for (const source of sources) {
      const label = source.kind === "book" ? `${source.title} · ${source.filename}, стр. ${source.page}`
        : source.art ? `${source.title} · артикул ${source.art}` : source.title;
      const catalogId = source.kind === "catalog" && source.razdel_id;
      const key = catalogId ? `catalog:${catalogId}` : label;
      if (shownSources.has(key)) continue;
      shownSources.add(key);
      const item = document.createElement("li");
      if (catalogId) {
        const link = document.createElement("a");
        link.href = `/catalog/#razdel_${encodeURIComponent(catalogId)}`;
        link.textContent = label;
        link.addEventListener("click", event => {
          if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          chatPanel.close("catalog");
          if (window.location.hash === link.hash) openCatalogAnchor();
          else window.location.hash = link.hash;
        });
        item.append(link);
      } else {
        item.textContent = label;
      }
      list.append(item);
    }
    section.append(heading, list);
    message.append(section);
  }
  return message;
}

function updateTurnsToggle() {
  const anyOpen = Array.from(chatTurns.values()).some(turn => turn.open);
  toggleAllTurns.disabled = chatTurns.size === 0;
  toggleAllTurns.textContent = anyOpen ? "Свернуть все" : "Развернуть все";
}

toggleAllTurns.addEventListener("click", () => {
  const open = !Array.from(chatTurns.values()).some(turn => turn.open);
  for (const turn of chatTurns.values()) turn.open = open;
  updateTurnsToggle();
});

function renderTurn(question, answer, open = false) {
  const id = question ? question.id : answer.id;
  const turn = document.createElement("details");
  turn.className = "chat-turn";
  turn.open = open;
  turn.addEventListener("toggle", updateTurnsToggle);

  const questionText = question ? question.text.trim() : "";
  const files = question && question.attachments ? question.attachments : [];
  const title = questionText || files.map(file => types[file.kind].label).join(" и ")
    || (question ? "Сообщение" : "Ответ");
  const summary = document.createElement("summary");
  const preview = document.createElement("span");
  preview.className = "chat-turn-preview";
  preview.textContent = questionText || (answer && answer.text) || title;
  const fullTitle = document.createElement("span");
  fullTitle.className = "chat-turn-question";
  fullTitle.textContent = title;
  summary.append(preview, fullTitle);

  const body = document.createElement("div");
  body.className = "chat-turn-body";
  if (files.length) body.append(renderMessage({...question, text: ""}));
  if (answer) {
    body.append(renderMessage(answer));
  } else {
    const pending = document.createElement("p");
    pending.className = "chat-turn-unanswered";
    pending.textContent = "Ответ ещё не получен.";
    body.append(pending);
  }
  turn.append(summary, body);

  const previous = chatTurns.get(id);
  if (previous) previous.replaceWith(turn);
  else conversation.append(turn);
  chatTurns.set(id, turn);
  emptyChat.hidden = true;
  return turn;
}

function renderHistory(messages) {
  const questionIds = new Set(messages.filter(message => message.role === "user").map(message => message.id));
  const replies = new Map(messages.filter(message => questionIds.has(message.reply_to_message_id))
    .map(message => [message.reply_to_message_id, message]));
  for (const message of messages) {
    if (message.role === "user") renderTurn(message, replies.get(message.id));
    else if (!questionIds.has(message.reply_to_message_id)) renderTurn(null, message);
  }
  updateTurnsToggle();
  conversation.scrollTop = conversation.scrollHeight;
}

async function loadHistory() {
  if (loadingHistory || historyLoaded || sending) return;
  loadingHistory = true;
  updateSend();
  showStatus("Загружаем историю…");
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch("/api/chat/history", {cache: "no-store", signal: controller.signal});
    if (!response.ok) throw new Error("История недоступна");
    const result = await response.json();
    renderHistory(result.messages);
    historyLoaded = true;
    showStatus("");
  } catch {
    showStatus("Не удалось загрузить историю. Откройте чат ещё раз, чтобы повторить.", true);
  } finally {
    window.clearTimeout(timeout);
    loadingHistory = false;
    updateSend();
  }
}

for (const [kind, type] of Object.entries(types)) {
  const input = composer.elements.namedItem(kind);
  composer.querySelector(`[data-pick="${kind}"]`).addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    if (!file.size || (!file.type.startsWith(`${kind}/`) && !type.extensions.test(file.name))) {
      showStatus(kind === "image" ? "Выберите файл изображения." : "Выберите звуковой файл.", true);
      return;
    }
    removeFile(kind);
    attachments.set(kind, {file, preview: URL.createObjectURL(file)});
    draftRequestId = undefined;
    showStatus("");
    renderDraft();
  });
}

textField.addEventListener("input", () => {
  draftRequestId = undefined;
  updateSend();
});
composer.addEventListener("submit", async event => {
  event.preventDefault();
  const text = textField.value.trim();
  if (sending || loadingHistory || (!text && !attachments.size)) return;

  const pending = Array.from(attachments);
  const body = new FormData();
  if (text) body.append("text", text);
  body.append("search_strategy", searchStrategies[searchStrategyIndex][0]);
  for (const [kind, selection] of pending) body.append(kind, selection.file);
  if (!draftRequestId) draftRequestId = crypto.randomUUID();

  sending = true;
  searchStrategyButton.disabled = true;
  fields.disabled = true;
  updateSend();
  showStatus("Отправляем запрос…");
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 120000);
  try {
    const response = await fetch(composer.action, {method: "POST", body, signal: controller.signal,
      headers: {"X-Chat-Request-Id": draftRequestId}});
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      const message = response.status === 413 ? "Размер вложений превышает лимит сервера."
        : typeof error.detail === "string" ? error.detail : "Не удалось отправить запрос.";
      showStatus(`${message} Черновик сохранён.`, true);
      return;
    }
    const reply = await response.json();
    const turn = renderTurn(reply.message, reply.assistant, true);
    updateTurnsToggle();
    turn.scrollIntoView({block: "start"});
    for (const [kind] of pending) removeFile(kind);
    textField.value = "";
    draftRequestId = undefined;
    renderDraft();
    showStatus("");
  } catch (problem) {
    const message = problem.name === "AbortError" ? "Сервер не ответил вовремя." : "Не удалось получить ответ от сервера.";
    showStatus(`${message} Черновик сохранён.`, true);
  } finally {
    window.clearTimeout(timeout);
    sending = false;
    searchStrategyButton.disabled = false;
    fields.disabled = false;
    updateSend();
    if (chatPanel.open && composer.contains(document.activeElement)) textField.focus({preventScroll: true});
  }
});
