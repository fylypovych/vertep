import { expect, test } from '@playwright/test';

const endpoint = '/api/production/task-board';
const when = '2026-12-15T12:15:00Z';
const card = { job_id: 'P-42', topic: 'Репортаж', brand_id: 'brand-a',
  status: 'SCRIPT_GENERATING', updated_at: when, worker: null, action_revision: '"revision-1"', preview_artifact_id: 'art-1' };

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
  test(`Production board at ${width}px, exact filters and details`, async ({ page }) => {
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
    await expect(active.locator('app-job-thumbnail')).toHaveCount(1);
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
    await expect(board.getByRole('link', { name: 'Редагувати' })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

test('keyboard actions and drag require confirmation and the observed revision', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('**/api/session', route =>
    route.fulfill({ json: { authenticated: true, user: 'operator', role: 'admin', brands: [] } }));
  let state = 'SCRIPT_FAILED';
  let revision = '"revision-1"';
  const actions: string[][] = [];
  await page.route('**/api/jobs/P-42', route => route.fulfill({ json: { ...card, status: state, version: 7 } }));
  const approvals: unknown[] = [];
  await page.route('**/api/jobs/P-42/script/approve', route => {
    approvals.push(route.request().postDataJSON().expected_version);
    state = 'SCRIPT_APPROVED';
    return route.fulfill({ json: { ...card, status: state } });
  });
  await page.route('**/api/jobs/P-42/*', route => {
    const action = new URL(route.request().url()).pathname.split('/').at(-1)!;
    actions.push([action, route.request().headers()['if-match']]);
    expect(route.request().method()).toBe('POST');
    if (action === 'retry') {
      // CORE changes between confirmation and receipt, but keeps the same status.
      revision = '"revision-2"';
      return route.fulfill({ status: 412, json: { detail: 'Job changed; refresh the board' } });
    }
    state = ({ pause: 'PAUSED', cancel: 'CANCELLED', approve: 'SCRIPT_APPROVED', resume: 'SCRIPT_PENDING_APPROVAL' } as Record<string, string>)[action] ?? state;
    revision = '"revision-3"';
    return route.fulfill({ json: { ...card, status: state } });
  });
  await page.route(`**${endpoint}?*`, route => {
    const laneByStatus: Record<string, string> = { SCRIPT_GENERATING: 'active', PAUSED: 'planned', SCRIPT_FAILED: 'failed', CANCELLED: 'terminal', SCRIPT_PENDING_APPROVAL: 'decision', SCRIPT_APPROVED: 'active' };
    const currentLane = laneByStatus[state];
    return route.fulfill({ json: {
      lanes: ['planned', 'active', 'decision', 'terminal', 'failed'].map(id =>
        ({ id, total: id === currentLane ? 1 : 0, cards: id === currentLane ? [{ ...card, status: state, action_revision: revision }] : [] })),
      unknown: { total: 0, cards: [] },
      brand_ids: ['brand-a'], statuses: [state],
      observed_at: when, offset: 0, limit: 20,
    } });
  });
  await page.goto('/mc/production-board');
  const board = page.getByTestId('production-board');
  const inLane = (id: string) => board.getByTestId('production-lane-' + id);
  const retry = inLane('failed').getByRole('button', { name: 'Перезапустити' });
  // A drop only asks for the action that leads to the column, with the same confirmation.
  await inLane('failed').locator('.board-card').dragTo(inLane('planned'));
  const dropDialog = page.getByRole('dialog', { name: 'Перезапустити завдання' });
  await dropDialog.getByRole('button', { name: 'Скасувати', exact: true }).click();
  await inLane('failed').locator('.board-card').dragTo(inLane('decision'));
  await expect(board.getByRole('alert')).toContainText('немає такої дії');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(actions).toEqual([]);
  await retry.focus();
  await retry.press('Enter');
  const retryDialog = page.getByRole('dialog', { name: 'Перезапустити завдання' });
  await expect(retryDialog).toBeVisible();
  expect(actions).toEqual([]);
  await retryDialog.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(board.getByRole('alert')).toContainText('Стан завдання або доступ змінилися');
  expect(actions).toEqual([['retry', '"revision-1"']]);

  state = 'SCRIPT_GENERATING';
  // Refresh from CORE using the existing filter; never optimistically move the card.
  await board.getByRole('searchbox').fill('P-42');
  const pause = inLane('active').getByRole('button', { name: 'Призупинити' });
  await pause.click();
  const pauseDialog = page.getByRole('dialog', { name: 'Призупинити завдання' });
  await expect(pauseDialog).toBeVisible();
  await pauseDialog.getByRole('button', { name: 'Скасувати', exact: true }).click();
  expect(actions).toEqual([['retry', '"revision-1"']]);
  await pause.click();
  await pauseDialog.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(inLane('planned').getByText('PAUSED', { exact: true })).toBeVisible();
  expect(actions).toEqual([['retry', '"revision-1"'], ['pause', '"revision-2"']]);
  await expect(inLane('planned').getByRole('button', { name: 'Продовжити' })).toBeVisible();

  state = 'SCRIPT_PENDING_APPROVAL';
  await board.getByRole('searchbox').fill('P-4');
  const waiting = inLane('decision').locator('.board-card');
  await waiting.getByRole('link').dragTo(inLane('terminal'));
  await page.getByRole('dialog', { name: 'Скасувати завдання' }).getByRole('button', { name: 'Підтвердити' }).click();
  await expect(inLane('terminal').getByText('CANCELLED', { exact: true })).toBeVisible();
  expect(actions.at(-1)).toEqual(['cancel', '"revision-3"']);

  // A cancelled task comes back to its step, then dragging approves the script that was read.
  await inLane('terminal').locator('.board-card').dragTo(inLane('active'));
  const restore = page.getByRole('dialog', { name: 'Продовжити завдання' });
  await expect(restore).toContainText('на якому його скасовано');
  await restore.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(waiting).toBeVisible();
  expect(actions.at(-1)).toEqual(['resume', '"revision-3"']);
  await waiting.dragTo(inLane('active'));
  const approve = page.getByRole('dialog', { name: 'Погодити завдання' });
  await expect(approve).toContainText('«Репортаж» · P-42. Буде погоджено сценарій.');
  expect(approvals).toEqual([]);
  await approve.getByRole('button', { name: 'Підтвердити' }).click();
  await expect(inLane('active').getByText('SCRIPT_APPROVED', { exact: true })).toBeVisible();
  expect(approvals).toEqual([7]);
});

test('read-only system policy blocks board writes, even for an administrator', async ({ page }) => {
  await page.route('**/api/session', route =>
    route.fulfill({ json: { authenticated: true, user: 'operator', role: 'admin', brands: [] } }));
  await page.route('**/api/status', route => route.fulfill({ json: { system: { state: 'READ_ONLY' } } }));
  await page.route(`**${endpoint}?*`, route => route.fulfill({ json: {
    lanes: ['planned', 'active', 'decision', 'terminal', 'failed'].map(id =>
      ({ id, total: id === 'active' ? 1 : 0, cards: id === 'active' ? [card] : [] })),
    unknown: { total: 0, cards: [] }, brand_ids: ['brand-a'], statuses: [card.status],
    observed_at: when, offset: 0, limit: 20,
  } }));
  const writes: string[] = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/jobs/') && request.method() !== 'GET') writes.push(request.url());
  });
  await page.goto('/mc/production-board');
  const board = page.getByTestId('production-board');
  const active = board.getByTestId('production-lane-active');
  await expect(active.getByRole('link', { name: /P-42/ })).toBeVisible();
  await expect(active.getByRole('link', { name: 'Редагувати' })).toHaveCount(0);
  await expect(active.getByRole('button')).toHaveCount(0);
  await expect(active.locator('.board-card')).not.toHaveAttribute('draggable', 'true');
  await active.locator('.board-card').dragTo(board.getByTestId('production-lane-terminal'));
  expect(writes).toEqual([]);
});

