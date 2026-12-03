const dialog = document.querySelector("#gallery-dialog");
const galleryContent = document.querySelector("#gallery-content");
let galleryRequest;

function showGalleryStatus(message) {
  const status = document.createElement("p");
  status.className = "catalog-message";
  status.setAttribute("role", "status");
  status.textContent = message;
  galleryContent.replaceChildren(status);
}

if (typeof dialog.showModal === "function") {
  document.querySelector(".catalog-tree").addEventListener("click", async event => {
    const link = event.target.closest(".gallery-link");
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();

    const controller = new AbortController();
    galleryRequest = controller;
    showGalleryStatus("Загружаем изображения…");
    dialog.showModal();
    dialog.scrollTop = 0;

    const url = new URL(link.href);
    url.searchParams.set("fragment", "true");
    try {
      const response = await fetch(url, {signal: controller.signal});
      if (!response.ok) throw new Error("Ошибка загрузки галереи");
      const html = await response.text();
      if (galleryRequest === controller && dialog.open) galleryContent.innerHTML = html;
    } catch (error) {
      if (!controller.signal.aborted && dialog.open) {
        showGalleryStatus("Не удалось загрузить галерею. Закройте окно и попробуйте ещё раз.");
      }
    }
  });

  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });

  dialog.addEventListener("close", () => {
    if (galleryRequest) galleryRequest.abort();
    galleryRequest = null;
    galleryContent.replaceChildren();
  });
}
