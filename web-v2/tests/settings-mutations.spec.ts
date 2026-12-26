import { test, expect } from '@playwright/test';

function mockApi(page: any, overrides: Record<string, any> = {}) {
  return page.route('**/api/**', async (route: any) => {
    const r = route.request();
    const p = new URL(r.url()).pathname;
    const m = r.method();
    if (p.endsWith('/session')) return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin' } });
    if (p.endsWith('/status')) return route.fulfill({ json: overrides['status'] || { system: { state: 'NORMAL' }, version: '0.0.1.30' } });
    if (p.endsWith('/settings/secrets') && m === 'GET') return route.fulfill({ json: { secrets: overrides['secrets'] || {} } });
    if (p.endsWith('/settings/secrets') && m === 'PUT') return route.fulfill({ json: { saved: true } });
    if (p.endsWith('/settings/secrets') && m === 'DELETE') return route.fulfill({ json: { deleted: true } });
    if (p.endsWith('/models') && m === 'GET') return route.fulfill({ json: { models: overrides['models'] || [] } });
    if (p.endsWith('/models') && m === 'POST') return route.fulfill({ json: { ok: true } });
    if (p.endsWith('/settings/logo') && m === 'GET') return route.fulfill({ status: 404 });
    if (p.endsWith('/backups') && m === 'GET') return route.fulfill({ json: { snapshots: overrides['backups'] || [] } });
    if (p.endsWith('/backups') && m === 'POST') return route.fulfill({ json: { snapshot_id: 'snap_1' } });
    return route.fulfill({ json: [] });
  });
}

test.describe('Settings — Secrets', () => {
  test('Вкладка Секрети відображається', async ({ page }) => {
    await mockApi(page, { secrets: { smtp_password: true, external_ai_api_key: false } });
    await page.goto('/mc/settings?tab=secrets');
    await expect(page.getByTestId('settings-secrets')).toBeVisible();
    await expect(page.getByText('smtp_password')).toBeVisible();
    await expect(page.getByText('Збережено', { exact: true }).first()).toBeVisible();
  });

  test('Редагування секрету', async ({ page }) => {
    await mockApi(page, { secrets: { smtp_password: true } });
    await page.goto('/mc/settings?tab=secrets');
    await page.getByText('smtp_password').locator('xpath=ancestor::div[contains(@class,"border-t")][1]').locator('button:has-text("Редагувати")').click();
    await expect(page.getByRole('button', { name: 'Зберегти' })).toBeVisible();
  });
});

test.describe('Settings — Models', () => {
  test('Вкладка Моделі відображається', async ({ page }) => {
    await mockApi(page, { models: [{ name: 'llama3', size: 4000000000 }] });
    await page.goto('/mc/settings?tab=models');
    await expect(page.getByTestId('settings-models')).toBeVisible();
    await expect(page.getByText('llama3')).toBeVisible();
  });
});

