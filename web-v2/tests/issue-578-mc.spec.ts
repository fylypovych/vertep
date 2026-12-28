import { readFileSync } from 'node:fs';
import { expect, Page, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/nodes/module-catalog')) return route.fulfill({ json: { modules: [], nodes: [] } });
    if (path.endsWith('/settings/users')) return route.fulfill({ json: { users: [] } });
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'reader', role: 'moderator', brands: ['brand01'] } });
    }
    if (path.endsWith('/status')) {
      return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    }
    if (path.endsWith('/setup')) {
      return route.fulfill({ json: { configured: false, setup_action: null, deployment_modules: [], hardware: {} } });
    }
    if (path.endsWith('/modules/navigation')) {
      return route.fulfill({ json: { items: [
        { path: '/modules/reader-module', label: 'Reader module', admin_only: false },
        { path: '/modules/storyboard', label: 'Сторіборд', admin_only: false },
        { path: '/modules/admin-module', label: 'Admin module', admin_only: true },
      ] } });
    }
    return route.fulfill({ json: [] });
  });
});

for (const width of [1280, 390]) {
  test(`MC tokens render at ${width}px and stay inside the shell`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/mc/jobs');

    const shell = page.locator('.mc-shell');
    await expect(shell).toHaveCSS('background-color', 'rgb(7, 10, 13)');
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'void');
    await shell.getByTestId('mc-theme-toggle').click();
    await expect(shell.getByRole('menuitemradio')).toHaveCount(4);
    await shell.getByTestId('mc-theme-light').click();
    await expect(shell).toHaveCSS('background-color', 'rgb(255, 255, 255)');
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');

    if (width === 390) {
      await page.getByTestId('mc-mobile-menu-toggle').click();
    }
    await expect(shell.getByRole('link', { name: 'Reader module' })).toBeVisible();
    await expect(shell.getByRole('link', { name: 'Admin module' })).toHaveCount(0);
    await shell.locator('nav a[href="/mc/modules"]').click();
    await expect(page).toHaveURL(/\/mc\/modules$/);
    await expect(shell.locator('nav a[href="/mc/settings"]')).toHaveCount(0);

    // No legacy selector or route-tree switching remains; layout follows the same URL.
    await shell.getByTestId('mc-theme-toggle').click();
    await expect(shell.getByTestId('switch-to-v3')).toHaveCount(0);
    await expect(shell.getByTestId('switch-to-v2')).toHaveCount(0);
    await shell.getByTestId('mc-layout-glass').click();
    await expect(shell).toHaveClass(/\blayout-glass\b/);
    await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', 'glass');
    await expect(page).toHaveURL(/\/mc\/modules$/);
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
  });
}

for (const [path, selector] of [['/login', 'app-login'], ['/setup?token=abc', 'app-setup']]) {
  test(`${path} uses the saved MC palette`, async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_mc_theme', 'paper');
    });
    await page.route('**/api/**/session', route => route.fulfill({ json: { authenticated: false } }));
    await page.goto(path, { waitUntil: 'domcontentloaded' });
    await expect(page.locator(selector)).toHaveClass(/\bmc-public\b/);
    await expect(page.locator(selector)).toHaveCSS('background-color', 'rgb(255, 255, 255)');
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
    await expect(page.locator('app-mc-nav-rail')).toHaveCount(0);
  });
}

test('the legacy MC storyboard link opens the module host', async ({ page }) => {
  await page.route('**/api/modules/ui-extensions', route => route.fulfill({ json: { extensions: [
    { module_id: 'storyboard', url: '/api/modules/ui/storyboard/index.html' },
  ] } }));
  await page.route('**/api/modules/ui/storyboard/index.html', route => route.fulfill({
    contentType: 'text/html',
    headers: {
      'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'",
    },
    body: readFileSync('../modules/storyboard/ui/index.html', 'utf8'),
  }));
  await page.goto('/mc/storyboard');
  await expect(page).toHaveURL(/\/mc\/modules\/storyboard$/);
  await expect(page.getByTestId('module-extension')).toBeVisible();
  const storyboard = page.frameLocator('[data-testid="module-extension-frame"]');
  await expect(storyboard.getByRole('heading', { name: 'Бібліотека сценаріїв' })).toBeVisible();
  await expect(storyboard.locator('html')).toHaveAttribute('data-mc-palette', 'void');
  await page.locator('.mc-shell [data-testid="mc-theme-toggle"]').click();
  await page.getByTestId('mc-theme-light').click();
  await expect(storyboard.locator('html')).toHaveAttribute('data-mc-palette', 'light');
});

