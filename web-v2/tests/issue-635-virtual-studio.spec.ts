import { expect, test } from '@playwright/test';
import { activeModules } from './module-menu';

const catalog = '/api/modules/characters/v1/characters';
const character = { id: 'one', name: 'Перший', enabled: true, language: 'uk', owner_brand_id: 'brand-a',
  visual: {}, references: [], sprites: {} as Record<string, string>, is_owner: true, collaborations: [] as string[] };
const task = (task_id: string, scene_id: number, attempt: number, version: number) => ({
  task_id, scene_id, attempt, version, stage: 'image', status: 'RUNNING', worker: 'Worker-A',
});
const job = (job_id: string, topic: string, status: string, lane: string) => ({
  job_id, topic, status, lane, character_ids: ['one'],
  progress: undefined as { ready_scenes: number; total_scenes: number } | undefined,
  tasks: [] as Record<string, unknown>[], channels: [] as { channel: string; status: string }[],
});

test('профіль зберігає спрайт; у Studio дві роботи зберігають стан під час зміни локації', async ({ page }) => {
  await page.route('**/*', route => {
    const host = new URL(route.request().url()).hostname;
    return ['localhost', '127.0.0.1'].includes(host) ? route.continue() : route.abort();
  });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.clock.install();
  let stored = structuredClone(character);
  const a = job('approval', 'Перша робота', 'STORYBOARD_PENDING_APPROVAL', 'decision');
  const b = job('scenes', 'Друга робота', 'STORYBOARD_GENERATING', 'active');
  b.tasks = [{ task_id: 'saved-script', stage: 'storyboard', status: 'RUNNING', worker: 'Worker-A' }];
  let jobs: Array<typeof a> = [];
  let outdated = false;
  await page.route('**/api/**', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin', brands: null } });
    }
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === catalog) return route.fulfill({ json: [stored] });
    if (path === catalog + '/one') {
      if (req.method() === 'PUT') stored = { ...stored, ...req.postDataJSON() };
      return route.fulfill({ json: stored });
    }
    if (path === catalog + '/one/references' && req.method() === 'POST') {
      const purpose = new URL(req.url()).searchParams.get('purpose')!;
      if (req.headers()['content-type'] === 'image/webp') return route.fulfill({ status: 422,
        json: { detail: req.postDataBuffer()?.length === 4 ? 'x' : 'Dynamic sprite must be an animated GIF, WebP or PNG' } });
      const filename = purpose + '.gif';
      stored = { ...stored, sprites: { ...stored.sprites, [purpose.replace('sprite_', '')]: filename } };
      return route.fulfill({ status: 201, json: { filename } });
    }
    if (path.startsWith(catalog + '/one/references/')) {
      if (req.method() === 'DELETE') { stored = { ...stored, sprites: { dynamic: stored.sprites['dynamic'] } }; return route.fulfill({ json: {} }); }
      return route.fulfill({ contentType: 'image/gif', body: Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64') });
    }
    if (path === '/api/production/virtual-studio') {
      const now = await page.evaluate(() => Date.now());
      return route.fulfill({ json: { observed_at: new Date(outdated ? now - 60_000 : now).toISOString(), jobs } });
    }
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/characters/one');
  // Two own images from the computer; reference photos are not offered as sprites.
  const slot = (kind: string) => page.getByTestId('mc-character-sprite-' + kind);
  await expect(slot('static')).toBeHidden(); // the profile does not repeat the References tab
  await page.getByRole('tab', { name: 'Референси', exact: true }).click();
  for (const kind of ['static', 'dynamic']) {
    await expect(slot(kind)).toContainText('Не завантажено');
    await expect(slot(kind).locator('label')).toHaveText('Вибрати файл');
    await slot(kind).locator('input').setInputFiles({ name: 'a.gif', mimeType: 'image/gif', buffer: Buffer.from('GIF89a') });
    await expect(slot(kind).locator('img')).toHaveAttribute('src', new RegExp(`/one/references/sprite_${kind}\\.gif$`));
  }
  await slot('dynamic').locator('input').setInputFiles({ name: 'b.webp', mimeType: 'image/webp', buffer: Buffer.from('RIFF') });
  const rejected = page.getByText('Файл не підійшов');
  await expect(rejected).toBeVisible();
  const header = (await page.locator('.mc-topbar').boundingBox())!;
  expect((await rejected.boundingBox())!.y).toBeGreaterThanOrEqual(header.y + header.height);
  await slot('dynamic').locator('input').setInputFiles({ name: 'c.webp', mimeType: 'image/webp', buffer: Buffer.from('RIFF-still') });
  await expect(page.getByText('У цьому файлі немає анімації')).toBeVisible();
  await expect(page.getByTestId('mc-character-ref-thumb')).toHaveCount(0);
  await page.goto('/mc/characters');
  await page.goto('/mc/characters/one');
  await page.getByRole('tab', { name: 'Референси', exact: true }).click();
  await expect(slot('dynamic').locator('img')).toBeVisible();

  await page.goto('/mc/virtual-studio');
  const actor = page.getByTestId('studio-actor-one');
  const inspector = page.getByTestId('studio-inspector');
  const stage = page.getByTestId('studio-stage');
  const refresh = async () => {
    const response = page.waitForResponse(resp => new URL(resp.url()).pathname === '/api/production/virtual-studio');
    await page.clock.runFor(8_100);
    await response;
  };
  await expect(actor.locator('img')).toHaveAttribute('src', /sprite_static\.gif$/);
  for (const size of [{ width: 1920, height: 1080 }, { width: 1533, height: 698 }, { width: 1280, height: 720 }]) {
    await page.setViewportSize(size);
    const box = (await stage.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
    expect(box.width / box.height).toBeCloseTo(1.5, 1);
  }
  await expect(inspector).toHaveCount(0);
  await actor.focus();
  await actor.press('Enter');
  await expect(inspector).toContainText('Відпочинок');

  jobs = [a, b];
  await refresh();
  await expect(inspector.locator('[data-job-id]')).toHaveCount(2);
  await expect(inspector.locator('[data-job-id="scenes"]')).toContainText('storyboard');
  await expect(page.getByTestId('studio-role-artist')).toBeVisible();
  // Reduced motion keeps the still image; otherwise a working character is animated.
  await expect(actor.locator('img')).toHaveAttribute('src', /sprite_static\.gif$/);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await refresh();
  await expect(actor.locator('img')).toHaveAttribute('src', /sprite_dynamic\.gif$/);
  await page.emulateMedia({ reducedMotion: 'reduce' });

  b.status = 'ASSET_GENERATION';
  b.progress = { ready_scenes: 1, total_scenes: 3 };
  b.tasks = [task('scene-1-retry', 1, 2, 3), task('scene-2', 2, 1, 1)];
  await refresh();
  const scenes = inspector.locator('[data-job-id="scenes"]');
  await expect(scenes.getByRole('listitem').nth(0)).toContainText('Сцена 1 · Спроба 2 · Версія 3');
  await expect(scenes.getByTestId('studio-scene-progress')).toContainText('1 / 3');
  await expect(scenes.getByRole('listitem').nth(1)).toContainText('Сцена 2 · Спроба 1 · Версія 1');
  const photographer = page.getByTestId('studio-role-photo');
  const firstWorkplace = await photographer.evaluate(el => [(el as HTMLElement).style.left, (el as HTMLElement).style.getPropertyValue('--entry-x')]);
  await page.getByLabel('Локація студії').selectOption('workshop');
  await expect(stage).toHaveAttribute('data-theme', 'workshop');
  await expect(stage.locator('img.studio-background')).toHaveAttribute('src', /workshop\.svg$/);
  const secondWorkplace = await photographer.evaluate(el => [(el as HTMLElement).style.left, (el as HTMLElement).style.getPropertyValue('--entry-x')]);
  expect(secondWorkplace[0]).not.toBe(firstWorkplace[0]);
  expect(secondWorkplace[1]).not.toBe(firstWorkplace[1]);
  await expect(photographer).toHaveCSS('animation-name', 'none');
  await expect(scenes.getByTestId('studio-scene-progress')).toContainText('1 / 3');
  await expect(scenes.getByRole('listitem').nth(0)).toContainText('Сцена 1 · Спроба 2 · Версія 3');
  await photographer.focus();
  await photographer.press('Enter');
  await expect(page.getByTestId('studio-role-inspector')).toContainText('Worker-A');
  await actor.click();

  b.status = 'ASSEMBLY';
  b.progress = { ready_scenes: 3, total_scenes: 3 };
  b.tasks = [{ task_id: 'assembly', stage: 'assembly', status: 'RUNNING', worker: 'Worker-A' }];
  await refresh();
  await expect(page.getByTestId('studio-role-assembly')).toBeVisible();
  expect(await page.getByTestId('studio-role-assembly').evaluate(el => getComputedStyle(el).animationName)).toBe('none');

  b.status = 'PUBLISHED';
  b.lane = 'terminal';
  b.tasks = [];
  b.channels = [{ channel: 'facebook', status: 'PUBLISHED' }, { channel: 'instagram', status: 'FAILED' }];
  await refresh();
  await expect(scenes).toContainText('facebook');
  await expect(scenes).toContainText('instagram');
  await expect(inspector).not.toContainText('Відпочинок');
  a.lane = 'terminal';
  await refresh();
  await expect(inspector).toContainText('Відпочинок');

  b.lane = 'unknown';
  await refresh();
  await expect(inspector).toContainText('Стан невідомий');
  outdated = true;
  await refresh();
  await expect(inspector.locator('[data-job-id]')).toHaveCount(0);
  await expect(inspector).not.toContainText('Відпочинок');
});
