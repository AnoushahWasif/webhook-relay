import { useState } from 'react';
import { PAGE, type Api, type Delivery, type Status, type Try } from './api';
import { useAction, usePolled } from './hooks';
import { Exact, Problem, until, When } from './parts';

const NAMES: Record<Status, string> = {
  pending: 'Waiting',
  delivered: 'Delivered',
  failed: 'Failed',
};
const FILTERS: [Status | undefined, string][] = [
  [undefined, 'All'],
  ['pending', NAMES.pending],
  ['delivered', NAMES.delivered],
  ['failed', NAMES.failed],
];

export function Deliveries({ api }: { api: Api }) {
  const [status, setStatus] = useState<Status>();
  // Where each page after the first one starts, so "Newer" can go back the same way.
  const [starts, setStarts] = useState<string[]>([]);
  const [open, setOpen] = useState<string>();
  const before = starts.at(-1);
  const { data, error, reload } = usePolled(`${status ?? 'all'} ${before ?? ''}`, () =>
    api.deliveries(status, before),
  );
  const last = data?.at(-1);

  function show(filter: Status | undefined) {
    setStatus(filter);
    setStarts([]);
    setOpen(undefined);
  }

  return (
    <>
      <h1>Deliveries</h1>
      <div className="filters" role="group" aria-label="Show">
        {FILTERS.map(([filter, name]) => (
          <button
            key={name}
            type="button"
            aria-pressed={status === filter}
            onClick={() => show(filter)}
          >
            {name}
          </button>
        ))}
      </div>
      {error && <Problem>{error}</Problem>}
      {!data && !error && <p className="soft">Loading…</p>}
      {data?.length === 0 && <Nothing status={status} later={starts.length > 0} />}
      {data && data.length > 0 && (
        <ul className="rows">
          {data.map((delivery) => (
            <Row
              key={delivery.id}
              api={api}
              delivery={delivery}
              open={open === delivery.id}
              onToggle={() => setOpen(open === delivery.id ? undefined : delivery.id)}
              onChange={reload}
            />
          ))}
        </ul>
      )}
      <div className="pages">
        {starts.length > 0 && (
          <button type="button" onClick={() => setStarts(starts.slice(0, -1))}>
            Newer
          </button>
        )}
        {last && data?.length === PAGE && (
          <button type="button" onClick={() => setStarts([...starts, last.id])}>
            Older
          </button>
        )}
      </div>
    </>
  );
}

function Nothing({ status, later }: { status: Status | undefined; later: boolean }) {
  if (later) return <p className="empty">Nothing older than this.</p>;
  if (status === 'failed') return <p className="empty">Nothing has failed.</p>;
  if (status === 'pending') return <p className="empty">Nothing is waiting.</p>;
  return (
    <p className="empty">
      Nothing sent yet. Add an endpoint, then send an event to <code>POST /v1/events</code>. It shows
      up here within a few seconds.
    </p>
  );
}

function Row(props: {
  api: Api;
  delivery: Delivery;
  open: boolean;
  onToggle: () => void;
  onChange: () => void;
}) {
  const { delivery, open } = props;
  return (
    <li className={`row ${delivery.status}`}>
      <button type="button" className="summary" aria-expanded={open} onClick={props.onToggle}>
        <span className="status">{NAMES[delivery.status]}</span>
        <span className="what">
          <code>{delivery.event_type}</code>
          <span className="where">{delivery.url}</span>
        </span>
        <span className="soft">
          {delivery.attempts} {delivery.attempts === 1 ? 'try' : 'tries'}
        </span>
        <span className="soft">
          <When at={delivery.created_at} />
        </span>
      </button>
      {open && <Details {...props} />}
    </li>
  );
}

function Details(props: { api: Api; delivery: Delivery; onChange: () => void }) {
  const { api, delivery } = props;
  const { data, error, reload } = usePolled(delivery.id, () => api.delivery(delivery.id));
  const { busy, error: refused, run } = useAction();
  const now = data ?? delivery;

  return (
    <div className="details">
      <p>{story(now)}</p>
      {error && <Problem>{error}</Problem>}
      {data && data.history.length > 0 && (
        <table>
          <caption>Tries, oldest first</caption>
          <thead>
            <tr>
              <th scope="col">When</th>
              <th scope="col">Answer</th>
              <th scope="col">Took</th>
            </tr>
          </thead>
          <tbody>
            {data.history.map((one) => (
              <tr key={one.started_at} className={worked(one) ? 'delivered' : 'failed'}>
                <td>
                  <Exact at={one.started_at} />
                </td>
                <td>{one.error ?? `HTTP ${one.status_code}`}</td>
                <td>{took(one.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <dl>
        <dt>Event id</dt>
        <dd>
          <code>{delivery.event_id}</code>
        </dd>
      </dl>
      {refused && <Problem>{refused}</Problem>}
      {now.status === 'failed' && (
        <button
          type="button"
          className="strong"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              await api.resend(delivery.id);
              reload();
              props.onChange();
            })
          }
        >
          Send again
        </button>
      )}
    </div>
  );
}

function worked(one: Try): boolean {
  return one.status_code !== null && one.status_code >= 200 && one.status_code < 300;
}

function took(ms: number): string {
  return ms < 1_000 ? `${ms} ms` : `${(ms / 1_000).toFixed(1)} s`;
}

function story(delivery: Delivery): string {
  if (delivery.status === 'delivered') return 'The receiver has it.';
  if (delivery.status === 'failed') {
    return `Given up: ${delivery.last_error ?? 'no reason was saved'}. It won't be sent unless you send it again.`;
  }
  const wait = until(delivery.next_attempt_at);
  // While a worker has it, this is when it would be given to another one. So "within", not "in".
  const next = wait ? `The next try comes within ${wait}.` : 'It will be sent as soon as there is room.';
  return delivery.last_error ? `Last answer: ${delivery.last_error}. ${next}` : next;
}
