import { expect, test, type Page } from '@playwright/test';

const node = { node_name: 'fixture-text', ready: true, model_count: 1, models: ['qwen2.5:7b'] };
const model = { name: 'qwen2.5:7b', family: 'Qwen', parameters: '7B', download_bytes: 4200000000 };
const wav = Buffer.from('UklGRiYAAABXQVZFZm10IBAAAAABAAEAIlYAAESsAAACABAAZGF0YQIAAAAAAA==', 'base64');

async function fakeSettings(page: Page, theme = 'void', language = 'uk') {
  await page.addInitScript(({ theme, language }) => {
    localStorage.setItem('vertep_ui_version', 'mc');
    localStorage.setItem('vertep_mc_theme', theme);
    localStorage.setItem('vertep_language', language);
  }, { theme, language });
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  const writes: [string, unknown][] = [];
  const reads: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const comfyui = { available: true, installed: true, filename: 'initial.safetensors', models: ['initial.safetensors', 'alternate.safetensors'] };
  const responses: Record<string, unknown> = {
    '/api/system/models/comfyui-checkpoint': comfyui,
    '/api/setup': { configured: true },
    '/api/session': { authenticated: true, user: 'fixture', role: 'admin', brands: [] },
    '/api/status': { system: { state: 'NORMAL' } },
    '/api/modules/navigation': { items: [] },
    '/api/system/models': { local_status: 'ok', models: [{ name: 'llama3.2:3b' }], nodes: [node], active: 'llama3.2:3b' },
    '/api/system/models/nodes': { nodes: [node] },
    '/api/system/models/catalog': { models: [model] },
    '/api/settings/providers': { matrix: { tts: { backend: 'piper', configured: true } } },
    '/api/models/voices': { voices: [{ id: 'uk', name: 'Ukrainian' }], speed_range: { min: 85, max: 300 } },
  };
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === 'GET') {
      reads.push(path);
      if (path.endsWith('/logo')) return route.fulfill({ status: 404 });
      return route.fulfill({ json: responses[path] ?? [] });
    }
    if (path === '/api/system/models/comfyui-checkpoint') {
      const query = new URL(route.request().url()).searchParams;
      const name = query.get('name') ?? '';
      const body = [...(route.request().postDataBuffer() ?? [])];
      writes.push([path, { contentType: route.request().headers()['content-type'], name, offset: query.get('offset'), total: query.get('total'), body }]);
      comfyui.models.push(name);
      comfyui.filename = name;
      return route.fulfill({ json: { received: body.length, installed: true } });
    }
    writes.push([path, route.request().postDataJSON()]);
    if (path === '/api/system/models/comfyui-checkpoint/select') {
      comfyui.filename = route.request().postDataJSON().name;
      return route.fulfill({ json: { installed: true, filename: comfyui.filename } });
    }
    if (path === '/api/models/voices/preview') {
      return route.fulfill({ contentType: 'audio/wav', body: wav });
    }
    if (path === '/api/system/models/pull') {
      return route.fulfill({ json: { operation_id: 'mock-model-pull', status: 'QUEUED', model: model.name, progress: 0 } });
    }
    if (path === '/api/system/models/pull/mock-model-pull/cancel') {
      return route.fulfill({ json: { operation_id: 'mock-model-pull', status: 'CANCELLED', model: model.name, progress: 0 } });
    }
    return route.fulfill({ status: 501, json: { detail: 'write not part of this fixture' } });
  });
  return { writes, reads, errors };
}

