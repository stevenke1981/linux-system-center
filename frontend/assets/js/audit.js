import { apiFetch } from "./api.js";
import { el, formatTime, renderEmptyRow, showToast } from "./ui.js";

export async function loadAudit() {
  const tbody = document.getElementById("audit-tbody");
  if (!tbody) return;

  const category = document.getElementById("audit-category-filter")?.value || "";
  const qs = category
    ? `?limit=150&category=${encodeURIComponent(category)}`
    : "?limit=150";

  try {
    const events = await apiFetch(`/api/v1/control/audit${qs}`);
    const list = Array.isArray(events) ? events : [];
    if (!list.length) {
      renderEmptyRow(tbody, 7, "查無符合條件之稽核紀錄。");
      return;
    }

    tbody.replaceChildren();
    for (const ev of list) {
      const tr = el("tr");

      const catTd = el("td", "nowrap");
      catTd.append(el("span", "badge badge-info", ev.category || "-"));

      const status = String(ev.status || "").toLowerCase();
      const statusCls =
        status === "ok"
          ? "badge badge-ok"
          : status === "denied"
            ? "badge badge-danger"
            : "badge badge-warn";
      const statusTd = el("td", "nowrap");
      statusTd.append(el("span", statusCls, ev.status || "-"));

      const targetTd = el("td", "mono truncate", ev.target || "-");
      targetTd.title = ev.target || "";

      const detailTd = el("td", "text-muted truncate", ev.detail || "-");
      detailTd.title = ev.detail || "";

      tr.append(
        el("td", "mono text-muted nowrap", formatTime(ev.timestamp)),
        catTd,
        el("td", "mono", ev.action || "-"),
        targetTd,
        statusTd,
        el("td", "mono text-muted nowrap", ev.client_ip || "-"),
        detailTd
      );
      tbody.append(tr);
    }
  } catch (err) {
    renderEmptyRow(tbody, 7, `無法讀取稽核日誌：${err.message}`);
    showToast(`無法讀取稽核日誌：${err.message}`, true);
  }
}

export function bindAuditEvents() {
  document.getElementById("audit-category-filter")?.addEventListener("change", loadAudit);
  document.getElementById("btn-refresh-audit")?.addEventListener("click", loadAudit);
}
