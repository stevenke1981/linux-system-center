import { apiFetch } from "./api.js";
import {
  el,
  formatBytes,
  formatShortTime,
  renderEmptyRow,
  showConfirm,
  showToast,
  triggerBlobDownload,
} from "./ui.js";

const controlState = {
  capabilities: null,
  activeTab: "overview",
  procTimer: null,
  logLiveTimer: null,
  cachedProcs: [],
  cachedSvcs: [],
  cachedLogs: [],
  activeContainerTarget: null,
  onOpenUnitLogs: null,
};

export function setControlCapabilities(cap) {
  controlState.capabilities = cap || null;
}

export function stopControlTimers() {
  if (controlState.procTimer) {
    clearInterval(controlState.procTimer);
    controlState.procTimer = null;
  }
  if (controlState.logLiveTimer) {
    clearInterval(controlState.logLiveTimer);
    controlState.logLiveTimer = null;
  }
}

export function syncControlTimersForTab(tabName) {
  controlState.activeTab = tabName;

  const procAuto = Boolean(document.getElementById("proc-auto-refresh")?.checked);
  if (tabName === "processes" && procAuto) {
    if (!controlState.procTimer) {
      controlState.procTimer = setInterval(() => {
        if (controlState.activeTab === "processes") {
          loadProcesses();
        }
      }, 3000);
    }
  } else if (controlState.procTimer) {
    clearInterval(controlState.procTimer);
    controlState.procTimer = null;
  }

  const logLive = Boolean(document.getElementById("log-live-tail")?.checked);
  if (tabName === "logs" && logLive) {
    if (!controlState.logLiveTimer) {
      controlState.logLiveTimer = setInterval(() => {
        if (controlState.activeTab === "logs") {
          loadLogs();
        }
      }, 3000);
    }
  } else if (controlState.logLiveTimer) {
    clearInterval(controlState.logLiveTimer);
    controlState.logLiveTimer = null;
  }
}

function sortProcesses(list, mode) {
  const copy = [...list];
  if (mode === "memory") {
    copy.sort((a, b) => (b.memory_bytes || 0) - (a.memory_bytes || 0));
  } else if (mode === "pid") {
    copy.sort((a, b) => (a.pid || 0) - (b.pid || 0));
  } else if (mode === "name") {
    copy.sort((a, b) => String(a.name || "").localeCompare(String(b.name || "")));
  } else {
    copy.sort((a, b) => (b.cpu_percent || 0) - (a.cpu_percent || 0));
  }
  return copy;
}

function renderProcessesTable() {
  const tbody = document.getElementById("procs-tbody");
  if (!tbody) return;
  const sortMode = document.getElementById("proc-sort")?.value || "cpu";
  const sorted = sortProcesses(controlState.cachedProcs, sortMode);

  if (!sorted.length) {
    renderEmptyRow(tbody, 9, "查無符合條件之行程。");
    return;
  }

  const policyBlocked =
    controlState.capabilities && controlState.capabilities.allow_process_kill === false;

  tbody.replaceChildren();
  for (const p of sorted) {
    const tr = el("tr");
    const isProtected = Number(p.pid) <= 1;
    const disabled = Boolean(policyBlocked || isProtected);
    const disabledHint = policyBlocked
      ? "系統策略已停用行程訊號操作"
      : isProtected
        ? "受保護的系統核心行程 (PID <= 1)"
        : "";

    const actions = el("td", "text-right nowrap");
    for (const [label, sig, cls] of [
      ["HUP", "SIGHUP", "btn btn-subtle"],
      ["TERM", "SIGTERM", "btn btn-subtle"],
      ["KILL", "SIGKILL", "btn btn-danger"],
    ]) {
      const btn = el("button", cls, label);
      btn.type = "button";
      btn.disabled = disabled;
      if (disabledHint) btn.title = disabledHint;
      btn.addEventListener("click", () => sendProcessSignal(p.pid, p.name, sig));
      actions.append(btn);
    }

    const cmdCell = el("td", "mono text-muted truncate", p.cmdline);
    cmdCell.title = p.cmdline || "";

    tr.append(
      el("td", "mono text-cyan", p.pid),
      el("td", "mono text-muted", p.ppid),
      el("td", "", p.user),
      el("td", "mono", p.name),
      el("td", "mono text-muted", p.state),
      el("td", "mono", `${Number(p.cpu_percent).toFixed(1)}%`),
      el("td", "mono text-muted", formatBytes(p.memory_bytes)),
      cmdCell,
      actions
    );
    tbody.append(tr);
  }
}