for (const width of [1280, 390]) for (const theme of ['void', 'light']) {
  test('native MC Models and Voice render independently · ' + theme + ' ' + width, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    const { reads, writes, errors } = await fakeSettings(page, theme, theme === 'light' ? 'en' : 'uk');
    const native = page.locator('app-mc-settings-models').getByTestId('settings-models');

    await page.goto('/mc/settings?tab=models');
    await expect(page.locator('html')).toHaveAttribute('data-vertep-mc-theme', theme);
    await expect(native.getByRole('heading', { name: theme === 'light' ? 'Models (Ollama)' : 'Моделі (Ollama)' })).toBeVisible();
    await expect(page.locator('app-settings-models')).toHaveCount(0);
    await expect(native.getByTestId('model-node-fixture-text')).toBeVisible();
    await expect(native.getByTestId('model-active-llama3.2:3b')).toBeVisible();
    await expect(native.getByTestId('voice-preview')).toHaveCount(0);
    expect(reads).not.toContain('/api/models/voices');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: testInfo.outputPath('models-' + theme + '-' + width + '.png'), animations: 'disabled' });

    reads.length = 0;
    await page.goto('/mc/settings?tab=voice');
    await expect(native.getByTestId('voice-preview')).toBeVisible();
    await expect(native.getByTestId('voice-preview-voice').locator('option[value="uk"]')).toHaveText('Ukrainian (uk)');
    await expect(native.getByTestId('model-pull')).toHaveCount(0);
    await expect(page.locator('app-settings-models')).toHaveCount(0);
    expect(reads).not.toContain('/api/system/models/catalog');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: testInfo.outputPath('voice-' + theme + '-' + width + '.png'), animations: 'disabled' });
    expect(writes).toEqual([]);
    expect(errors).toEqual([]);
  });
}

test('native MC settings submit the existing node pull, cancel and voice contracts', async ({ page }) => {
  const { writes } = await fakeSettings(page);
  await page.goto('/mc/settings?tab=models');
  const native = page.locator('app-mc-settings-models');
  await native.getByTestId('pull-node-select').selectOption('fixture-text');
  await native.getByTestId('pull-catalog-select').selectOption(model.name);
  await expect(native.getByTestId('pull-model-input')).toHaveValue(model.name);
  await native.getByTestId('pull-model-button').click();
  await expect(native.getByTestId('pull-progress')).toBeVisible();
  await native.getByTestId('pull-cancel-button').click();
  await expect(native.getByTestId('pull-status')).toContainText('скасовано');
  await page.goto('/mc/settings?tab=voice');
  await native.getByTestId('voice-preview-voice').selectOption('uk');
  await expect(native.getByTestId('voice-preview-speed')).toHaveAttribute('max', '300');
  await native.getByTestId('voice-preview-button').click();
  await expect(native.getByTestId('voice-preview-audio')).toBeVisible();
  expect(writes).toEqual([
    ['/api/system/models/pull', { name: model.name, node: 'fixture-text' }],
    ['/api/system/models/pull/mock-model-pull/cancel', {}],
    ['/api/models/voices/preview', { text: 'Перевірка голосу Vertep.', voice: 'uk', speed: 150 }],
  ]);
});


test('native ComfyUI preserves the legacy fragment, model selection and checkpoint upload wire format', async ({ page }) => {
  const { writes } = await fakeSettings(page);
  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto('/mc/settings?tab=models#comfyui-checkpoint');
  const native = page.locator('app-mc-comfyui-checkpoint').getByTestId('comfyui-checkpoint');
  const select = native.getByTestId('comfyui-checkpoint-select');
  await expect(select).toHaveValue('initial.safetensors');
  await expect(page.locator('app-comfyui-checkpoint')).toHaveCount(0);
  await expect(page.getByTestId('model-pull')).toHaveCount(0);
  await select.selectOption('alternate.safetensors');
  await expect(select).toHaveValue('alternate.safetensors');
  await native.locator('input[type="file"]').setInputFiles({
    name: 'test-upload.safetensors', mimeType: 'application/octet-stream', buffer: Buffer.from([1, 2, 3]),
  });
  await native.getByTestId('mc-comfyui-upload').click();
  await expect(select).toHaveValue('test-upload.safetensors');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(writes).toEqual([
    ['/api/system/models/comfyui-checkpoint/select', { name: 'alternate.safetensors' }],
    ['/api/system/models/comfyui-checkpoint', { contentType: 'application/octet-stream', name: 'test-upload.safetensors', offset: '0', total: '3', body: [1, 2, 3] }],
  ]);
});
