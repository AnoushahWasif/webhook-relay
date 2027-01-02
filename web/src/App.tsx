import { useState, type FormEvent } from 'react';
import { Api, UNKNOWN_KEY } from './api';
import { Deliveries } from './Deliveries';
import { Endpoints } from './Endpoints';
import { useAction } from './hooks';
import { Problem } from './parts';

const VIEWS = { deliveries: 'Deliveries', endpoints: 'Endpoints' } as const;
type View = keyof typeof VIEWS;

export function App() {
  // Only here, in memory. Kept in the browser's storage it would still be there tomorrow.
  const [api, setApi] = useState<Api>();
  const [message, setMessage] = useState<string>();
  const [view, setView] = useState<View>('deliveries');

  function signOut(why?: string) {
    setApi(undefined);
    setMessage(why);
    setView('deliveries');
  }

  if (!api) {
    return (
      <SignIn
        message={message}
        onKey={(key) => setApi(new Api(key, () => signOut(UNKNOWN_KEY)))}
      />
    );
  }
  return (
    <>
      <header className="top">
        <p className="name">webhook-relay</p>
        <nav aria-label="Views">
          {(Object.keys(VIEWS) as View[]).map((name) => (
            <button
              key={name}
              type="button"
              aria-current={view === name ? 'page' : undefined}
              onClick={() => setView(name)}
            >
              {VIEWS[name]}
            </button>
          ))}
        </nav>
        <button type="button" className="quiet" onClick={() => signOut()}>
          Sign out
        </button>
      </header>
      <main>{view === 'deliveries' ? <Deliveries api={api} /> : <Endpoints api={api} />}</main>
    </>
  );
}

function SignIn({ message, onKey }: { message: string | undefined; onKey: (key: string) => void }) {
  const [key, setKey] = useState('');
  const { busy, error, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    const typed = key.trim();
    void run(async () => {
      await new Api(typed).endpoints();
      onKey(typed);
    });
  }

  const problem = error ?? message;
  return (
    <main className="signin">
      <p className="name">webhook-relay</p>
      <h1>See where your events went</h1>
      <form onSubmit={submit}>
        <label htmlFor="key">API key</label>
        <input
          id="key"
          type="password"
          autoComplete="off"
          required
          value={key}
          aria-describedby="key-note"
          onChange={(event) => setKey(event.target.value)}
        />
        <p id="key-note" className="soft">
          The one you send events with. It isn&apos;t stored: reload the page and you&apos;ll need it
          again.
        </p>
        {problem && <Problem>{problem}</Problem>}
        <button type="submit" className="strong" disabled={busy}>
          {busy ? 'Checking…' : 'Open'}
        </button>
      </form>
    </main>
  );
}