const panelPages: ReadonlyArray<readonly [string, string, string]> = [
  ['', 'dashboard', 'app-mc-dashboard'], ['/jobs', 'jobs', 'app-mc-jobs'],
  ['/queue', 'queue', 'app-mc-queue'], ['/workers', 'workers', 'app-mc-workers'],
  ['/workflows', 'workflows', 'app-mc-workflows'], ['/modules', 'modules', 'app-mc-modules'],
  ['/logs', 'logs', 'app-mc-logs'], ['/health', 'health', 'app-mc-health'],
  ['/profile', 'profile', 'app-mc-profile'], ['/characters', 'characters', 'app-mc-characters'],
  ['/brands', 'brands', 'app-mc-brands'], ['/published', 'published', 'app-mc-published'],
  ['/settings?tab=request-limit', 'settings-request-limit', 'app-mc-settings'],
  ['/lab', 'lab', 'app-mc-lab'], ['/modules/storyboard', 'storyboard', 'app-mc-module-extension'],
];

for (const width of [1280, 768, 390]) {
  for (const layout of ['mc', 'glass']) {
  for (const theme of ['void', 'light']) {
    test(`${layout} pages stay within ${width}px in ${theme}`, async ({ page }) => {
      test.setTimeout(60_000);
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript(value => {
        if (window === window.top) localStorage.setItem('vertep_appearance.v1.account.admin', JSON.stringify(value));
      }, {layout, palette:theme});
      await page.route('**/api/**/session', route => route.fulfill({
        json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
      }));
      await page.route('**/api/modules/navigation', route => route.fulfill({ json: { items: [
        { path: '/characters', label: 'Персонажі' },
        { path: '/brands', label: 'Бренди' },
        { path: '/published', label: 'Опубліковано' },
      ] } }));
      await page.route('**/api/modules/ui-extensions', route => route.fulfill({ json: { extensions: [
        { module_id: 'storyboard', url: '/api/modules/ui/storyboard/index.html' },
      ] } }));
      await page.route('**/api/modules/ui/storyboard/index.html', route => route.fulfill({
        contentType: 'text/html',
        headers: {
          'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'",
        },
        body: readFileSync('../modules/storyboard/ui/index.html', 'utf8'),
      }));
      const errors: string[] = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('console', message => {
        if (message.type() === 'error' && message.text().includes('[GlobalErrorHandler]')) errors.push(message.text());
      });
      for (const [path, name, selector] of panelPages) {
        await test.step(name, async () => {
          await page.goto('/mc' + path, { waitUntil: 'domcontentloaded' });
          await expect(page).toHaveURL(url => url.pathname + url.search === '/mc' + path);
          await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
          await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', layout);
          await expect(page.locator('.mc-shell main').locator(selector)).toBeVisible();
          if (name === 'storyboard') {
            await expect(page.frameLocator('[data-testid="module-extension-frame"]')
              .getByRole('heading', { name: 'Бібліотека сценаріїв' })).toBeVisible();
          }
          await expect.poll(() => page.locator('html').evaluate(root => root.scrollWidth)).toBeLessThanOrEqual(width);
          const screenshots = process.env['VERTEP_628_SCREENSHOT_DIR'];
          if (screenshots) {
            await page.evaluate(() => document.fonts.ready);
            await page.screenshot({path: `${screenshots}/${name}-${layout}-${theme}-${width}.png`, animations: 'disabled', caret: 'hide'});
          }
        });
      }
      expect(errors).toEqual([]);
    });
  }
  }
}

test('two layouts and two palettes remain independent, persist per identity and retain keyboard focus', async ({ page }) => {
  let user = 'reader';
  await page.route('**/api/**/session', route => route.fulfill({ json: { authenticated: true, user, role: 'moderator', brands: ['brand01'] } }));
  await page.goto('/mc/jobs?group=active#content');
  const root = page.locator('html');
  const body = page.locator('body');
  const toggle = page.getByTestId('mc-theme-toggle');
  const url = page.url();
  for (const layout of ['glass', 'mc', 'glass']) {
    await toggle.click();
    await expect(page.getByRole('menuitemradio')).toHaveCount(4);
    await page.getByTestId(`mc-layout-${layout}`).focus();
    await page.getByTestId(`mc-layout-${layout}`).press('Enter');
    await expect(root).toHaveAttribute('data-vertep-ui-layout', layout);
    await expect(toggle).toBeFocused();
    for (const palette of ['void','light']) {
      await toggle.click();
      await page.getByTestId(`mc-theme-${palette}`).click();
      await expect(root).toHaveAttribute('data-vertep-mc-theme', palette);
      await expect(root).toHaveAttribute('data-vertep-ui-layout', layout);
      await expect(root).toHaveCSS('color-scheme', palette === 'light' ? 'light' : 'dark');
      await expect(body).toHaveCSS('font-family', /Inter/);
      expect(page.url()).toBe(url);
      expect(await page.evaluate(() => JSON.parse(localStorage.getItem('vertep_appearance.v1.account.reader')!))).toEqual({ layout, palette });
    }
  }
  await toggle.click();
  await expect(page.getByTestId('mc-layout-mc')).toBeFocused();
  await page.keyboard.press('End');
  await expect(page.getByTestId('mc-theme-light')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(toggle).toBeFocused();
  await expect(page.getByRole('menu')).toHaveCount(0);
  await page.reload();
  await expect(root).toHaveAttribute('data-vertep-mc-theme', 'light');
  await expect(root).toHaveAttribute('data-vertep-ui-layout', 'glass');
  user = 'other-reader';
  await page.reload();
  await expect(root).toHaveAttribute('data-vertep-mc-theme', 'void');
  await expect(root).toHaveAttribute('data-vertep-ui-layout', 'mc');
  user = 'reader';
  await page.reload();
  await expect(root).toHaveAttribute('data-vertep-mc-theme', 'light');
  await expect(root).toHaveAttribute('data-vertep-ui-layout', 'glass');
});

test('legacy paper migrates once; invalid preferences and blocked storage stay usable', async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('vertep_appearance.v1.migrated')) {
      localStorage.setItem('vertep_ui_version', 'v3');
      localStorage.setItem('vertep_mc_theme', 'paper');
    }
  });
  await page.goto('/mc');
  await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
  await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', 'mc');
  await page.evaluate(() => localStorage.setItem('vertep_appearance.v1.account.reader', '{bad-json'));
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'void');
  await page.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('blocked', 'SecurityError'); } });
  });
  await page.reload();
  await page.getByTestId('mc-theme-toggle').click();
  await page.getByTestId('mc-layout-glass').click();
  await page.getByTestId('mc-theme-toggle').click();
  await page.getByTestId('mc-theme-light').click();
  await expect(page.locator('html')).toHaveAttribute('data-vertep-ui-layout', 'glass');
  await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', 'light');
});

