import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
});

test('MC providers distinguishes optional runtime setup, brand publishing and persisted provider switching', async ({ page }) => {
  const writes: unknown[] = [];
  const matrix = {
    llm: { backend: 'ollama', options: ['ollama', 'openai'], configured: true },
    stt: { backend: 'faster-whisper', options: ['faster-whisper'], configured: false },
    lipsync: { backend: 'musetalk', options: ['musetalk'], configured: false },
    publisher: { backend: 'vertep-official', options: ['youtube', 'tiktok', 'telegram'], configured: false,
      platforms: { youtube: { configured: false, ready: false }, telegram: { configured: false, ready: false } } },
  };
  await page.route('**/api/**', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/settings/providers') return route.fulfill({ json: { matrix } });
    if (path === '/api/settings/providers/llm' && request.method() === 'POST') {
      writes.push(request.postDataJSON());
      return route.fulfill({ json: { backend: 'openai', matrix: { ...matrix, llm: {
        ...matrix.llm, backend: 'ollama', selected_backend: 'openai', activation_status: 'AWAITING_WORKER',
      } }, worker_activation: { status: 'AWAITING_WORKER' } } });
    }
    if (request.method() !== 'GET') throw new Error('Unexpected provider write: ' + path);
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/settings?tab=providers');
  const stt = page.getByTestId('provider-slot-stt');
  const lipsync = page.getByTestId('provider-slot-lipsync');
  const publisher = page.getByTestId('provider-slot-publisher');

  await expect(stt).toContainText('URL у CORE: Ні');
  await expect(stt.getByText('STT_URL', { exact: true })).toBeVisible();
  await expect(lipsync.getByText('MUSETALK_URL', { exact: true })).toBeVisible();
  await expect(lipsync).toContainText('NVIDIA CUDA');
  for (const optional of [stt, lipsync]) {
    await expect(optional.getByRole('combobox')).toHaveCount(0);
    await expect(optional.getByRole('link', { name: 'Перевірити вузли Worker' })).toHaveAttribute('href', '/mc/workers');
  }

  await expect(publisher).toContainText('vertep-official');
  await expect(publisher.getByRole('combobox')).toHaveCount(0);
  await expect(publisher).not.toContainText('youtube');
  await expect(publisher).not.toContainText('telegram');
  await expect(publisher).not.toContainText('Налаштовано:');
  await expect(publisher).toContainText('Канали й доступи задаються окремо для кожного бренду.');
  await expect(publisher.getByRole('link', { name: 'Бренди → Канали' })).toHaveAttribute('href', '/mc/brands');
  expect(writes).toEqual([]);

  const choice = page.getByTestId('provider-select-llm');
  const apply = page.getByTestId('provider-switch-llm');
  await expect(apply).toBeDisabled();
  await choice.selectOption('openai');
  await expect(apply).toBeEnabled();
  await apply.click();
  await expect(page.getByTestId('provider-current-llm')).toContainText('Очікує Worker: openai');
  await expect(choice).toHaveValue('openai');
  await expect(apply).toBeDisabled();
  expect(writes).toEqual([{ backend: 'openai' }]);
});
