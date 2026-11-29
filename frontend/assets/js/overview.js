import { apiFetch } from "./api.js";
import {
  el,
  formatBytes,
  formatShortTime,
  formatUptime,
  renderEmptyRow,
  showToast,
} from "./ui.js";

const MAX_POINTS = 40;

const overviewState = {
  cpuChart: null,
  netChart: null,
  resizeBound: false,
  labels: [],
  timestamps: [],
  cpuSeries: [],
  memSeries: [],
  rxSeries: [],
  txSeries: [],
  lastDiskVirtualRefreshTs: 0,
};

function computeAggregateNetRates(networkList) {
  const list = Array.isArray(networkList) ? networkList : [];
  const nonLoopback = list.filter((n) => n.interface !== "lo");
  const target = nonLoopback.length ? nonLoopback : list;
  const rxBytes = target.reduce((sum, n) => sum + Math.max(0, Number(n.rx_bytes_per_sec || 0)), 0);
  const txBytes = target.reduce((sum, n) => sum + Math.max(0, Number(n.tx_bytes_per_sec || 0)), 0);
  return {
    rxKbps: Number((rxBytes / 1024).toFixed(2)),
    txKbps: Number((txBytes / 1024).toFixed(2)),
  };
}

function drawNativeLineChart(canvasId, config) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;

  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(260, Math.floor(rect.width));
  const height = Math.max(170, Math.floor(rect.height));
  if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
    canvas.width = width * dpr;
    canvas.height = height * dpr;
  }

  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  const padL = config.padL ?? 46;
  const padR = 14;
  const padT = 22;
  const padB = 22;
  const plotW = Math.max(40, width - padL - padR);
  const plotH = Math.max(40, height - padT - padB);
  const maxVal = Math.max(1, config.maxY);

  ctx.strokeStyle = "rgba(51, 65, 85, 0.45)";
  ctx.fillStyle = "#94a3b8";
  ctx.font = "11px monospace";

  const steps = 4;
  for (let i = 0; i <= steps; i++) {
    const val = (maxVal * i) / steps;
    const y = padT + plotH - (val / maxVal) * plotH;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(width - padR, y);
    ctx.stroke();
    ctx.fillText(config.formatTick(val), 4, y + 4);
  }

  const count = Math.max(MAX_POINTS, overviewState.labels.length);
  const denom = Math.max(1, count - 1);

  for (const series of config.seriesList) {
    const pts = series.data;
    if (!pts.length) continue;

    ctx.beginPath();
    pts.forEach((raw, idx) => {
      const clamped = Math.max(0, Math.min(maxVal, Number(raw) || 0));
      const x = pts.length === 1 ? padL + plotW : padL + (idx / denom) * plotW;
      const y = padT + plotH - (clamped / maxVal) * plotH;
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = series.stroke;
    ctx.lineWidth = 2;
    ctx.stroke();

    if (pts.length >= 2) {
      const lastX = padL + ((pts.length - 1) / denom) * plotW;
      ctx.lineTo(lastX, padT + plotH);
      ctx.lineTo(padL, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = series.fill;
      ctx.fill();
    }
  }

  let legendX = padL + 4;
  for (const series of config.seriesList) {
    ctx.fillStyle = series.stroke;
    const label = `■ ${series.label}`;
    ctx.fillText(label, legendX, 13);
    legendX += ctx.measureText(label).width + 14;
  }

  if (overviewState.labels.length > 0) {
    ctx.fillStyle = "#64748b";
    ctx.fillText(overviewState.labels[0], padL, height - 6);
    if (overviewState.labels.length > 1) {
      const lastLabel = overviewState.labels[overviewState.labels.length - 1];
      const w = ctx.measureText(lastLabel).width;
      ctx.fillText(lastLabel, Math.max(padL + 60, width - padR - w), height - 6);
    }
  }

  ctx.restore();
}

function drawAllNativeCharts() {
  drawNativeLineChart("telemetry-chart", {
    maxY: 100,
    padL: 40,
    formatTick: (v) => `${Math.round(v)}%`,
    seriesList: [
      {
        label: "CPU %",
        data: overviewState.cpuSeries,
        stroke: "#22d3ee",
        fill: "rgba(34, 211, 238, 0.12)",
      },
      {
        label: "Memory %",
        data: overviewState.memSeries,
        stroke: "#34d399",
        fill: "rgba(52, 211, 153, 0.10)",
      },
    ],
  });

  const peakNet = Math.max(
    10,
    ...overviewState.rxSeries,
    ...overviewState.txSeries
  );
  const netMax = Math.ceil(peakNet * 1.15);

  drawNativeLineChart("network-chart", {
    maxY: netMax,
    padL: 58,
    formatTick: (v) => `${v >= 100 ? Math.round(v) : v.toFixed(1)}K`,
    seriesList: [
      {
        label: "RX (KB/s)",
        data: overviewState.rxSeries,
        stroke: "#22d3ee",
        fill: "rgba(34, 211, 238, 0.12)",
      },
      {
        label: "TX (KB/s)",
        data: overviewState.txSeries,
        stroke: "#818cf8",
        fill: "rgba(129, 140, 248, 0.10)",
      },
    ],
  });
}

function buildChartJsOptions(yConfig) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "index", intersect: false },
    scales: {
      y: {
        ...yConfig,
        grid: { color: "rgba(51, 65, 85, 0.4)" },
        ticks: { color: "#94a3b8" },
      },
      x: {
        grid: { display: false },
        ticks: { color: "#64748b", maxTicksLimit: 8 },
      },
    },
    plugins: {
      legend: { labels: { color: "#cbd5e1" } },
    },
  };
}

