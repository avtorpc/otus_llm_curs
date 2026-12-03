const chatPanel = document.querySelector("#catalog-chat");
const chatLauncher = document.querySelector("#chat-launcher");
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
const shownMessages = new Set();

function openChat() {
  if (chatPanel.open) return;
  chatPanel.show();
  chatLauncher.setAttribute("aria-expanded", "true");
  const focusTarget = sending ? document.querySelector("#chat-close") : textField;
  focusTarget.focus({preventScroll: true});
  loadHistory();
}

chatLauncher.addEventListener("click", openChat);
chatPanel.addEventListener("close", () => {
  chatLauncher.setAttribute("aria-expanded", "false");
  chatLauncher.focus({preventScroll: true});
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

function appendMessage({id, text, attachments: messageAttachments = [], role}) {
  if (id != null && shownMessages.has(id)) return;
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
  emptyChat.hidden = true;
  conversation.append(message);
  if (id != null) shownMessages.add(id);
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
    result.messages.forEach(appendMessage);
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
  for (const [kind, selection] of pending) body.append(kind, selection.file);
  if (!draftRequestId) draftRequestId = crypto.randomUUID();

  sending = true;
  fields.disabled = true;
  updateSend();
  showStatus("Отправляем запрос…");
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 45000);
  try {
    const response = await fetch(composer.action, {method: "POST", body, signal: controller.signal,
      headers: {"X-Chat-Request-Id": draftRequestId}});
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      const message = response.status === 413 ? "Размер вложений превышает лимит сервера."
        : typeof error.detail === "string" && response.status < 500 ? error.detail : "Не удалось отправить запрос.";
      showStatus(`${message} Черновик сохранён.`, true);
      return;
    }
    const reply = await response.json();
    appendMessage(reply.message);
    for (const [kind] of pending) removeFile(kind);
    textField.value = "";
    draftRequestId = undefined;
    renderDraft();
    const answered = typeof reply.answer === "string" && reply.answer.trim();
    if (answered) appendMessage({text: reply.answer, role: "assistant"});
    showStatus(answered ? "" : "Сообщение сохранено. Поиск пока не подключён.");
  } catch (problem) {
    const message = problem.name === "AbortError" ? "Сервер не ответил вовремя." : "Не удалось получить ответ от сервера.";
    showStatus(`${message} Черновик сохранён.`, true);
  } finally {
    window.clearTimeout(timeout);
    sending = false;
    fields.disabled = false;
    updateSend();
    if (chatPanel.open && chatPanel.contains(document.activeElement)) textField.focus({preventScroll: true});
  }
});
