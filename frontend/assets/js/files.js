import { apiFetch, apiFetchBlob } from "./api.js";
import {
  el,
  formatBytes,
  formatTime,
  renderEmptyRow,
  showConfirm,
  showPrompt,
  showToast,
  triggerBlobDownload,
} from "./ui.js";

const filesState = {
  roots: [],
  currentDir: "",
  currentListing: null,
  currentFile: null,
  allowMutations: true,
  initialized: false,
};

function posixJoin(dir, rawName) {
  const name = String(rawName || "").trim();
  if (!name) return "";
  if (name.startsWith("/")) return name;
  const base = !dir || dir === "/" ? "" : dir.replace(/\/+$/, "");
  return `${base}/${name.replace(/^\/+/, "")}`;
}

function posixBasename(path) {
  const parts = String(path || "").split("/").filter(Boolean);
  return parts.length ? parts[parts.length - 1] : "download";
}

function findMatchingRoot(dirPath) {
  if (!dirPath || !filesState.roots.length) return "";
  let best = "";
  for (const root of filesState.roots) {
    if (root === "/" || dirPath === root || dirPath.startsWith(`${root}/`)) {
      if (root.length > best.length) {
        best = root;
      }
    }
  }
  return best || filesState.roots[0];
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  const chunks = [];
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize);
    chunks.push(String.fromCharCode(...slice));
  }
  return btoa(chunks.join(""));
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      try {
        resolve(arrayBufferToBase64(reader.result));
      } catch (err) {
        reject(err);
      }
    };
    reader.onerror = () => reject(reader.error || new Error("讀取本機檔案失敗"));
    reader.readAsArrayBuffer(file);
  });
}

function setEditorBadge(text, badgeCls) {
  const badge = document.getElementById("file-editor-status");
  if (!badge) return;
  badge.textContent = text;
  badge.className = `badge ${badgeCls}`;
}

function updateEditorUi() {
  const pathEl = document.getElementById("file-editor-path");
  const metaEl = document.getElementById("file-editor-meta");
  const editor = document.getElementById("file-editor");
  const btnSave = document.getElementById("btn-file-save");
  const btnDl = document.getElementById("btn-file-download");
  const btnRename = document.getElementById("btn-file-rename");
  const btnDelete = document.getElementById("btn-file-delete");
  const btnMkdir = document.getElementById("btn-file-mkdir");
  const btnNew = document.getElementById("btn-file-new");
  const btnUpload = document.getElementById("btn-file-upload");

  const mutAllowed = filesState.allowMutations;
  if (btnMkdir) btnMkdir.disabled = !mutAllowed;
  if (btnNew) btnNew.disabled = !mutAllowed;
  if (btnUpload) btnUpload.disabled = !mutAllowed;

  const file = filesState.currentFile;
  if (!file) {
    if (pathEl) pathEl.textContent = "未選取檔案";
    if (metaEl) metaEl.textContent = "請從左側目錄點選檔案以檢視或編輯";
    if (editor) {
      editor.value = "";
      editor.readOnly = true;
    }
    setEditorBadge("待機中", "badge-neutral");
    if (btnSave) btnSave.disabled = true;
    if (btnDl) btnDl.disabled = true;
    if (btnRename) btnRename.disabled = true;
    if (btnDelete) btnDelete.disabled = true;
    return;
  }

  const readOnly = Boolean(file.readOnly || !mutAllowed);
  if (pathEl) pathEl.textContent = file.path;
  if (metaEl) {
    metaEl.textContent = `${formatBytes(file.size)} (${file.size} bytes) · ${file.encoding || "utf-8"}${readOnly ? " · 唯讀" : ""}`;
  }
  if (editor) {
    if (editor.value !== file.content && !file.dirty) {
      editor.value = file.content;
    }
    editor.readOnly = readOnly;
  }

  if (readOnly) {
    setEditorBadge("唯讀模式", "badge-warn");
  } else if (file.dirty) {
    setEditorBadge("未儲存變更", "badge-warn");
  } else if (file.justSaved) {
    setEditorBadge("已儲存", "badge-ok");
  } else {
    setEditorBadge("已載入", "badge-info");
  }

  if (btnSave) btnSave.disabled = readOnly;
  if (btnDl) btnDl.disabled = false;
  if (btnRename) btnRename.disabled = !mutAllowed;
  if (btnDelete) btnDelete.disabled = !mutAllowed;
}