test.describe('Settings — LAB panel', () => {
  test('адреса панелі LAB зберігається й показується після перезавантаження', async ({ page }) => {
    let saved: string | null = null;
    await mockApi(page);
    await page.route('**/api/settings/lab-panel', async (route: any) => {
      if (route.request().method() === 'PUT') saved = route.request().postDataJSON().url || null;
      return route.fulfill({ json: { url: saved } });
    });
    await page.goto('/mc/settings?tab=lab');
    await page.getByTestId('lab-panel-url').fill('https://10.10.10.20:8444');
    await page.getByTestId('lab-panel-save').click();
    expect(saved).toBe('https://10.10.10.20:8444');
    await page.reload();
    await expect(page.getByTestId('lab-panel-url')).toHaveValue('https://10.10.10.20:8444');
  });

  test('«Підключити лабораторію» дає одноразову команду з адресою CORE, токеном і відбитком сертифіката', async ({ page }) => {
    let connected = false;
    await mockApi(page);
    await page.route('**/api/lab/connection', (route: any) => {
      if (route.request().method() === 'DELETE') connected = false;
      return route.fulfill({ json: { connected, connected_at: null, panel_url: connected ? 'https://10.10.10.50:8444' : null } });
    });
    await page.route('**/api/lab/connection-token', (route: any) =>
      route.fulfill({ json: { token: 'a'.repeat(64), expires_at: '2026-11-27T15:00:00+00:00', core_certificate_sha256: 'b'.repeat(64) } }));
    await page.goto('/mc/settings?tab=lab');
    await page.getByTestId('lab-connect').click();
    const command = page.getByTestId('lab-connect-command');
    await expect(command).toContainText('bootstrap-lab.sh');
    await expect(command).toContainText(`VERTEP_LAB_TOKEN=${'a'.repeat(64)}`);
    await expect(command).toContainText(`VERTEP_CORE_PIN=${'b'.repeat(64)}`);
    await expect(command).toContainText('VERTEP_CORE_URL=http');
    connected = true;
    await page.reload();
    await expect(page.getByTestId('lab-connected')).toBeVisible();
    await page.getByTestId('lab-disconnect').click();
    await expect(page.getByTestId('lab-connect')).toBeVisible();
  });
});

test.describe('Settings — side reads', () => {
  test('відмова в адресі LAB чи у фоновій перевірці бекапів не викидає з налаштувань на вхід', async ({ page }) => {
    await mockApi(page, { status: { system: { state: 'NORMAL' }, version: '0.0.1.19', core: 'OK' } });
    await page.route('**/api/settings/lab-panel', (route: any) => route.fulfill({ status: 401, json: { detail: 'Not authenticated' } }));
    await page.route('**/api/system/backups', (route: any) => route.fulfill({ status: 502, json: { detail: 'Сервіс BACKUP_URL недоступний' } }));
    await page.goto('/mc/settings?tab=system-info');
    await expect(page.getByTestId('system-info')).toContainText('0.0.1.19', { timeout: 20000 });
    await page.goto('/mc/settings?tab=lab');
    await expect(page.getByTestId('lab-panel')).toBeVisible({ timeout: 20000 });
    await expect(page).toHaveURL(/\/mc\/settings\?tab=lab/);
    await page.goto('/settings?tab=backup');
    await expect(page.getByTestId('backup-module-missing')).toBeVisible();
    await expect(page).toHaveURL(/\/settings\?tab=backup/);
  });
});

test('v3 дозволяє призначити бренди вже створеному модератору', async ({ page }) => {
  await mockApi(page);
  let user = { user: 'anna', role: 'moderator', brands: [] as string[], editable: true };
  const writes: unknown[] = [];
  let brandsAvailable = false;
  await page.route('**/api/settings/users', route => route.fulfill({ json: { users: [user] } }));
  await page.route('**/api/settings/users/anna', route => {
    const body = route.request().postDataJSON();
    writes.push(body);
    user = { ...user, ...body };
    return route.fulfill({ json: user });
  });
  await page.route('**/api/brands', route => brandsAvailable
    ? route.fulfill({ json: [{ id: 'brand-a', name: 'Перший бренд' }, { id: 'brand-b', name: 'Другий бренд' }] })
    : route.fulfill({ status: 503, json: { detail: 'Brands module unavailable' } }));
  await page.goto('/v3/settings?tab=users');
  const row = page.getByTestId('user-anna');
  await row.getByRole('button', { name: 'Редагувати', exact: true }).click();
  const editor = page.getByTestId('user-edit');
  await expect(editor.getByText('Не вдалося завантажити бренди', { exact: false })).toBeVisible();
  expect(writes).toEqual([]);

  brandsAvailable = true;
  await editor.getByRole('button', { name: 'Повторити' }).click();
  await editor.getByRole('checkbox', { name: 'Перший бренд' }).check();
  await editor.getByRole('checkbox', { name: 'Другий бренд' }).check();
  expect(writes).toEqual([]);
  await editor.getByTestId('user-edit-save').click();
  await expect(row).toContainText('Перший бренд, Другий бренд');
  expect(writes).toEqual([{ role: 'moderator', brands: ['brand-a', 'brand-b'] }]);

  await page.reload();
  await row.getByRole('button', { name: 'Редагувати', exact: true }).click();
  await expect(editor.getByRole('checkbox', { name: 'Перший бренд' })).toBeChecked();
  await expect(editor.getByRole('checkbox', { name: 'Другий бренд' })).toBeChecked();
});

