import { apiFetch } from "./api.js";
import { el, formatTime, renderEmptyRow, showConfirm, showToast } from "./ui.js";

const KEY_SEQUENCES = {
  "ctrl-c": "\x03",
  "ctrl-d": "\x04",
  "ctrl-l": "\x0c",
  tab: "\t",
  esc: "\x1b",
};

const MIN_COLS = 10;
const MAX_COLS = 500;
const MIN_ROWS = 5;
const MAX_ROWS = 200;

function clampTerminalSize(cols, rows) {
  const rawCols = Number(cols);
  const rawRows = Number(rows);
  const safeCols = Number.isFinite(rawCols) ? Math.round(rawCols) : 80;
  const safeRows = Number.isFinite(rawRows) ? Math.round(rawRows) : 24;
  return {
    cols: Math.max(MIN_COLS, Math.min(MAX_COLS, safeCols)),
    rows: Math.max(MIN_ROWS, Math.min(MAX_ROWS, safeRows)),
  };
}

const termState = {
  tabs: [],
  activeTabId: null,
  nextNum: 1,
  capabilities: null,
  initialized: false,
};

function getActiveTab() {
  return termState.tabs.find((t) => t.id === termState.activeTabId) || null;
}

function getTabTerminal(tab) {
  return tab ? tab.term || tab.fallback : null;
}

function appendFallbackOutput(fbState, rawChunk) {
  let chunk = String(rawChunk || "").replace(/\r\n/g, "\n");
  chunk = chunk.replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "");

  const clearIdx = chunk.lastIndexOf("\x1b[2J");
  if (clearIdx !== -1) {
    fbState.buffer = "";
    chunk = chunk.slice(clearIdx + 4);
  }

  chunk = chunk.replace(/\r\x1b\[K/g, "\r");
  chunk = chunk.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "");

  for (let i = 0; i < chunk.length; i++) {
    const ch = chunk[i];
    if (ch === "\b") {
      if (fbState.buffer.length > 0 && fbState.buffer[fbState.buffer.length - 1] !== "\n") {
        fbState.buffer = fbState.buffer.slice(0, -1);
      }
    } else if (ch === "\r") {
      const lastNl = fbState.buffer.lastIndexOf("\n");
      fbState.buffer = lastNl === -1 ? "" : fbState.buffer.slice(0, lastNl + 1);
    } else {
      fbState.buffer += ch;
    }
  }

  if (fbState.buffer.length > 100000) {
    fbState.buffer = fbState.buffer.slice(-80000);
  }
}

function updateTabStatus(tab, connected, text, badgeTone) {
  tab.connected = connected;
  tab.statusText = text;
  tab.statusTone = badgeTone || (connected ? "badge-ok" : "badge-neutral");
  if (tab.id === termState.activeTabId) {
    syncActiveToolbar();
  }
  renderTermTabsBar();
}

function syncActiveToolbar() {
  const tab = getActiveTab();
  const statusEl = document.getElementById("term-status");
  const btnConnect = document.getElementById("btn-term-connect");
  const btnDisconnect = document.getElementById("btn-term-disconnect");
  if (!tab) return;

  if (statusEl) {
    statusEl.textContent = tab.statusText;
    statusEl.className = `badge ${tab.statusTone}`;
  }
  if (btnConnect) btnConnect.classList.toggle("hidden", tab.connected);
  if (btnDisconnect) btnDisconnect.classList.toggle("hidden", !tab.connected);
}

function renderTermTabsBar() {
  const bar = document.getElementById("term-tabs-bar");
  if (!bar) return;
  bar.replaceChildren();

  for (const tab of termState.tabs) {
    const isActive = tab.id === termState.activeTabId;
    const item = el("div", `term-tab${isActive ? " active" : ""}`);
    item.setAttribute("role", "tab");
    item.setAttribute("aria-selected", String(isActive));

    const dot = el(
      "span",
      tab.connected ? "text-emerald" : "text-muted",
      tab.connected ? "●" : "○"
    );
    const label = el("span", "", tab.title);
    const closeBtn = el("button", "term-tab-close", "×");
    closeBtn.type = "button";
    closeBtn.title = `關閉 ${tab.title}`;
    closeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeTerminalTab(tab.id);
    });

    item.addEventListener("click", () => selectTerminalTab(tab.id));
    item.append(dot, label, closeBtn);
    bar.append(item);
  }
}