export async function loadProcesses() {
  const tbody = document.getElementById("procs-tbody");
  if (!tbody) return;
  const q = document.getElementById("proc-search")?.value.trim() || "";
  const qs = q ? `?limit=150&search=${encodeURIComponent(q)}` : "?limit=150";
  try {
    const procs = await apiFetch(`/api/v1/control/processes${qs}`);
    controlState.cachedProcs = Array.isArray(procs) ? procs : [];
    renderProcessesTable();
  } catch (err) {
    renderEmptyRow(tbody, 9, `無法讀取行程：${err.message}`);
    showToast(`無法讀取行程：${err.message}`, true);
  }
}

async function sendProcessSignal(pid, name, signal) {
  const ok = await showConfirm(
    "確認發送行程訊號",
    `確定要對行程 ${name} (PID ${pid}) 發送 ${signal}？`
  );
  if (!ok) return;
  try {
    const res = await apiFetch(`/api/v1/control/processes/${pid}/signal`, {
      method: "POST",
      body: JSON.stringify({ signal }),
    });
    showToast(res.detail || `已送出 ${signal} 至 PID ${pid}`);
    await loadProcesses();
  } catch (err) {
    showToast(`訊號發送失敗：${err.message}`, true);
  }
}

function isUnitMutationAllowed(unit) {
  const cap = controlState.capabilities;
  if (!cap) return true;
  if (cap.allow_service_mutations === false) return false;
  if (!Array.isArray(cap.allowed_units) || cap.allowed_units.length === 0) return true;
  const normalize = (name) => (name.endsWith(".service") ? name : `${name}.service`);
  const allowed = new Set(cap.allowed_units.map(normalize));
  return allowed.has(normalize(String(unit || "")));
}

function renderServicesTable() {
  const tbody = document.getElementById("svcs-tbody");
  if (!tbody) return;
  const stateFilter = document.getElementById("svc-state-filter")?.value || "all";
  const filtered =
    stateFilter === "all"
      ? controlState.cachedSvcs
      : controlState.cachedSvcs.filter((s) => s.active_state === stateFilter);

  if (!filtered.length) {
    renderEmptyRow(tbody, 5, "查無符合條件之系統服務。");
    return;
  }

  tbody.replaceChildren();
  for (const s of filtered) {
    const tr = el("tr");
    const stateTd = el("td", "nowrap");
    const badgeCls =
      s.active_state === "active"
        ? "badge badge-ok"
        : s.active_state === "failed"
          ? "badge badge-danger"
          : "badge badge-neutral";
    stateTd.append(
      el("span", badgeCls, s.active_state),
      el("span", "muted-xs", ` (${s.load_state})`)
    );

    const allowed = isUnitMutationAllowed(s.unit);
    const actions = el("td", "text-right nowrap");
    for (const act of ["start", "restart", "reload", "stop"]) {
      const btn = el("button", act === "stop" ? "btn btn-danger" : "btn btn-subtle", act);
      btn.type = "button";
      btn.disabled = !allowed;
      if (!allowed) btn.title = "系統策略或單元白名單未允許變更此服務";
      btn.addEventListener("click", () => runServiceAction(s.unit, act));
      actions.append(btn);
    }

    const logsBtn = el("button", "btn btn-subtle", "日誌");
    logsBtn.type = "button";
    logsBtn.addEventListener("click", () => {
      if (typeof controlState.onOpenUnitLogs === "function") {
        controlState.onOpenUnitLogs(s.unit);
      }
    });
    actions.append(logsBtn);

    tr.append(
      el("td", "mono", s.unit),
      stateTd,
      el("td", "text-muted", s.sub_state),
      el("td", "", s.description),
      actions
    );
    tbody.append(tr);
  }
}

export async function loadServices() {
  const tbody = document.getElementById("svcs-tbody");
  if (!tbody) return;
  const q = document.getElementById("svc-search")?.value.trim() || "";
  const qs = q ? `?search=${encodeURIComponent(q)}` : "";
  try {
    const svcs = await apiFetch(`/api/v1/control/services${qs}`);
    controlState.cachedSvcs = Array.isArray(svcs) ? svcs : [];
    renderServicesTable();
  } catch (err) {
    renderEmptyRow(tbody, 5, `無法讀取服務：${err.message}`);
    showToast(`無法讀取服務：${err.message}`, true);
  }
}

async function runServiceAction(unit, action) {
  const ok = await showConfirm(
    "確認服務控制操作",
    `確定要對服務 ${unit} 執行 ${action}？`
  );
  if (!ok) return;
  try {
    const res = await apiFetch(
      `/api/v1/control/services/${encodeURIComponent(unit)}/action`,
      {
        method: "POST",
        body: JSON.stringify({ action }),
      }
    );
    showToast(res.detail || `${unit} ${action} 完成`);
    await loadServices();
  } catch (err) {
    showToast(`服務操作失敗：${err.message}`, true);
  }
}

