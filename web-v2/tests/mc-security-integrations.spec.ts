import { expect, test } from '@playwright/test';

test('MC security omits global publisher rows and keeps independent checks', async ({ page }) => {
  await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
  await page.route('**/api/**', route => {
    const request = route.request();
    expect(request.method()).toBe('GET');
    const path = new URL(request.url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: { authenticated: true, user: 'fixture', role: 'admin' } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/security/check') return route.fulfill({ json: {
      ok: true, recommendation: 'fixture-security', weak_or_missing: [],
      checks: {
        secrets_store: { status: "ok", detail: "fixture-store" },
        certificates: { server_certificate: { status: 'ok' } },
        integrations: [
          { name: 'llm', status: 'external' },
          { name: 'publisher', status: 'mock' },
          ...['youtube', 'tiktok', 'facebook', 'instagram', 'threads', 'telegram'].map(platform =>
            ({ name: 'publisher:' + platform, status: 'not_configured' })),
        ],
        effective_config: { llm_provider: 'openai' },
      },
    } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/settings?tab=security');
  const security = page.getByTestId('settings-security');
  await expect(security.getByTestId('security-check-recommendation')).toHaveText('fixture-security');
  await expect(security.getByTestId('security-cert-server_certificate')).toBeVisible();
  const integrations = security.getByTestId('security-integrations');
  await expect(integrations).toContainText('llm:');
  await expect(integrations).not.toContainText('publisher');
  await expect(integrations.locator('li')).toHaveCount(1);
  await expect(security.getByTestId('security-effective-config')).toBeVisible();
});