const themedModuleIds = ['brands', 'characters', 'monitoring', 'publisher', 'storyboard', 'web-ui'];
for (const width of [1280, 390]) {
  test(`official module extensions receive the MC palette at ${width}px`, async ({ page }) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width, height: 900 });
    await page.route('**/api/modules/ui-extensions', route => route.fulfill({ json: {
      extensions: themedModuleIds.map(module_id => ({ module_id, url: `/api/modules/ui/${module_id}/index.html` })),
    } }));
    await page.route('**/api/modules/ui/*/index.html', route => {
      const moduleId = new URL(route.request().url()).pathname.split('/').at(-2);
      if (!moduleId || !themedModuleIds.includes(moduleId)) return route.fulfill({ status: 404 });
      return route.fulfill({
        contentType: 'text/html',
        headers: {
          'Content-Security-Policy': "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'",
        },
        body: readFileSync(`../modules/${moduleId}/ui/index.html`, 'utf8'),
      });
    });
    for (const id of themedModuleIds) {
      await test.step(id, async () => {
        await page.goto(`/mc/modules/${id}`, { waitUntil: 'domcontentloaded' });
        const frame = page.getByTestId('module-extension-frame');
        await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
        const body = frame.contentFrame().locator('body');
        const root = frame.contentFrame().locator('html');
        for (const layout of ['mc','glass']) {
          await page.getByTestId('mc-theme-toggle').click();
          await page.getByTestId(`mc-layout-${layout}`).click();
          await expect(root).toHaveAttribute('data-mc-layout', layout);
          for (const [theme, background] of [['void', 'rgb(7, 10, 13)'], ['light', 'rgb(255, 255, 255)']]) {
            await page.getByTestId('mc-theme-toggle').click();
            await page.getByTestId(`mc-theme-${theme}`).click();
            // Storyboard is laid out as part of the page and shows the panel background.
            const seamless = id === 'storyboard';
            await expect(body).toHaveCSS('background-color', seamless ? 'rgba(0, 0, 0, 0)' : background);
            await expect(root).toHaveAttribute('data-mc-palette', theme);
            await expect(root).toHaveAttribute('data-mc-layout', layout);
            if (layout === 'glass') {
              if (!seamless) await expect(body).not.toHaveCSS('background-image', 'none');
              const variables = ['--glass-fill', '--glass-edge', '--glass-wallpaper', '--glass-chart-mint'];
              const host = await page.locator('.mc-shell').evaluate((el, names) =>
                names.map(name => getComputedStyle(el).getPropertyValue(name).replace(/\s+/g, '')), variables);
              const embedded = await root.evaluate((el, names) =>
                names.map(name => getComputedStyle(el).getPropertyValue(name).replace(/\s+/g, '')), variables);
              expect(embedded).toEqual(host);
            }
            else await expect(body).toHaveCSS('background-image', 'none');
            const screenshots = process.env['VERTEP_628_SCREENSHOT_DIR'];
            if (screenshots) await page.screenshot({path: `${screenshots}/module-${id}-${layout}-${theme}-${width}.png`, animations: 'disabled', caret: 'hide'});
          }
        }
      });
    }
  });
}

async function asAdmin(page: Page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('**/api/**/session', route => route.fulfill({
    json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
  }));
}