function renderBreadcrumb(dirPath) {
  const nav = document.getElementById("file-breadcrumb");
  if (!nav) return;
  nav.replaceChildren();

  if (!dirPath) return;
  const root = findMatchingRoot(dirPath);
  const rootBtn = el("button", "breadcrumb-seg", root || "/");
  rootBtn.type = "button";
  rootBtn.addEventListener("click", () => loadDirectory(root || "/"));
  nav.append(rootBtn);

  let remainder = dirPath;
  if (root && root !== "/" && dirPath.startsWith(root)) {
    remainder = dirPath.slice(root.length);
  } else if (root === "/" && dirPath.startsWith("/")) {
    remainder = dirPath.slice(1);
  }

  const parts = remainder.split("/").filter(Boolean);
  let accum = root === "/" ? "" : root;
  for (const part of parts) {
    accum = `${accum}/${part}`;
    const targetPath = accum;
    nav.append(el("span", "breadcrumb-sep", "/"));
    const segBtn = el("button", "breadcrumb-seg", part);
    segBtn.type = "button";
    segBtn.addEventListener("click", () => loadDirectory(targetPath));
    nav.append(segBtn);
  }
}

function renderListingRows() {
  const tbody = document.getElementById("files-tbody");
  const listing = filesState.currentListing;
  if (!tbody || !listing) return;

  tbody.replaceChildren();
  const entries = Array.isArray(listing.entries) ? listing.entries : [];

  if (listing.parent) {
    const parentTr = el("tr");
    const nameTd = el("td");
    const upBtn = el("button", "file-entry-btn mono text-cyan", ".. (上一層)");
    upBtn.type = "button";
    upBtn.addEventListener("click", () => loadDirectory(listing.parent));
    nameTd.append(upBtn);
    parentTr.append(
      nameTd,
      el("td", "text-muted", "-"),
      el("td", "mono text-muted", "-"),
      el("td", "text-muted", "-"),
      el("td", "text-right", "")
    );
    tbody.append(parentTr);
  }

  if (!entries.length && !listing.parent) {
    renderEmptyRow(tbody, 5, "此目錄為空。");
    return;
  }

  for (const entry of entries) {
    const tr = el("tr");
    if (filesState.currentFile && filesState.currentFile.path === entry.path) {
      tr.classList.add("selected");
    }

    const nameTd = el("td");
    const entryBtn = el("button", "file-entry-btn");
    entryBtn.type = "button";
    const kindBadge = el(
      "span",
      entry.is_dir ? "mono text-amber" : "mono text-cyan",
      entry.is_dir ? "[DIR]" : "[FILE]"
    );
    const labelText = entry.is_symlink ? `${entry.name} ->` : entry.name;
    entryBtn.append(kindBadge, el("span", "mono", labelText));
    entryBtn.addEventListener("click", () => {
      if (entry.is_dir) {
        loadDirectory(entry.path);
      } else {
        openFile(entry.path);
      }
    });
    nameTd.append(entryBtn);

    const actionsTd = el("td", "text-right nowrap");
    if (!entry.is_dir) {
      const dlBtn = el("button", "btn btn-subtle", "下載");
      dlBtn.type = "button";
      dlBtn.addEventListener("click", () => downloadFilePath(entry.path));
      actionsTd.append(dlBtn);
    }

    const renBtn = el("button", "btn btn-subtle", "改名");
    renBtn.type = "button";
    renBtn.disabled = !filesState.allowMutations;
    renBtn.addEventListener("click", () => renameEntry(entry.path));

    const delBtn = el("button", "btn btn-danger", "刪除");
    delBtn.type = "button";
    delBtn.disabled = !filesState.allowMutations;
    delBtn.addEventListener("click", () => deleteEntry(entry.path));

    actionsTd.append(renBtn, delBtn);

    tr.append(
      nameTd,
      el("td", "mono text-muted", entry.is_dir ? "-" : formatBytes(entry.size)),
      el("td", "mono text-muted", entry.mode || "-"),
      el("td", "mono text-muted nowrap", formatTime(entry.modified_at)),
      actionsTd
    );
    tbody.append(tr);
  }
}