export function initCharts() {
  if (typeof window.Chart === "function") {
    const cpuCanvas = document.getElementById("telemetry-chart");
    const netCanvas = document.getElementById("network-chart");

    if (overviewState.cpuChart) {
      overviewState.cpuChart.destroy();
      overviewState.cpuChart = null;
    }
    if (overviewState.netChart) {
      overviewState.netChart.destroy();
      overviewState.netChart = null;
    }

    if (cpuCanvas) {
      overviewState.cpuChart = new window.Chart(cpuCanvas.getContext("2d"), {
        type: "line",
        data: {
          labels: overviewState.labels,
          datasets: [
            {
              label: "CPU %",
              data: overviewState.cpuSeries,
              borderColor: "#22d3ee",
              backgroundColor: "rgba(34, 211, 238, 0.12)",
              fill: true,
              tension: 0.3,
              pointRadius: 0,
            },
            {
              label: "Memory %",
              data: overviewState.memSeries,
              borderColor: "#34d399",
              backgroundColor: "rgba(52, 211, 153, 0.12)",
              fill: true,
              tension: 0.3,
              pointRadius: 0,
            },
          ],
        },
        options: buildChartJsOptions({ min: 0, max: 100 }),
      });
    }

    if (netCanvas) {
      overviewState.netChart = new window.Chart(netCanvas.getContext("2d"), {
        type: "line",
        data: {
          labels: overviewState.labels,
          datasets: [
            {
              label: "RX (KB/s)",
              data: overviewState.rxSeries,
              borderColor: "#22d3ee",
              backgroundColor: "rgba(34, 211, 238, 0.12)",
              fill: true,
              tension: 0.3,
              pointRadius: 0,
            },
            {
              label: "TX (KB/s)",
              data: overviewState.txSeries,
              borderColor: "#818cf8",
              backgroundColor: "rgba(129, 140, 248, 0.12)",
              fill: true,
              tension: 0.3,
              pointRadius: 0,
            },
          ],
        },
        options: buildChartJsOptions({ beginAtZero: true, suggestedMax: 10 }),
      });
    }
    return;
  }

  if (!overviewState.resizeBound) {
    window.addEventListener("resize", drawAllNativeCharts);
    overviewState.resizeBound = true;
  }
  drawAllNativeCharts();
}

export function refreshOverviewCharts() {
  if (overviewState.cpuChart) {
    overviewState.cpuChart.resize();
    overviewState.cpuChart.update("none");
  }
  if (overviewState.netChart) {
    overviewState.netChart.resize();
    overviewState.netChart.update("none");
  }
  if (!overviewState.cpuChart || !overviewState.netChart) {
    drawAllNativeCharts();
  }
}

function pushSeriesPoint({ timestamp, label, cpu, mem, rxKbps, txKbps }) {
  overviewState.timestamps.push(timestamp);
  overviewState.labels.push(label);
  overviewState.cpuSeries.push(cpu);
  overviewState.memSeries.push(mem);
  overviewState.rxSeries.push(rxKbps);
  overviewState.txSeries.push(txKbps);

  while (overviewState.labels.length > MAX_POINTS) {
    overviewState.timestamps.shift();
    overviewState.labels.shift();
    overviewState.cpuSeries.shift();
    overviewState.memSeries.shift();
    overviewState.rxSeries.shift();
    overviewState.txSeries.shift();
  }
}

