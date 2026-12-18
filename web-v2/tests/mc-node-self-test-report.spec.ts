import { expect, test } from '@playwright/test';

test('MC shows node self-test results without raw report values', async ({ page }) => {
  await page.route('**/*', route => {
    const { hostname } = new URL(route.request().url());
    return ['localhost', '127.0.0.1'].includes(hostname) ? route.continue() : route.abort();
  });
  const fixtures = new Map([
    ['core-test', { runtime: { self_test: { status: 'PASSED', module_results: {
      image: { status: 'NOT_READY', reason: 'image_model_missing', error: 'internal probe evidence' },
      audio: { status: 'SKIPPED', evidence: { provider: 'TTS_PROVIDER=off' } },
      backup: { status: 'PASSED', evidence: { sha256: 'not-for-display' } },
    } } } }],
    ['worker-test', { self_test: { status: 'FAILED', error: 'NVIDIA GPU/driver is unavailable' } }],
    ['text-test', { self_test: { status: 'PASSED', module_results: { text: { status: 'PASSED', evidence: { text_sha256: 'a'.repeat(64) } } } } }],
    ['unknown-test', { self_test: { status: 'new-status' } }],
    ['pending-test', { self_test: { status: 'PASSED' }, update_state: { self_test_requested_at: '2026-12-15T10:00:00Z' } }],
  ]);
  await page.route('**/api/**', route => {
    const { pathname } = new URL(route.request().url());
    if (pathname.endsWith('/session')) {
      return route.fulfill({ json: { authenticated: true, user: 'admin', role: 'admin', brands: null } });
    }
    const id = pathname.split('/').pop()!;
    const node = fixtures.get(id);
    if (pathname.startsWith('/api/nodes/') && node) {
      return route.fulfill({ json: { node_id: id, node_name: id, status: 'READY', is_core_local: false, capabilities: [], update_state: {}, ...node } });
    }
    if (pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    return route.fulfill({ json: [] });
  });
  const report = page.getByTestId('node-self-test-report');
  await page.goto('/mc/workers/core-test');
  for (const label of ['Пройдено', 'Модель зображень не налаштована', 'Пропущено']) {
    await expect(report).toContainText(label);
  }
  const technical = report.getByTestId('node-self-test-technical');
  await expect(technical.locator('pre')).not.toBeVisible();
  await technical.locator('summary').click();
  await expect(technical.locator('pre')).toContainText('"status": "ok"');
  for (const hidden of ['not-for-display', 'TTS_PROVIDER', 'internal probe evidence']) {
    await expect(report).not.toContainText(hidden);
  }
  await page.goto('/mc/workers/worker-test');
  await expect(report).toContainText('Не пройдено');
  await expect(report).toContainText('GPU або драйвер NVIDIA недоступний');
  await page.goto('/mc/workers/text-test');
  await expect(report).toContainText('Генерація тексту');
  await expect(report).not.toContainText('a'.repeat(64));
  await page.goto('/mc/workers/unknown-test');
  await expect(report).toContainText('Невідомий статус');
  await page.goto('/mc/workers/pending-test');
  await expect(report).toContainText('Очікує перевірки');
  await expect(report).not.toContainText('Пройдено');
});
