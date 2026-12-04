const catalogAnchorStatus = document.querySelector("#catalog-anchor-status");
let selectedCatalogNode;

function openCatalogAnchor() {
  if (selectedCatalogNode) selectedCatalogNode.classList.remove("catalog-selection");
  selectedCatalogNode = undefined;
  catalogAnchorStatus.hidden = true;
  const fragment = window.location.hash.slice(1);
  if (!fragment.startsWith("razdel_")) return;

  let node;
  try {
    node = document.getElementById(decodeURIComponent(fragment));
  } catch {
    // A malformed URL fragment cannot identify a catalog position.
  }
  if (!node || !node.matches(".catalog-tree li[data-id]")) {
    catalogAnchorStatus.textContent = "Позиция не найдена в текущем каталоге.";
    catalogAnchorStatus.hidden = false;
    catalogAnchorStatus.scrollIntoView({block: "nearest"});
    return;
  }

  for (let parent = node.parentElement; parent; parent = parent.parentElement) {
    if (parent instanceof HTMLDetailsElement) parent.open = true;
  }
  const branch = node.querySelector(":scope > details");
  if (branch) branch.open = true;

  selectedCatalogNode = node;
  node.classList.add("catalog-selection");
  const label = branch ? branch.querySelector(":scope > summary") : node;
  if (label === node) label.tabIndex = -1;
  label.focus({preventScroll: true});
  label.scrollIntoView({block: "center"});
}

window.addEventListener("hashchange", openCatalogAnchor);
openCatalogAnchor();