function getFilteredLogs() {
  const keyword = (document.getElementById("log-keyword")?.value || "").trim().toLowerCase();
  if (!keyword) return controlState.cachedLogs;
  return controlState.cachedLogs.filter((item) => {
    const hay = `${item.timestamp} ${item.priority} ${item.unit} ${item.message}`.toLowerCase();
    return hay.includes(keyword);
  });
}

function renderLogs() {
  const container = document.getElementById("logs-container");
  if (!container) return;
  const entries = getFilteredLogs();
  container.replaceChildren();
  if (!entries.length) {
    container.append(el("div", "text-muted", "查無符合條件之日誌。"));
    return;
  }
  for (const item of entries) {
    const row = el("div", "log-row");
    const prio = String(item.priority || "info").toLowerCase();
    const prioColor =
      prio === "err" || prio === "crit" || prio === "alert" || prio === "emerg"
        ? "text-rose"
        : prio === "warning"
          ? "text-amber"
          : "text-cyan";
    row.append(
      el("span", "text-muted nowrap", formatShortTime(item.timestamp)),
      el("span", `log-prio ${prioColor}`, item.priority),
      el("span", "text-emerald nowrap", `[${item.unit}]`),
      el("span", "log-msg", item.message)
    );
    container.append(row);
  }
}

export async function loadLogs() {
  const container = document.getElementById("logs-container");
  if (!container) return;
  const params = new URLSearchParams();
  const unit = document.getElementById("log-unit")?.value.trim() || "";
  const prio = document.getElementById("log-priority")?.value || "";
  const since = document.getElementById("log-since")?.value || "";
  const rawLines = parseInt(document.getElementById("log-lines")?.value || "100", 10);
  const lines = Number.isFinite(rawLines) ? Math.max(1, Math.min(500, rawLines)) : 100;

  params.set("lines", String(lines));
  if (unit) params.set("unit", unit);
  if (prio) params.set("priority", prio);
  if (since) params.set("since", since);

  try {
    const entries = await apiFetch(`/api/v1/control/logs?${params.toString()}`);
    controlState.cachedLogs = Array.isArray(entries) ? entries : [];
    renderLogs();
  } catch (err) {
    container.replaceChildren(el("div", "text-rose", `日誌查詢失敗：${err.message}`));
    showToast(`日誌查詢失敗：${err.message}`, true);
  }
}

function exportLogs() {
  const entries = getFilteredLogs();
  if (!entries.length) {
    showToast("目前沒有可匯出的日誌內容", true);
    return;
  }
  const content = entries
    .map((e) => `[${e.timestamp}] [${String(e.priority).toUpperCase()}] [${e.unit}] ${e.message}`)
    .join("\n");
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const blob = new Blob([`${content}\n`], { type: "text/plain;charset=utf-8" });
  triggerBlobDownload(blob, `system-logs-${stamp}.log`);
  showToast(`已匯出 ${entries.length} 筆系統日誌`);
}

export async function loadContainers() {
  const tbody = document.getElementById("containers-tbody");
  const notice = document.getElementById("containers-notice");
  if (!tbody || !notice) return;
  notice.classList.add("hidden");

  try {
    const items = await apiFetch("/api/v1/control/containers");
    const list = Array.isArray(items) ? items : [];
    if (!list.length) {
      renderEmptyRow(tbody, 6, "目前沒有偵測到容器。");
      return;
    }

    const mutationsDisabled =
      controlState.capabilities && controlState.capabilities.allow_container_mutations === false;

    tbody.replaceChildren();
    for (const c of list) {
      const tr = el("tr");
      const statusCell = el("td");
      const isRunning = String(c.state || "").toLowerCase() === "running";
      statusCell.append(
        el("span", isRunning ? "badge badge-ok" : "badge badge-neutral", c.state || "unknown"),
        el("span", "muted-xs", ` ${c.status || ""}`)
      );

      const actions = el("td", "text-right nowrap");
      for (const act of ["start", "restart", "stop"]) {
        const btn = el("button", act === "stop" ? "btn btn-danger" : "btn btn-subtle", act);
        btn.type = "button";
        btn.disabled = Boolean(mutationsDisabled);
        if (mutationsDisabled) btn.title = "系統策略已停用容器控制操作";
        btn.addEventListener("click", () => runContainerAction(c, act));
        actions.append(btn);
      }

      const logsBtn = el("button", "btn btn-subtle", "日誌");
      logsBtn.type = "button";
      logsBtn.addEventListener("click", () => openContainerLogsModal(c));
      actions.append(logsBtn);

      tr.append(
        el("td", "mono text-cyan", c.id),
        el("td", "", c.name),
        el("td", "mono text-muted", c.image),
        statusCell,
        el("td", "mono text-muted", c.ports || "-"),
        actions
      );
      tbody.append(tr);
    }
  } catch (err) {
    tbody.replaceChildren();
    notice.textContent = `Docker 狀態不可用：${err.message}`;
    notice.classList.remove("hidden");
  }
}

