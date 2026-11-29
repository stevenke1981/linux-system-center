import { apiFetch, getToken, setToken } from "./js/api.js";
import { bindAuditEvents, loadAudit } from "./js/audit.js";
import {
  bindControlEvents,
  loadContainers,
  loadLogs,
  loadProcesses,
  loadServices,
  setControlCapabilities,
  syncControlTimersForTab,
} from "./js/control.js";
import {
  bindFilesEvents,
  ensureFilesInitialized,
  resetFilesInitialized,
  setFileCapabilities,
} from "./js/files.js";
import {
  bindOverviewEvents,
  initCharts,
  loadNetworkTab,
  preloadHistory,
  refreshOverviewCharts,
  renderOverview,
} from "./js/overview.js";
import {
  bindTerminalEvents,
  ensureTerminalInitialized,
  fitActiveTerminal,
  loadTerminalSessions,
  setTerminalCapabilities,
} from "./js/terminal.js";
import { showToast, updateTokenBadge, updateVendorBadge } from "./js/ui.js";

const appState = {
  activeTab: "overview",
  telemetryWs: null,
  telemetryRetryMs: 1500,
  telemetryRetryTimer: null,
  telemetryInterval: 2,
  telemetryPaused: false,
  telemetryConnectSeq: 0,
  requireTelemetryAuth: null,
  healthPromise: null,
  capabilities: null,
};

function updateModeBadgeFromHealth(health) {
  const badge = document.getElementById("mode-badge");
  if (!badge || !health) return;
  if (health.provider === "mock") {
    badge.textContent = "Mock 模擬模式";
    badge.className = "badge badge-info";
  } else {
    badge.textContent = `Native (${health.provider})`;
    badge.className = "badge badge-ok";
  }
}

function updateModeBadgeFromCapabilities(cap) {
  const badge = document.getElementById("mode-badge");
  if (!badge || !cap) return;
  const modes = [
    cap.provider_mode,
    cap.control_mode,
    cap.terminal_mode,
    cap.file_manager_mode,
  ];
  if (modes.every((m) => m === "mock")) {
    badge.textContent = "Mock 模擬模式";
    badge.className = "badge badge-info";
  } else if (modes.every((m) => m === "linux")) {
    badge.textContent = "Linux Native";
    badge.className = "badge badge-ok";
  } else {
    badge.textContent = `混合 (${cap.provider_mode}/${cap.control_mode})`;
    badge.className = "badge badge-info";
  }
}

function formatCapabilitiesSummary(cap) {
  const allowDeny = (flag) => (flag ? "允許" : "停用");
  const units =
    Array.isArray(cap.allowed_units) && cap.allowed_units.length
      ? cap.allowed_units.join(", ")
      : "全部 (未限制)";
  const roots =
    Array.isArray(cap.file_manager_roots) && cap.file_manager_roots.length
      ? cap.file_manager_roots.join(", ")
      : "無";
  const shells =
    Array.isArray(cap.terminal_allowed_shells) && cap.terminal_allowed_shells.length
      ? cap.terminal_allowed_shells.join(", ")
      : cap.terminal_default_shell;

  return [
    `版本: v${cap.version} · 票證儲存: ${cap.ticket_store}`,
    `模式: 遙測=${cap.provider_mode}, 控制=${cap.control_mode}, 終端=${cap.terminal_mode}, 檔案=${cap.file_manager_mode}`,
    `權限: 行程訊號=${allowDeny(cap.allow_process_kill)} · 服務變更=${allowDeny(cap.allow_service_mutations)} · 容器變更=${allowDeny(cap.allow_container_mutations)} · 檔案寫入=${allowDeny(cap.allow_file_mutations)}`,
    `允許服務單元: ${units}`,
    `檔案沙盒根目錄: ${roots}`,
    `終端機 Shell (${cap.terminal_max_sessions} max): ${shells}`,
  ].join("\n");
}

async function ensureTelemetryAuthPolicy() {
  if (appState.requireTelemetryAuth !== null) {
    return appState.requireTelemetryAuth;
  }
  if (!appState.healthPromise) {
    appState.healthPromise = apiFetch("/api/v1/health")
      .then((health) => {
        appState.requireTelemetryAuth = Boolean(health?.require_telemetry_auth);
        if (!appState.capabilities) {
          updateModeBadgeFromHealth(health);
        }
        return appState.requireTelemetryAuth;
      })
      .finally(() => {
        appState.healthPromise = null;
      });
  }
  return appState.healthPromise;
}

