import { test, expect } from '@playwright/test';
import { activeModules } from './module-menu';

interface MockOptions {
  role?: 'admin' | 'moderator';
  brands?: any[];
  characters?: any[];
  users?: any[];
  workers?: any[];
  jobs?: any[];
  labUrl?: string | null;
  modules?: any[];
  catalog?: string[];
}

const pageErrors: string[] = [];
test.beforeEach(() => { pageErrors.length = 0; });
test.afterEach(() => { expect(pageErrors, 'uncaught UI errors').toEqual([]); });

async function setupApiMocks(page: any, opts: MockOptions = {}) {
  page.on('console', (m: any) => { if (m.type() === 'error' && m.text().includes('GlobalErrorHandler')) pageErrors.push(m.text()); });
  const role = opts.role ?? 'admin';
  const brands = opts.brands ?? [
    { id: 'vertep', name: 'Vertep Studio', enabled: true, metadata: {}, publishing: {} },
    { id: 'legends', name: 'Legends', enabled: true, metadata: {}, publishing: {} },
  ];
  const characters = opts.characters ?? [
    {
      id: 'narrator-1',
      name: 'Дід Оповідач',
      language: 'uk',
      enabled: true,
      active: true,
      owner_brand_id: 'vertep',
      system_prompt: 'Спокійний наратор',
      voice: { provider: 'piper', language: 'uk', voice: 'uk_Kyiv' },
      visual: { style: 'warm documentary', aspect_ratio: '16:9', output_preset: 'youtube' },
      generation: { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
      publishing: { enabled: true, channels: 'youtube' },
      references: [{ filename: 'ref1.png', sha256: 'abc', size: 100 }],
      collaborations: [],
      is_owner: true,
    },
    {
      id: 'hero-2',
      name: 'Козак Мамай',
      language: 'uk',
      enabled: true,
      active: false,
      owner_brand_id: 'vertep',
      system_prompt: 'Мудрий мандрівник',
      voice: { provider: 'kokoro', language: 'uk', voice: 'uk_Mamai' },
      visual: { style: 'painterly', aspect_ratio: '9:16', output_preset: 'shorts' },
      generation: { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
      publishing: { enabled: false, channels: '' },
      references: [],
      collaborations: [],
      is_owner: true,
    },
  ];
  const users = opts.users ?? [
    { user: 'admin', role: 'admin', brands: null, display_name: 'Головний Адмін', email: 'admin@vertep.local', editable: false },
    { user: 'mod1', role: 'moderator', brands: ['vertep'], display_name: 'Олена Модератор', email: 'olena@vertep.local', editable: true },
  ];
  const workers = opts.workers ?? [
    { node_id: 'gpu-1', node_name: 'gpu-node-01', is_core_local: false, status: 'READY', capabilities: ['image', 'video'], gpu_name: 'RTX 4090', gpu_load: 42, temperature: 61 },
  ];
  const jobs = opts.jobs ?? [
    { job_id: 'job-001', topic: 'Історія Карпат', status: 'SCRIPT_GENERATING', character_id: 'narrator-1', priority: 5, created_at: '2026-11-26T09:00:00Z' },
  ];

  await page.route('**/api/**', async (route: any) => {
    const req = route.request();
    const url = new URL(req.url()).pathname;

    if (url.endsWith('/session')) {
      return route.fulfill({
        json: {
          authenticated: true,
          user: role === 'admin' ? 'admin' : 'mod1',
          username: role === 'admin' ? 'admin' : 'mod1',
          display_name: role === 'admin' ? 'Головний Адмін' : 'Олена Модератор',
          email: role === 'admin' ? 'admin@vertep.local' : 'olena@vertep.local',
          role,
          brands: role === 'admin' ? null : ['vertep'],
          password_policy: { min_length: 12 },
        },
      });
    }
    if (url.endsWith('/session/profile') && req.method() === 'PUT') {
      const body = req.postDataJSON();
      return route.fulfill({
        json: {
          authenticated: true,
          user: role === 'admin' ? 'admin' : 'mod1',
          role,
          display_name: body.display_name,
          email: body.email,
          password_policy: { min_length: 12 },
        },
      });
    }
    if (url.endsWith('/status')) {
      return route.fulfill({
        json: {
          version: '0.0.4.50',
          api_major: 1,
          system: { state: 'NORMAL', reason: 'Штатний режим' },
          resources: { cpu: 28, ram: 54, disk: 41, cpu_cores: 8, cpu_used_cores: 2 },
        },
      });
    }
    if (url.endsWith('/lab/panel')) {
      return route.fulfill({ json: { url: opts.labUrl ?? null } });
    }
    if (url.endsWith('/workers')) {
      return route.fulfill({ json: workers });
    }
    if (url.endsWith('/jobs')) {
      return route.fulfill({ json: jobs });
    }
    if (url.endsWith('/tasks/queue')) {
      return route.fulfill({ json: { ready: [], inflight: [], dead_letter: [] } });
    }
    if (url.endsWith('/brands')) {
      return route.fulfill({ json: brands });
    }
    if (/\/brands\/[^/]+\/channels$/.test(url)) {
      return route.fulfill({ json: [] });
    }
    if (url.endsWith('/shared-content')) {
      return route.fulfill({ json: { brand_id: new URL(req.url()).searchParams.get('brand_id'), items: [] } });
    }
    if (url.endsWith('/modules/characters/v1/characters')) {
      return route.fulfill({ json: characters });
    }
    if (/\/modules\/characters\/v1\/characters\/[^/]+$/.test(url)) {
      const id = decodeURIComponent(url.split('/').pop() || '');
      if (req.method() === 'PUT') {
        const body = req.postDataJSON();
        return route.fulfill({ json: { ...characters[0], ...body, id } });
      }
      const found = characters.find(c => c.id === id);
      return found ? route.fulfill({ json: found }) : route.fulfill({ status: 404, json: { detail: 'Not found' } });
    }
    if (/\/references\/[^/]+$/.test(url)) {
      // 1x1 transparent PNG
      const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
      return route.fulfill({ status: 200, contentType: 'image/png', body: png });
    }
    if (url.endsWith('/settings/users')) {
      return route.fulfill({ json: { users } });
    }
    if (url.endsWith('/alerts') || url.endsWith('/logs')) {
      return route.fulfill({ json: [] });
    }
    if (url.endsWith('/health')) {
      return route.fulfill({ json: { status: 'ok', service: 'core', jobs: {}, checks: {} } });
    }
    if (url.endsWith('/health/history')) return route.fulfill({ json: { history: [] } });
    if (url.endsWith('/system/models')) return route.fulfill({ json: { models: [], active: null, nodes: [] } });
    if (url.endsWith('/system/models/catalog')) return route.fulfill({ json: { models: [] } });
    if (url.endsWith('/system/models/nodes')) return route.fulfill({ json: { nodes: [] } });
    if (url.endsWith('/system/backups')) return route.fulfill({ json: { snapshots: [] } });
    if (url.endsWith('/settings/integrations')) return route.fulfill({ json: { ollama: { status: 'ONLINE' }, comfyui: { status: 'OFFLINE' } } });
    if (url.endsWith('/nodes/module-catalog')) return route.fulfill({ json: { modules: [], nodes: [] } });
    if (url.endsWith('/modules/ui-extensions')) return route.fulfill({ json: { extensions: [] } });
    if (/\/jobs\/[^/]+$/.test(url)) {
      return route.fulfill({ json: { job_id: decodeURIComponent(url.split('/').pop() || ''), topic: 'Деталі завдання', status: 'FAILED', events: [], event_log: [], scenes: [], artifacts: [], published_to: [], publication_results: {}, stages: {} } });
    }
    return route.fulfill({ json: req.method() === 'GET' ? [] : {} });
  });

  await activeModules(page, opts.modules, opts.catalog);
}

test('#536/#673: V2 і V3 deep-links відкривають один MC layout із збереженням параметрів', async ({ page }) => {
  test.setTimeout(180_000);
  await setupApiMocks(page, { role: 'admin' });
  await page.addInitScript(() => localStorage.setItem('vertep_ui_version', 'v3'));
  const cases: ReadonlyArray<readonly [string, string, string, string]> = [
    ['/alerts?level=ERROR#historical', '/mc/logs', 'level=ERROR', 'historical'],
    ['/v3/monitor?tab=logs&level=WARNING&tag=a&tag=b#event', '/mc/logs', 'tab=logs&level=WARNING&tag=a&tag=b', 'event'],
    ['/v3/monitor?tab=alerts#firing', '/mc/alerts', 'tab=alerts', 'firing'],
    ['/v3/monitor?tab=integrations&source=legacy#status', '/mc/settings', 'tab=connection-status&source=legacy', 'status'],
    ['/v3/settings?tab=integrations&section=secrets#keys', '/mc/settings', 'tab=secrets&section=secrets', 'keys'],
    ['/v3/settings?tab=general#system', '/mc/settings', 'tab=overview', 'system'],
    ['/settings?tab=system#backends', '/mc/settings', 'tab=system-info', 'backends'],
    ['/settings?tab=integrations#status', '/mc/settings', 'tab=connection-status', 'status'],
    ['/v3/settings?tab=models', '/mc/settings', 'tab=models', ''],
    ['/v3/pipeline?tab=video-engine&source=old#config', '/mc/settings', 'tab=video-engine&source=old', 'config'],
    ['/v3/modules?tab=backup', '/mc/settings', 'tab=backup', ''],
    ['/v3/modules?tab=update', '/mc/settings', 'tab=update', ''],
    ['/v3/jobs?tab=queue&group=active#tasks', '/mc/queue', 'tab=queue&group=active', 'tasks'],
    ['/v3/queue', '/mc/queue', '', ''],
    ['/v3/jobs?tab=list', '/mc/jobs', 'tab=list', ''],
    ['/jobs/job%2F001?edit=1#script', '/mc/jobs/job%2F001', 'edit=1', 'script'],
    ['/v3/characters/narrator-1?tab=profile#visual', '/mc/characters/narrator-1', 'tab=profile', 'visual'],
    ['/v3/workers/gpu-1?tab=health#metrics', '/mc/workers/gpu-1', 'tab=health', 'metrics'],
    ['/v3/modules/storyboard?view=list#library', '/mc/modules/storyboard', 'view=list', 'library'],
    ['/mc/storyboard?view=list#library', '/mc/modules/storyboard', 'view=list', 'library'],
    ['/v3/pipeline?tab=workflows#templates', '/mc/workflows', 'tab=workflows', 'templates'],
  ];
  for (const [legacy, canonical, query, fragment] of cases) {
    await test.step(legacy, async () => {
      await page.goto(legacy);
      await expect(page.locator('.mc-shell'), legacy).toBeVisible({ timeout: 15_000 });
      await expect(page, legacy).toHaveURL(url => url.pathname === canonical && url.searchParams.toString() === query && url.hash.slice(1) === fragment);
      await expect(page.getByTestId('v3-layout')).toHaveCount(0);
    });
  }
  await expect(page.getByTestId('switch-to-v2')).toHaveCount(0);
  await expect(page.getByTestId('switch-to-v3')).toHaveCount(0);
});

test('#536: спільне меню враховує RBAC, динамічні модулі, LAB та офлайн-ресурси', async ({ page }) => {
  const externalUrls: string[] = [];
  page.on('request', req => {
    const url = new URL(req.url());
    if (!['localhost', '127.0.0.1'].includes(url.hostname) && url.protocol !== 'data:') externalUrls.push(req.url());
  });
  await setupApiMocks(page, { role: 'admin', labUrl: 'https://lab.local' });
  await page.goto('/v3/jobs');
  const nav = page.locator('#mc-navigation');
  await expect(nav.locator('a[href="/mc/brands"]')).toBeVisible({ timeout: 20000 });
  await expect(nav.locator('a[href="/mc/characters"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/published"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/lab"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/workers"]')).toBeVisible();
  await expect(page.locator('app-mc-nav-rail')).toContainText('Налаштування');
  expect(externalUrls).toEqual([]);

  await setupApiMocks(page, { role: 'moderator', labUrl: 'https://lab.local' });
  await page.goto('/v3/jobs');
  await expect(nav.locator('a[href="/mc/workers"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/lab"]')).toHaveCount(0);
  await expect(nav.locator('a[href^="/mc/settings"]')).toHaveCount(0);
  await expect(page.locator('app-mc-nav-rail')).not.toContainText('Налаштування');
});

test('#536: успадковані сторінки через MC aliases — Dashboard, Profile, Brands (Персонажі та Модератори бренду), Characters і Character Detail', async ({ page }) => {
  await setupApiMocks(page, { role: 'admin' });

  // 1. Dashboard: KPI cards + Workers MembersListCard + Jobs table
  await page.goto('/v3');
  await expect(page.getByTestId('dashboard')).toBeVisible({ timeout: 20000 });
  await expect(page.getByTestId('stat-workers')).toContainText('1');
  await expect(page.getByTestId('dashboard-production')).toContainText('Історія Карпат');
  await page.goto('/v3/workers');
  await expect(page.getByTestId('workers-page')).toContainText('gpu-node-01');
  await page.goto('/v3/jobs');
  await expect(page.getByTestId('jobs-page')).toContainText('Історія Карпат');

  // 2. Profile (EntityProfileLayout)
  await page.goto('/v3/profile');
  await expect(page.getByTestId('profile-page')).toBeVisible({ timeout: 20000 });
  await expect(page.getByTestId('v3-profile-title')).toHaveText('Головний Адмін');
  await expect(page.getByTestId('profile-permissions')).toBeVisible();
  await page.getByTestId('display-name-input').fill('Оновлений Адмін');
  await page.getByTestId('account-save').click();
  await expect(page.getByTestId('v3-profile-title')).toHaveText('Оновлений Адмін');

  // 3. Brands: Team Members blocks (Brand Characters + Brand Moderators)
  await page.goto('/v3/brands');
  await expect(page.getByTestId('brands-page')).toBeVisible({ timeout: 20000 });
  const brandChars = page.getByTestId('brand-characters-vertep');
  await expect(brandChars).toContainText('Дід Оповідач');
  await expect(brandChars).toContainText('Козак Мамай');
  const brandMods = page.getByTestId('brand-moderators-vertep');
  await expect(brandMods).toContainText('Олена Модератор');
  await expect(page.getByTestId('brand-channels-vertep')).toBeVisible();
  await expect(page.getByTestId('publishing-credentials')).toHaveCount(0);

  // Navigate directly from Brand -> Character Profile (EntityProfileLayout)
  await brandChars.getByText('Дід Оповідач').click();
  await expect(page).toHaveURL(/\/mc\/characters\/narrator-1$/);
  await expect(page.getByTestId('character-profile')).toBeVisible({ timeout: 20000 });
  await expect(page.getByTestId('v3-profile-title')).toHaveText('Дід Оповідач');
  await expect(page.getByTestId('v3-profile-avatar-img')).toBeVisible();
  await page.getByTestId('character-name').fill('Дід Оповідач Оновлений');
  await page.getByTestId('character-save-btn').click();
  await expect(page.getByTestId('v3-profile-title')).toHaveText('Дід Оповідач Оновлений');

  // 4. Characters catalog with brand filter
  await page.goto('/v3/characters');
  await expect(page.getByTestId('characters-page')).toBeVisible({ timeout: 20000 });
  await expect(page.getByTestId('character-card-narrator-1')).toBeVisible();
  await expect(page.getByTestId('character-card-hero-2')).toBeVisible();
});

test('#554: модератор бачить workflow і не отримує адмінські екрани через legacy-адреси', async ({ page }) => {
  await setupApiMocks(page, { role: 'moderator' });
  for (const path of ['/workflows', '/v3/pipeline?tab=workflows', '/v3/workflows']) {
    await page.goto(path);
    await expect(page.locator('app-mc-workflows')).toBeVisible();
    await expect(page.locator('.mc-shell nav').locator('a[href^="/mc/settings"]')).toHaveCount(0);
  }
  // V3's public workspaces fall back to their public tab when requested
  // admin-only content was never permitted.
  await page.goto('/v3/pipeline?tab=models&source=old#legacy');
  await expect(page).toHaveURL(/\/mc\/workflows\?tab=workflows&source=old#legacy$/);
  await expect(page.locator('app-mc-workflows')).toBeVisible();
  await page.goto('/v3/monitor?tab=integrations');
  await expect(page).toHaveURL(/\/mc\/health\?tab=health$/);
  await expect(page.locator('app-mc-health')).toBeVisible();
  // Direct admin settings and LAB stay guarded.
  for (const path of ['/v3/settings?tab=users', '/v3/lab']) {
    await page.goto(path);
    await expect(page.locator('app-mc-settings')).toHaveCount(0);
    await expect(page.locator('app-mc-lab')).toHaveCount(0);
  }
});

test('#554: deep-links publishing/integrations і неактивний модуль', async ({ page }) => {
  await setupApiMocks(page, { role: 'admin' });
  await page.goto('/settings?tab=publishing');
  await expect(page).toHaveURL(/\/mc\/settings\?tab=publishing$/);
  await expect(page.getByTestId('publishing-public-url')).toBeVisible();

  await page.goto('/v3/brands');
  await page.getByTestId('brand-moderators-vertep').getByText('Олена Модератор').click();
  await expect(page).toHaveURL(/\/mc\/settings\?tab=users$/);
  await expect(page.locator('app-mc-settings-users')).toBeVisible();

  await page.goto('/v3/settings?tab=integrations');
  await expect(page).toHaveURL(/\/mc\/settings\?tab=telegram$/);
  await expect(page.locator('app-mc-settings-telegram')).toBeVisible();
  await expect(page.getByTestId('publishing-public-url')).toHaveCount(0);

  await setupApiMocks(page, { role: 'admin', modules: [] });
  await page.goto('/v3/brands');
  await expect(page).toHaveURL(/\/mc$/);
  await expect(page.locator('app-mc-brands')).toHaveCount(0);
  await page.goto('/v3/settings?tab=publishing');
  await expect(page.getByTestId('publishing-public-url')).toBeVisible();
  await expect(page.getByTestId('publishing-credentials')).toHaveCount(0);
});

test('#554: миттєве оновлення меню при зміні модулів/LAB, без колізії monitoring, заголовки модулів і підсвічування вкладок/аліасів', async ({ page }) => {
  let navItems: any[] = [
    { module_id: 'brands', id: 'brands', label: 'Бренди', path: '/brands', group: 'content', admin_only: false },
  ];
  let backupOn = true;
  let labUrl: string | null = null;
  let labConnected = false;
  let catalogModules: any[] = [
    {
      module_id: 'brands', label: 'Бренди', version: '0.0.4.17', kind: 'application', bundled: true, state: 'ACTIVE',
      runtime_module: null, requires_gpu: false, target: 'any', scaling: 'single_owner', resources: {},
      dependencies: [], permissions: [], approved_permissions: [], placement: ['core'],
      nodes: [{ node_id: 'core', compatible_reasons: [], runtime_missing: false, instance: { state: 'READY', reasons: [], version: '0.0.4.17' } }],
    },
    {
      module_id: 'monitoring', label: 'Моніторинг', version: '0.0.4.17', kind: 'application', bundled: true, state: 'INACTIVE',
      runtime_module: null, requires_gpu: false, target: 'any', scaling: 'single_owner', resources: {},
      dependencies: [], permissions: [], approved_permissions: [], placement: ['core'],
      nodes: [{ node_id: 'core', compatible_reasons: [], runtime_missing: false, instance: { state: 'INSTALLED', reasons: [], version: '0.0.4.17' } }],
    },
    {
      module_id: 'storyboard', label: 'Сторіборд', version: '0.0.4.19', kind: 'application', bundled: true, state: 'INACTIVE',
      runtime_module: null, requires_gpu: false, target: 'any', scaling: 'single_owner', resources: {},
      dependencies: [], permissions: [], approved_permissions: [], placement: ['core'],
      nodes: [{ node_id: 'core', compatible_reasons: [], runtime_missing: false, instance: { state: 'INSTALLED', reasons: [], version: '0.0.4.19' } }],
    },
    {
      module_id: 'backup', label: 'Резервні копії', version: '0.0.3.91', kind: 'role', bundled: true, state: 'ACTIVE',
      runtime_module: 'backup', requires_gpu: false, target: 'any', scaling: 'single_owner', resources: {},
      dependencies: [], permissions: [], approved_permissions: [], placement: ['core'],
      nodes: [{ node_id: 'core', compatible_reasons: [], runtime_missing: false, instance: { state: 'READY', reasons: [], version: '0.0.3.91' } }],
    },
  ];

  await setupApiMocks(page, { role: 'admin' });
  await page.route('**/api/modules/navigation', (route: any) => route.fulfill({ json: { items: navItems } }));
  await page.route('**/api/system/backups/available', (route: any) => route.fulfill({ json: { available: backupOn } }));
  await page.route('**/api/lab/panel', (route: any) => route.fulfill({ json: { url: labUrl } }));
  await page.route('**/api/lab/connection', (route: any) => {
    if (route.request().method() === 'DELETE') {
      labConnected = false;
      labUrl = null;
      return route.fulfill({ json: { connected: false } });
    }
    return route.fulfill({ json: { connected: labConnected, connected_at: labConnected ? '2026-11-28T09:00:00Z' : null, panel_url: labUrl } });
  });
  await page.route('**/api/settings/lab-panel', (route: any) => {
    if (route.request().method() === 'PUT') {
      const body = route.request().postDataJSON();
      labUrl = body.url || null;
      labConnected = Boolean(labUrl);
      return route.fulfill({ json: { url: labUrl } });
    }
    return route.fulfill({ json: { url: labUrl } });
  });
  await page.route('**/api/modules/ui-extensions', (route: any) => route.fulfill({
    json: {
      extensions: [
        { module_id: 'storyboard', version: '0.0.4.19', url: '/api/modules/ui/storyboard/index.html', navigation: [{ id: 'storyboard', label: 'Сторіборд' }] },
      ],
    },
  }));
  await page.route('**/api/modules/ui/storyboard/index.html', (route: any) =>
    route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body>Storyboard UI</body></html>' }));
  await page.route('**/api/nodes/module-catalog', (route: any) => route.fulfill({
    json: { modules: catalogModules, nodes: [{ node_id: 'core', is_core_local: true, environment: 'docker', isolation: 'container' }] },
  }));
  await page.route('**/api/nodes/module-registry/lifecycle/**', (route: any) => {
    const action = route.request().url().split('/').pop();
    const { module_id } = route.request().postDataJSON();
    catalogModules = catalogModules.map(m => m.module_id === module_id ? { ...m, state: action === 'activate' ? 'ACTIVE' : 'INACTIVE' } : m);
    if (module_id === 'brands') {
      navItems = action === 'activate'
        ? [...navItems, { module_id: 'brands', id: 'brands', label: 'Бренди', path: '/brands', group: 'content', admin_only: false }]
        : navItems.filter(i => i.module_id !== 'brands');
    }
    if (module_id === 'monitoring') {
      navItems = action === 'activate'
        ? [...navItems, { module_id: 'monitoring', id: 'monitoring', label: 'Моніторинг', path: '/modules/monitoring', group: 'modules', admin_only: false }]
        : navItems.filter(i => i.module_id !== 'monitoring');
    }
    if (module_id === 'storyboard') {
      navItems = action === 'activate'
        ? [...navItems, { module_id: 'storyboard', id: 'storyboard', label: 'Сторіборд', path: '/modules/storyboard', group: 'modules', admin_only: false }]
        : navItems.filter(i => i.module_id !== 'storyboard');
    }
    if (module_id === 'backup') {
      backupOn = action === 'activate';
    }
    return route.fulfill({ json: { ok: true } });
  });

  await page.goto('/v3/modules');
  const nav = page.locator('#mc-navigation');
  await expect(nav.locator('a[href="/mc/brands"]')).toBeVisible({ timeout: 20000 });
  await expect(nav.locator('a[href="/mc/modules"]')).toHaveAttribute('aria-current', 'page');

  // Dynamic lifecycle controls are the real shared MC controls.
  await page.getByTestId('deactivate-brands').click();
  await expect(nav.locator('a[href="/mc/brands"]')).toHaveCount(0);
  await page.getByTestId('deactivate-backup').click();
  await expect(nav.locator('a[href="/mc/settings?tab=backup"]')).toHaveCount(0);
  await page.getByTestId('activate-monitoring').click();
  await page.getByTestId('activate-storyboard').click();
  await expect(nav.locator('a[href="/mc/modules/monitoring"]')).toBeVisible();
  await expect(nav.locator('a[href="/mc/modules/storyboard"]')).toBeVisible();

  const allLinks = await nav.locator('a').evaluateAll(anchors => anchors.map(a => a.getAttribute('href')));
  expect(new Set(allLinks).size).toBe(allLinks.length);

  // The actual module host uses the canonical route, not a catalog alias.
  await nav.locator('a[href="/mc/modules/storyboard"]').click();
  await expect(page).toHaveURL(/\/mc\/modules\/storyboard$/);
  await expect(page.getByTestId('module-extension')).toBeVisible();
  await expect(nav.locator('a[href="/mc/modules"]')).not.toHaveAttribute('aria-current', 'page');

  await page.goto('/v3/queue');
  await expect(page).toHaveURL(/\/mc\/queue$/);
  await expect(page.getByTestId('queue-page')).toBeVisible();
  await page.goto('/v3/alerts');
  await expect(page).toHaveURL(/\/mc\/alerts$/);
  await expect(page.getByTestId('alerts-page')).toBeVisible();
  await page.goto('/v3/workflows');
  await expect(nav.locator('a[href="/mc/workflows"]')).toHaveAttribute('aria-current', 'page');

  // LAB nav is updated immediately on saved/disconnected settings.
  await page.goto('/v3/settings?tab=lab');
  await expect(nav.locator('a[href="/mc/lab"]')).toHaveCount(0);
  await page.getByTestId('lab-panel-url').fill('https://lab.local');
  await page.getByTestId('lab-panel-save').click();
  await expect(nav.locator('a[href="/mc/lab"]')).toBeVisible();
  await expect(page.getByTestId('lab-disconnect')).toBeVisible();
  await page.getByTestId('lab-disconnect').click();
  await expect(nav.locator('a[href="/mc/lab"]')).toHaveCount(0);
});

test.describe('MC — єдиний маршрут за замовчуванням', () => {
  for (const value of ['', 'v2', 'v3', 'unknown']) {
    test(`legacy preference "${value}" never reopens a retired panel`, async ({ page }) => {
      await setupApiMocks(page, { role: 'admin' });
      await page.addInitScript(value => {
        if (value) localStorage.setItem('vertep_ui_version', value);
        else localStorage.removeItem('vertep_ui_version');
      }, value);
      await page.goto('/');
      await expect(page).toHaveURL(/\/mc$/);
      await expect(page.locator('.mc-shell')).toBeVisible();
      await page.goto('/logs');
      await expect(page).toHaveURL(/\/mc\/logs$/);
      await expect(page.locator('app-mc-logs')).toBeVisible();
    });
  }
});

test('головний референс зберігається для профілю і каталогу персонажів', async ({ page }) => {
  const character = {
    id: 'hero', name: 'Персонаж', owner_brand_id: 'vertep', enabled: true, is_owner: true,
    voice: { provider: 'none' },
    visual: { style: 'documentary', primary_reference: undefined as string | undefined },
    references: [{ filename: 'first.png' }, { filename: 'second.png' }],
  };
  await setupApiMocks(page, { characters: [character] });
  await page.route('**/api/modules/characters/v1/characters/hero?**', route => {
    if (route.request().method() === 'PUT') character.visual = route.request().postDataJSON().visual;
    return route.fulfill({ json: character });
  });
  await page.goto('/v3/characters/hero');
  const avatar = page.getByTestId('v3-profile-avatar-img');
  await expect(avatar).toHaveAttribute('src', /\/first\.png$/);
  await page.getByRole('tab', { name: 'Референси' }).click();
  await page.getByTestId('character-primary-second.png').click();
  await expect(avatar).toHaveAttribute('src', /\/second\.png$/);
  expect(character.visual.primary_reference).toBeUndefined();

  await page.getByTestId('character-save-btn').click();
  await expect.poll(() => character.visual.primary_reference).toBe('second.png');
  expect(character.visual.style).toBe('documentary');
  expect(character.references.map(ref => ref.filename)).toEqual(['first.png', 'second.png']);
  await page.reload();
  await expect(avatar).toHaveAttribute('src', /\/second\.png$/);
  await page.goto('/v3/characters');
  const cardAvatar = page.getByTestId('character-card-hero').getByRole('img');
  await expect(cardAvatar).toHaveAttribute('src', /\/second\.png$/);

  character.references.pop();
  await page.reload();
  await expect(cardAvatar).toHaveAttribute('src', /\/first\.png$/);
});

test('дашборд показує проблему ComfyUI навіть у штатному режимі системи', async ({ page }) => {
  await setupApiMocks(page);
  await page.route('**/api/health', route => route.fulfill({ json: {
    status: 'UNHEALTHY', service: 'core', jobs: 0,
    checks: { required: ['core_api', 'gpu_worker'], core_api: [true, 'local'],
      gpu_worker: [false, 'health_gpu_model_missing'] },
  } }));
  await page.goto('/v3');
  const system = page.getByTestId('stat-system-state');
  await expect(system).toContainText('Система має проблеми');
  await expect(system).toContainText('Потрібна модель зображень для ComfyUI');
  await page.goto('/v3/monitor?tab=health');
  await expect(page.getByTestId('health-page')).toContainText('Потрібна модель');
  await expect(page.getByTestId('health-comfyui-settings')).toHaveAttribute('href', '/mc/settings?tab=models#comfyui-checkpoint');
});

test('character card has no Character Engine mode: one module-wide mode lives on the module page', async ({ page }) => {
  const character = { id: 'hero', name: 'Hero', owner_brand_id: 'vertep', enabled: true, is_owner: true, references: [] };
  await setupApiMocks(page, { characters: [character] });
  await page.route('**/api/modules/characters/v1/characters/hero?**', route => route.fulfill({ json: character }));
  let queried = false;
  await page.route('**/api/modules/character_engine/v1/mode*', route => {
    queried = true;
    return route.fulfill({ json: { mode: 'simple', epoch: 1 } });
  });
  await page.goto('/v3/characters/hero');
  await expect(page.getByTestId('character-profile')).toBeVisible();
  await expect(page.getByTestId('character-engine-mode')).toHaveCount(0);
  expect(queried).toBe(false);
});