export function setFileCapabilities(cap) {
  filesState.allowMutations = cap ? cap.allow_file_mutations !== false : true;
  if (cap && Array.isArray(cap.file_manager_roots) && cap.file_manager_roots.length) {
    filesState.roots = [...cap.file_manager_roots];
  }
  updateEditorUi();
  if (filesState.currentListing) {
    renderListingRows();
  }
}

export async function loadFileRoots() {
  const select = document.getElementById("file-root-select");
  if (!select) return;
  try {
    const roots = await apiFetch("/api/v1/files/roots");
    filesState.roots = Array.isArray(roots) ? roots : [];
    select.replaceChildren();
    for (const root of filesState.roots) {
      const opt = el("option", "", root);
      opt.value = root;
      select.append(opt);
    }
    if (!filesState.roots.length) {
      const tbody = document.getElementById("files-tbody");
      if (tbody) renderEmptyRow(tbody, 5, "尚未設定允許存取的檔案根目錄。");
      return;
    }
    const targetDir =
      filesState.currentDir && filesState.roots.includes(findMatchingRoot(filesState.currentDir))
        ? filesState.currentDir
        : filesState.roots[0];
    await loadDirectory(targetDir);
  } catch (err) {
    const tbody = document.getElementById("files-tbody");
    if (tbody) renderEmptyRow(tbody, 5, `無法載入檔案根目錄：${err.message}`);
    showToast(`無法載入檔案根目錄：${err.message}`, true);
  }
}

export async function loadDirectory(path) {
  const tbody = document.getElementById("files-tbody");
  if (!tbody) return;
  const qs = path ? `?path=${encodeURIComponent(path)}` : "";
  try {
    const listing = await apiFetch(`/api/v1/files/list${qs}`);
    filesState.currentListing = listing;
    filesState.currentDir = listing.path;
    if (Array.isArray(listing.roots) && listing.roots.length) {
      filesState.roots = listing.roots;
    }
    const select = document.getElementById("file-root-select");
    if (select) {
      const matched = findMatchingRoot(listing.path);
      if (matched) select.value = matched;
    }
    renderBreadcrumb(listing.path);
    renderListingRows();
  } catch (err) {
    renderEmptyRow(tbody, 5, `讀取目錄失敗：${err.message}`);
    showToast(`讀取目錄失敗：${err.message}`, true);
  }
}

export async function openFile(path) {
  if (filesState.currentFile && filesState.currentFile.dirty) {
    const discard = await showConfirm(
      "未儲存的變更",
      `${filesState.currentFile.path} 尚有未儲存變更，確定放棄並開啟其他檔案？`
    );
    if (!discard) return;
  }

  try {
    const res = await apiFetch(`/api/v1/files/read?path=${encodeURIComponent(path)}`);
    filesState.currentFile = {
      path: res.path,
      name: res.name,
      size: res.size,
      encoding: res.encoding || "utf-8",
      content: res.content || "",
      readOnly: Boolean(res.read_only),
      dirty: false,
      justSaved: false,
    };
    const editor = document.getElementById("file-editor");
    if (editor) editor.value = filesState.currentFile.content;
    updateEditorUi();
    renderListingRows();
  } catch (err) {
    showToast(`無法讀取檔案：${err.message}`, true);
  }
}