test('MC sidebar preserves expanded sections and marks the current page', async ({ page }) => {
  await asAdmin(page);
  await page.goto('/mc/settings?tab=providers');
  const menu = page.getByRole('navigation', { name: 'Навігація' });
  const pipeline = menu.getByRole('button', { name: 'Конвеєр' });
  const models = menu.getByRole('button', { name: 'Моделі' });
  await expect(pipeline).toHaveAttribute('aria-expanded', 'true');
  await expect(menu.getByRole('link', { name: 'Провайдери' })).toHaveAttribute('aria-current', 'page');
  await expect(page.locator('header')).toContainText('Конвеєр / Провайдери');

  await models.click();
  await expect(models).toHaveAttribute('aria-expanded', 'true');
  await expect(pipeline).toHaveAttribute('aria-expanded', 'true');
  await expect(page).toHaveURL(/tab=providers$/);
  await menu.getByRole('link', { name: 'Перевірка голосу' }).click();
  await expect(page).toHaveURL(/tab=voice$/);
  await expect(pipeline).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByTestId('voice-preview')).toBeVisible();
  await expect(page.getByTestId('model-pull')).toHaveCount(0);

  await menu.getByRole('button', { name: 'Завдання' }).click();
  await menu.getByRole('link', { name: 'Усі завдання' }).click();
  await expect(page).toHaveURL(/\/mc\/jobs$/);
  await expect(page.getByTestId('jobs-page')).toBeVisible();
  await expect(page.locator('.panel-page-tabs')).toHaveCount(0);
  await menu.getByRole('link', { name: 'Черга виконання' }).click();
  await expect(page).toHaveURL(/\/mc\/queue$/);
  await expect(page.getByTestId('queue-page')).toBeVisible();
  await expect(page.locator('.panel-page-tabs')).toHaveCount(0);
});

test('MC settings show one topic per page', async ({ page }) => {
  await asAdmin(page);
  await page.route('**/api/update/status', route => route.fulfill({ json: { state: 'SUCCEEDED', current_version: '1.0.0' } }));
  const pages: [string, string, string][] = [
    // tab, visible block, block that now lives on a neighbouring page
    ['publishing', 'settings-publishing', 'settings-branding'],
    ['dispatch', 'turn-timeout', 'dispatch-capability-nodes'],
    ['bindings', 'dispatch-capability-nodes', 'turn-timeout'],
    ['security', 'settings-security', 'certificate-renew'],
    ['certificates', 'certificate-renew', 'security-check-state'],
    ['update', 'update-check', 'rolling-target-version'],
    ['rolling-update', 'rolling-target-version', 'update-check'],
    ['self-test', 'maintenance-self-test', 'maintenance-cleanup'],
    ['cleanup', 'maintenance-cleanup', 'maintenance-restart'],
    ['restart', 'maintenance-restart', 'maintenance-module-archives'],
    ['module-archives', 'maintenance-module-archives', 'maintenance-self-test'],
    ['comfyui', 'comfyui-checkpoint', 'model-pull'],
  ];
  for (const [tab, shown, hidden] of pages) {
    await page.goto(`/mc/settings?tab=${tab}`);
    await expect(page.getByTestId(shown), tab).toBeVisible();
    await expect(page.getByTestId(hidden), tab).toHaveCount(0);
  }
});

test('unified updates show the node check that blocked a module rollback', async ({ page }) => {
  await asAdmin(page);
  await page.route('**/api/update/status', route => route.fulfill({ json: { state: 'SUCCEEDED', current_version: '0.0.5.74' } }));
  await page.route('**/api/nodes/module-registry/updates', route => route.fulfill({ json: { plans: [{
    id: 'publisher-update', status: 'FAILED', steps: [{
      component: 'publisher', from: '0.0.3.98', to: '0.0.3.99', status: 'ROLLBACK_FAILED',
      nodes: [{ node: 'vertep', status: 'FAILED', checks: { container: true, api: false, database: true, dependencies: true } }],
    }],
  }] } }));
  await page.goto('/mc/settings?tab=update');
  await expect(page.getByTestId('update-check')).toBeVisible();
  await expect(page.getByTestId('module-updates')).toBeVisible();
  await expect(page.getByTestId('update-step-publisher')).toContainText('Відкат не підтверджено');
  await expect(page.getByTestId('update-node-publisher-vertep')).toContainText('HTTP API: Не пройдено');
  await expect(page.locator('.mc-nav-rail [href$="tab=module-updates"]')).toHaveCount(0);
});


