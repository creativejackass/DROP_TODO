(() => {
  const formatBytes = (value) => {
    let size = Number(value || 0);
    for (const unit of ["B", "KB", "MB", "GB"]) {
      if (size < 1024 || unit === "GB") {
        return unit === "B" ? `${Math.round(size)} B` : `${size.toFixed(1)} ${unit}`;
      }
      size /= 1024;
    }
    return `${size.toFixed(1)} GB`;
  };

  for (const button of document.querySelectorAll(".tab-button[data-target]")) {
    button.addEventListener("click", () => {
      const target = document.getElementById(button.dataset.target);
      if (!target) return;
      const group = button.closest(".panel") || document;
      for (const peer of group.querySelectorAll(".tab-button[data-target]")) peer.classList.remove("active");
      for (const view of group.querySelectorAll("#share-gallery-view, #share-tree-view")) view.classList.add("hidden");
      button.classList.add("active");
      target.classList.remove("hidden");
    });
  }

  const selected = new Set();
  const checkboxes = Array.from(document.querySelectorAll(".file-select-input[data-file-id]"));
  const selectedButton = document.getElementById("download-selected");
  const selectedForm = document.getElementById("selected-zip-form");
  const selectedFields = document.getElementById("selected-zip-fields");
  const selectionSummary = document.getElementById("selection-summary");
  const selectAllButton = document.getElementById("select-all-files");
  const clearButton = document.getElementById("clear-selected-files");

  const uniqueFiles = () => {
    const files = new Map();
    for (const input of checkboxes) {
      if (!files.has(input.dataset.fileId)) {
        files.set(input.dataset.fileId, Number(input.dataset.fileSize || 0));
      }
    }
    return files;
  };

  const syncSelection = () => {
    for (const input of checkboxes) {
      input.checked = selected.has(input.dataset.fileId);
    }
    const files = uniqueFiles();
    let totalSize = 0;
    for (const fileId of selected) totalSize += files.get(fileId) || 0;
    const count = selected.size;
    if (selectedButton) selectedButton.disabled = count === 0;
    if (selectionSummary) {
      selectionSummary.textContent = count === 0
        ? "No files selected"
        : `${count} selected, ${formatBytes(totalSize)}`;
    }
  };

  for (const input of checkboxes) {
    input.addEventListener("click", (event) => event.stopPropagation());
    input.addEventListener("change", () => {
      if (input.checked) selected.add(input.dataset.fileId);
      else selected.delete(input.dataset.fileId);
      syncSelection();
    });
  }

  selectAllButton?.addEventListener("click", () => {
    for (const fileId of uniqueFiles().keys()) selected.add(fileId);
    syncSelection();
  });

  clearButton?.addEventListener("click", () => {
    selected.clear();
    syncSelection();
  });

  selectedForm?.addEventListener("submit", (event) => {
    if (!selected.size) {
      event.preventDefault();
      return;
    }
    selectedFields.replaceChildren();
    for (const fileId of selected) {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "file_ids";
      input.value = fileId;
      selectedFields.appendChild(input);
    }
  });

  syncSelection();

  const lightbox = document.getElementById("media-lightbox");
  const stage = document.getElementById("lightbox-stage");
  const nameEl = document.getElementById("lightbox-name");
  const pathEl = document.getElementById("lightbox-path");
  const sizeEl = document.getElementById("lightbox-size");
  const downloadEl = document.getElementById("lightbox-download");
  const mediaItems = Array.from(document.querySelectorAll(".share-file-card"))
    .filter((card) => card.dataset.previewKind === "image" || card.dataset.previewKind === "video")
    .map((card) => ({
      id: card.dataset.fileId,
      name: card.dataset.fileName || "",
      path: card.dataset.filePath || "",
      size: card.dataset.sizeLabel || formatBytes(card.dataset.fileSize),
      kind: card.dataset.previewKind,
      previewUrl: card.dataset.previewUrl,
      downloadUrl: card.dataset.downloadUrl,
    }));
  let lightboxIndex = -1;
  let touchStartX = 0;

  const stopMedia = () => {
    const media = stage?.querySelector("video");
    if (media) media.pause();
  };

  const renderLightbox = () => {
    if (!stage || lightboxIndex < 0) return;
    const item = mediaItems[lightboxIndex];
    stopMedia();
    stage.replaceChildren();
    const media = document.createElement(item.kind === "video" ? "video" : "img");
    media.src = item.previewUrl;
    if (item.kind === "video") {
      media.controls = true;
      media.autoplay = true;
    } else {
      media.alt = item.name;
      media.decoding = "async";
      media.loading = "eager";
      media.onerror = () => {
        const fallback = document.createElement("div");
        fallback.className = "lightbox-error";
        fallback.textContent = "Preview failed. Download file.";
        stage.replaceChildren(fallback);
      };
    }
    stage.appendChild(media);
    if (nameEl) nameEl.textContent = item.name;
    if (pathEl) pathEl.textContent = item.path;
    if (sizeEl) sizeEl.textContent = item.size;
    if (downloadEl) downloadEl.href = item.downloadUrl;
  };

  const openLightbox = (fileId) => {
    const index = mediaItems.findIndex((item) => item.id === fileId);
    if (index < 0 || !lightbox) return;
    lightboxIndex = index;
    lightbox.classList.remove("hidden");
    lightbox.setAttribute("aria-hidden", "false");
    document.body.classList.add("lightbox-open");
    renderLightbox();
  };

  const closeLightbox = () => {
    if (!lightbox) return;
    stopMedia();
    lightbox.classList.add("hidden");
    lightbox.setAttribute("aria-hidden", "true");
    document.body.classList.remove("lightbox-open");
    lightboxIndex = -1;
  };

  const moveLightbox = (direction) => {
    if (lightboxIndex < 0 || !mediaItems.length) return;
    lightboxIndex = (lightboxIndex + direction + mediaItems.length) % mediaItems.length;
    renderLightbox();
  };

  for (const card of document.querySelectorAll(".share-file-card")) {
    const open = () => openLightbox(card.dataset.fileId);
    card.addEventListener("dblclick", (event) => {
      if (event.target.closest("a, button, input, label, audio, iframe")) return;
      open();
    });
    const media = card.querySelector(".preview-open");
    media?.addEventListener("click", (event) => {
      if (event.target.closest("video[controls]")) return;
      open();
    });
    media?.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      open();
    });
  }

  for (const close of document.querySelectorAll("[data-lightbox-close]")) {
    close.addEventListener("click", closeLightbox);
  }
  document.querySelector("[data-lightbox-prev]")?.addEventListener("click", () => moveLightbox(-1));
  document.querySelector("[data-lightbox-next]")?.addEventListener("click", () => moveLightbox(1));

  document.addEventListener("keydown", (event) => {
    if (lightboxIndex < 0) return;
    if (event.key === "Escape") closeLightbox();
    if (event.key === "ArrowLeft") moveLightbox(-1);
    if (event.key === "ArrowRight") moveLightbox(1);
  });

  lightbox?.addEventListener("touchstart", (event) => {
    touchStartX = event.changedTouches[0]?.clientX || 0;
  }, { passive: true });

  lightbox?.addEventListener("touchend", (event) => {
    const delta = (event.changedTouches[0]?.clientX || 0) - touchStartX;
    if (Math.abs(delta) < 40) return;
    moveLightbox(delta > 0 ? -1 : 1);
  }, { passive: true });
})();