async function saveCurrentFile() {
  const file = filesState.currentFile;
  const editor = document.getElementById("file-editor");
  if (!file || !editor) return;
  try {
    const content = editor.value;
    await apiFetch("/api/v1/files/write", {
      method: "POST",
      body: JSON.stringify({ path: file.path, content }),
    });
    file.content = content;
    file.size = new Blob([content]).size;
    file.dirty = false;
    file.justSaved = true;
    updateEditorUi();
    showToast(`已儲存檔案：${file.path}`);
    await loadDirectory(filesState.currentDir);
  } catch (err) {
    showToast(`儲存檔案失敗：${err.message}`, true);
  }
}

async function createDirectoryPrompt() {
  if (!filesState.currentDir) {
    showToast("請先選取目錄", true);
    return;
  }
  const raw = await showPrompt(
    "新增資料夾",
    `在 ${filesState.currentDir} 下建立資料夾（可輸入名稱或完整路徑）：`,
    ""
  );
  if (raw === null) return;
  const target = posixJoin(filesState.currentDir, raw);
  if (!target) {
    showToast("資料夾名稱不可為空", true);
    return;
  }
  try {
    await apiFetch("/api/v1/files/mkdir", {
      method: "POST",
      body: JSON.stringify({ path: target }),
    });
    showToast(`已建立資料夾：${target}`);
    await loadDirectory(filesState.currentDir);
  } catch (err) {
    showToast(`建立資料夾失敗：${err.message}`, true);
  }
}

async function createNewFilePrompt() {
  if (!filesState.currentDir) {
    showToast("請先選取目錄", true);
    return;
  }
  const raw = await showPrompt(
    "新增檔案",
    `在 ${filesState.currentDir} 下建立空白檔案（可輸入檔名或完整路徑）：`,
    ""
  );
  if (raw === null) return;
  const target = posixJoin(filesState.currentDir, raw);
  if (!target) {
    showToast("檔案名稱不可為空", true);
    return;
  }
  try {
    await apiFetch("/api/v1/files/write", {
      method: "POST",
      body: JSON.stringify({ path: target, content: "" }),
    });
    showToast(`已建立檔案：${target}`);
    await loadDirectory(filesState.currentDir);
    await openFile(target);
  } catch (err) {
    showToast(`建立檔案失敗：${err.message}`, true);
  }
}

async function renameEntry(sourcePath) {
  const source = sourcePath || filesState.currentFile?.path;
  if (!source) return;
  const destInput = await showPrompt(
    "重新命名 / 移動",
    `輸入 ${source} 的新名稱或完整目標路徑：`,
    source
  );
  if (destInput === null) return;
  const destination = posixJoin(filesState.currentDir, destInput);
  if (!destination || destination === source) return;

  try {
    await apiFetch("/api/v1/files/rename", {
      method: "POST",
      body: JSON.stringify({ source, destination }),
    });
    if (filesState.currentFile && filesState.currentFile.path === source) {
      filesState.currentFile.path = destination;
      filesState.currentFile.name = posixBasename(destination);
      updateEditorUi();
    }
    showToast(`已重新命名：${destination}`);
    await loadDirectory(filesState.currentDir);
  } catch (err) {
    showToast(`重新命名失敗：${err.message}`, true);
  }
}

async function deleteEntry(targetPath) {
  const target = targetPath || filesState.currentFile?.path;
  if (!target) return;
  const ok = await showConfirm("確認刪除", `確定要永久刪除 ${target}？此操作無法復原。`);
  if (!ok) return;

  try {
    await apiFetch(`/api/v1/files?path=${encodeURIComponent(target)}`, {
      method: "DELETE",
    });
    if (
      filesState.currentFile &&
      (filesState.currentFile.path === target ||
        filesState.currentFile.path.startsWith(`${target}/`))
    ) {
      filesState.currentFile = null;
      const editor = document.getElementById("file-editor");
      if (editor) editor.value = "";
      updateEditorUi();
    }
    showToast(`已刪除：${target}`);
    await loadDirectory(filesState.currentDir);
  } catch (err) {
    showToast(`刪除失敗：${err.message}`, true);
  }
}