test('у налаштуваннях v3 OK зелений, а помилки системних перевірок червоні', async ({ page }) => {
  await mockApi(page, { status: {
    system: { state: 'NORMAL' }, version: '0.0.4.95', core: 'OK', postgres: 'OFFLINE', redis: 'ERROR',
  } });
  await page.goto('/mc/settings?tab=system-info');
  const system = page.getByTestId('system-info');
  await expect(system.getByText('Нормальний', { exact: true })).toHaveClass(/text-success/);
  await expect(system.getByText('OK', { exact: true })).toHaveClass(/text-success/);
  await expect(system.locator('p').filter({ hasText: 'База даних:' }).locator('span')).toHaveClass(/text-destructive/);
  await expect(system.locator('p').filter({ hasText: 'Redis:' }).locator('span')).toHaveClass(/text-destructive/);
});

test('налаштування моделей є біля бекендів Ollama і ComfyUI', async ({ page }) => {
  await mockApi(page, { status: {
    system: { state: 'NORMAL' },
    providers: { llm: { backend: 'ollama', configured: true }, image: { backend: 'vertep-worker', configured: true } },
  } });
  let size = 0;
  let uploadedName = '';
  let selectedName = '';
  let state = { available: true, filename: 'model.safetensors', installed: false, models: ['old.safetensors'] };
  await page.route('**/api/system/models/comfyui-checkpoint/select', route => {
    selectedName = route.request().postDataJSON().name;
    state = { ...state, filename: selectedName, installed: true };
    return route.fulfill({ json: { filename: selectedName, installed: true } });
  });
  await page.route('**/api/system/models/comfyui-checkpoint?*', route => {
    const query = new URL(route.request().url()).searchParams;
    size = route.request().postDataBuffer()?.length || 0;
    uploadedName = query.get('name') || '';
    expect(query.get('offset')).toBe('0');
    expect(query.get('total')).toBe(String(size));
    state = { ...state, filename: uploadedName, installed: true, models: [...state.models, uploadedName].sort() };
    return route.fulfill({ json: { received: size, installed: true } });
  });
  await page.route('**/api/system/models/comfyui-checkpoint', route => route.fulfill({ json: state }));
  await page.goto('/mc/settings?tab=system-info');
  await expect(page.getByTestId('backend-row-llm').getByTestId('ollama-models-link'))
    .toHaveAttribute('href', '/mc/settings?tab=models');
  await page.getByTestId('backend-row-image').getByTestId('system-comfyui-link').click();
  const model = page.getByTestId('comfyui-checkpoint');
  // Installed models from /vertep_share/ai/models are offered in a list; the choice is saved.
  const select = model.getByTestId('comfyui-checkpoint-select');
  await expect(select.locator('option')).toHaveText(['Виберіть модель', 'old.safetensors']);
  await select.selectOption('old.safetensors');
  await expect(select).toHaveValue('old.safetensors');
  expect(selectedName).toBe('old.safetensors');
  // A file from the computer keeps its name and becomes the active model.
  await model.locator('input[type=file]').setInputFiles({
    name: 'checkpoint.safetensors', mimeType: 'application/octet-stream', buffer: Buffer.from([1, 2, 3]),
  });
  await model.getByRole('button', { name: 'Завантажити модель ComfyUI' }).click();
  await expect(select).toHaveValue('checkpoint.safetensors');
  expect(uploadedName).toBe('checkpoint.safetensors');
  expect(size).toBe(3);
});
