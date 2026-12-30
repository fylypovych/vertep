import { expect, test } from '@playwright/test';

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j3H8AAAAASUVORK5CYII=', 'base64');
const entry = (name: string, directory = false, writable = false) => ({ name, directory, writable, size: directory ? 0 : png.length, modified: 1766480000 });

test('unified media views use only authorized storage paths and preserve file-manager operations', async ({ page }) => {
  const reads: string[] = [];
  const writes: string[] = [];
  await page.route('**/api/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.searchParams.get('path') ?? '';
    if (req.method() !== 'GET') writes.push(url.pathname);
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'moderator', role: 'moderator', brands: ['own'] } });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/status') return route.fulfill({ json: { version: '0.0.6.48', api_major: 1, system: { state: 'NORMAL' } } });
    if (url.pathname === '/api/files') {
      reads.push(path);
      expect(url.searchParams.get('scope')).toBe('share');
      const entries = path === '' ? [entry('library', true), entry('knowledge', true)]
        : path === 'library' ? [entry('own', true)]
        : path === 'library/own' ? [entry('portrait.png'), entry('book.pdf'), entry('private.json')]
        : path === 'knowledge' ? [entry('hero', true)]
        : path === 'knowledge/hero' ? [entry('reference.docx', false, true), entry('script.html', false, true)]
        : [];
      return route.fulfill({ json: { scopes: ['share'], writable: path === 'knowledge/hero', mkdir_allowed: false, entries } });
    }
    if (url.pathname === '/api/files/download') {
      expect(url.searchParams.get('scope')).toBe('share');
      return route.fulfill({ body: png, contentType: 'application/octet-stream' });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files');
  const panel = page.getByTestId('file-manager');
  await expect(panel).toBeVisible();
  await panel.getByTestId('media-view-gallery').click();
  await expect(page).toHaveURL(/view=gallery/);
  await panel.getByTestId('media-entry-own').click();
  await expect(panel.getByTestId('media-entry-portrait.png')).toBeVisible();
  await expect(panel.getByTestId('media-entry-book.pdf')).toHaveCount(0);
  await expect(panel.getByTestId('media-entry-private.json')).toHaveCount(0);
  await panel.getByTestId('media-entry-portrait.png').click();
  await expect(panel.getByRole('heading', { name: 'portrait.png' })).toBeVisible();
  // One picture only: the tile already shows it, the list does not.
  await expect(panel.getByRole('img', { name: 'portrait.png' })).toHaveCount(1);
  await expect(panel.getByTestId('media-image-preview')).toHaveCount(0);
  await panel.getByTestId('media-layout-list').click();
  await expect(panel.getByTestId('media-image-preview')).toBeVisible();
  await expect(panel.locator('input[type=file]')).toHaveCount(0);

  await panel.getByTestId('media-view-library').click();
  await expect(page).toHaveURL(/view=library/);
  await panel.getByTestId('media-entry-own').click();
  await expect(panel.getByTestId('media-entry-book.pdf')).toBeVisible();
  await expect(panel.getByTestId('media-entry-portrait.png')).toHaveCount(0);
  await panel.getByTestId('media-search').fill('other');
  await expect(panel.getByTestId('media-empty')).toBeVisible();
  await panel.getByTestId('media-knowledge').click();
  await expect(page).toHaveURL(/view=knowledge/);
  await panel.getByTestId('media-entry-hero').click();
  await panel.getByTestId('media-entry-script.html').click();
  await expect(panel.getByTestId('media-image-preview')).toHaveCount(0);
  await expect(panel.locator('iframe')).toHaveCount(0);
  await expect(panel.locator('input[type=file]')).toHaveCount(0);
  // Document content cannot be executed or mutate the managed Knowledge store in Media preview.
  await panel.getByTestId('media-open-files').click();
  await expect(panel.getByTestId('media-browser')).toHaveCount(0);
  await expect(panel.getByRole('row').filter({ hasText: 'reference.docx' })).toBeVisible();
  await expect(panel.locator('input[type=file]')).toBeEnabled();
  expect(reads).toEqual(expect.arrayContaining(['', 'library', 'library/own', 'knowledge', 'knowledge/hero']));
  expect(writes).toEqual([]);
});

test('direct unauthorized knowledge view fails closed rather than displaying previous storage', async ({ page }) => {
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'moderator', role: 'moderator', brands: ['own'] } });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/files') return route.fulfill({ status: 403, json: { detail: 'Доступ заборонено' } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files?view=knowledge');
  const panel = page.getByTestId('file-manager');
  await expect(panel.getByRole('alert')).toBeVisible();
  await expect(panel.getByTestId('media-browser').getByRole('button')).toHaveCount(0);
  await expect(panel.locator('input[type=file]')).toHaveCount(0);
});

