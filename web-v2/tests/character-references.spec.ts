import { activeModules } from './module-menu';
import { test, expect } from '@playwright/test';

const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==',
  'base64',
);
const file = { name: 'ref.png', mimeType: 'image/png', buffer: PNG };

const charactersApi = '/api/modules/characters/v1/characters';

function mockApi(page: any, uploads: string[]) {
  const stored: Array<Record<string, unknown>> = [];
  return page.route('**/api/**', async (route: any) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    if (path.endsWith('/session')) return route.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
    if (path.endsWith('/status')) return route.fulfill({ json: { system: { state: 'NORMAL', reason: null }, version: '0' } });
    if (/\/brands$/.test(path) && method === 'GET') return route.fulfill({ json: [{ id: 'vertep_brand', name: 'Vertep', enabled: true }] });
    if (path === charactersApi && method === 'GET') return route.fulfill({ json: [{ id: 'old_one', name: 'Старий', language: 'uk' }] });
    if (path === `${charactersApi}/old_one` && method === 'GET') return route.fulfill({ json: { id: 'old_one', name: 'Старий', language: 'uk', enabled: true } });
    if (path === charactersApi && method === 'POST') return route.fulfill({ json: JSON.parse(request.postData() || '{}') });
    if (path.endsWith('/references') && method === 'POST') {
      uploads.push(path);
      stored.push({ filename: `${stored.length}.png`, sha256: 'x', size: PNG.length });
      return route.fulfill({ json: stored[stored.length - 1] });
    }
    if (path.endsWith('/references')) return route.fulfill({ json: stored });
    if (path.includes('/references/')) return route.fulfill({ body: PNG, contentType: 'image/png' });
    return route.fulfill({ json: method === 'GET' ? [] : {} });
  });
}

test('«Редагувати» відкриває профіль персонажа, де референс завантажується одразу', async ({ page }) => {
  const uploads: string[] = [];
  await mockApi(page, uploads);
  await activeModules(page);
  await page.goto('/characters');
  await page.getByTestId('edit-character-button').click();
  await expect(page).toHaveURL(/\/characters\/old_one$/);
  await page.getByTestId('character-reference-input').setInputFiles(file);
  await expect(page.getByTestId('character-ref-thumb')).toHaveCount(1);
  expect(uploads).toEqual(['/api/characters/old_one/references']);
});

test('референс нового персонажа завантажується лише після збереження', async ({ page }) => {
  const uploads: string[] = [];
  await mockApi(page, uploads);
  await activeModules(page);
  await page.goto('/characters');
  await page.getByTestId('create-character-button').click();
  await page.getByTestId('character-reference-input').setInputFiles(file);
  await expect(page.getByTestId('character-reference-pending')).toHaveCount(1);
  expect(uploads).toEqual([]);
  await page.getByRole('button', { name: 'Зберегти' }).click();
  await expect(page.getByTestId('character-modal')).toHaveCount(0);
  expect(uploads).toHaveLength(1);
  expect(uploads[0]).toMatch(/^\/api\/modules\/characters\/v1\/characters\/character_[0-9a-f]+\/references$/);
});

for (const root of ['', '/mc']) {
  test(`форма персонажа має окремі шаблони кадрів і відео та поля на всю ширину (${root || '/v3'})`, async ({ page }) => {
    await mockApi(page, []);
    await page.route('**/api/workflows', route => route.fulfill({ json: [
      { type: 'image', name: 'demo.json', path: 'workflows/image/demo.json' },
      { type: 'image', name: 'sdxl-9x16.json', path: 'workflows/image/sdxl-9x16.json' },
      { type: 'video', name: 'clip.json', path: 'workflows/video/clip.json' },
    ] }));
    await activeModules(page);
    await page.goto(`${root}/characters`);
    await page.getByTestId('create-character-button').click();
    const modal = page.getByTestId('character-modal');
    const template = modal.getByTestId('character-workflow');
    await expect(template.locator('option')).toHaveText(['Стандартний', 'Вертикальний 9:16']);
    // The owner is a real brand, never a built-in ID that exists nowhere.
    await expect(modal.getByTestId('character-owner-brand').locator('option')).toHaveText(['Vertep (vertep_brand)']);
    await expect(modal.getByPlaceholder('workflows/image/demo.json')).toHaveCount(0);
    const prompt = modal.locator('textarea').first();
    const [inner, outer] = await prompt.evaluate(el => [el.clientWidth, el.parentElement!.clientWidth]);
    expect(inner).toBeGreaterThan(outer * 0.9);
    await template.selectOption({ label: 'Вертикальний 9:16' });
    const saved = page.waitForRequest(req => new URL(req.url()).pathname === charactersApi && req.method() === 'POST');
    await modal.getByRole('button', { name: 'Зберегти' }).click();
    const body = (await saved).postDataJSON();
    expect(body.generation.image_workflow || body.generation.workflow).toBe('workflows/image/sdxl-9x16.json');
    expect(body.owner_brand_id).toBe('vertep_brand');
  });
}

test('dedicated References tab shares profile state and does not save edits on tab switch', async ({ page }) => {
  const uploads: string[] = [];
  await mockApi(page, uploads);
  await activeModules(page);
  await page.goto('/mc/characters/old_one');
  const name = page.getByTestId('character-name');
  await name.fill('Незбережене ім’я');
  await page.getByRole('tab', { name: 'Референси', exact: true }).click();
  await expect(name).toBeHidden();
  await page.getByTestId('character-reference-input').setInputFiles(file);
  await expect(page.getByTestId('character-ref-thumb')).toHaveCount(1);
  expect(uploads).toEqual(['/api/characters/old_one/references']);
  await page.getByRole('tab', { name: 'Профіль', exact: true }).click();
  await expect(name).toHaveValue('Незбережене ім’я');
  await expect(page.getByTestId('character-ref-thumb')).toHaveCount(1);
});

test('character Memory deep link opens the existing memory panel', async ({ page }) => {
  await mockApi(page, []);
  await activeModules(page);
  await page.goto('/mc/characters/old_one?tab=memory');
  await expect(page.getByTestId('character-memory')).toBeVisible();
  await expect(page.getByRole('tab', { name: "Пам'ять", exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('character-profile')).toBeHidden();
});
