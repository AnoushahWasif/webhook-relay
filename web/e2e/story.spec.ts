import { execFileSync } from 'node:child_process';
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

const key = process.env.RELAY_KEY ?? '';
const receiver = 'http://receiver:9000/';
// A container of our own, so the address check refuses it every time.
const internal = 'http://postgres:5432/';

let shots = 0;
/** A picture, and an accessibility check of the same screen in both colour schemes. */
async function look(page: Page, name: string) {
  shots += 1;
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme });
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
    const path = `test-results/look/${shots}-${name}-${colorScheme}.png`;
    await page.screenshot({ path, fullPage: true });
  }
  await page.emulateMedia({ colorScheme: 'light' });
}

async function send(page: Page, id: string, type: string) {
  const answer = await page.request.post('/v1/events', {
    headers: { Authorization: `Bearer ${key}`, 'Idempotency-Key': id },
    data: { type, data: { order: id } },
  });
  expect(answer.status()).toBe(202);
}

async function add(page: Page, url: string): Promise<string> {
  await page.getByLabel('Add an endpoint').fill(url);
  await page.getByRole('button', { name: 'Add', exact: true }).click();
  const box = page.getByRole('region', { name: 'Save this signing secret now' });
  await expect(box).toContainText(url);
  return (await box.locator('.value').textContent()) ?? '';
}

test('add an endpoint, follow an event, and send a failed one again', async ({ page }) => {
  const problems: string[] = [];
  page.on('console', (message) => {
    // The browser notes the refused key by itself.
    if (message.type() === 'error' && !message.text().includes('401')) problems.push(message.text());
  });
  page.on('pageerror', (error) => problems.push(error.message));

  await page.goto('/');
  await page.getByLabel('API key').fill('relay_wrong');
  await page.getByRole('button', { name: 'Open' }).click();
  await expect(page.getByRole('alert')).toContainText("isn't known");
  await look(page, 'sign-in');
  await page.getByLabel('API key').fill(key);
  await page.getByRole('button', { name: 'Open' }).click();
  await expect(page.getByText('Nothing sent yet.')).toBeVisible();

  await page.getByRole('button', { name: 'Endpoints' }).click();
  const secret = await add(page, receiver);
  expect(secret).toMatch(/^whsec_/);
  await look(page, 'secret');
  await page.getByRole('button', { name: 'I saved it' }).click();
  await expect(page.getByText(secret)).toHaveCount(0);
  execFileSync('docker', ['compose', '--profile', 'demo', 'up', '-d', '--wait', 'receiver'], {
    cwd: '..',
    env: { ...process.env, WEBHOOK_SECRET: secret },
  });

  // The receiver refuses the first two tries of each event.
  await page.getByRole('button', { name: 'Deliveries' }).click();
  await send(page, 'order-1001', 'order.paid');
  const paid = page.getByRole('listitem').filter({ hasText: 'order.paid' });
  await expect(paid).toContainText('Delivered');
  await paid.getByRole('button').click();
  await expect(paid.getByRole('row')).toHaveCount(4);
  await expect(paid.getByRole('cell', { name: 'HTTP 500' })).toHaveCount(2);
  await expect(paid.getByRole('cell', { name: 'HTTP 204' })).toHaveCount(1);

  await page.getByRole('button', { name: 'Endpoints' }).click();
  await add(page, internal);
  await page.getByRole('button', { name: 'I saved it' }).click();
  await page.getByRole('button', { name: 'Deliveries' }).click();
  await send(page, 'order-1002', 'order.shipped');
  await page.getByRole('button', { name: 'Failed' }).click();
  const failed = page.getByRole('listitem').filter({ hasText: internal });
  await expect(failed).toContainText('4 tries');
  await failed.getByRole('button').click();
  await expect(failed).toContainText('Given up: no public address.');
  await look(page, 'failed');

  await failed.getByRole('button', { name: 'Send again' }).click();
  await expect(failed).toHaveCount(0);
  await page.getByRole('button', { name: 'All' }).click();
  const again = page.getByRole('listitem').filter({ hasText: internal });
  await expect(again).toContainText('Failed');
  await again.getByRole('button').first().click();
  await expect(again.getByRole('row')).toHaveCount(9); // four more tries, and the heading
  await look(page, 'deliveries');

  await page.getByRole('button', { name: 'Endpoints' }).click();
  const broken = page.getByRole('listitem').filter({ hasText: internal });
  await expect(broken).toContainText('Failing');
  await look(page, 'endpoints');
  await broken.getByRole('button', { name: /^Turn off/ }).click();
  await expect(broken.getByRole('button', { name: 'Turn off', exact: true })).toBeFocused();
  await look(page, 'turning-off');
  await page.keyboard.press('Enter');
  await expect(broken.getByRole('button', { name: /^Turn on/ })).toBeVisible();

  await page.setViewportSize({ width: 360, height: 740 });
  for (const view of ['Endpoints', 'Deliveries']) {
    await page.getByRole('button', { name: view }).click();
    await expect(page.getByRole('listitem').first()).toBeVisible();
    await look(page, `phone-${view.toLowerCase()}`);
    const wider = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(wider, view).toBe(0);
  }

  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
  await page.reload();
  await expect(page.getByLabel('API key')).toHaveValue('');
  expect(problems).toEqual([]);
});