for (const mode of ['unanswered', 'stale'] as const) {
  test(`MC module recommendations leave loading and recover on retry: ${mode}`, async ({ page }) => {
    await asAdmin(page);
    await page.clock.install();
    let recovery: 'none' | 'empty' | 'result' = 'none';
    let originalRequests = 0;
    let releaseOriginal!: () => void;
    const waitForRelease = new Promise<void>(resolve => { releaseOriginal = resolve; });
    const timerMs = mode === 'unanswered' ? 8_100 : 30_100;
    const api = '**/api/nodes/module-registry/updates';
    await page.route(api, route => route.fulfill({ json: { plans: [{ id: 'retain', status: 'DONE', steps: [] }] } }));
    await page.route(api + '/recommendations', async route => {
      if (recovery === 'result') {
        return route.fulfill({ json: { recommendations: [{
          module_id: 'monitoring', current: '1.0', available: '1.1', recommended: true, reasons: [],
        }] } });
      }
      if (recovery === 'empty') return route.fulfill({ json: { recommendations: [] } });
      originalRequests++;
      if (mode === 'stale') return route.fulfill({ json: { recommendations: [], stale: true, refreshing: true } });
      await waitForRelease;
      // The timeout can cancel the browser request before we release the fixture.
      await route.fulfill({ json: { recommendations: [] } }).catch(() => undefined);
    });

    try {
      await page.goto('/mc/settings?tab=update');
      await expect.poll(() => originalRequests).toBeGreaterThan(0);
      await expect(page.getByTestId('module-recommendations-loading')).toBeVisible();
      await expect(page.getByTestId('update-plan-card-retain')).toBeVisible();
      await page.clock.fastForward(timerMs);
      await expect(page.getByTestId('module-recommendations-error')).toContainText('не завершилася вчасно');
      await expect(page.getByTestId('module-recommendations-loading')).toHaveCount(0);
      await expect(page.getByTestId('update-plan-card-retain')).toBeVisible();

      recovery = mode === 'unanswered' ? 'result' : 'empty';
      await page.getByTestId('module-recommendations-retry').click();
      await expect(page.getByTestId('module-recommendations-error')).toHaveCount(0);
      if (mode === 'unanswered') {
        await expect(page.getByTestId('update-recommendation-monitoring')).toContainText('1.1');
        await expect(page.getByTestId('update-module-monitoring')).toBeEnabled();
      } else {
        await expect(page.getByTestId('module-updates')).toContainText('Немає модулів із закріпленим джерелом');
      }
    } finally {
      releaseOriginal();
    }
  });
}

test('one click updates a module: plan, permissions, start; a refusal starts nothing', async ({ page }) => {
  await asAdmin(page);
  const api = '**/api/nodes/module-registry/updates';
  const step = { kind: 'module', component: 'monitoring', from: '1.0', to: '1.1', status: 'PENDING', new_permissions: ['monitoring.read'] };
  const plan = { id: 'p1', status: 'PENDING_APPROVAL', steps: [step], stages: [['monitoring']], approved_by: null, events: [{ at: Date.now() / 1000 }] };
  const calls: string[] = [];
  let refuse = true;
  await page.route(api, route => route.fulfill({ json: { plans: calls.length ? [plan] : [] } }));
  await page.route(api + '/recommendations', route => route.fulfill({ json: { recommendations: [{
    module_id: 'monitoring', current: '1.0', available: '1.1', recommended: true, reasons: [],
  }] } }));
  await page.route(api + '/plan', route => { calls.push('plan'); return route.fulfill({ json: plan }); });
  await page.route(api + '/p1/approve', route => {
    calls.push('approve');
    if (refuse) return route.fulfill({ status: 409, json: { detail: 'Update plan action failed: refused' } });
    plan.status = 'APPROVED';
    return route.fulfill({ json: plan });
  });
  await page.route(api + '/p1/execute', route => {
    calls.push('execute');
    plan.status = 'RUNNING';
    return route.fulfill({ json: plan });
  });

  await page.goto('/mc/settings?tab=update');
  const button = page.getByTestId('update-module-monitoring');
  await expect(button).toHaveText('Оновити');
  await button.click();
  await expect(page.getByTestId('module-updates-error')).toContainText('refused');
  expect(calls).toEqual(['plan', 'approve']);

  // The unfinished plan continues from its card with the same single action.
  refuse = false;
  await page.getByTestId('update-resume').click();
  await expect(page.getByTestId('update-plan-status')).toHaveText('RUNNING');
  expect(calls).toEqual(['plan', 'approve', 'approve', 'execute']);
  await expect(button).toBeDisabled();
  await expect(page.getByTestId('update-resume')).toHaveCount(0);

  // Interrupted by a CORE restart: no events for a long time, so the update can be started again.
  plan.events = [{ at: Date.now() / 1000 - 3600 }];
  await expect(button).toBeEnabled();
});

