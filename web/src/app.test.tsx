import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from './App';
import { PAGE, type Delivery, type Endpoint } from './api';
import { ago, until } from './parts';

type Answer = [status: number, body: unknown];
type Handler = (path: string, init: RequestInit) => Answer | Promise<Answer>;

function serve(handler: Handler) {
  const fake = vi.fn(async (path: string, init: RequestInit = {}) => {
    const [status, body] = await handler(path, init);
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal('fetch', fake);
  return fake;
}

const delivery = (n: number, more: Partial<Delivery> = {}): Delivery => ({
  id: `d${n}`,
  event_id: `e${n}`,
  event_type: `type.${n}`,
  created_at: new Date().toISOString(),
  endpoint_id: 'p1',
  url: 'https://a.example/hook',
  status: 'delivered',
  attempts: 1,
  next_attempt_at: new Date().toISOString(),
  last_error: null,
  ...more,
});
const endpoint = (more: Partial<Endpoint> = {}): Endpoint => ({
  id: 'p1',
  url: 'https://a.example/hook',
  active: true,
  failing_since: null,
  ...more,
});

async function open() {
  const user = userEvent.setup();
  render(<App />);
  await user.type(screen.getByLabelText('API key'), 'relay_key');
  await user.click(screen.getByRole('button', { name: 'Open' }));
  await screen.findByRole('heading', { name: 'Deliveries' });
  return user;
}

async function openEndpoints() {
  const user = await open();
  await user.click(screen.getByRole('button', { name: 'Endpoints' }));
  return user;
}

describe('signing in', () => {
  test('a key nobody has', async () => {
    serve(() => [401, { detail: 'Missing or unknown API key' }]);
    const user = userEvent.setup();
    render(<App />);
    await user.type(screen.getByLabelText('API key'), 'wrong');
    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("isn't known");
  });

  test('a key that fits in no header is not sent', async () => {
    const fake = serve(() => [200, []]);
    const user = userEvent.setup();
    render(<App />);
    await user.type(screen.getByLabelText('API key'), 'کلید');
    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("isn't known");
    expect(fake).not.toHaveBeenCalled();
  });

  test('the key goes in the header and nowhere else', async () => {
    const fake = serve(() => [200, []]);
    await open();
    for (const [path, init] of fake.mock.calls) {
      expect(path).not.toContain('relay_key');
      expect(new Headers(init?.headers).get('authorization')).toBe('Bearer relay_key');
    }
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  test('a key that stops working leads back to the start', async () => {
    let known = true;
    serve(() => (known ? [200, []] : [401, {}]));
    const user = await open();
    known = false;
    await user.click(screen.getByRole('button', { name: 'Failed' }));
    expect(await screen.findByLabelText('API key')).toHaveValue('');
    expect(screen.getByRole('alert')).toHaveTextContent("isn't known");
  });
});

describe('deliveries', () => {
  test('text from an event stays text', async () => {
    const nasty = '<img src=x onerror=alert(1)>';
    serve((path) => [200, path.includes('/deliveries') ? [delivery(1, { url: nasty })] : []]);
    await open();
    expect(await screen.findByText(nasty)).toBeInTheDocument();
    expect(document.querySelector('img')).toBeNull();
  });

  test('older and back again', async () => {
    const full = Array.from({ length: PAGE }, (_, n) => delivery(n));
    serve((path) => {
      if (!path.includes('/deliveries')) return [200, []];
      return [200, path.includes(`before=d${PAGE - 1}`) ? [delivery(99)] : full];
    });
    const user = await open();
    await user.click(await screen.findByRole('button', { name: 'Older' }));
    expect(await screen.findByText('type.99')).toBeInTheDocument();
    expect(screen.queryByText('type.1')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Older' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Newer' }));
    expect(await screen.findByText('type.1')).toBeInTheDocument();
  });

  test('a slow answer for the filter before does not replace the new one', async () => {
    let finish: (answer: Answer) => void = () => undefined;
    serve((path) => {
      if (path.includes('status=failed')) return new Promise((resolve) => (finish = resolve));
      if (path.includes('status=pending')) return [200, [delivery(2, { status: 'pending' })]];
      return [200, []];
    });
    const user = await open();
    await user.click(screen.getByRole('button', { name: 'Failed' }));
    await user.click(screen.getByRole('button', { name: 'Waiting' }));
    await screen.findByText('type.2');
    await act(async () => finish([200, [delivery(1, { status: 'failed' })]]));
    expect(screen.getByText('type.2')).toBeInTheDocument();
    expect(screen.queryByText('type.1')).toBeNull();
  });

  test('a failed one is sent again, and a refusal is shown', async () => {
    const failed = delivery(1, { status: 'failed', last_error: 'HTTP 500', attempts: 10 });
    const one = { started_at: '2027-01-02T10:00:00Z', duration_ms: 1_500, status_code: 500, error: null };
    let answer: Answer = [409, { detail: 'Its endpoint is off. Turn it on first' }];
    const fake = serve((path, init) => {
      if (init.method === 'POST') return answer;
      if (path.endsWith('/d1')) return [200, { ...failed, history: [one] }];
      return [200, path.includes('/deliveries') ? [failed] : []];
    });
    const user = await open();
    await user.click(await screen.findByRole('button', { name: /type\.1/ }));
    expect(await screen.findByRole('cell', { name: '1.5 s' })).toBeInTheDocument();
    expect(screen.getByText(/Given up: HTTP 500\./)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send again' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Turn it on first');
    answer = [202, failed];
    await user.click(screen.getByRole('button', { name: 'Send again' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    const sent = fake.mock.calls.filter(([, init]) => init?.method === 'POST');
    expect(sent.map(([path]) => path)).toEqual(Array(2).fill('/v1/deliveries/d1/resend'));
  });

  test('when the server goes away the last list stays', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let up = true;
      serve((path) => {
        if (!up) throw new TypeError('Failed to fetch');
        return [200, path.includes('/deliveries') ? [delivery(1)] : []];
      });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      render(<App />);
      await user.type(screen.getByLabelText('API key'), 'relay_key');
      await user.click(screen.getByRole('button', { name: 'Open' }));
      await screen.findByText('type.1');
      up = false;
      await act(() => vi.advanceTimersByTimeAsync(5_100));
      expect(screen.getByRole('alert')).toHaveTextContent("can't be reached");
      expect(screen.getByText('type.1')).toBeInTheDocument();
      up = true;
      await act(() => vi.advanceTimersByTimeAsync(5_100));
      expect(screen.queryByRole('alert')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('endpoints', () => {
  test('a new one shows its secret once', async () => {
    serve((path, init) => {
      if (init.method === 'POST') return [201, { ...endpoint(), secret: 'whsec_x' }];
      return [200, path.includes('endpoints') ? [endpoint()] : []];
    });
    const user = await openEndpoints();
    await user.type(screen.getByLabelText('Add an endpoint'), 'https://a.example/hook');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    const box = await screen.findByRole('region', { name: /Save this signing secret/ });
    expect(box).toHaveTextContent('whsec_x');
    await user.click(within(box).getByRole('button', { name: 'I saved it' }));
    expect(screen.queryByText('whsec_x')).toBeNull();
  });

  test('an address the API refuses', async () => {
    serve((_, init) =>
      init.method === 'POST'
        ? [422, { detail: [{ where: ['body', 'url'], problem: 'must be a public address' }] }]
        : [200, []],
    );
    const user = await openEndpoints();
    await user.type(screen.getByLabelText('Add an endpoint'), 'http://127.0.0.1/');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('must be a public address');
    expect(screen.getByLabelText('Add an endpoint')).toHaveValue('http://127.0.0.1/');
  });

  test('turning off asks first', async () => {
    const fake = serve((path, init) =>
      init.method === 'PATCH' ? [200, endpoint({ active: false })] : [200, path.includes('endp') ? [endpoint()] : []],
    );
    const changes = () => fake.mock.calls.filter(([, init]) => init?.method === 'PATCH');
    const user = await openEndpoints();
    await user.click(await screen.findByRole('button', { name: /^Turn off:/ }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('button', { name: /^Turn off:/ })).toHaveFocus();
    expect(changes()).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: /^Turn off:/ }));
    await user.click(screen.getByRole('button', { name: 'Turn off' }));
    expect(changes()).toHaveLength(1);
    expect(changes()[0]?.[1]?.body).toBe('{"active":false}');
  });

  test('says which ones are in trouble', async () => {
    const since = new Date(Date.now() - 6 * 86_400_000).toISOString();
    serve((path) => [
      200,
      path.includes('endp')
        ? [
            endpoint({ id: '1', url: 'https://good.example/' }),
            endpoint({ id: '2', url: 'https://bad.example/', failing_since: since }),
            endpoint({ id: '3', url: 'https://dead.example/', failing_since: since, active: false }),
          ]
        : [],
    ]);
    await openEndpoints();
    await screen.findByText('https://good.example/');
    const [good, bad, dead] = screen.getAllByRole('listitem');
    expect(good).toHaveTextContent(/^On/);
    expect(bad).toHaveTextContent(/^Failing.*6 days ago/);
    expect(dead).toHaveTextContent(/^Off.*until you turn it on/);
  });
});

test('times in words', () => {
  const now = Date.parse('2027-01-02T12:00:00Z');
  expect(ago('2027-01-02T11:59:30Z', now)).toBe('30 seconds ago');
  expect(ago('2027-01-01T12:00:00Z', now)).toBe('yesterday');
  expect(until('2027-01-02T12:00:01Z', now)).toBe('1 second');
  expect(until('2027-01-02T12:04:30Z', now)).toBe('5 minutes');
  expect(until('2027-01-02T11:59:00Z', now)).toBeUndefined();
});
