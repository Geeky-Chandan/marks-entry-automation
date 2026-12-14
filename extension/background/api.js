/**
 * The only place that talks to the FastAPI backend.
 *
 * Failures surface as ApiError with `retryable` set for the cases the outbox
 * should retry later (backend unreachable, 5xx, 408, 429) and cleared for
 * answers that will not change on retry (4xx).
 */
import { clearAuth, getAuth, getSettings } from './settings.js';

export class ApiError extends Error {
  constructor(message, status, retryable, payload) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.retryable = retryable;
    this.payload = payload || null; // the parsed error body, for structured details
  }
}

const RETRYABLE_STATUS = new Set([408, 425, 429, 500, 502, 503, 504]);

/** The backend address requests go to right now. */
export async function currentApiBase() {
  return (await getSettings()).apiBase;
}

/**
 * @param {string} path  e.g. `/api/extension/ping`
 * @param {{method?: string, body?: any, auth?: boolean, timeoutMs?: number}} [options]
 */
export async function api(path, { method = 'GET', body = null, auth = true, timeoutMs = 0 } = {}) {
  const [{ token }, { apiBase }] = await Promise.all([getAuth(), getSettings()]);
  if (auth && !token) throw new ApiError('Not signed in.', 401, false);

  const headers = { 'Content-Type': 'application/json' };
  if (auth) headers.Authorization = `Bearer ${token}`;

  const controller = timeoutMs > 0 ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let response;
  let text;
  try {
    response = await fetch(`${apiBase}${path}`, {
      method,
      headers,
      body: body === null ? undefined : JSON.stringify(body),
      signal: controller ? controller.signal : undefined,
    });
    text = await response.text();
  } catch (error) {
    throw new ApiError(
      `Cannot reach the backend at ${apiBase}. Check the backend address and that the server is running.`,
      0,
      true,
    );
  } finally {
    if (timer) clearTimeout(timer);
  }

  let payload = null;
  try {
    payload = text ? JSON.parse(text) : null;
  } catch (error) {
    payload = null;
  }

  if (!response.ok) {
    if (response.status === 401 && auth) await clearAuth();
    const detail = payload && (payload.message || payload.detail);
    const message =
      typeof detail === 'string' ? detail : `Request failed with status ${response.status}.`;
    throw new ApiError(message, response.status, RETRYABLE_STATUS.has(response.status), payload);
  }
  return payload;
}