test('board headings, filters and card controls are localized in English', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('vertep_language', 'en'));
  await page.route(`**${endpoint}?*`, route => route.fulfill({ json: {
    lanes: ['planned', 'active', 'decision', 'terminal', 'failed'].map(id =>
      ({ id, total: id === 'active' ? 1 : 0, cards: id === 'active' ? [card] : [] })),
    unknown: { total: 0, cards: [] }, brand_ids: ['brand-a'], statuses: [card.status],
    observed_at: when, offset: 0, limit: 20,
  } }));
  await page.goto('/mc/production-board');
  const board = page.getByTestId('production-board');
  await expect(board.getByRole('heading', { name: 'Task board · Production' })).toBeVisible();
  await expect(board.getByRole('combobox', { name: 'Exact status' })).toBeVisible();
  const active = board.getByTestId('production-lane-active');
  await expect(active.getByRole('link', { name: /Open task P-42/ })).toBeVisible();
  await expect(active.getByRole('button', { name: 'Pause', exact: true })).toBeVisible();
});

test('board shows confirmed task assignments, counted scene evidence and structured failure', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route(`**${endpoint}?*`, route => route.fulfill({ json: {
    lanes: ['planned', 'active', 'decision', 'terminal', 'failed'].map(id => ({
      id, total: id === 'active' || id === 'failed' ? 1 : 0,
      cards: id === 'active' ? [{ ...card, assignments: [{ task_id: 'task-22', node_name: 'worker-1' }],
        progress: { stage: 'SCRIPT', attempt: 2, ready_scenes: 1, total_scenes: 2 } }]
        : id === 'failed' ? [{ ...card, job_id: 'P-43', status: 'FAILED',
          failure: { status: 'FAILED', at: when, summary: 'fixture timeout' } }] : [],
    })),
    unknown: { total: 0, cards: [] }, brand_ids: ['brand-a'], statuses: [card.status, 'FAILED'],
    observed_at: when, offset: 0, limit: 20,
  } }));
  await page.goto('/mc/production-board');
  const board = page.getByTestId('production-board');
  const assignments = board.getByTestId('board-assignments');
  await expect(assignments).toContainText('worker-1');
  await expect(assignments).toContainText('task-22');
  const progress = board.getByTestId('board-progress');
  await expect(progress).toContainText('Етап: Сценарій');
  await expect(progress).toContainText('Спроба: 2');
  await expect(progress).toContainText('Готові сцени: 1/2');
  await expect(progress).not.toContainText('%');
  await expect(board.getByTestId('board-failure')).toContainText('fixture timeout');
  await expect(board.getByRole('link', { name: /P-43/ })).toHaveAttribute('href', '/mc/jobs/P-43');
});