function updateCharts() {
  if (overviewState.cpuChart) {
    overviewState.cpuChart.update("none");
  }
  if (overviewState.netChart) {
    overviewState.netChart.update("none");
  }
  if (!overviewState.cpuChart || !overviewState.netChart) {
    drawAllNativeCharts();
  }
}

export async function preloadHistory() {
  try {
    const points = await apiFetch("/api/v1/system/history?limit=40");
    if (!Array.isArray(points) || !points.length) {
      return;
    }

    const livePoints = overviewState.timestamps.map((ts, idx) => ({
      timestamp: ts,
      label: overviewState.labels[idx],
      cpu: overviewState.cpuSeries[idx],
      mem: overviewState.memSeries[idx],
      rxKbps: overviewState.rxSeries[idx],
      txKbps: overviewState.txSeries[idx],
    }));

    overviewState.timestamps.length = 0;
    overviewState.labels.length = 0;
    overviewState.cpuSeries.length = 0;
    overviewState.memSeries.length = 0;
    overviewState.rxSeries.length = 0;
    overviewState.txSeries.length = 0;

    let lastHistoryMs = 0;
    for (const pt of points) {
      const ms = Date.parse(pt.timestamp) || 0;
      if (ms > lastHistoryMs) lastHistoryMs = ms;
      pushSeriesPoint({
        timestamp: pt.timestamp,
        label: formatShortTime(pt.timestamp),
        cpu: Number(pt.cpu_percent || 0),
        mem: Number(pt.memory_percent || 0),
        rxKbps: Number((Number(pt.rx_bytes_per_sec || 0) / 1024).toFixed(2)),
        txKbps: Number((Number(pt.tx_bytes_per_sec || 0) / 1024).toFixed(2)),
      });
    }

    for (const live of livePoints) {
      const liveMs = Date.parse(live.timestamp) || 0;
      if (liveMs > lastHistoryMs) {
        pushSeriesPoint(live);
      }
    }

    updateCharts();
  } catch (err) {
    if (err.status !== 401 && err.status !== 503) {
      showToast(`無法載入歷史趨勢：${err.message}`, true);
    }
  }
}

function renderCoreGrid(perCorePercent) {
  const grid = document.getElementById("cpu-cores-grid");
  if (!grid) return;
  grid.replaceChildren();

  if (!Array.isArray(perCorePercent) || !perCorePercent.length) {
    grid.append(el("div", "text-muted muted-xs", "無核心使用率資訊"));
    return;
  }

  perCorePercent.forEach((rawPct, idx) => {
    const pct = Math.max(0, Math.min(100, Number(rawPct || 0)));
    const item = el("div", "core-item");
    const head = el("div", "core-head");
    head.append(
      el("span", "text-muted", `Core ${idx}`),
      el("span", "mono text-cyan", `${pct.toFixed(1)}%`)
    );
    const barBg = el("div", "progress-bg");
    const barCls =
      pct > 90 ? "progress-fill high" : pct > 70 ? "progress-fill warn" : "progress-fill";
    const barFill = el("div", barCls);
    barFill.style.width = `${pct}%`;
    barBg.append(barFill);
    item.append(head, barBg);
    grid.append(item);
  });
}

export function renderDisks(disks) {
  const disksList = document.getElementById("disks-list");
  if (!disksList) return;
  disksList.replaceChildren();

  if (!Array.isArray(disks) || !disks.length) {
    disksList.append(el("div", "text-muted muted-xs", "查無磁碟掛載點"));
    return;
  }

  for (const d of disks) {
    const wrap = el("div");
    const row = el("div", "disk-row");
    row.append(
      el("span", "mono", `${d.mountpoint} (${d.fstype})`),
      el(
        "span",
        "text-muted tabular-nums",
        `${formatBytes(d.used_bytes)} / ${formatBytes(d.total_bytes)} (${Number(d.usage_percent).toFixed(1)}%)`
      )
    );
    const barBg = el("div", "progress-bg");
    const pct = Math.max(0, Math.min(100, Number(d.usage_percent || 0)));
    const barCls =
      pct > 85 ? "progress-fill high" : pct > 70 ? "progress-fill warn" : "progress-fill";
    const barFill = el("div", barCls);
    barFill.style.width = `${pct}%`;
    barBg.append(barFill);
    wrap.append(row, barBg);
    disksList.append(wrap);
  }
}