test('a finished module update card is green, a failed one red, a running one neutral', async ({ page }) => {
  await asAdmin(page);
  const api = '**/api/nodes/module-registry/updates';
  await page.route(api, route => route.fulfill({ json: { plans: ['DONE', 'FAILED', 'RUNNING'].map(status => ({
    id: status, status, stages: [], approved_by: 'admin',
    steps: [{ kind: 'module', component: 'publisher', from: '1.0', to: '1.1', status }],
  })) } }));
  await page.route(api + '/recommendations', route => route.fulfill({ json: { recommendations: [] } }));
  await page.goto('/mc/settings?tab=update');
  // [red, green] of the card border as the browser really paints it.
  const border = (id: string) => page.getByTestId('update-plan-card-' + id).evaluate(card =>
    getComputedStyle(card).borderTopColor.match(/[\d.]+/g)!.slice(0, 2).map(Number));
  await expect(page.getByTestId('update-plan-card-DONE')).toBeVisible();
  const [done, failed, running] = [await border('DONE'), await border('FAILED'), await border('RUNNING')];
  expect(done[1]).toBeGreaterThan(done[0] + 50);
  expect(failed[0]).toBeGreaterThan(failed[1] + 50);
  expect(Math.abs(running[0] - running[1])).toBeLessThan(50);
  if (process.env['CARD_SHOT']) await page.getByTestId('module-updates').screenshot({ path: process.env['CARD_SHOT'] });
});

const mcSettingsTabs = [...readFileSync('src/app/mc/mc-settings-tabs.ts', 'utf8').matchAll(/\bid: '([a-z-]+)'/g)].map(match => match[1]);

test('every MC settings card keeps its inner padding, also inside a wrapper', async ({ page }) => {
  test.setTimeout(120_000);  // opens every settings tab
  await asAdmin(page);
  const broken: string[] = [];
  let cards = 0;
  for (const tab of mcSettingsTabs) {
    await page.goto('/mc/settings?tab=' + tab);
    await page.waitForLoadState('networkidle');
    const paddings = await page.locator('.mc-settings-surface').evaluateAll(items =>
      items.map(item => parseFloat(getComputedStyle(item).paddingLeft)));
    cards += paddings.length;
    if (paddings.some(value => value < 12)) broken.push(`${tab}: ${paddings}`);
    if (process.env['ARCHIVES_SHOT'] && tab === 'module-archives') {
      await page.screenshot({ path: process.env['ARCHIVES_SHOT'] });
    }
  }
  expect(cards).toBeGreaterThan(10);
  expect(broken).toEqual([]);
});

test('old MC settings links open the new pages', async ({ page }) => {
  await asAdmin(page);
  for (const [from, to] of [
    ['', 'publishing'], ['?tab=general', 'publishing'], ['?tab=pipeline', 'providers'], ['?tab=integrations', 'telegram'],
    ['?tab=access', 'users'], ['?tab=maintenance', 'update'], ['?tab=unknown', 'publishing'],
    ['?tab=models#comfyui-checkpoint', 'comfyui'], ['?tab=module-updates', 'update'],
  ]) {
    await page.goto('/mc/settings' + from);
    await expect(page).toHaveURL(url => url.searchParams.get('tab') === to);
    await expect(page.locator('.mc-nav-rail [aria-current="page"]')).toHaveCount(1);
  }
  await page.goto('/mc/settings?tab=connection-status');
  await expect(page).toHaveURL(/\/mc\/settings\?tab=connection-status$/);
});

test('MC desktop sidebar collapses to the same accessible sections', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto('/mc/jobs');
  const menu = page.getByRole('navigation', { name: 'Навігація' });
  await expect(menu.getByRole('link', { name: 'Усі завдання' })).toHaveAttribute('aria-current', 'page');
  const rail = page.locator('.mc-nav-rail');
  await expect(rail).toHaveCSS('width', '220px');
  await page.getByRole('button', { name: 'Згорнути меню' }).click();
  await expect(rail).toHaveCSS('width', '56px');
  await menu.getByRole('link', { name: 'Модулі' }).click();
  await expect(page).toHaveURL(/\/mc\/modules$/);
  await page.getByRole('button', { name: 'Розгорнути меню' }).click();
  await expect(rail).toHaveCSS('width', '220px');
});

test('MC shows the worker confirmation dialog without issuing a request when cancelled', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  let revokeCalls = 0;
  await page.route('**/api/**/session', route => route.fulfill({
    json: { authenticated: true, user: 'admin', role: 'admin', brands: null },
  }));
  await page.route('**/api/workers', route => route.fulfill({
    json: [{ node_id: 'node-test', node_name: 'Test node', is_core_local: false, status: 'READY', capabilities: [] }],
  }));
  await page.route('**/api/nodes/node-test/revoke', route => {
    if (route.request().method() === 'POST') revokeCalls++;
    return route.fulfill({ json: {} });
  });
  await page.goto('/mc/workers');
  const table = page.getByTestId('workers-table');
  await expect(table.getByRole('row').last()).toHaveCSS('display', 'grid');
  const remove = table.getByRole('button', { name: 'Видалити' });
  await remove.scrollIntoViewIfNeeded();
  await expect(remove).toBeInViewport();
  await remove.click();
  const confirm = page.getByRole('dialog', { name: 'Видалити вузол' });
  await expect(confirm).toBeVisible();
  await confirm.getByRole('button', { name: 'Скасувати' }).press('Escape');
  await expect(confirm).toHaveCount(0);
  expect(revokeCalls).toBe(0);
});