async function downloadFilePath(targetPath) {
  const path = targetPath || filesState.currentFile?.path;
  if (!path) return;
  try {
    const blob = await apiFetchBlob(`/api/v1/files/download?path=${encodeURIComponent(path)}`);
    triggerBlobDownload(blob, posixBasename(path));
    showToast(`已下載：${posixBasename(path)}`);
  } catch (err) {
    showToast(`下載失敗：${err.message}`, true);
  }
}

async function handleFileUpload(file) {
  if (!file || !filesState.currentDir) return;
  const targetPath = posixJoin(filesState.currentDir, file.name);
  try {
    const base64 = await readFileAsBase64(file);
    try {
      await apiFetch("/api/v1/files/upload", {
        method: "POST",
        body: JSON.stringify({
          path: targetPath,
          content_base64: base64,
          overwrite: false,
        }),
      });
    } catch (err) {
      if (err.status === 400 && /already exists/i.test(err.message)) {
        const overwrite = await showConfirm(
          "檔案已存在",
          `${targetPath} 已存在，是否要覆蓋原檔案？`
        );
        if (!overwrite) return;
        await apiFetch("/api/v1/files/upload", {
          method: "POST",
          body: JSON.stringify({
            path: targetPath,
            content_base64: base64,
            overwrite: true,
          }),
        });
      } else {
        throw err;
      }
    }
    showToast(`已上傳檔案：${targetPath}`);
    await loadDirectory(filesState.currentDir);
  } catch (err) {
    showToast(`上傳檔案失敗：${err.message}`, true);
  }
}

export async function ensureFilesInitialized() {
  if (!filesState.initialized) {
    filesState.initialized = true;
    updateEditorUi();
    await loadFileRoots();
  } else if (filesState.currentDir) {
    await loadDirectory(filesState.currentDir);
  } else {
    await loadFileRoots();
  }
}

export function resetFilesInitialized() {
  filesState.initialized = false;
}

export function bindFilesEvents() {
  document.getElementById("file-root-select")?.addEventListener("change", (e) => {
    const root = e.target.value;
    if (root) loadDirectory(root);
  });

  document.getElementById("btn-file-refresh")?.addEventListener("click", () => {
    if (filesState.currentDir) loadDirectory(filesState.currentDir);
    else loadFileRoots();
  });
  document.getElementById("btn-file-mkdir")?.addEventListener("click", createDirectoryPrompt);
  document.getElementById("btn-file-new")?.addEventListener("click", createNewFilePrompt);

  const uploadBtn = document.getElementById("btn-file-upload");
  const uploadInput = document.getElementById("file-upload-input");
  uploadBtn?.addEventListener("click", () => uploadInput?.click());
  uploadInput?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (file) {
      await handleFileUpload(file);
    }
    e.target.value = "";
  });

  const editor = document.getElementById("file-editor");
  editor?.addEventListener("input", () => {
    if (!filesState.currentFile || filesState.currentFile.readOnly || !filesState.allowMutations) {
      return;
    }
    filesState.currentFile.dirty = editor.value !== filesState.currentFile.content;
    filesState.currentFile.justSaved = false;
    updateEditorUi();
  });

  document.getElementById("btn-file-save")?.addEventListener("click", saveCurrentFile);
  document
    .getElementById("btn-file-download")
    ?.addEventListener("click", () => downloadFilePath());
  document
    .getElementById("btn-file-rename")
    ?.addEventListener("click", () => renameEntry());
  document
    .getElementById("btn-file-delete")
    ?.addEventListener("click", () => deleteEntry());
}
