import { test, expect } from '@playwright/test';
import { activeModules } from './module-menu';

test.use({ timezoneId: 'Europe/Warsaw' });

for (const emitsCommitted of [true, false]) {
  const contract = emitsCommitted ? 'чинний контракт' : 'попередній Publisher';
  test(`показує передперегляд, імпортує лише чернетки та планує їх (${contract})`, async ({ page }) => {
    const calls: string[] = [];
    let items: object[] = [];
    const rows = Array.from({ length: 100 }, (_, i) => ({
      key: String(i), filename: i + '.jpg', text: 'Текст ' + i,
      status: i < 98 ? 'ready' : i === 98 ? 'duplicate' : 'error',
      error: i === 99 ? 'Фото не знайдено' : undefined,
    }));
    const preview = { rows, ready_count: 98, duplicate_count: 1, error_count: 1, draft_ids: [], ...(emitsCommitted ? { committed: false } : {}) };
    await page.route('**/api/**', async route => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
      if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (path.endsWith('/brands')) return route.fulfill({ json: [{ id: 'b', name: 'Бренд', enabled: true }] });
      if (path.endsWith('/brands/b/channels')) return route.fulfill({ json: [
        { channel_id: 'fb', channel_type: 'facebook', target: 'B', enabled: true },
        { channel_id: 'ig', channel_type: 'instagram', target: 'B', enabled: true },
      ] });
      if (path.endsWith('/photo-posts')) return route.fulfill({ json: { items, scheduling_available: true } });
      if (path.endsWith('/preview') || path.endsWith('/commit')) {
        calls.push(path.split('/').pop()!);
        expect(req.headers()['content-type']).toMatch(/^multipart\/form-data; boundary=/);
        expect(req.postData()).toContain('name="document"');
        expect(req.postData()).toContain('name="images"');
        if (path.endsWith('/preview')) return route.fulfill({ json: preview });
        const draftIds = rows.slice(0, 98).map(row => row.key);
        items = rows.slice(0, 98).map(row => ({ ...row, id: row.key, state: 'draft', channels: [] }));
        return route.fulfill({ json: { ...preview, draft_ids: draftIds, ...(emitsCommitted ? { committed: true } : {}) } });
      }
      if (path.endsWith('/schedule')) {
        calls.push('schedule');
        expect(req.postDataJSON()).toEqual({
          brand_id: 'b', ids: rows.slice(0, 98).map(row => row.key), scheduled_at: '2031-02-01T10:00:00.000Z',
          channel_ids: ['fb', 'ig'],
        });
        return route.fulfill({ json: {} });
      }
      return route.fulfill({ json: [] });
    });
    await activeModules(page);
    await page.goto('/mc/published');
    await page.getByTestId('open-photo-posts').click();
    await page.getByTestId('photo-brand').selectOption('b');
    await page.getByTestId('photo-document').setInputFiles({ name: 'posts.docx', mimeType: 'application/octet-stream', buffer: Buffer.from('mock') });
    await page.getByTestId('photo-zip').setInputFiles({ name: 'photos.zip', mimeType: 'application/zip', buffer: Buffer.from('mock') });
    await page.getByTestId('photo-preview').click();
    await expect(page.getByTestId('photo-preview-result')).toContainText('98');
    await expect(page.getByTestId('photo-preview-row')).toHaveCount(100);
    await expect(page.getByText('Фото не знайдено')).toBeVisible();
    expect(calls).toEqual(['preview']);
    await page.getByTestId('photo-commit').click();
    await expect(page.getByTestId('photo-post')).toHaveCount(98);
    expect(calls).toEqual(['preview', 'commit']);
    await page.getByTestId('photo-time').fill('2031-02-01T11:00');
    await page.getByLabel('facebook · B').check();
    await page.getByLabel('instagram · B').check();
    await page.getByTestId('photo-schedule').click();
    await expect(page.getByText('План збережено')).toBeVisible();
    expect(calls).toEqual(['preview', 'commit', 'schedule']);
  });
}
