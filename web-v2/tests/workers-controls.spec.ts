import { test, expect } from '@playwright/test';

const mockWorkers = [
  { node_id: 'node_1', node_name: 'gpu-worker-1', role: 'gpu', status: 'FREE', capabilities: ['image_generation', 'video_generation'], vram_mb: 8192, cpu_load: 10 },
  { node_id: 'node_2', node_name: 'text-worker-1', role: 'text', status: 'ONLINE', capabilities: ['text_generation'], vram_mb: 0, cpu_load: 5 },
];

function mockApi(page: any) {
  return page.route('**/api/**', async (route: any) => {
    const r = route.request();
    const p = new URL(r.url()).pathname;
    if (p.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (p.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' }, version: '0.0.1.30' } });
    if (p === '/api/workers' && r.method() === 'GET') return route.fulfill({ json: mockWorkers });
    if (p.endsWith('/settings/secrets')) return route.fulfill({ json: { secrets: {} } });
    if (p.endsWith('/settings/logo')) return route.fulfill({ status: 404 });
    return route.fulfill({ json: [] });
  });
}

test.describe('Workers', () => {
  test('Список воркерів відображається', async ({ page }) => {
    await mockApi(page);
    await page.goto('/workers');
    await expect(page.getByTestId('workers-page')).toBeVisible();
    await expect(page.getByText('gpu-worker-1')).toBeVisible();
    await expect(page.getByText('text-worker-1')).toBeVisible();
  });

  for (const prefix of ['', '/v3']) {
    test(`Деталі основного вузла без керування ролями (${prefix || 'v2'})`, async ({ page }) => {
      let roleRequests = 0;
      await page.route('**/api/**', async route => {
        const path = new URL(route.request().url()).pathname;
        if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
        if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
        if (path === '/api/nodes/node_1') return route.fulfill({ json: {
          ...mockWorkers[0], role: 'core', runtime: {}, self_test: null, update_state: {},
        } });
        if (path.endsWith('/system/roles')) {
          roleRequests += 1;
          return route.fulfill({ json: { active_roles: ['gpu'], available_roles: [{ id: 'gpu' }] } });
        }
        return route.fulfill({ json: [] });
      });
      await page.goto(`${prefix}/workers/node_1`);
      const detail = page.getByTestId('worker-detail-page');
      await expect(detail.getByText('Тип вузла')).toBeVisible();
      await expect(detail.getByText('Основний вузол')).toBeVisible();
      await expect(detail.getByTestId('node-capabilities-control')).toBeVisible();
      await expect(detail.getByTestId('node-roles')).toHaveCount(0);
      expect(roleRequests).toBe(0);
    });
  }

  test('Додати вузол підключає встановлену LAB окремим токеном', async ({ page }) => {
    let labTokenRequests = 0;
    let connected = false;
    await mockApi(page);
    await page.route('**/api/lab/connection-token', route => {
      labTokenRequests += 1;
      return route.fulfill({ json: { token: 'a'.repeat(64), core_certificate_sha256: 'b'.repeat(64) } });
    });
    await page.route('**/api/lab/connection', route => route.fulfill({ json: {
      connected, panel_url: connected ? 'https://lab.example:8444' : null,
    } }));
    await page.route('**/api/nodes/registration-tokens', () => {
      throw new Error('Встановлена LAB не потребує токена вузла');
    });
    await page.goto('/v3/workers');
    await page.getByTestId('create-worker-button').click();
    await page.getByTestId('add-installed-lab').click();
    await page.getByTestId('lab-connect').click();
    await expect(page.getByTestId('lab-connect-command')).toContainText('--connect-only');
    expect(labTokenRequests).toBe(1);
    connected = true;
    await page.getByRole('button', { name: 'Перевірити підключення LAB' }).click();
    await expect(page.getByTestId('lab-connected')).toContainText('https://lab.example:8444');
  });

  test('Пошук воркерів', async ({ page }) => {
    await mockApi(page);
    await page.goto('/workers');
    await page.getByTestId('workers-search').fill('gpu');
    await expect(page.getByText('gpu-worker-1')).toBeVisible();
  });
});
