import { useState, type FormEvent } from 'react';
import type { Api, Endpoint } from './api';
import { useAction, usePolled } from './hooks';
import { Careful, focus, Problem, When } from './parts';

interface Shown {
  url: string;
  secret: string;
}

export function Endpoints({ api }: { api: Api }) {
  const { data, error, reload } = usePolled('endpoints', () => api.endpoints());
  const [shown, setShown] = useState<Shown>();

  return (
    <>
      <h1>Endpoints</h1>
      <p className="soft">Every event goes to each endpoint that is on.</p>
      {shown && <NewSecret key={shown.secret} {...shown} onDone={() => setShown(undefined)} />}
      <Add
        api={api}
        onAdded={(added) => {
          setShown(added);
          reload();
        }}
      />
      {error && <Problem>{error}</Problem>}
      {!data && !error && <p className="soft">Loading…</p>}
      {data?.length === 0 && <p className="empty">No endpoints yet. Add the first one above.</p>}
      {data && data.length > 0 && (
        <ul className="rows">
          {data.map((endpoint) => (
            <One key={endpoint.id} api={api} endpoint={endpoint} onSecret={setShown} onChange={reload} />
          ))}
        </ul>
      )}
    </>
  );
}

function Add({ api, onAdded }: { api: Api; onAdded: (added: Shown) => void }) {
  const [url, setUrl] = useState('');
  const { busy, error, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const added = await api.addEndpoint(url.trim());
      setUrl('');
      onAdded(added);
    });
  }

  return (
    <form className="add" onSubmit={submit}>
      <label htmlFor="url">Add an endpoint</label>
      <div className="line">
        <input
          id="url"
          type="url"
          required
          placeholder="https://example.com/webhooks"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
        />
        <button type="submit" className="strong" disabled={busy}>
          Add
        </button>
      </div>
      {error && <Problem>{error}</Problem>}
    </form>
  );
}

function NewSecret({ url, secret, onDone }: Shown & { onDone: () => void }) {
  const [copied, setCopied] = useState<boolean>();
  return (
    <section className="secret" aria-labelledby="secret-title">
      <h2 id="secret-title" tabIndex={-1} ref={focus}>
        Save this signing secret now
      </h2>
      <p>
        You won&apos;t see it again. The receiver at <span className="where">{url}</span> needs it to
        check that an event is really from here.
      </p>
      <code className="value">{secret}</code>
      <div className="line">
        <button
          type="button"
          className="strong"
          onClick={() => {
            // Missing when the page isn't on https or localhost.
            const copying = navigator.clipboard?.writeText(secret) ?? Promise.reject(new Error());
            copying.then(
              () => setCopied(true),
              () => setCopied(false),
            );
          }}
        >
          Copy
        </button>
        <button type="button" onClick={onDone}>
          I saved it
        </button>
        <span role="status">
          {copied === true && 'Copied.'}
          {copied === false && "Couldn't copy. Select the text instead."}
        </span>
      </div>
    </section>
  );
}

function One(props: {
  api: Api;
  endpoint: Endpoint;
  onSecret: (shown: Shown) => void;
  onChange: () => void;
}) {
  const { api, endpoint } = props;
  const { busy, error, run } = useAction();
  const health = !endpoint.active ? 'off' : endpoint.failing_since ? 'failed' : 'delivered';

  function turn(active: boolean) {
    void run(async () => {
      await api.switchEndpoint(endpoint.id, active);
      props.onChange();
    });
  }

  return (
    <li className={`row endpoint ${health}`}>
      <span className="status">{{ off: 'Off', failed: 'Failing', delivered: 'On' }[health]}</span>
      <span className="what">
        <span className="where">{endpoint.url}</span>
        {endpoint.failing_since && (
          <span className="soft">
            First failed <When at={endpoint.failing_since} />, and nothing has arrived since.
            {!endpoint.active && ' It gets no events until you turn it on.'}
          </span>
        )}
      </span>
      <div className="actions">
        {endpoint.active ? (
          <Careful
            label="Turn off"
            name={endpoint.url}
            warning="It gets no new events, and what is waiting for it fails. You can send those again later."
            confirm="Turn off"
            busy={busy}
            onConfirm={() => turn(false)}
          />
        ) : (
          <button
            type="button"
            aria-label={`Turn on: ${endpoint.url}`}
            disabled={busy}
            onClick={() => turn(true)}
          >
            Turn on
          </button>
        )}
        <Careful
          label="New secret"
          name={endpoint.url}
          warning="The old secret stops working at once. What the receiver refuses until it has the new one is tried again."
          confirm="Replace it"
          busy={busy}
          onConfirm={() =>
            void run(async () => {
              const { secret } = await api.newSecret(endpoint.id);
              props.onSecret({ url: endpoint.url, secret });
            })
          }
        />
      </div>
      {error && <Problem>{error}</Problem>}
    </li>
  );
}