async function loadCapabilities() {
  const capStatusEl = document.getElementById("token-cap-status");

  if (!getToken()) {
    appState.capabilities = null;
    setControlCapabilities(null);
    setFileCapabilities(null);
    setTerminalCapabilities(null);
    if (capStatusEl) {
      capStatusEl.textContent =
        "尚未設定 API Token。設定 Token 後可載入執行環境與權限策略。";
    }
    try {
      await ensureTelemetryAuthPolicy();
    } catch {
      // Ignore transient startup errors
    }
    return;
  }

  try {
    const cap = await apiFetch("/api/v1/control/capabilities");
    appState.capabilities = cap;
    updateModeBadgeFromCapabilities(cap);
    setControlCapabilities(cap);
    setFileCapabilities(cap);
    setTerminalCapabilities(cap);
    if (capStatusEl) {
      capStatusEl.textContent = formatCapabilitiesSummary(cap);
    }
  } catch (err) {
    if (capStatusEl) {
      capStatusEl.textContent = `無法驗證權限策略：${err.message}`;
    }
    if (err.status === 401) {
      showToast("API Token 無效，請重新檢查設定", true);
    }
  }
}

function updatePauseButtonUi() {
  const btn = document.getElementById("btn-telemetry-pause");
  if (!btn) return;
  if (appState.telemetryPaused) {
    btn.textContent = "恢復更新";
    btn.className = "btn btn-primary btn-sm";
  } else {
    btn.textContent = "暫停更新";
    btn.className = "btn btn-secondary btn-sm";
  }
}

function sendTelemetryControl(payload) {
  const ws = appState.telemetryWs;
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function scheduleTelemetryReconnect() {
  if (appState.telemetryRetryTimer) {
    clearTimeout(appState.telemetryRetryTimer);
  }
  appState.telemetryRetryTimer = setTimeout(connectTelemetryWs, appState.telemetryRetryMs);
  appState.telemetryRetryMs = Math.min(10000, Math.round(appState.telemetryRetryMs * 1.5));
}

function closeExistingTelemetryWs(reason = "Reconnecting") {
  const prev = appState.telemetryWs;
  if (prev) {
    appState.telemetryWs = null;
    prev.onclose = null;
    prev.onmessage = null;
    if (prev.readyState === WebSocket.OPEN || prev.readyState === WebSocket.CONNECTING) {
      prev.close(1000, reason);
    }
  }
}

async function connectTelemetryWs() {
  const dot = document.getElementById("ws-dot");
  const seq = ++appState.telemetryConnectSeq;
  if (appState.telemetryRetryTimer) {
    clearTimeout(appState.telemetryRetryTimer);
    appState.telemetryRetryTimer = null;
  }

  closeExistingTelemetryWs("Reconnecting");

  const intervalSel = document.getElementById("telemetry-interval");
  const intervalVal = Number(intervalSel?.value || appState.telemetryInterval || 2);
  appState.telemetryInterval =
    Number.isFinite(intervalVal) && intervalVal >= 1 ? intervalVal : 2;

  let requireAuth = false;
  try {
    requireAuth = await ensureTelemetryAuthPolicy();
  } catch {
    if (seq !== appState.telemetryConnectSeq) return;
    dot?.classList.add("offline");
    scheduleTelemetryReconnect();
    return;
  }
  if (seq !== appState.telemetryConnectSeq) return;

  let ticketQuery = "";
  if (requireAuth) {
    if (!getToken()) {
      dot?.classList.add("offline");
      const hostMeta = document.getElementById("host-meta");
      if (hostMeta && !appState.capabilities) {
        hostMeta.textContent = "遙測串流受保護 — 請先點擊右上角設定 API Token";
      }
      return;
    }

    try {
      const ticketRes = await apiFetch("/api/v1/telemetry/tickets", {
        method: "POST",
      });
      if (seq !== appState.telemetryConnectSeq) return;
      ticketQuery = `&ticket=${encodeURIComponent(ticketRes.ticket)}`;
    } catch (err) {
      if (seq !== appState.telemetryConnectSeq) return;
      dot?.classList.add("offline");
      if (err.status === 401 || err.status === 503) {
        showToast(`無法驗證遙測串流權限：${err.message}`, true);
        return;
      }
      scheduleTelemetryReconnect();
      return;
    }
  }

  const wsProto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(
    `${wsProto}//${location.host}/ws/v1/telemetry?interval=${encodeURIComponent(
      String(appState.telemetryInterval)
    )}${ticketQuery}`
  );
  appState.telemetryWs = ws;

  ws.onopen = () => {
    appState.telemetryRetryMs = 1500;
    dot?.classList.remove("offline");
    if (appState.telemetryPaused) {
      sendTelemetryControl({ type: "pause", paused: true });
    }
  };

  ws.onmessage = (evt) => {
    const payload = JSON.parse(evt.data);
    if (payload.error) {
      showToast(payload.error.message || "遙測串流錯誤", true);
      return;
    }
    renderOverview(payload);
  };

  ws.onclose = (evt) => {
    if (appState.telemetryWs !== ws) return;
    appState.telemetryWs = null;
    dot?.classList.add("offline");

    if (evt.code === 1008) {
      appState.requireTelemetryAuth = null;
      showToast(`遙測連線遭伺服器拒絕 (${evt.reason || "code 1008"})`, true);
      return;
    }

    scheduleTelemetryReconnect();
  };
}

function refreshActiveTabContent(tabName) {
  if (tabName === "overview") refreshOverviewCharts();
  else if (tabName === "processes") loadProcesses();
  else if (tabName === "services") loadServices();
  else if (tabName === "logs") loadLogs();
  else if (tabName === "containers") loadContainers();
  else if (tabName === "files") ensureFilesInitialized();
  else if (tabName === "network") loadNetworkTab();
  else if (tabName === "terminal") {
    ensureTerminalInitialized();
    fitActiveTerminal();
    loadTerminalSessions();
  } else if (tabName === "audit") {
    loadAudit();
  }
}

function switchTab(tabName) {
  const panel = document.getElementById(`tab-${tabName}`);
  if (!panel) return;

  appState.activeTab = tabName;
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.add("hidden"));
  panel.classList.remove("hidden");
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });

  syncControlTimersForTab(tabName);
  refreshActiveTabContent(tabName);
}