test('MC shares the existing sign-out flow', async ({ page }) => {
  let authenticated = true;
  await page.route('**/api/**/session', route => {
    if (route.request().method() === 'DELETE') authenticated = false;
    return route.fulfill({ json: authenticated
      ? { authenticated, user: 'user', role: 'moderator' }
      : { authenticated } });
  });
  await page.goto('/mc');
  await page.getByRole('button', { name: 'Вийти' }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(authenticated).toBe(false);
});

test('MC keeps job actions in the mobile card viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  await page.route('**/api/jobs?*', route => route.fulfill({ json: {
    items: [{ job_id: 'mobile-job', topic: 'Mobile test job', status: 'READY', created_at: '2026-12-09T12:00:00Z' }],
    total: 1, page: 1, per_page: 10, pages: 1, has_more: false,
  } }));
  await page.goto('/mc/jobs');
  const row = page.getByTestId('jobs-table').getByRole('row', { name: /Mobile test job/ });
  await expect(row).toHaveCSS('display', 'grid');
  await expect(row.getByRole('button', { name: 'Відкрити' })).toBeInViewport();
});

test('MC logs include alerts and allow acknowledging a firing alert', async ({ page }) => {
  await asAdmin(page);
  let ackCalled = false;
  await page.route('**/api/alerts/7/acknowledge', route => {
    ackCalled = true;
    return route.fulfill({ json: { state: 'acknowledged' } });
  });
  await page.route('**/api/logs*', route => {
    const url = new URL(route.request().url());
    expect(url.searchParams.get('include_alerts')).toBe('true');
    return route.fulfill({ json: [
      { alert_id: '7', level: 'ERROR', alert_type: 'WORKER_OFFLINE', node_name: 'gpu-1', alert_state: 'firing', message: 'node down' },
    ] });
  });
  await page.goto('/mc/logs');
  await expect(page).toHaveURL(/\/mc\/logs$/);
  await expect(page.locator('[title="WORKER_OFFLINE"]')).toBeVisible();
  await page.getByTestId('alert-ack-7').click();
  await expect(page.getByTestId('alert-ack-7')).toHaveCount(0);
  await expect(page.getByText(/підтверджене/)).toBeVisible();
  expect(ackCalled).toBe(true);
});

test('MC brands shows v3 character and moderator cards with /mc/ links', async ({ page }) => {
  await asAdmin(page);
  await page.route('**/api/modules/navigation', route => route.fulfill({ json: { items: [
    { path: '/brands', label: 'Бренди' },
    { path: '/characters', label: 'Персонажі' },
  ] } }));
  await page.route('**/api/brands', route => route.fulfill({ json: [
    { id: 'vertep', name: 'Vertep Studio', enabled: true },
  ] }));
  await page.route('**/api/brands/vertep/channels', route => route.fulfill({ json: [] }));
  await page.route('**/api/modules/characters/v1/characters', route => route.fulfill({ json: [
    { id: 'narrator-1', name: 'Дід Оповідач', owner_brand_id: 'vertep', language: 'uk', active: true, voice: { provider: 'none' } },
  ] }));
  await page.route('**/api/settings/users', route => route.fulfill({ json: { users: [
    { user: 'olena', role: 'moderator', brands: ['vertep'], display_name: 'Олена Модератор', email: 'olena@example.com', editable: true },
  ] } }));

  await page.goto('/mc/brands');
  await expect(page.getByTestId('brands-page')).toBeVisible();
  const brandChars = page.getByTestId('brand-characters-vertep');
  await expect(brandChars).toContainText('Дід Оповідач');
  await expect(page.getByTestId('brand-moderators-vertep')).toContainText('Олена Модератор');
  await expect(page.getByTestId('brand-new-character-vertep')).toHaveAttribute('href', '/mc/characters/new?brand=vertep');
  await brandChars.getByText('Дід Оповідач').click();
  await expect(page).toHaveURL(/\/mc\/characters\/narrator-1$/);
});

test('MC sidebar shows CORE version, panel build, and API incompatibility warning', async ({ page }) => {
  await page.route('**/ui-version.json', route =>
    route.fulfill({ json: { version: '0.0.4.60', commit_sha: 'abcdef1234567890', api_major: 1 } }));
  await page.route('**/api/status', route =>
    route.fulfill({ json: { version: '0.0.5.99', api_major: 2, system: { state: 'NORMAL' } } }));

  await page.goto('/mc/jobs');
  const nav = page.locator('.mc-nav-rail');
  await expect(nav).toContainText('Vertep v0.0.5.99');
  await expect(nav.getByTestId('panel-version')).toContainText('0.0.4.60');
  await expect(nav.getByTestId('panel-version')).toContainText('abcdef123456');
  await expect(nav.getByTestId('panel-incompatible')).toBeVisible();
});