function ensureTabTerminal(tab) {
  if (typeof window.Terminal === "function") {
    if (tab.term) return;
    tab.term = new window.Terminal({
      cursorBlink: true,
      fontSize: tab.fontSize,
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
      theme: { background: "#020617", foreground: "#e2e8f0", cursor: "#22d3ee" },
    });

    if (window.FitAddon && typeof window.FitAddon.FitAddon === "function") {
      tab.fitAddon = new window.FitAddon.FitAddon();
      tab.term.loadAddon(tab.fitAddon);
    }

    tab.term.open(tab.mountNode);
    if (tab.fitAddon && tab.mountNode.offsetParent !== null) {
      tab.fitAddon.fit();
    }

    tab.term.onData((data) => {
      if (tab.ws && tab.ws.readyState === WebSocket.OPEN) {
        tab.ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    tab.resizeObserver = new ResizeObserver(() => {
      if (
        tab.id !== termState.activeTabId ||
        !tab.fitAddon ||
        !tab.term ||
        tab.mountNode.offsetParent === null
      ) {
        return;
      }
      tab.fitAddon.fit();
      if (tab.ws && tab.ws.readyState === WebSocket.OPEN) {
        const size = clampTerminalSize(tab.term.cols, tab.term.rows);
        tab.ws.send(JSON.stringify({ type: "resize", cols: size.cols, rows: size.rows }));
      }
    });
    tab.resizeObserver.observe(tab.mountNode);
    return;
  }

  if (tab.fallback) return;
  tab.mountNode.replaceChildren();

  const fbState = {
    buffer: "[離線輕量終端機就緒 — 點擊「建立連線」開啟互動 Shell]\n",
  };
  const out = el("pre", "fallback-term-out", fbState.buffer);
  out.style.fontSize = `${tab.fontSize}px`;

  const bar = el("div", "fallback-term-bar");
  const input = el("input", "input-field grow mono");
  input.type = "text";
  input.placeholder = "輸入 Linux 指令按 Enter 送出（Up/Down 歷史、Ctrl+L 清空、Tab 補全）...";

  const btnCtrlC = el("button", "btn btn-danger", "Ctrl+C");
  btnCtrlC.type = "button";
  btnCtrlC.addEventListener("click", () => {
    sendRawToTab(tab, "\x03");
    input.focus();
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const cmd = input.value;
      if (cmd.trim()) {
        if (tab.cmdHistory[tab.cmdHistory.length - 1] !== cmd) {
          tab.cmdHistory.push(cmd);
          if (tab.cmdHistory.length > 200) tab.cmdHistory.shift();
        }
      }
      tab.historyIdx = -1;
      tab.historyDraft = "";
      if (tab.ws && tab.ws.readyState === WebSocket.OPEN) {
        tab.ws.send(JSON.stringify({ type: "input", data: `${cmd}\r` }));
        input.value = "";
      } else {
        showToast("請先建立終端機連線", true);
      }
      return;
    }

    if (e.key === "ArrowUp") {
      if (!tab.cmdHistory.length) return;
      e.preventDefault();
      if (tab.historyIdx === -1) {
        tab.historyDraft = input.value;
        tab.historyIdx = tab.cmdHistory.length - 1;
      } else if (tab.historyIdx > 0) {
        tab.historyIdx -= 1;
      }
      input.value = tab.cmdHistory[tab.historyIdx] || "";
      return;
    }

    if (e.key === "ArrowDown") {
      if (tab.historyIdx === -1) return;
      e.preventDefault();
      if (tab.historyIdx < tab.cmdHistory.length - 1) {
        tab.historyIdx += 1;
        input.value = tab.cmdHistory[tab.historyIdx] || "";
      } else {
        tab.historyIdx = -1;
        input.value = tab.historyDraft;
      }
      return;
    }

    if (e.ctrlKey && e.key.toLowerCase() === "l") {
      e.preventDefault();
      fbState.buffer = "";
      out.textContent = "";
      return;
    }

    if (e.ctrlKey && e.key.toLowerCase() === "c") {
      const hasSelection = input.selectionStart !== input.selectionEnd;
      if (!hasSelection && tab.ws && tab.ws.readyState === WebSocket.OPEN) {
        e.preventDefault();
        tab.ws.send(JSON.stringify({ type: "input", data: "\x03" }));
      }
      return;
    }

    if (e.key === "Tab" && tab.ws && tab.ws.readyState === WebSocket.OPEN) {
      e.preventDefault();
      if (input.value) {
        tab.ws.send(JSON.stringify({ type: "input", data: `${input.value}\t` }));
        input.value = "";
      } else {
        tab.ws.send(JSON.stringify({ type: "input", data: "\t" }));
      }
    }
  });

  bar.append(input, btnCtrlC);
  tab.mountNode.append(out, bar);

  tab.fallback = {
    cols: 100,
    rows: 28,
    write(text) {
      appendFallbackOutput(fbState, text);
      out.textContent = fbState.buffer;
      out.scrollTop = out.scrollHeight;
    },
    writeln(text) {
      this.write(`${text}\n`);
    },
    clear() {
      fbState.buffer = "";
      out.textContent = "";
    },
    reset() {
      fbState.buffer = "";
      out.textContent = "";
    },
    focus() {
      input.focus();
    },
    setFontSize(size) {
      out.style.fontSize = `${size}px`;
    },
  };
}

function createTerminalTab() {
  const mount = document.getElementById("terminal-mount");
  if (!mount) return null;

  const num = termState.nextNum++;
  const mountNode = el("div", "w-full");
  mountNode.style.flex = "1 1 auto";
  mountNode.style.minHeight = "0";
  mountNode.style.display = "flex";
  mountNode.style.flexDirection = "column";
  mount.append(mountNode);

  const tab = {
    id: `term-${num}`,
    title: `終端 #${num}`,
    mountNode,
    term: null,
    fitAddon: null,
    fallback: null,
    ws: null,
    pingTimer: null,
    resizeObserver: null,
    connecting: false,
    connected: false,
    statusText: "未連線",
    statusTone: "badge-neutral",
    fontSize: 13,
    cmdHistory: [],
    historyIdx: -1,
    historyDraft: "",
  };

  termState.tabs.push(tab);
  selectTerminalTab(tab.id);
  return tab;
}

function selectTerminalTab(tabId) {
  termState.activeTabId = tabId;
  for (const tab of termState.tabs) {
    const active = tab.id === tabId;
    tab.mountNode.classList.toggle("hidden", !active);
    tab.mountNode.style.display = active ? "flex" : "none";
  }
  const activeTab = getActiveTab();
  if (activeTab) {
    ensureTabTerminal(activeTab);
  }
  renderTermTabsBar();
  syncActiveToolbar();
  fitActiveTerminal();
  getTabTerminal(activeTab)?.focus();
}

function detachTabSocket(tab, reason = "Reconnecting") {
  if (!tab) return;
  if (tab.pingTimer) {
    clearInterval(tab.pingTimer);
    tab.pingTimer = null;
  }
  if (tab.ws) {
    const oldWs = tab.ws;
    tab.ws = null;
    oldWs.onclose = null;
    oldWs.onmessage = null;
    if (oldWs.readyState === WebSocket.OPEN || oldWs.readyState === WebSocket.CONNECTING) {
      oldWs.close(1000, reason);
    }
  }
}

function cleanupTabResources(tab) {
  detachTabSocket(tab, "Tab closed");
  if (tab.resizeObserver) {
    tab.resizeObserver.disconnect();
    tab.resizeObserver = null;
  }
  if (tab.term && typeof tab.term.dispose === "function") {
    tab.term.dispose();
    tab.term = null;
  }
  tab.mountNode.remove();
}

function closeTerminalTab(tabId) {
  const idx = termState.tabs.findIndex((t) => t.id === tabId);
  if (idx === -1) return;

  const [removed] = termState.tabs.splice(idx, 1);
  cleanupTabResources(removed);

  if (!termState.tabs.length) {
    createTerminalTab();
    return;
  }

  if (termState.activeTabId === tabId) {
    const nextIdx = Math.min(idx, termState.tabs.length - 1);
    selectTerminalTab(termState.tabs[nextIdx].id);
  } else {
    renderTermTabsBar();
  }
}

export function fitActiveTerminal() {
  const tab = getActiveTab();
  if (!tab || !tab.fitAddon || tab.mountNode.offsetParent === null) return;
  setTimeout(() => {
    if (!tab.fitAddon || !tab.term || tab.mountNode.offsetParent === null) return;
    tab.fitAddon.fit();
    if (tab.ws && tab.ws.readyState === WebSocket.OPEN) {
      const size = clampTerminalSize(tab.term.cols, tab.term.rows);
      tab.ws.send(JSON.stringify({ type: "resize", cols: size.cols, rows: size.rows }));
    }
  }, 40);
}

async function connectActiveTerminal() {
  const tab = getActiveTab() || createTerminalTab();
  if (!tab || tab.connecting) return;
  tab.connecting = true;

  try {
    ensureTabTerminal(tab);
    if (tab.fitAddon && tab.mountNode.offsetParent !== null) {
      tab.fitAddon.fit();
    }
    const term = getTabTerminal(tab);
    const shell = document.getElementById("term-shell")?.value || "/bin/bash";

    if (tab.ws) {
      detachTabSocket(tab, "Reconnecting");
    }

    updateTabStatus(tab, true, "核發票證與連線中...", "badge-info");
    const size = clampTerminalSize(term?.cols ?? 80, term?.rows ?? 24);
    const ticketRes = await apiFetch("/api/v1/terminal/tickets", {
      method: "POST",
      body: JSON.stringify({
        shell,
        cols: size.cols,
        rows: size.rows,
      }),
    });

    if (!termState.tabs.includes(tab)) {
      return;
    }

    const wsProto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${wsProto}//${location.host}${ticketRes.ws_path}`);
    tab.ws = ws;
    term?.reset();

    ws.onmessage = (evt) => {
      const msg = JSON.parse(evt.data);
      if (msg.type === "ready") {
        updateTabStatus(
          tab,
          true,
          `已連線 (${msg.shell} · ${msg.cols}x${msg.rows})`,
          "badge-ok"
        );
        term?.focus();
        loadTerminalSessions();
      } else if (msg.type === "output") {
        term?.write(msg.data);
      } else if (msg.type === "error") {
        showToast(`終端機錯誤：${msg.message}`, true);
      } else if (msg.type === "exit") {
        term?.writeln(`\r\n[會話結束: ${msg.reason}]`);
      }
    };

    tab.pingTimer = setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping" }));
      }
    }, 25000);

    ws.onclose = (evt) => {
      if (tab.pingTimer) {
        clearInterval(tab.pingTimer);
        tab.pingTimer = null;
      }
      if (tab.ws === ws) {
        tab.ws = null;
      }
      updateTabStatus(
        tab,
        false,
        `已中斷 (code ${evt.code})`,
        evt.code === 1000 ? "badge-neutral" : "badge-warn"
      );
      loadTerminalSessions();
    };
  } catch (err) {
    showToast(`無法建立終端機連線：${err.message}`, true);
    updateTabStatus(tab, false, "連線失敗", "badge-err");
  } finally {
    tab.connecting = false;
  }
}

