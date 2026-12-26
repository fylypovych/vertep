import { test, expect } from '@playwright/test';

async function openModules(page: import('@playwright/test').Page, gpuInstance: () => unknown = () => null, gpuAvailable = true) {
  const placements: string[][] = [];
  let placement: string[] = [];
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', username: 'admin', role: 'admin' } });
    if (path.endsWith('/nodes/module-registry/placement/image')) {
      placement = request.postDataJSON().node_ids;
      placements.push(placement);
      return route.fulfill({ json: { node_ids: placement } });
    }
    if (path.endsWith('/nodes/module-catalog')) return route.fulfill({ json: {
      modules: [{ module_id: 'image', label: 'Зображення та відео', version: '1.0.0', bundled: true,
        state: 'INSTALLED', requires_gpu: true, placement, permissions: [],
        nodes: [
          { node_id: 'gpu', compatible_reasons: [], runtime_missing: false, instance: gpuInstance() },
          { node_id: 'cpu', compatible_reasons: ['Потрібен GPU'], runtime_missing: false,
            instance: { state: 'NOT_READY', reasons: ['self_test_not_passed'], version: '1.0.0' } },
        ],
      }],
      nodes: [{ node_id: 'gpu', is_core_local: false, gpu_available: gpuAvailable }, { node_id: 'cpu', is_core_local: true }],
    } });
    if (path.endsWith('/system/modules')) return route.fulfill({ json: { active_modules: [], queued: false, deployment: null } });
    return route.fulfill({ json: {} });
  });
  await page.goto('/modules');
  return placements;
}

test('«Розмістити тут» одразу зберігає вузол, після reload він розміщений, а активація чекає на вузол', async ({ page }) => {
  const placements = await openModules(page);
  await expect(page.getByTestId('activate-blocker-image')).toHaveText('Спершу розмістіть модуль на вузлі');
  await expect(page.getByTestId('activate-image')).toBeDisabled();
  await page.getByTestId('place-image-gpu').click();
  await expect.poll(() => placements).toEqual([['gpu']]);
  await page.reload();
  await expect(page.getByTestId('placed-image-gpu')).toHaveText('Розміщено');
  await expect(page.getByTestId('waiting-node-image')).toBeVisible();
  await expect(page.getByTestId('activate-blocker-image')).toHaveText('Чекаємо на запуск модуля на вузлі');
  const bar = page.getByTestId('progress-image');
  await expect(bar).toContainText('Вузол запускає модуль');
  await expect(bar).toContainText('3/5 · 60%');
  await expect(bar.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '60');
  await expect(page.getByTestId('ready-image-gpu')).toHaveText('Вузол не повідомляв модуль');
  await page.getByTestId('unplace-image-gpu').click();
  await expect.poll(() => placements).toEqual([['gpu'], []]);
});

for (const available of [true, false]) {
  test(`індикатор GPU в каталозі показує фактичну наявність (${available})`, async ({ page }) => {
    await openModules(page, () => null, available);
    const indicator = page.getByTestId('module-gpu-image');
    await expect(indicator).toHaveText(available ? 'GPU виявлено' : 'GPU не виявлено');
    await expect(indicator).toHaveClass(available ? /mc-health-ok-surface text-success/ : /mc-health-error-surface text-destructive/);
  });
}

test('несумісний вузол показує причину й не приймає модуль', async ({ page }) => {
  await openModules(page);
  await expect(page.getByTestId('place-image-cpu')).toBeDisabled();
  await expect(page.getByTestId('incompatible-image-cpu')).toHaveText('Потрібен GPU');
  await expect(page.getByTestId('ready-image-cpu')).toContainText('Самоперевірка не пройдена');
});

test('активація чекає на успішну самоперевірку та показує причину відмови', async ({ page }) => {
  let ready = false;
  await openModules(page, () => ({
    state: 'NOT_READY', version: '1.0.0',
    reasons: ready ? ['lifecycle_installed'] : ['lifecycle_installed', 'self_test_not_passed'],
    health_error: ready ? undefined : 'Перевірка /health повернула HTTP 503',
  }));
  await page.getByTestId('place-image-gpu').click();
  await expect(page.getByTestId('ready-image-gpu')).toContainText('HTTP 503');
  await expect(page.getByTestId('activate-image')).toBeDisabled();
  ready = true;
  await expect(page.getByTestId('activate-image')).toBeEnabled({ timeout: 10000 });
  await expect(page.getByTestId('ready-image-gpu')).not.toContainText('HTTP 503');
});

test('підготовка GPU на CORE передає лише канонічні ідентифікатори модулів', async ({ page }) => {
  const events: Array<[string, string[]]> = [];
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', username: 'admin', role: 'admin' } });
    if (path.endsWith('/system/modules')) {
      if (request.method() === 'POST') {
        events.push(['prepare', request.postDataJSON().selected_modules]);
        return route.fulfill({ json: { state: 'QUEUED' } });
      }
      return route.fulfill({ json: { active_modules: ['audio', 'image'], queued: false, deployment: null } });
    }
    if (path.endsWith('/nodes/module-registry/placement/image')) {
      events.push(['placement', request.postDataJSON().node_ids]);
      return route.fulfill({ json: { node_ids: ['core'] } });
    }
    if (path.endsWith('/nodes/module-catalog')) return route.fulfill({ json: {
      modules: [{ module_id: 'image', label: 'Зображення та відео', version: '1.0.0', bundled: true,
        state: 'INSTALLED', runtime_module: 'image', requires_gpu: true, placement: [], permissions: [],
        nodes: [{ node_id: 'core', compatible_reasons: [], runtime_missing: true, instance: null }],
      }],
      nodes: [{ node_id: 'core', is_core_local: true, gpu_available: true }],
    } });
    return route.fulfill({ json: {} });
  });
  await page.goto('/modules');
  await page.getByTestId('place-image-core').click();
  await expect.poll(() => events).toEqual([['prepare', ['audio', 'image']], ['placement', ['core']]]);
});
