export type Status = 'pending' | 'delivered' | 'failed';

export interface Delivery {
  id: string;
  event_id: string;
  event_type: string;
  created_at: string;
  endpoint_id: string;
  url: string;
  status: Status;
  attempts: number;
  next_attempt_at: string;
  last_error: string | null;
}

export interface Try {
  started_at: string;
  duration_ms: number;
  status_code: number | null;
  error: string | null;
}

export interface DeliveryWithTries extends Delivery {
  history: Try[];
}

export interface Endpoint {
  id: string;
  url: string;
  active: boolean;
  failing_since: string | null;
}

export interface Secret {
  secret: string;
}

/** The message is written for the person using the page. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export const UNKNOWN_KEY = "That key isn't known. Check that you copied all of it.";
export const PAGE = 25;

function problem(status: number, body: unknown): string {
  if (status === 401) return UNKNOWN_KEY;
  if (status === 429) return 'Too many requests. Wait a few seconds and try again.';
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((d: { problem?: unknown }) => String(d.problem)).join('. ');
  }
  return `The server answered with an error (${status}).`;
}

export class Api {
  readonly #key: string;
  readonly #onUnknownKey: () => void;

  constructor(key: string, onUnknownKey: () => void = () => undefined) {
    this.#key = key;
    this.#onUnknownKey = onUnknownKey;
  }

  async #ask<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    // Anything else can't be put in a header.
    if (!/^[\x21-\x7e]+$/.test(this.#key)) throw new ApiError(401, UNKNOWN_KEY);
    let answer: Response;
    try {
      answer = await fetch(`/v1${path}`, {
        method,
        headers: {
          Authorization: `Bearer ${this.#key}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
    } catch {
      throw new ApiError(0, "The server can't be reached.");
    }
    const read: unknown = await answer.json().catch(() => null);
    if (answer.ok && read !== null) return read as T;
    if (answer.status === 401) this.#onUnknownKey();
    throw new ApiError(answer.status, problem(answer.status, read));
  }

  deliveries(status?: Status, before?: string): Promise<Delivery[]> {
    const query = new URLSearchParams({ limit: String(PAGE) });
    if (status) query.set('status', status);
    if (before) query.set('before', before);
    return this.#ask(`/deliveries?${query}`);
  }

  delivery(id: string): Promise<DeliveryWithTries> {
    return this.#ask(`/deliveries/${id}`);
  }

  resend(id: string): Promise<Delivery> {
    return this.#ask(`/deliveries/${id}/resend`, 'POST');
  }

  endpoints(): Promise<Endpoint[]> {
    return this.#ask('/endpoints');
  }

  addEndpoint(url: string): Promise<Endpoint & Secret> {
    return this.#ask('/endpoints', 'POST', { url });
  }

  switchEndpoint(id: string, active: boolean): Promise<Endpoint> {
    return this.#ask(`/endpoints/${id}`, 'PATCH', { active });
  }

  newSecret(id: string): Promise<Secret> {
    return this.#ask(`/endpoints/${id}/secret`, 'POST');
  }
}