function disconnectActiveTerminal() {
  const tab = getActiveTab();
  if (!tab || !tab.ws) return;
  detachTabSocket(tab, "User disconnected");
  updateTabStatus(tab, false, "已中斷 (User disconnected)", "badge-neutral");
  loadTerminalSessions();
}

function sendRawToTab(tab, data) {
  if (!tab || !tab.ws || tab.ws.readyState !== WebSocket.OPEN) {
    showToast("終端機尚未連線", true);
    return;
  }
  tab.ws.send(JSON.stringify({ type: "input", data }));
  getTabTerminal(tab)?.focus();
}

function adjustFontSize(delta) {
  const tab = getActiveTab();
  if (!tab) return;
  tab.fontSize = Math.max(11, Math.min(22, tab.fontSize + delta));
  if (tab.term) {
    tab.term.options.fontSize = tab.fontSize;
    fitActiveTerminal();
  } else if (tab.fallback) {
    tab.fallback.setFontSize(tab.fontSize);
  }
  getTabTerminal(tab)?.focus();
}

function clearActiveTerminal() {
  const tab = getActiveTab();
  const term = getTabTerminal(tab);
  if (!term) return;
  term.clear();
  term.focus();
}

function toggleFullscreen() {
  const panel = document.getElementById("terminal-panel");
  const btn = document.getElementById("btn-term-fullscreen");
  if (!panel) return;
  const isFull = panel.classList.toggle("fullscreen");
  if (btn) btn.textContent = isFull ? "退出全螢幕" : "全螢幕";
  fitActiveTerminal();
}