for (const width of [1280, 390]) {
  test(`MC Dashboard resource tracks and navigation at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.route('**/api/status', route => route.fulfill({
      json: { system: { state: 'NORMAL' }, resources: { cpu: 33, ram: 50, disk: 24 } },
    }));
    await page.goto('/mc');
    const tracks = page.getByTestId('resources').locator('.mc-dashboard-resource-track');
    await expect(tracks).toHaveCount(3);
    const cpu = tracks.nth(0).locator(':scope > div');
    await expect(cpu).toHaveAttribute('style', /width:\s*33%/);
    await expect(cpu).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(tracks.nth(0)).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    const voidColor = await cpu.evaluate(el => getComputedStyle(el).backgroundColor);
    await page.getByTestId('mc-theme-toggle').click();
    await page.getByTestId('mc-theme-light').click();
    await expect(cpu).not.toHaveCSS('background-color', voidColor);
    await expect(cpu).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    if (width === 1280) {
      await expect(page.getByRole('button', { name: 'Згорнути меню' })).toBeVisible();
      await page.getByRole('button', { name: 'Згорнути меню' }).click();
      await page.getByRole('button', { name: 'Розгорнути меню' }).click();
      await expect(page.getByRole('button', { name: 'Згорнути меню' })).toBeVisible();
    } else {
      await page.getByTestId('mc-mobile-menu-toggle').click();
      await expect(page.getByRole('link', { name: 'Вузли' })).toBeVisible();
      await page.getByRole('button', { name: 'Закрити меню' }).click();
      await expect(page.getByTestId('mc-mobile-menu-toggle')).toBeVisible();
    }
  });
}

for (const role of ['admin', 'moderator'] as const) {
  test(`MC Health and Modules render dedicated screens with ${role} access`, async ({ page }) => {
    await page.route('**/api/**/session', route => route.fulfill({
      json: { authenticated: true, user: role, role, brands: ['brand01'] },
    }));
    await page.route('**/api/health', route => route.fulfill({
      json: { status: 'HEALTHY', service: 'core', checks: { queue: [true, 'ok'] } },
    }));
    await page.route('**/api/health/history**', route => route.fulfill({ json: { history: [] } }));
    await page.route('**/api/metrics', route => route.fulfill({ json: { jobs_total: 12, queue_ready: 7, queue_inflight: 3, workers_online: 2 } }));
    await page.route('**/api/nodes/module-catalog', route => route.fulfill({
      json: { nodes: [], modules: [{
        module_id: 'fixture', label: 'Fixture Module', version: '1.0', kind: 'service',
        bundled: true, state: 'NOT_INSTALLED', runtime_module: null, requires_gpu: false,
        target: 'production', scaling: '', resources: {}, dependencies: [], permissions: [],
        approved_permissions: [], placement: [], nodes: [],
      }] },
    }));
    await page.route('**/api/system/modules', route => route.fulfill({
      json: { active_modules: [], queued: false, requested_modules: null, deployment: null },
    }));
    await page.goto('/mc/health');
    const health = page.locator('app-mc-health').getByTestId('health-page');
    for (const value of ['7', '3', '2']) {
      await expect(health.getByText(value, { exact: true })).toBeVisible();
    }
    await expect(health.getByText('12', { exact: true })).toHaveCount(0);
    await expect(page.locator('app-mc-health app-health')).toHaveCount(0);
    await expect(page.locator('app-mc-health app-settings-integrations')).toHaveCount(0);
    await page.goto('/mc/modules');
    const modules = page.locator('app-mc-modules').getByTestId('module-management');
    await expect(modules.getByTestId('module-fixture')).toBeVisible();
    await expect(page.locator('app-mc-modules app-module-management')).toHaveCount(0);
    await expect(modules.getByTestId('install-fixture')).toHaveCount(role === 'admin' ? 1 : 0);
  });
}

test('unified updates show the journal error as plain text', async ({ page }) => {
  await asAdmin(page);
  await page.route('**/api/update/status', route => route.fulfill({ json: { state: 'SUCCEEDED', current_version: '0.0.5.99' } }));
  await page.route('**/api/nodes/module-registry/updates', route => route.fulfill({ json: { plans: [{
    id: 'a0f2a228', status: 'FAILED', steps: [{
      component: 'publisher', from: '0.0.3.99', to: '0.0.3.99', status: 'FAILED',
      nodes: [{ node: 'vertep', status: 'PENDING' }],
    }],
  }] } }));
  const detail = '<script>bad</script> character_engine@0.0.0.1 (incompatible with CORE 0.0.5.99)';
  await page.route('**/api/logs?*', route => route.fulfill({
    json: [{ message: 'UPDATE module failed', component: 'publisher', error: detail }],
  }));
  await page.goto('/mc/settings?tab=update');
  await page.getByTestId('update-show-log').click();
  const error = page.getByTestId('update-log-error');
  await expect(error).toHaveText(detail);
  await expect(error.locator('script')).toHaveCount(0);
});