function bindAppEvents() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  const modal = document.getElementById("token-modal");
  const input = document.getElementById("token-input");
  const openTokenBtn = document.getElementById("btn-open-token");
  const cancelBtn = document.getElementById("btn-token-cancel");
  const clearBtn = document.getElementById("btn-token-clear");
  const saveBtn = document.getElementById("btn-token-save");

  const closeTokenModal = () => modal?.classList.add("hidden");

  openTokenBtn?.addEventListener("click", () => {
    if (!modal || !input) return;
    input.value = getToken();
    modal.classList.remove("hidden");
    input.focus();
    if (getToken()) {
      loadCapabilities();
    }
  });

  cancelBtn?.addEventListener("click", closeTokenModal);
  modal?.addEventListener("click", (e) => {
    if (e.target === modal) closeTokenModal();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal && !modal.classList.contains("hidden")) {
      closeTokenModal();
    }
  });

  const applyTokenAndReload = async () => {
    if (!input) return;
    setToken(input.value);
    updateTokenBadge();
    resetFilesInitialized();
    closeTokenModal();
    await loadCapabilities();
    preloadHistory();
    appState.telemetryRetryMs = 1500;
    connectTelemetryWs();
    if (appState.activeTab !== "overview") {
      refreshActiveTabContent(appState.activeTab);
    }
    showToast("已更新 API Token");
  };

  clearBtn?.addEventListener("click", async () => {
    setToken("");
    updateTokenBadge();
    resetFilesInitialized();
    closeTokenModal();
    await loadCapabilities();
    if (appState.requireTelemetryAuth) {
      appState.telemetryConnectSeq += 1;
      if (appState.telemetryRetryTimer) {
        clearTimeout(appState.telemetryRetryTimer);
        appState.telemetryRetryTimer = null;
      }
      closeExistingTelemetryWs("Token cleared");
      document.getElementById("ws-dot")?.classList.add("offline");
    }
    showToast("已清除 API Token");
  });

  saveBtn?.addEventListener("click", applyTokenAndReload);
  input?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      applyTokenAndReload();
    }
  });
}

function boot() {
  updateTokenBadge();
  updateVendorBadge();
  updatePauseButtonUi();
  initCharts();

  bindOverviewEvents({
    onIntervalChange: (val) => {
      appState.telemetryInterval = val;
      sendTelemetryControl({ type: "set_interval", interval: val });
    },
    onTogglePause: () => {
      appState.telemetryPaused = !appState.telemetryPaused;
      updatePauseButtonUi();
      sendTelemetryControl({ type: "pause", paused: appState.telemetryPaused });
    },
  });

  bindControlEvents({
    onOpenUnitLogs: (unit) => {
      const logUnitInput = document.getElementById("log-unit");
      if (logUnitInput) logUnitInput.value = unit;
      switchTab("logs");
    },
  });

  bindFilesEvents();
  bindTerminalEvents();
  bindAuditEvents();
  bindAppEvents();

  loadCapabilities();
  preloadHistory();
  connectTelemetryWs();
}

boot();