export function setTerminalCapabilities(cap) {
  termState.capabilities = cap || null;
  const select = document.getElementById("term-shell");
  if (!select) return;

  const shells =
    cap && Array.isArray(cap.terminal_allowed_shells) && cap.terminal_allowed_shells.length
      ? cap.terminal_allowed_shells
      : ["/bin/bash", "/bin/sh"];
  const previous = select.value;

  select.replaceChildren();
  for (const sh of shells) {
    const opt = el("option", "", sh);
    opt.value = sh;
    select.append(opt);
  }

  if (shells.includes(previous)) {
    select.value = previous;
  } else if (cap?.terminal_default_shell && shells.includes(cap.terminal_default_shell)) {
    select.value = cap.terminal_default_shell;
  }
}

export async function loadTerminalSessions() {
  const tbody = document.getElementById("term-sessions-tbody");
  if (!tbody) return;
  try {
    const sessions = await apiFetch("/api/v1/terminal/sessions");
    const list = Array.isArray(sessions) ? sessions : [];
    if (!list.length) {
      renderEmptyRow(tbody, 7, "目前沒有作用中的終端機工作階段。");
      return;
    }

    tbody.replaceChildren();
    for (const s of list) {
      const tr = el("tr");
      const actionsTd = el("td", "text-right nowrap");
      const termBtn = el("button", "btn btn-danger", "終止");
      termBtn.type = "button";
      termBtn.addEventListener("click", () => terminateSession(s.session_id));
      actionsTd.append(termBtn);

      tr.append(
        el("td", "mono text-cyan", s.session_id),
        el("td", "mono", s.shell),
        el("td", "mono text-muted", `${s.cols}x${s.rows}`),
        el("td", "mono text-muted", s.client_ip),
        el("td", "mono text-muted", s.pid ?? "-"),
        el("td", "mono text-muted nowrap", formatTime(s.last_activity_at)),
        actionsTd
      );
      tbody.append(tr);
    }
  } catch (err) {
    if (err.status === 401 || err.status === 503) {
      renderEmptyRow(tbody, 7, "請先設定有效的 API Token 以檢視工作階段。");
      return;
    }
    renderEmptyRow(tbody, 7, `無法載入終端機工作階段：${err.message}`);
  }
}

