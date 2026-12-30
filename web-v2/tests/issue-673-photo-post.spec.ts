import { expect, test } from '@playwright/test';
import { activeModules } from './module-menu';

const JPEG = Buffer.from('/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q==', 'base64');

test('new post is approved and planned in one step, a draft photo can be replaced', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const calls: string[] = [];
  const items: { id: string; state: string; [key: string]: unknown }[] = [];
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path.endsWith('/brands')) return route.fulfill({ json: [{ id: 'b', name: 'Бренд', enabled: true, publication_policy: 'approval_required' }] });
    if (path.endsWith('/brands/b/channels')) return route.fulfill({ json: [{ channel_id: 'fb', channel_type: 'facebook', target: 'B', enabled: true }] });
    if (path.endsWith('/photo') && request.method() === 'GET') return route.fulfill({ contentType: 'image/jpeg', body: JPEG });
    if (path.includes('/photo-posts') && request.method() === 'POST') {
      calls.push(path.split('/photo-posts')[1]);
      if (path.endsWith('/photo-posts')) items.push({ id: 'new', text: 'Привіт', filename: 'a.jpg', state: 'draft', channels: [] });
      if (path.endsWith('/schedule')) expect(request.postDataJSON()).toEqual({
        brand_id: 'b', ids: ['new'], channel_ids: ['fb'], scheduled_at: new Date('2031-02-01T11:00').toISOString() });
      return route.fulfill({ json: { id: 'new' } });
    }
    if (path.endsWith('/photo-posts')) return route.fulfill({ json: { items, scheduling_available: true } });
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/published');
  await page.getByTestId('open-photo-posts').click();
  await page.getByTestId('photo-brand').selectOption('b');
  await page.getByTestId('new-photo-post').click();
  await expect(page.getByTestId('new-photo-plan')).toBeDisabled();
  await page.getByTestId('new-photo-text').fill('Привіт');
  await page.getByTestId('new-photo-file').setInputFiles({ name: 'a.jpg', mimeType: 'image/jpeg', buffer: JPEG });
  await page.getByTestId('photo-time').fill('2031-02-01T11:00');
  await page.getByLabel('facebook · B').check();
  await expect(page.getByTestId('new-photo-plan')).toHaveText('Погодити й запланувати');
  await page.getByTestId('new-photo-plan').click();
  await expect(page.getByText('План збережено')).toBeVisible();
  expect(calls).toEqual(['', '/approve', '/schedule']);
  await page.getByTestId('replace-photo').setInputFiles({ name: 'b.jpg', mimeType: 'image/jpeg', buffer: JPEG });
  await expect(page.getByText('Фото замінено')).toBeVisible();
  expect(calls.at(-1)).toBe('/new/photo');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
});

test('brand picture is uploaded from the editor and shown on the card', async ({ page }) => {
  let brand: Record<string, unknown> = { id: 'b', name: 'Бренд', enabled: true, publishing: {}, metadata: { watermark: '/w.png' } };
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path.endsWith('/brands')) return route.fulfill({ json: [brand] });
    if (path.endsWith('/brands/b/logo')) {
      if (request.method() === 'PUT') expect(request.headers()['content-type']).toBe('image/jpeg');
      brand = { ...brand, metadata: { watermark: '/w.png', ...(request.method() === 'PUT' ? { logo: 'data:image/png;base64,iVBORw0KGgo=' } : {}) } };
      return route.fulfill({ json: brand });
    }
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/brands');
  await page.getByRole('button', { name: 'Редагувати', exact: true }).click();
  await page.getByTestId('brand-logo-input').setInputFiles({ name: 'a.jpg', mimeType: 'image/jpeg', buffer: JPEG });
  await expect(page.getByTestId('brand-logo-b')).toHaveCount(1);
  await page.getByRole('button', { name: 'Прибрати зображення' }).click();
  await expect(page.getByTestId('brand-logo-b')).toHaveCount(0);
});
