import { getToken } from "./api.js";

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const idx = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  if (idx === 0) return `${Math.round(bytes)} B`;
  return `${(bytes / 1024 ** idx).toFixed(1)} ${units[idx]}`;
}

export function formatUptime(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return d > 0 ? `${d}d ${h}h ${m}m` : `${h}h ${m}m`;
}

export function formatTime(isoString) {
  if (!isoString) return "-";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) return String(isoString);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function formatShortTime(isoString) {
  if (!isoString) return "--:--:--";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) {
    return String(isoString).slice(11, 19) || String(isoString);
  }
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function showToast(message, isError = false) {
  const box = document.getElementById("toast-box");
  if (!box) return;
  box.textContent = message;
  box.className = `toast ${isError ? "toast-err" : "toast-ok"}`;
  clearTimeout(box._timer);
  box._timer = setTimeout(() => box.classList.add("hidden"), 3500);
}

export function updateTokenBadge() {
  const badge = document.getElementById("token-badge");
  if (!badge) return;
  if (getToken()) {
    badge.textContent = "已授權 Token";
    badge.className = "badge badge-ok";
  } else {
    badge.textContent = "未設定 Token";
    badge.className = "badge badge-warn";
  }
}

export function updateVendorBadge() {
  const badge = document.getElementById("vendor-badge");
  if (!badge) return;
  const hasChart = typeof window.Chart === "function";
  const hasXterm = typeof window.Terminal === "function";
  if (hasChart && hasXterm) {
    badge.textContent = "本地 Vendor (Chart.js + xterm.js)";
    badge.className = "badge badge-ok";
  } else if (hasChart || hasXterm) {
    badge.textContent = hasChart ? "部分 Vendor (Chart.js)" : "部分 Vendor (xterm.js)";
    badge.className = "badge badge-info";
  } else {
    badge.textContent = "零依賴離線模式";
    badge.className = "badge badge-neutral";
  }
}

export function renderEmptyRow(tbody, colSpan, message) {
  tbody.replaceChildren();
  const tr = el("tr");
  const td = el("td", "text-muted", message);
  td.colSpan = colSpan;
  tr.append(td);
  tbody.append(tr);
}

export function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename || "download";
  link.style.display = "none";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let activeConfirmCleanup = null;

export function showConfirm(title, message) {
  if (typeof activeConfirmCleanup === "function") {
    activeConfirmCleanup(false);
  }
  const modal = document.getElementById("confirm-modal");
  const titleEl = document.getElementById("confirm-title");
  const msgEl = document.getElementById("confirm-message");
  const btnOk = document.getElementById("btn-confirm-ok");
  const btnCancel = document.getElementById("btn-confirm-cancel");

  titleEl.textContent = title || "確認操作";
  msgEl.textContent = message || "";
  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      modal.classList.add("hidden");
      btnOk.removeEventListener("click", onOk);
      btnCancel.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKeyDown);
      activeConfirmCleanup = null;
      resolve(result);
    };

    const onOk = () => finish(true);
    const onCancel = () => finish(false);
    const onBackdrop = (e) => {
      if (e.target === modal) finish(false);
    };
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        finish(false);
      }
    };

    activeConfirmCleanup = finish;
    btnOk.addEventListener("click", onOk);
    btnCancel.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKeyDown);
    btnCancel.focus();
  });
}

let activePromptCleanup = null;

export function showPrompt(title, message, defaultValue = "") {
  if (typeof activePromptCleanup === "function") {
    activePromptCleanup(null);
  }
  const modal = document.getElementById("prompt-modal");
  const titleEl = document.getElementById("prompt-title");
  const msgEl = document.getElementById("prompt-message");
  const inputEl = document.getElementById("prompt-input");
  const btnOk = document.getElementById("btn-prompt-ok");
  const btnCancel = document.getElementById("btn-prompt-cancel");

  titleEl.textContent = title || "輸入內容";
  msgEl.textContent = message || "";
  inputEl.value = defaultValue ?? "";
  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      modal.classList.add("hidden");
      btnOk.removeEventListener("click", onOk);
      btnCancel.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      inputEl.removeEventListener("keydown", onInputKeyDown);
      document.removeEventListener("keydown", onKeyDown);
      activePromptCleanup = null;
      resolve(result);
    };

    const onOk = () => finish(inputEl.value);
    const onCancel = () => finish(null);
    const onBackdrop = (e) => {
      if (e.target === modal) finish(null);
    };
    const onInputKeyDown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        finish(inputEl.value);
      }
    };
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        finish(null);
      }
    };

    activePromptCleanup = finish;
    btnOk.addEventListener("click", onOk);
    btnCancel.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    inputEl.addEventListener("keydown", onInputKeyDown);
    document.addEventListener("keydown", onKeyDown);
    inputEl.focus();
    inputEl.select();
  });
}
