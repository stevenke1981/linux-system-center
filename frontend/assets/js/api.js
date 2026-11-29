export const TOKEN_KEY = "lsc_api_token";

export function getToken() {
  return sessionStorage.getItem(TOKEN_KEY) || "";
}

export function setToken(val) {
  const cleaned = typeof val === "string" ? val.trim() : "";
  if (cleaned) {
    sessionStorage.setItem(TOKEN_KEY, cleaned);
  } else {
    sessionStorage.removeItem(TOKEN_KEY);
  }
  return cleaned;
}

function buildAuthHeaders(extraHeaders, hasBody) {
  const headers = new Headers(extraHeaders || {});
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (hasBody && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return headers;
}

function createApiError(resp, data) {
  const msg =
    data?.error?.message ||
    (typeof data?.detail === "string" ? data.detail : null) ||
    `HTTP ${resp.status}`;
  const err = new Error(msg);
  err.status = resp.status;
  err.code = data?.error?.code || `HTTP_${resp.status}`;
  err.detail = data?.error?.detail || null;
  return err;
}

export async function apiFetch(path, options = {}) {
  const headers = buildAuthHeaders(options.headers, Boolean(options.body));
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 204) {
    return {};
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw createApiError(resp, data);
  }
  return data;
}

export async function apiFetchBlob(path, options = {}) {
  const headers = buildAuthHeaders(options.headers, false);
  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({}));
    throw createApiError(resp, data);
  }
  return resp.blob();
}