export async function refreshDisks() {
  const checkbox = document.getElementById("disk-include-virtual");
  const includeVirtual = Boolean(checkbox && checkbox.checked);
  try {
    const disks = await apiFetch(`/api/v1/system/disks?include_virtual=${includeVirtual}`);
    renderDisks(disks);
  } catch (err) {
    showToast(`無法讀取磁碟清單：${err.message}`, true);
  }
}

export function renderOverview(data) {
  if (!data || !data.host || !data.cpu || !data.memory) return;

  const hostMeta = document.getElementById("host-meta");
  if (hostMeta) {
    hostMeta.textContent = `${data.host.hostname} · ${data.host.os} · Kernel ${data.host.kernel}`;
  }

  const kpiCpu = document.getElementById("kpi-cpu");
  const kpiLoad = document.getElementById("kpi-load");
  const kpiMem = document.getElementById("kpi-mem");
  const kpiMemDetail = document.getElementById("kpi-mem-detail");
  const kpiCores = document.getElementById("kpi-cores");
  const kpiArch = document.getElementById("kpi-arch");
  const kpiCpuModel = document.getElementById("kpi-cpu-model");
  const kpiUptime = document.getElementById("kpi-uptime");
  const kpiSwap = document.getElementById("kpi-swap");
  const kpiTemp = document.getElementById("kpi-temp");

  if (kpiCpu) kpiCpu.textContent = `${Number(data.cpu.usage_percent).toFixed(1)}%`;
  if (kpiLoad) {
    const loads = Array.isArray(data.cpu.load_avg) ? data.cpu.load_avg : [0, 0, 0];
    kpiLoad.textContent = `Load: ${loads.map((v) => Number(v).toFixed(2)).join(" / ")}`;
  }
  if (kpiMem) kpiMem.textContent = `${Number(data.memory.usage_percent).toFixed(1)}%`;
  if (kpiMemDetail) {
    kpiMemDetail.textContent = `${formatBytes(data.memory.used_bytes)} / ${formatBytes(data.memory.total_bytes)}`;
  }
  if (kpiCores) kpiCores.textContent = `${data.cpu.logical_cores} vCPU`;
  if (kpiArch) kpiArch.textContent = data.host.arch || "--";
  if (kpiCpuModel) {
    const modelText = data.host.cpu_model ? `CPU: ${data.host.cpu_model}` : "CPU: --";
    kpiCpuModel.textContent = modelText;
    kpiCpuModel.title = data.host.cpu_model || "";
  }
  if (kpiUptime) kpiUptime.textContent = formatUptime(data.host.uptime_seconds);
  if (kpiSwap) {
    kpiSwap.textContent = `Swap: ${formatBytes(data.memory.swap_used_bytes)} / ${formatBytes(data.memory.swap_total_bytes)}`;
  }
  if (kpiTemp) {
    const hasTemp =
      data.host.temperature_c !== null &&
      data.host.temperature_c !== undefined &&
      Number.isFinite(Number(data.host.temperature_c));
    kpiTemp.textContent = hasTemp
      ? `Temp: ${Number(data.host.temperature_c).toFixed(1)} °C`
      : "Temp: N/A";
  }

  renderCoreGrid(data.cpu.per_core_percent || []);

  const rates = computeAggregateNetRates(data.network);
  pushSeriesPoint({
    timestamp: data.timestamp,
    label: formatShortTime(data.timestamp),
    cpu: Number(data.cpu.usage_percent || 0),
    mem: Number(data.memory.usage_percent || 0),
    rxKbps: rates.rxKbps,
    txKbps: rates.txKbps,
  });
  updateCharts();

  const includeVirtual = Boolean(document.getElementById("disk-include-virtual")?.checked);
  if (!includeVirtual) {
    renderDisks(data.disks || []);
  } else {
    const now = Date.now();
    if (now - overviewState.lastDiskVirtualRefreshTs >= 5000) {
      overviewState.lastDiskVirtualRefreshTs = now;
      refreshDisks();
    }
  }

  const netBody = document.getElementById("net-tbody");
  if (netBody) {
    const netList = Array.isArray(data.network) ? data.network : [];
    if (!netList.length) {
      renderEmptyRow(netBody, 4, "查無網路介面");
    } else {
      netBody.replaceChildren();
      for (const n of netList) {
        const tr = el("tr");
        tr.append(
          el("td", "mono", n.interface),
          el("td", n.is_up ? "text-emerald" : "text-muted", n.is_up ? "UP" : "DOWN"),
          el("td", "mono text-cyan", `${formatBytes(n.rx_bytes_per_sec)}/s`),
          el("td", "mono text-indigo", `${formatBytes(n.tx_bytes_per_sec)}/s`)
        );
        netBody.append(tr);
      }
    }
  }
}