async function terminateSession(sessionId) {
  const ok = await showConfirm(
    "確認終止工作階段",
    `確定要強制關閉終端機工作階段 ${sessionId}？`
  );
  if (!ok) return;
  try {
    await apiFetch(`/api/v1/terminal/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    });
    showToast(`已終止工作階段 ${sessionId}`);
    await loadTerminalSessions();
  } catch (err) {
    showToast(`終止工作階段失敗：${err.message}`, true);
  }
}

export function ensureTerminalInitialized() {
  if (!termState.initialized) {
    termState.initialized = true;
    createTerminalTab();
  } else {
    fitActiveTerminal();
  }
}

export function bindTerminalEvents() {
  document.getElementById("btn-term-new")?.addEventListener("click", () => {
    if (!termState.initialized) {
      ensureTerminalInitialized();
      return;
    }
    createTerminalTab();
  });

  document.getElementById("btn-term-connect")?.addEventListener("click", connectActiveTerminal);
  document
    .getElementById("btn-term-disconnect")
    ?.addEventListener("click", disconnectActiveTerminal);
  document.getElementById("btn-term-font-dec")?.addEventListener("click", () => adjustFontSize(-1));
  document.getElementById("btn-term-font-inc")?.addEventListener("click", () => adjustFontSize(1));
  document.getElementById("btn-term-clear")?.addEventListener("click", clearActiveTerminal);
  document
    .getElementById("btn-term-fullscreen")
    ?.addEventListener("click", toggleFullscreen);
  document
    .getElementById("btn-refresh-sessions")
    ?.addEventListener("click", loadTerminalSessions);

  document.getElementById("term-snippets")?.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-cmd]");
    if (!btn) return;
    const cmd = btn.dataset.cmd;
    if (cmd) sendRawToTab(getActiveTab(), `${cmd}\r`);
  });

  document.getElementById("term-keys")?.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-key]");
    if (!btn) return;
    const seq = KEY_SEQUENCES[btn.dataset.key];
    if (seq) sendRawToTab(getActiveTab(), seq);
  });
}
