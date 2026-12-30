import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
    }
    if (path.endsWith('/setup')) return route.fulfill({ json: { configured: true } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path.endsWith('/modules/navigation')) return route.fulfill({ json: { items: [{ path: '/brands', label: 'Бренди' }] } });
    if (path === '/api/brands') return route.fulfill({ json: [{ id: 'alpha', name: 'Alpha', enabled: true }] });
    return route.fulfill({ json: [] });
  });
});

for (const path of ['/jobs', '/mc/jobs']) {
  test(`${path}: catalog outages are visible, and the recovered modular ID is submitted`, async ({ page }) => {
    const errors = {
      '/api/modules/characters/v1/characters': 'job-characters-error',
      '/api/brands': 'job-brands-error',
      '/api/workflows': 'job-workflows-error',
    };
    let legacyCalls = 0;
    await page.route('**/api/characters', route => {
      legacyCalls++;
      return route.fulfill({ json: [{ id: 'legacy', name: 'Should not fall back' }] });
    });
    for (const [endpoint] of Object.entries(errors)) {
      let failed = false;
      await page.route(`**${endpoint}`, route => {
        if (!failed) {
          failed = true;
          return route.fulfill({ status: 503, json: { detail: 'fixture unavailable' } });
        }
        const items = endpoint.endsWith('characters')
          ? [{ id: 'module-only', name: 'Module only', active: true }]
          : [];
        return route.fulfill({ json: items });
      });
    }
    let postedCharacter = '';
    await page.route('**/api/jobs', route => {
      if (route.request().method() === 'POST') {
        postedCharacter = route.request().postDataJSON().character_id;
        return route.fulfill({ json: { job_id: 'fixture-001' } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto(path);
    await page.getByTestId('create-job-button').click();
    const modal = page.getByTestId('create-job-modal');
    await modal.getByTestId('job-topic-input').fill('Test catalog flow');
    await expect(modal.getByTestId('job-create-next')).toBeDisabled();
    for (const error of Object.values(errors)) {
      await expect(modal.getByTestId(error)).toBeVisible();
      await modal.getByTestId(error).getByRole('button').click();
    }
    await expect(modal.getByTestId('job-create-next')).toBeEnabled();
    await modal.getByTestId('job-character-select').selectOption('module-only');
    for (let step = 0; step < 3; step++) await modal.getByTestId('job-create-next').click();
    await expect(modal.getByTestId('job-create-summary')).toContainText('Test catalog flow');
    // Going back keeps what was entered.
    for (let step = 0; step < 3; step++) await modal.getByTestId('job-create-back').click();
    await expect(modal.getByTestId('job-character-select')).toHaveValue('module-only');
    for (let step = 0; step < 3; step++) await modal.getByTestId('job-create-next').click();
    await modal.getByTestId('job-create-submit').click();
    await expect.poll(() => postedCharacter).toBe('module-only');
    expect(legacyCalls).toBe(0);
  });
}

test('older CORE with a missing module route uses the legacy catalog', async ({ page }) => {
  await page.route('**/api/modules/characters/v1/characters', route =>
    route.fulfill({ status: 404, json: { detail: 'Not Found' } }));
  await page.route('**/api/characters', route =>
    route.fulfill({ json: [{ id: 'legacy-only', name: 'Legacy only', enabled: true }] }));
  await page.goto('/mc/jobs');
  await page.getByTestId('create-job-button').click();
  await page.getByTestId('job-character-select').selectOption('legacy-only');
  await expect(page.getByTestId('job-characters-error')).toHaveCount(0);
});

test('Brands can recover separate character and moderator errors without silent fallback', async ({ page }) => {
  let moduleCalls = 0;
  let moderatorCalls = 0;
  let legacyCalls = 0;
  await page.route('**/api/characters', route => {
    legacyCalls++;
    return route.fulfill({ json: [] });
  });
  await page.route('**/api/modules/characters/v1/characters', route => {
    if (++moduleCalls === 1) return route.fulfill({ status: 502, json: { detail: 'Module API is unavailable' } });
    return route.fulfill({ json: [{ id: 'char1', name: 'Character One', owner_brand_id: 'alpha', active: true }] });
  });
  await page.route('**/api/settings/users', route => {
    if (++moderatorCalls === 1) return route.fulfill({ status: 403, json: { detail: 'fixture denied' } });
    return route.fulfill({ json: { users: [{ user: 'moderator', role: 'moderator', brands: ['alpha'] }] } });
  });
  await page.goto('/mc/brands');
  await expect(page.getByTestId('brand-characters-error')).toBeVisible();
  await expect(page.getByTestId('brand-moderators-error')).toBeVisible();
  await page.getByTestId('brand-characters-error').getByRole('button').click();
  await page.getByTestId('brand-moderators-error').getByRole('button').click();
  await expect(page.getByText('Character One', { exact: true })).toBeVisible();
  await expect(page.getByTestId('brand-moderators-error')).toHaveCount(0);
  expect(legacyCalls).toBe(0);
});

test('MC dashboard counts BUSY and SELF_TESTING workers and Escape dismisses the new-job dialog (#643/#644)', async ({ page }) => {
  await page.route('**/api/workers', route => route.fulfill({ json: [
    { node_id: 'busy-worker', status: 'BUSY', is_core_local: true, capabilities: ['text'] },
    { node_id: 'probing-worker', status: 'SELF_TESTING', is_core_local: false, capabilities: ['speech_synthesis'] },
    { node_id: 'offline-worker', status: 'OFFLINE', is_core_local: false, capabilities: ['image'] },
  ] }));
  await page.goto('/mc');
  await expect(page.getByTestId('stat-workers')).toContainText('2');
  const topology = page.getByTestId('architecture');
  await expect(topology.getByText('(text)', { exact: true })).toBeVisible();
  await expect(topology.getByText('(speech_synthesis)', { exact: true })).toBeVisible();
  await expect(topology.getByText('(image)', { exact: true })).toHaveCount(0);

  await page.goto('/mc/jobs');
  await page.getByTestId('create-job-button').click();
  const dialog = page.getByTestId('create-job-modal');
  await dialog.getByTestId('job-topic-input').fill('Відмінити чернетку');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await page.getByTestId('create-job-button').click();
  await expect(dialog.getByTestId('job-topic-input')).toHaveValue('');
});