async function runContainerAction(container, action) {
  const ok = await showConfirm(
    "確認容器控制操作",
    `確定要對容器 ${container.name} (${container.id}) 執行 ${action}？`
  );
  if (!ok) return;
  try {
    const targetId = container.id || container.name;
    const res = await apiFetch(
      `/api/v1/control/containers/${encodeURIComponent(targetId)}/action`,
      {
        method: "POST",
        body: JSON.stringify({ action }),
      }
    );
    showToast(res.detail || `容器 ${container.name} ${action} 完成`);
    await loadContainers();
  } catch (err) {
    showToast(`容器操作失敗：${err.message}`, true);
  }
}

async function refreshContainerLogsBody() {
  const target = controlState.activeContainerTarget;
  const bodyEl = document.getElementById("container-logs-body");
  if (!target || !bodyEl) return;
  bodyEl.textContent = "正在載入容器日誌...";
  try {
    const targetId = target.id || target.name;
    const res = await apiFetch(
      `/api/v1/control/containers/${encodeURIComponent(targetId)}/logs?tail=200`
    );
    const lines = Array.isArray(res.lines) ? res.lines : [];
    bodyEl.textContent = lines.length ? lines.join("\n") : "(目前無容器日誌輸出)";
  } catch (err) {
    bodyEl.textContent = `載入容器日誌失敗：${err.message}`;
    showToast(`載入容器日誌失敗：${err.message}`, true);
  }
}

function openContainerLogsModal(container) {
  const modal = document.getElementById("container-logs-modal");
  const titleEl = document.getElementById("container-logs-title");
  if (!modal || !titleEl) return;
  controlState.activeContainerTarget = container;
  titleEl.textContent = `容器日誌 — ${container.name} (${container.id})`;
  modal.classList.remove("hidden");
  refreshContainerLogsBody();
}

function closeContainerLogsModal() {
  const modal = document.getElementById("container-logs-modal");
  if (modal) modal.classList.add("hidden");
  controlState.activeContainerTarget = null;
}

export function bindControlEvents({ onOpenUnitLogs } = {}) {
  controlState.onOpenUnitLogs = onOpenUnitLogs || null;

  document.getElementById("btn-refresh-procs")?.addEventListener("click", loadProcesses);
  document.getElementById("proc-search")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadProcesses();
  });
  document.getElementById("proc-sort")?.addEventListener("change", renderProcessesTable);
  document.getElementById("proc-auto-refresh")?.addEventListener("change", () => {
    syncControlTimersForTab(controlState.activeTab);
  });

  document.getElementById("btn-refresh-svcs")?.addEventListener("click", loadServices);
  document.getElementById("svc-search")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadServices();
  });
  document.getElementById("svc-state-filter")?.addEventListener("change", renderServicesTable);

  document.getElementById("btn-refresh-logs")?.addEventListener("click", loadLogs);
  document.getElementById("log-unit")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadLogs();
  });
  document.getElementById("log-priority")?.addEventListener("change", loadLogs);
  document.getElementById("log-since")?.addEventListener("change", loadLogs);
  document.getElementById("log-keyword")?.addEventListener("input", renderLogs);
  document.getElementById("log-keyword")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") renderLogs();
  });
  document.getElementById("log-live-tail")?.addEventListener("change", () => {
    syncControlTimersForTab(controlState.activeTab);
  });
  document.getElementById("btn-export-logs")?.addEventListener("click", exportLogs);

  document.getElementById("btn-refresh-containers")?.addEventListener("click", loadContainers);
  document
    .getElementById("btn-container-logs-refresh")
    ?.addEventListener("click", refreshContainerLogsBody);
  document
    .getElementById("btn-container-logs-close")
    ?.addEventListener("click", closeContainerLogsModal);

  const containerModal = document.getElementById("container-logs-modal");
  containerModal?.addEventListener("click", (e) => {
    if (e.target === containerModal) closeContainerLogsModal();
  });
  document.addEventListener("keydown", (e) => {
    if (
      e.key === "Escape" &&
      containerModal &&
      !containerModal.classList.contains("hidden")
    ) {
      closeContainerLogsModal();
    }
  });
}