test('registered Knowledge lists only selected character sources and does not infer registration from physical files', async ({ page }) => {
  const reads: string[] = [];
  const writes: string[] = [];
  await page.route('**/api/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (req.method() !== 'GET') writes.push(url.pathname);
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'moderator', role: 'moderator', brands: ['own'] } });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/files') return route.fulfill({ json: { scopes: ['share'], writable: false, entries: [entry('hero', true)] } });
    if (url.pathname === '/api/modules/characters/v1/characters') return route.fulfill({ json: [
      { id: 'hero', name: 'Герой', owner_brand_id: 'own' },
      { id: 'other', name: 'Інший', owner_brand_id: 'own' },
    ] });
    if (url.pathname.endsWith('/knowledge/sources')) {
      reads.push(url.pathname);
      expect(url.searchParams.get('brand_id')).toBe('own');
      if (url.pathname.endsWith('/hero/knowledge/sources')) return route.fulfill({ json: [
        { title: 'Підтверджена книга', rights_status: 'owned', source_type: 'pdf', source_id: 's1' },
        { title: 'Невідомий документ', rights_status: 'unverified', source_type: 'docx', source_id: 's2', quarantine_reason: 'перевірка' },
      ] });
      return route.fulfill({ status: 403, json: { detail: 'Доступ заборонено' } });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files?view=knowledge');
  const catalog = page.getByTestId('registered-knowledge');
  await catalog.getByTestId('knowledge-character-hero').click();
  const sources = catalog.getByTestId('knowledge-registered-source');
  await expect(sources).toHaveCount(2);
  await expect(sources.first()).toContainText('Права підтверджено');
  await expect(sources.last()).toContainText('У карантині');
  await catalog.getByTestId('knowledge-search').fill('КНИГА');
  await expect(sources).toHaveText([/Підтверджена книга/]);
  await catalog.getByTestId('knowledge-search').fill('');
  await catalog.getByTestId('knowledge-category-unverified').click();
  await expect(sources).toHaveText([/Невідомий документ/]);
  await catalog.getByTestId('knowledge-category-unverified').click();
  await expect(sources).toHaveCount(2);
  await expect(catalog.getByTestId('knowledge-open-memory')).toHaveAttribute('href', '/mc/characters/hero?tab=memory');
  await catalog.getByTestId('knowledge-character-other').click();
  await expect(catalog.getByRole('status')).toContainText('Джерела знань цього персонажа недоступні');
  await expect(sources).toHaveCount(0);
  expect(reads).toEqual([
    '/api/modules/characters/v1/characters/hero/knowledge/sources',
    '/api/modules/characters/v1/characters/other/knowledge/sources',
  ]);
  expect(writes).toEqual([]);
});

test('text documents open for reading in every media view and are never rendered as markup', async ({ page }) => {
  const long = 'рядок книги\n'.repeat(200_000); // 4.4 MB: over the shown part
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    const path = url.searchParams.get('path') ?? '';
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/files') return route.fulfill({ json: { scopes: ['share'], writable: false, entries: [entry('book.md'), entry('long.txt'), entry('scan.pdf')] } });
    if (url.pathname === '/api/files/download') {
      return route.fulfill({ body: path.endsWith('long.txt') ? long : '# Книга\n\n<img src=x onerror=alert(1)>', contentType: 'application/octet-stream' });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files');
  const panel = page.getByTestId('file-manager');
  const reader = page.getByTestId('media-text');
  await panel.getByTestId('media-entry-book.md').dblclick();
  await expect(reader).toContainText('# Книга');
  await expect(reader).toContainText('<img src=x');
  await expect(reader.locator('img')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(reader).toBeHidden();

  await panel.getByTestId('media-entry-long.txt').click({ button: 'right' });
  await page.getByRole('menuitem', { name: 'Переглянути' }).click();
  await expect(reader.getByRole('status')).toContainText('лише початок');
  await reader.getByRole('button', { name: 'Закрити' }).click();
  await panel.getByTestId('media-entry-scan.pdf').click({ button: 'right' });
  await expect(page.getByRole('menuitem', { name: 'Скачати' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Переглянути' })).toHaveCount(0);
  await page.keyboard.press('Escape');

  await panel.getByTestId('media-view-library').click();
  await panel.getByTestId('media-entry-book.md').click();
  await panel.getByTestId('media-open-text').click();
  await expect(reader).toContainText('# Книга');
});

test('gallery filters by type and groups; the library shows book data and cover', async ({ page }) => {
  const file = (name: string, modified: number) => ({ name, directory: false, writable: false, size: 10, modified });
  const cover = 'data:image/png;base64,' + png.toString('base64');
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/files') return route.fulfill({ json: { scopes: ['share'], writable: false, entries: [
      file('a.mp4', 1766480000), file('b.png', 1766480000), file('c.png', 1700000000), file('book.epub', 1766480000), file('empty.pdf', 1766480000)] } });
    if (url.pathname === '/api/files/book') return route.fulfill({ json: url.searchParams.get('path')!.endsWith('.epub') ? { title: 'Кобзар', author: 'Шевченко', year: '1840', cover } : {} });
    if (url.pathname === '/api/files/download') return route.fulfill({ body: png, contentType: 'application/octet-stream' });
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/files?view=gallery');
  const panel = page.getByTestId('file-manager');
  const groups = panel.getByTestId('media-group');
  const names = panel.locator('[data-testid^="media-entry-"]');
  await expect(names).toHaveCount(3);
  await expect(groups).toHaveCount(0);
  await panel.getByTestId('media-grouping').selectOption('type');
  await expect(groups).toHaveText(['Зображення · 2', 'Відео · 1']);
  await panel.getByTestId('media-grouping').selectOption('month');
  await expect(groups).toHaveText(['12.2025 · 2', '11.2023 · 1']);
  await panel.getByTestId('media-type').selectOption('video');
  await expect(names).toHaveCount(1);

  await panel.getByTestId('media-view-library').click();
  await expect(panel.getByTestId('media-entry-book.epub').getByRole('img')).toHaveAttribute('src', cover);
  await panel.getByTestId('media-entry-book.epub').click();
  await expect(panel.getByTestId('media-details')).toContainText('Шевченко');
  await expect(panel.getByTestId('media-book-cover')).toHaveCount(0);
  await panel.getByTestId('media-layout-table').click();
  await expect(panel.getByTestId('media-book-cover')).toBeVisible();
  await panel.getByTestId('media-entry-empty.pdf').click();
  await expect(panel.getByTestId('media-details')).toContainText('У файлі немає даних про книгу');
});
