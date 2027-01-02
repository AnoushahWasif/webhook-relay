import { useEffect, useRef, useState } from 'react';

const EVERY = 5_000;

export function words(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong.';
}

interface Loaded<T> {
  name: string;
  data?: T;
  error?: string;
}

/**
 * Loads now and every five seconds while the page is being looked at. `name` says what is loaded:
 * when it changes, the old data is gone at once. After an error the last data stays.
 */
export function usePolled<T>(name: string, load: () => Promise<T>) {
  const [loaded, setLoaded] = useState<Loaded<T>>({ name });
  const [round, setRound] = useState(0);
  const latest = useRef(load);
  useEffect(() => {
    latest.current = load;
  });

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const data = await latest.current();
        if (live) setLoaded({ name, data });
      } catch (error) {
        if (live) {
          setLoaded((old) => ({
            name,
            ...(old.name === name && old.data !== undefined ? { data: old.data } : {}),
            error: words(error),
          }));
        }
      }
      if (live) timer = setTimeout(next, EVERY);
    }
    function next() {
      if (document.hidden) timer = setTimeout(next, EVERY);
      else void refresh();
    }
    void refresh();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [name, round]);

  const current: Loaded<T> = loaded.name === name ? loaded : { name };
  return { data: current.data, error: current.error, reload: () => setRound((n) => n + 1) };
}

/** Runs one action at a time and keeps what went wrong. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(undefined);
    try {
      await action();
    } catch (problem) {
      setError(words(problem));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}
