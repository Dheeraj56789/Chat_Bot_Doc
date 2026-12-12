/**
 * DocuMind REST & SSE API client using HTTP-only cookies and CSRF double-submit protection.
 * Access tokens are NEVER stored in localStorage.
 */

export function getCookie(name) {
  const prefix = `${name}=`;
  const parts = document.cookie ? document.cookie.split(";") : [];
  for (const raw of parts) {
    const trimmed = raw.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return "";
}

export class ApiError extends Error {
  constructor(message, status, code = "api_error") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function parseError(response) {
  try {
    const data = await response.json();
    if (data?.error?.message) {
      return new ApiError(data.error.message, response.status, data.error.code || "api_error");
    }
    if (data?.detail) {
      return new ApiError(String(data.detail), response.status);
    }
  } catch {
    // ignore JSON parse failure
  }
  return new ApiError(`Request failed with status ${response.status}`, response.status);
}

let refreshPromise = null;

async function tryRefreshSession() {
  if (!refreshPromise) {
    refreshPromise = fetch("/api/v1/auth/refresh", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRF-Token": getCookie("documind_csrf_token"),
      },
    })
      .then((res) => res.ok)
      .catch(() => false)
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

export async function apiFetch(path, options = {}, retryAuth = true) {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  if (!headers.has("Content-Type") && options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    const csrf = getCookie("documind_csrf_token");
    if (csrf) {
      headers.set("X-CSRF-Token", csrf);
    }
  }

  const response = await fetch(path, {
    ...options,
    method,
    headers,
    credentials: "same-origin",
  });

  if (
    response.status === 401 &&
    retryAuth &&
    !path.startsWith("/api/v1/auth/login") &&
    !path.startsWith("/api/v1/auth/register") &&
    !path.startsWith("/api/v1/auth/refresh")
  ) {
    const refreshed = await tryRefreshSession();
    if (refreshed) {
      return apiFetch(path, options, false);
    }
  }

  if (!response.ok) {
    throw await parseError(response);
  }

  if (response.status === 204) {
    return null;
  }
  const contentType = response.headers.get("Content-Type") || "";
  if (contentType.includes("application/json")) {
    return response.json();
  }
  return response.text();
}

export function uploadFilesWithProgress(workspaceId, files, onProgress) {
  return new Promise((resolve, reject) => {
    const formData = new FormData();
    formData.append("workspace_id", workspaceId);
    for (const f of files) {
      formData.append("files", f);
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/documents/upload", true);
    xhr.withCredentials = true;
    const csrf = getCookie("documind_csrf_token");
    if (csrf) {
      xhr.setRequestHeader("X-CSRF-Token", csrf);
    }

    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && typeof onProgress === "function") {
        const pct = Math.round((evt.loaded / evt.total) * 100);
        onProgress(pct);
      }
    };

    xhr.onload = () => {
      try {
        const parsed = xhr.responseText ? JSON.parse(xhr.responseText) : {};
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(parsed);
        } else {
          const msg = parsed?.error?.message || `Upload failed (${xhr.status})`;
          reject(new ApiError(msg, xhr.status, parsed?.error?.code));
        }
      } catch {
        reject(new ApiError(`Upload failed (${xhr.status})`, xhr.status));
      }
    };

    xhr.onerror = () => reject(new ApiError("Network error during upload.", 0));
    xhr.send(formData);
  });
}

export async function streamChat(payload, { signal, onMetadata, onToken, onDone, onError }) {
  const headers = new Headers({ "Content-Type": "application/json" });
  const csrf = getCookie("documind_csrf_token");
  if (csrf) {
    headers.set("X-CSRF-Token", csrf);
  }

  let response = await fetch("/api/v1/chat/stream", {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
    credentials: "same-origin",
    signal,
  });

  if (response.status === 401) {
    const refreshed = await tryRefreshSession();
    if (refreshed) {
      const nextCsrf = getCookie("documind_csrf_token");
      if (nextCsrf) headers.set("X-CSRF-Token", nextCsrf);
      response = await fetch("/api/v1/chat/stream", {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
        credentials: "same-origin",
        signal,
      });
    }
  }

  if (!response.ok || !response.body) {
    throw await parseError(response);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const processBlock = (block) => {
    if (!block.trim()) return;
    let eventName = "message";
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (!dataLines.length) return;
    let parsed;
    try {
      parsed = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (eventName === "metadata" && onMetadata) onMetadata(parsed);
    else if (eventName === "token" && onToken) onToken(parsed);
    else if (eventName === "done" && onDone) onDone(parsed);
    else if (eventName === "error" && onError) onError(parsed);
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() || "";
    for (const part of parts) {
      processBlock(part);
    }
  }
  if (buffer.trim()) {
    processBlock(buffer);
  }
}
