import { expect, test } from '@playwright/test';

const endpoint = '/api/production/task-board';
const when = '2026-12-15T12:15:00Z';
const card = { job_id: 'P-42', topic: 'Репортаж', brand_id: 'brand-a',
  status: 'SCRIPT_GENERATING', updated_at: when, worker: null };

test.beforeEach(async ({ page }) => {
  await page.route('**/*', route => {
    const { hostname } = new URL(route.request().url());
    return ['localhost', '127.0.0.1'].includes(hostname) ? route.continue() : route.abort();
  });
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/session') {
      return route.fulfill({ json: { authenticated: true, user: 'reader', role: 'moderator', brands: ['brand-a'] } });
    }
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    return route.fulfill({ json: [] });
  });
});

for (const width of [1280, 390]) {
  test(`Production board at ${width}px, exact filters and read-only details`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const recorded: string[][] = [];
    await page.route(`**${endpoint}?*`, route => {
      const url = new URL(route.request().url());
      recorded.push([route.request().method(), url.searchParams.get('brand_id') || '',
        url.searchParams.get('status') || '', url.searchParams.get('q') || '', url.searchParams.get('offset') || '']);
      const offset = Number(url.searchParams.get('offset'));
      return route.fulfill({ json: {
        lanes: ['planned', 'active', 'decision', 'terminal', 'failed'].map(id =>
          ({ id, total: id === 'active' ? 21 : 0, cards: id === 'active' ? [card] : [] })),
        unknown: { total: 1, cards: offset ? [] : [{ ...card, job_id: 'P-99', status: 'FUTURE' }] },
        brand_ids: ['brand-a'], statuses: ['SCRIPT_GENERATING', 'READY', 'CANCELLED'],
        observed_at: when, offset, limit: 20,
      } });
    });
    await page.goto('/mc/production-board');
    const board = page.getByTestId('production-board');
    const active = board.getByTestId('production-lane-active');
    await expect(board.getByRole('heading', { name: /Дошка завдань/ })).toBeVisible();
    if (width < 400) {
      await expect(active).not.toBeVisible();
      const columns = board.getByRole('combobox', { name: 'Колонка' });
      await columns.focus();
      await columns.press('ArrowDown');
    } else {
      await expect(board.getByTestId(/production-lane-/)).toHaveCount(5);
      await expect(board.getByRole('combobox', { name: 'Колонка' })).not.toBeVisible();
    }
    await expect(active).toBeVisible();
    await expect(active.getByText('Виконавець: не підтверджено')).toBeVisible();
    await expect(active.getByText('SCRIPT_GENERATING', { exact: true })).toBeVisible();
    await expect(board.getByText('FUTURE', { exact: true })).toBeVisible();
    await expect(active.getByRole('link', { name: /P-42/ })).toHaveAttribute('href', '/mc/jobs/P-42');
    await board.getByRole('combobox', { name: 'Бренд' }).selectOption('brand-a');
    await board.getByRole('combobox', { name: 'Точний статус' }).selectOption('SCRIPT_GENERATING');
    await board.getByRole('searchbox').fill('Репортаж');
    await expect.poll(() => recorded.at(-1)).toEqual(['GET', 'brand-a', 'SCRIPT_GENERATING', 'Репортаж', '0']);
    const next = board.getByRole('button', { name: 'Наступна' });
    await next.focus();
    await next.press('Enter');
    await expect(board.getByText(/Сторінка 2/)).toBeVisible();
    await expect.poll(() => recorded.at(-1)).toEqual(['GET', 'brand-a', 'SCRIPT_GENERATING', 'Репортаж', '20']);
    await expect(board.getByRole('button', { name: /скасувати|повторити|схвалити|опублікувати/i })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