export async function loadNetworkTab() {
  const portsBody = document.getElementById("ports-tbody");
  const detailBody = document.getElementById("net-detail-tbody");
  const upCountEl = document.getElementById("net-up-count");
  const portCountEl = document.getElementById("net-port-count");

  try {
    const [ports, networks] = await Promise.all([
      apiFetch("/api/v1/system/ports"),
      apiFetch("/api/v1/system/network"),
    ]);

    const portList = Array.isArray(ports) ? ports : [];
    const netList = Array.isArray(networks) ? networks : [];

    if (upCountEl) {
      upCountEl.textContent = String(netList.filter((n) => n.is_up).length);
    }
    if (portCountEl) {
      portCountEl.textContent = String(portList.length);
    }

    if (portsBody) {
      if (!portList.length) {
        renderEmptyRow(portsBody, 5, "目前無監聽中連接埠");
      } else {
        portsBody.replaceChildren();
        for (const p of portList) {
          const tr = el("tr");
          const stateTd = el("td");
          stateTd.append(el("span", "badge badge-ok", p.state || "LISTEN"));
          const inodeLabel = p.process
            ? `${p.inode || "-"} (${p.process})`
            : p.inode || "-";
          tr.append(
            el("td", "mono text-cyan", String(p.protocol || "").toUpperCase()),
            el("td", "mono", p.local_address || "*"),
            el("td", "mono text-emerald", p.local_port),
            stateTd,
            el("td", "mono text-muted", inodeLabel)
          );
          portsBody.append(tr);
        }
      }
    }

    if (detailBody) {
      if (!netList.length) {
        renderEmptyRow(detailBody, 6, "查無網路介面統計");
      } else {
        detailBody.replaceChildren();
        for (const n of netList) {
          const tr = el("tr");
          const statusTd = el("td");
          statusTd.append(
            el("span", n.is_up ? "badge badge-ok" : "badge badge-neutral", n.is_up ? "UP" : "DOWN")
          );
          tr.append(
            el("td", "mono", n.interface),
            statusTd,
            el("td", "mono", formatBytes(n.rx_bytes_total)),
            el("td", "mono", formatBytes(n.tx_bytes_total)),
            el("td", "mono text-cyan", `${formatBytes(n.rx_bytes_per_sec)}/s`),
            el("td", "mono text-indigo", `${formatBytes(n.tx_bytes_per_sec)}/s`)
          );
          detailBody.append(tr);
        }
      }
    }
  } catch (err) {
    showToast(`無法載入網路與連接埠資訊：${err.message}`, true);
  }
}

export function bindOverviewEvents({ onIntervalChange, onTogglePause } = {}) {
  const virtualCb = document.getElementById("disk-include-virtual");
  if (virtualCb) {
    virtualCb.addEventListener("change", () => {
      overviewState.lastDiskVirtualRefreshTs = Date.now();
      refreshDisks();
    });
  }

  const intervalSel = document.getElementById("telemetry-interval");
  if (intervalSel && typeof onIntervalChange === "function") {
    intervalSel.addEventListener("change", () => {
      const val = Number(intervalSel.value);
      if (Number.isFinite(val)) {
        onIntervalChange(val);
      }
    });
  }

  const pauseBtn = document.getElementById("btn-telemetry-pause");
  if (pauseBtn && typeof onTogglePause === "function") {
    pauseBtn.addEventListener("click", () => {
      onTogglePause();
    });
  }

  const netRefreshBtn = document.getElementById("btn-refresh-network");
  if (netRefreshBtn) {
    netRefreshBtn.addEventListener("click", loadNetworkTab);
  }
}
