/** Unified HTTP client with keyed AbortController race protection. */

const inflight = new Map();

export async function apiFetch(url, options = {}) {
  const { abortKey, headers, body, ...rest } = options;
  let signal = rest.signal;

  if (abortKey) {
    const prev = inflight.get(abortKey);
    if (prev) prev.abort();
    const ctrl = new AbortController();
    inflight.set(abortKey, ctrl);
    signal = ctrl.signal;
  }

  const init = {
    ...rest,
    signal,
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(headers || {}),
    },
    ...(body !== undefined ? { body: typeof body === "string" ? body : JSON.stringify(body) } : {}),
  };

  try {
    const resp = await fetch(url, init);
    const text = await resp.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { message: text };
      }
    }
    if (!resp.ok) {
      const detail = (data && (data.detail || data.message || data.error)) || `请求失败 (${resp.status})`;
      const err = new Error(String(detail));
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  } finally {
    if (abortKey && inflight.get(abortKey)?.signal === signal) {
      inflight.delete(abortKey);
    }
  }
}
