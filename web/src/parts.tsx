import { useState, type ReactNode } from 'react';

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['day', 86_400],
  ['hour', 3_600],
  ['minute', 60],
];
const relative = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
const exact = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'medium' });

export function ago(iso: string, now = Date.now()): string {
  const seconds = (Date.parse(iso) - now) / 1_000;
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit);
  }
  return relative.format(Math.round(seconds), 'second');
}

/** How long until then, in the largest unit that fits. Undefined once it has passed. */
export function until(iso: string, now = Date.now()): string | undefined {
  const seconds = Math.ceil((Date.parse(iso) - now) / 1_000);
  if (seconds <= 0) return undefined;
  const [unit, size] = UNITS.find(([, length]) => seconds >= length) ?? ['second', 1];
  const count = Math.ceil(seconds / size);
  return `${count} ${unit}${count === 1 ? '' : 's'}`;
}

export function When({ at }: { at: string }) {
  return (
    <time dateTime={at} title={exact.format(new Date(at))}>
      {ago(at)}
    </time>
  );
}

export function Exact({ at }: { at: string }) {
  return <time dateTime={at}>{exact.format(new Date(at))}</time>;
}

export function Problem({ children }: { children: ReactNode }) {
  return (
    <p className="problem" role="alert">
      {children}
    </p>
  );
}

// Not written inline: React would run a new function, and take the focus, at every refresh.
export const focus = (element: HTMLElement | null) => element?.focus();

/** For what can't be undone by pressing it again: says what will happen, then asks. */
export function Careful(props: {
  label: string;
  name: string;
  warning: string;
  confirm: string;
  busy: boolean;
  onConfirm: () => void;
}) {
  const [asking, setAsking] = useState(false);
  const [asked, setAsked] = useState(false);

  function close() {
    setAsking(false);
    setAsked(true);
  }

  if (!asking) {
    return (
      <button
        type="button"
        aria-label={`${props.label}: ${props.name}`}
        ref={asked ? focus : undefined}
        onClick={() => setAsking(true)}
      >
        {props.label}
      </button>
    );
  }
  return (
    <div className="careful" role="group" aria-label={`${props.label}: ${props.name}`}>
      <p>{props.warning}</p>
      <button
        type="button"
        className="strong"
        // The button that was pressed is gone, so the keyboard would start at the top again.
        ref={focus}
        disabled={props.busy}
        onClick={() => {
          close();
          props.onConfirm();
        }}
      >
        {props.confirm}
      </button>
      <button type="button" onClick={close}>
        Cancel
      </button>
    </div>
  );
}
