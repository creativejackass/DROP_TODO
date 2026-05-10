(() => {
  const root = document.getElementById("upload-app");
  if (!root) return;

  const csrf = root.dataset.csrf;
  const inviteToken = root.dataset.invite || "";
  const form = document.getElementById("upload-form");
  const dropZone = document.getElementById("drop-zone");
  const fileInput = document.getElementById("file-input");
  const folderInput = document.getElementById("folder-input");
  const fileSummary = document.getElementById("file-summary");
  const expiryBadge = document.getElementById("expiry-badge");
  const expiryDays = document.getElementById("expiry-days");
  const sharePassword = document.getElementById("share-password");
  const uploadButton = document.getElementById("upload-button");
  const progressPanel = document.getElementById("progress-panel");
  const progressLabel = document.getElementById("progress-label");
  const progressPercent = document.getElementById("progress-percent");
  const progressBar = document.getElementById("progress-bar");
  const uploadSpeed = document.getElementById("upload-speed");
  const cancelUpload = document.getElementById("cancel-upload");
  const resultPanel = document.getElementById("result-panel");
  const shareLink = document.getElementById("share-link");
  const copyLink = document.getElementById("copy-link");
  const uploadAnother = document.getElementById("upload-another");
  const selectedPanel = document.getElementById("selected-files-panel");
  const galleryView = document.getElementById("gallery-view");
  const treeView = document.getElementById("tree-view");
  const pendingKey = "drop-todo-pending-upload";
  const lastUploadKey = "drop-todo-last-upload";
  const uploadConcurrency = 4;
  const galleryPreviewLimit = 60;

  let selectedItems = [];
  let currentController = null;
  let uploadStartedAt = 0;
  let uploadSpeedBaseBytes = 0;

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

  const formatSpeed = (bytesPerSecond) => `${formatBytes(bytesPerSecond)}/s`;

  const cleanPath = (value) => String(value || "").replaceAll("\\", "/").replace(/^\/+/, "") || "download";

  const extension = (name) => {
    const match = String(name || "").toLowerCase().match(/\.([a-z0-9]+)$/);
    return match ? match[1] : "";
  };

  const previewKind = (file) => {
    const ext = extension(file.name);
    if (file.type.startsWith("image/") && file.type !== "image/svg+xml") return "image";
    if (file.type.startsWith("video/")) return "video";
    if (file.type.startsWith("audio/")) return "audio";
    if (file.type === "application/pdf" || ext === "pdf") return "pdf";
    if (["png", "jpg", "jpeg", "gif", "webp", "bmp", "avif"].includes(ext)) return "image";
    if (["mp4", "webm", "mov", "m4v"].includes(ext)) return "video";
    if (["mp3", "wav", "ogg", "m4a", "flac"].includes(ext)) return "audio";
    return "file";
  };

  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const setProgress = (label, sent, total) => {
    const pct = total > 0 ? Math.floor((sent / total) * 100) : 0;
    progressLabel.textContent = label;
    progressPercent.textContent = `${Math.min(100, pct)}%`;
    progressBar.style.width = `${Math.min(100, pct)}%`;
    if (uploadStartedAt && uploadSpeed) {
      const elapsed = Math.max((performance.now() - uploadStartedAt) / 1000, 0.001);
      const sessionBytes = Math.max(0, sent - uploadSpeedBaseBytes);
      uploadSpeed.textContent = `Speed: ${formatSpeed(sessionBytes / elapsed)}`;
    }
  };

  const updateExpiryBadge = () => {
    if (!expiryBadge) return;
    const days = Math.max(1, Math.min(Number(root.dataset.maxExpiry || 10), Number(expiryDays.value || root.dataset.defaultExpiry)));
    expiryBadge.textContent = `Files will expire in ${days} day${days === 1 ? "" : "s"}`;
  };

  const updateFileSummary = () => {
    if (!selectedItems.length) {
      fileSummary.textContent = "No files selected";
      selectedPanel.classList.add("hidden");
      return;
    }
    const total = selectedItems.reduce((sum, item) => sum + item.file.size, 0);
    const names = selectedItems.slice(0, 3).map((item) => item.path).join(", ");
    const more = selectedItems.length > 3 ? ` +${selectedItems.length - 3} more` : "";
    fileSummary.textContent = `${selectedItems.length} file${selectedItems.length === 1 ? "" : "s"} - ${formatBytes(total)} - ${names}${more}`;
    selectedPanel.classList.remove("hidden");
  };

  const renderGallery = () => {
    for (const item of selectedItems) {
      if (item.objectUrl) URL.revokeObjectURL(item.objectUrl);
      delete item.objectUrl;
    }
    galleryView.replaceChildren();
    const visibleItems = selectedItems.slice(0, galleryPreviewLimit);
    visibleItems.forEach((item, index) => {
      const card = make("article", "preview-card");
      const media = make("div", "preview-media");
      const kind = previewKind(item.file);
      const url = URL.createObjectURL(item.file);
      item.objectUrl = url;

      if (kind === "image") {
        const img = make("img");
        img.src = url;
        img.alt = item.file.name;
        media.append(img);
      } else if (kind === "video") {
        const video = make("video");
        video.src = url;
        video.controls = true;
        video.preload = "metadata";
        media.append(video);
      } else if (kind === "audio") {
        media.append(make("div", "file-icon", "AUD"));
        const audio = make("audio");
        audio.src = url;
        audio.controls = true;
        audio.preload = "metadata";
        media.append(audio);
      } else if (kind === "pdf") {
        const frame = make("iframe");
        frame.src = url;
        frame.title = item.file.name;
        media.append(frame);
      } else {
        media.append(make("div", "file-icon", extension(item.file.name).slice(0, 4).toUpperCase() || "FILE"));
      }

      const meta = make("div", "preview-meta");
      meta.append(make("strong", "", item.file.name));
      meta.append(make("span", "", item.path));
      meta.append(make("span", "", formatBytes(item.file.size)));
      if (kind === "file") meta.append(make("span", "muted", "Preview unavailable. Download / open with VLC after upload."));
      const remove = make("button", "secondary remove-file", "Remove");
      remove.type = "button";
      remove.dataset.index = String(index);
      meta.append(remove);
      card.append(media, meta);
      galleryView.append(card);
    });
    if (selectedItems.length > galleryPreviewLimit) {
      const card = make("article", "preview-card preview-more-card");
      const media = make("div", "preview-media");
      media.append(make("div", "file-icon", `+${selectedItems.length - galleryPreviewLimit}`));
      const meta = make("div", "preview-meta");
      meta.append(make("strong", "", `${selectedItems.length - galleryPreviewLimit} more files`));
      meta.append(make("span", "", "Hidden from preview to keep upload page fast. They will still upload."));
      card.append(media, meta);
      galleryView.append(card);
    }
  };

  const renderTree = () => {
    treeView.replaceChildren();
    const seenDirs = new Set();
    const sorted = [...selectedItems].sort((a, b) => a.path.localeCompare(b.path));
    for (const item of sorted) {
      const parts = item.path.split("/").filter(Boolean);
      parts.slice(0, -1).forEach((part, depth) => {
        const key = parts.slice(0, depth + 1).join("/");
        if (seenDirs.has(key)) return;
        seenDirs.add(key);
        const row = make("div", `tree-row tree-dir depth-${Math.min(depth, 6)}`);
        row.append(make("span", "", "DIR"), make("strong", "", part));
        treeView.append(row);
      });
      const row = make("div", `tree-row tree-file depth-${Math.min(parts.length - 1, 6)}`);
      const remove = make("button", "secondary remove-file tree-remove", "Remove");
      remove.type = "button";
      remove.dataset.index = String(selectedItems.indexOf(item));
      row.append(make("span", "", "FILE"), make("strong", "", item.file.name), make("em", "", formatBytes(item.file.size)), remove);
      treeView.append(row);
    }
  };

  const clearObjectUrls = () => {
    for (const item of selectedItems) {
      if (item.objectUrl) URL.revokeObjectURL(item.objectUrl);
    }
  };

  const setSelectedItems = (items) => {
    clearObjectUrls();
    selectedItems = items.filter((item) => item.file && item.file.size > 0).map((item) => ({
      file: item.file,
      path: cleanPath(item.path || item.file.webkitRelativePath || item.file.name),
    }));
    updateFileSummary();
    renderGallery();
    renderTree();
  };

  const removeSelectedItem = (index) => {
    if (currentController) return;
    const item = selectedItems[index];
    if (!item) return;
    if (item.objectUrl) URL.revokeObjectURL(item.objectUrl);
    selectedItems.splice(index, 1);
    updateFileSummary();
    renderGallery();
    renderTree();
    fileInput.value = "";
    folderInput.value = "";
  };

  const itemsFromFileList = (fileList) =>
    Array.from(fileList || []).map((file) => ({ file, path: file.webkitRelativePath || file.name }));

  const readDirectoryEntries = (reader) =>
    new Promise((resolve, reject) => {
      reader.readEntries(resolve, reject);
    });

  const walkEntry = async (entry, prefix = "") => {
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      return [{ file, path: `${prefix}${file.name}` }];
    }
    if (!entry.isDirectory) return [];
    const reader = entry.createReader();
    const found = [];
    while (true) {
      const batch = await readDirectoryEntries(reader);
      if (!batch.length) break;
      for (const child of batch) {
        found.push(...await walkEntry(child, `${prefix}${entry.name}/`));
      }
    }
    return found;
  };

  const itemsFromDrop = async (dataTransfer) => {
    const entries = Array.from(dataTransfer.items || [])
      .filter((item) => item.kind === "file")
      .map((item) => (item.webkitGetAsEntry ? item.webkitGetAsEntry() : null))
      .filter(Boolean);
    if (!entries.length) return itemsFromFileList(dataTransfer.files);
    const batches = await Promise.all(entries.map((entry) => walkEntry(entry)));
    return batches.flat();
  };

  const fileMeta = (items) =>
    items.map((item) => ({
      name: item.file.name,
      path: item.path,
      size: item.file.size,
      last_modified: item.file.lastModified,
      type: item.file.type,
    }));

  const sameFiles = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  const jsonFetch = async (url, options = {}) => {
    const response = await fetch(url, options);
    let body = {};
    try {
      body = await response.json();
    } catch (_) {
      body = {};
    }
    if (!response.ok) throw new Error(body.detail || `Request failed: ${response.status}`);
    return body;
  };

  const loadPending = () => {
    try {
      return JSON.parse(localStorage.getItem(pendingKey) || "null");
    } catch (_) {
      return null;
    }
  };

  const savePending = (data) => {
    localStorage.setItem(pendingKey, JSON.stringify(data));
  };

  const loadLastUpload = () => {
    try {
      return JSON.parse(localStorage.getItem(lastUploadKey) || "null");
    } catch (_) {
      return null;
    }
  };

  const saveLastUpload = (transfer, items) => {
    localStorage.setItem(lastUploadKey, JSON.stringify({
      share_url: transfer.share_url,
      files: fileMeta(items),
      total_size: items.reduce((sum, item) => sum + item.file.size, 0),
      expires_at: transfer.expires_at,
      saved_at: new Date().toISOString(),
    }));
  };

  const showLastUpload = () => {
    const last = loadLastUpload();
    if (!last || !last.share_url) return;
    const total = formatBytes(last.total_size || 0);
    const count = (last.files || []).length;
    const names = (last.files || []).slice(0, 3).map((file) => file.path || file.name).join(", ");
    const more = count > 3 ? ` +${count - 3} more` : "";
    fileSummary.textContent = `Last upload retained: ${count} file${count === 1 ? "" : "s"} - ${total}${names ? ` - ${names}${more}` : ""}`;
    shareLink.value = last.share_url;
    resultPanel.classList.remove("hidden");
  };

  const initOrResume = async (items, signal) => {
    const meta = fileMeta(items);
    const pending = loadPending();
    if (pending && pending.upload_id && pending.upload_secret && sameFiles(pending.files, meta)) {
      try {
        const status = await jsonFetch(`/api/uploads/${pending.upload_id}/status`, {
          headers: { "x-upload-secret": pending.upload_secret },
          signal,
        });
        if (status.status === "uploading") {
          return { ...status, upload_secret: pending.upload_secret, share_url: pending.share_url };
        }
      } catch (_) {
        localStorage.removeItem(pendingKey);
      }
    }

    const transfer = await jsonFetch("/api/uploads/init", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-csrf-token": csrf,
      },
      body: JSON.stringify({
        files: meta,
        expiry_days: Number(expiryDays.value || root.dataset.defaultExpiry),
        password: sharePassword.value,
        invite_token: inviteToken,
      }),
      signal,
    });
    savePending({
      files: meta,
      upload_id: transfer.upload_id,
      upload_secret: transfer.upload_secret,
      share_url: transfer.share_url,
    });
    return transfer;
  };

  const expectedChunkSize = (serverFile, index) => {
    if (index === serverFile.total_chunks - 1) return serverFile.size - index * serverFile.chunk_size;
    return serverFile.chunk_size;
  };

  const uploadChunkRequest = (url, headers, chunk, signal, onProgress) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      let settled = false;
      const uploadSignal = signal || new AbortController().signal;

      const fail = (error) => {
        if (settled) return;
        settled = true;
        uploadSignal.removeEventListener("abort", abort);
        reject(error);
      };

      const abort = () => {
        xhr.abort();
      };

      if (uploadSignal.aborted) {
        const error = new Error("Upload aborted");
        error.name = "AbortError";
        reject(error);
        return;
      }

      uploadSignal.addEventListener("abort", abort, { once: true });
      xhr.upload.onprogress = (event) => {
        if (event.loaded) {
          onProgress(Math.min(event.loaded, chunk.size));
        }
      };
      xhr.onload = () => {
        if (settled) return;
        settled = true;
        uploadSignal.removeEventListener("abort", abort);
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve();
          return;
        }
        let detail = `Chunk upload failed: ${xhr.status}`;
        try {
          const body = JSON.parse(xhr.responseText || "{}");
          detail = body.detail || detail;
        } catch (_) {}
        reject(new Error(detail));
      };
      xhr.onerror = () => fail(new Error("Network error during chunk upload"));
      xhr.onabort = () => {
        const error = new Error("Upload aborted");
        error.name = "AbortError";
        fail(error);
      };
      xhr.open("PUT", url);
      for (const [key, value] of Object.entries(headers)) {
        xhr.setRequestHeader(key, value);
      }
      xhr.send(chunk);
    });

  const uploadAll = async (transfer, items, signal) => {
    const totalBytes = items.reduce((sum, item) => sum + item.file.size, 0);
    let sentBytes = 0;
    let completedChunks = 0;
    const chunkTotal = transfer.files.reduce((sum, serverFile) => sum + serverFile.total_chunks, 0);
    const tasks = [];
    const activeProgress = new Map();

    transfer.files.forEach((serverFile, fileIndex) => {
      const item = items[fileIndex];
      const received = new Set(serverFile.received_chunks || []);
      for (let index = 0; index < serverFile.total_chunks; index += 1) {
        const size = expectedChunkSize(serverFile, index);
        if (received.has(index)) {
          sentBytes += size;
          completedChunks += 1;
          continue;
        }
        const start = index * serverFile.chunk_size;
        tasks.push({
          item,
          serverFile,
          index,
          size,
          start,
          end: start + size,
        });
      }
    });

    uploadSpeedBaseBytes = sentBytes;
    setProgress(`Uploading ${completedChunks} / ${chunkTotal} chunks`, sentBytes, totalBytes);

    let nextTask = 0;
    const updateLiveProgress = () => {
      let activeBytes = 0;
      for (const loaded of activeProgress.values()) {
        activeBytes += loaded;
      }
      setProgress(`Uploading ${completedChunks} / ${chunkTotal} chunks`, sentBytes + activeBytes, totalBytes);
    };

    const uploadChunk = async (task) => {
      const chunk = task.item.file.slice(task.start, task.end);
      const key = `${task.serverFile.file_id}:${task.index}`;
      await uploadChunkRequest(
        `/api/uploads/${transfer.upload_id}/files/${task.serverFile.file_id}/chunks/${task.index}`,
        {
          "content-type": "application/octet-stream",
          "x-upload-secret": transfer.upload_secret,
        },
        chunk,
        signal,
        (loaded) => {
          activeProgress.set(key, loaded);
          updateLiveProgress();
        },
      );
      activeProgress.delete(key);
      sentBytes += task.size;
      completedChunks += 1;
      updateLiveProgress();
    };

    const worker = async () => {
      while (nextTask < tasks.length) {
        if (signal.aborted) return;
        const task = tasks[nextTask];
        nextTask += 1;
        await uploadChunk(task);
      }
    };

    try {
      const workers = Array.from({ length: Math.min(uploadConcurrency, tasks.length) }, () => worker());
      await Promise.all(workers);
    } catch (error) {
      if (!signal.aborted && currentController) currentController.abort();
      throw error;
    }

    setProgress("Finalizing", totalBytes, totalBytes);
    await jsonFetch(`/api/uploads/${transfer.upload_id}/complete`, {
      method: "POST",
      headers: {
        "x-csrf-token": csrf,
        "x-upload-secret": transfer.upload_secret,
      },
      signal,
    });
    localStorage.removeItem(pendingKey);
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!selectedItems.length) {
      fileSummary.textContent = "Choose or drop files first";
      return;
    }

    uploadButton.disabled = true;
    cancelUpload.classList.remove("hidden");
    uploadSpeed.classList.remove("hidden");
    currentController = new AbortController();
    uploadStartedAt = performance.now();
    progressPanel.classList.remove("hidden");
    resultPanel.classList.add("hidden");
    setProgress("Starting", 0, 1);

    try {
      const transfer = await initOrResume(selectedItems, currentController.signal);
      await uploadAll(transfer, selectedItems, currentController.signal);
      saveLastUpload(transfer, selectedItems);
      shareLink.value = transfer.share_url;
      resultPanel.classList.remove("hidden");
      setProgress("Complete", 1, 1);
      uploadSpeed.classList.add("hidden");
    } catch (error) {
      if (error.name === "AbortError") {
        localStorage.removeItem(pendingKey);
        progressLabel.textContent = "Upload canceled";
      } else {
        progressLabel.textContent = error.message;
      }
    } finally {
      uploadButton.disabled = false;
      cancelUpload.classList.add("hidden");
      currentController = null;
      uploadStartedAt = 0;
      uploadSpeedBaseBytes = 0;
    }
  });

  if (fileInput) fileInput.addEventListener("change", () => setSelectedItems(itemsFromFileList(fileInput.files)));
  if (folderInput) folderInput.addEventListener("change", () => setSelectedItems(itemsFromFileList(folderInput.files)));
  if (expiryDays) {
    expiryDays.addEventListener("input", updateExpiryBadge);
    expiryDays.addEventListener("change", updateExpiryBadge);
  }

  if (selectedPanel) {
    selectedPanel.addEventListener("click", (event) => {
      const button = event.target.closest(".remove-file");
      if (!button) return;
      removeSelectedItem(Number(button.dataset.index));
    });
  }

  if (cancelUpload) {
    cancelUpload.addEventListener("click", () => {
      if (currentController) currentController.abort();
    });
  }

  if (uploadAnother) {
    uploadAnother.addEventListener("click", () => {
      localStorage.removeItem(pendingKey);
      localStorage.removeItem(lastUploadKey);
      window.location.reload();
    });
  }

  for (const button of root.querySelectorAll(".tab-button[data-tab]")) {
    button.addEventListener("click", () => {
      for (const peer of root.querySelectorAll(".tab-button[data-tab]")) peer.classList.remove("active");
      button.classList.add("active");
      galleryView.classList.toggle("hidden", button.dataset.tab !== "gallery");
      treeView.classList.toggle("hidden", button.dataset.tab !== "tree");
    });
  }

  ["dragenter", "dragover"].forEach((eventName) => {
    if (!dropZone) return;
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      event.stopPropagation();
      dropZone.classList.add("dragging");
    });
  });

  ["dragleave", "drop"].forEach((eventName) => {
    if (!dropZone) return;
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      event.stopPropagation();
      dropZone.classList.remove("dragging");
    });
  });

  if (dropZone) {
    dropZone.addEventListener("drop", async (event) => {
      const items = await itemsFromDrop(event.dataTransfer);
      setSelectedItems(items);
    });
  }

  if (copyLink && shareLink) {
    copyLink.addEventListener("click", async () => {
      shareLink.select();
      try {
        await navigator.clipboard.writeText(shareLink.value);
        copyLink.textContent = "Copied";
        setTimeout(() => {
          copyLink.textContent = "Copy link";
        }, 1200);
      } catch (_) {
        document.execCommand("copy");
      }
    });
  }

  showLastUpload();
  updateExpiryBadge();
})();
