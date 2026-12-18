import { test, expect } from '@playwright/test';

const ROUTES = ['/', '/jobs', '/characters', '/brands', '/workflows', '/workers', '/alerts', '/logs', '/published',
  '/health', '/profile', '/settings', '/settings?tab=backup', '/settings?tab=update', '/settings?tab=secrets', '/settings?tab=publishing',
  '/settings?tab=workflow-mode', '/settings?tab=integrations', '/modules', '/settings?tab=security', '/jobs/j1', '/setup?token=x', '/login'];

for (const route of ROUTES) {
  test(`англійською без українського тексту й обрізання: ${route}`, async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (error: Error) => errors.push(error.message));
    page.on('console', (message: any) => { if (message.text().includes('[GlobalErrorHandler]')) errors.push(message.text().slice(0, 300)); });
    await page.addInitScript(() => localStorage.setItem('vertep_language', 'en'));
    await page.route('**/api/**', async (r: any) => {
      const path = new URL(r.request().url()).pathname;
      if (path.endsWith('/session')) return r.fulfill({ json: { authenticated: true, username: 'admin', user: 'admin', role: 'admin' } });
      if (path.endsWith('/status')) return r.fulfill({ json: { system: { state: 'NORMAL', reason: null }, version: '0' } });
      if (path.endsWith('/jobs/j1')) return r.fulfill({ json: { job_id: 'j1', topic: 'Topic', status: 'FAILED', character_id: 'c', events: [], event_log: [], scenes: [], artifacts: [], published_to: [], publication_results: {}, stages: {} } });
      if (path.endsWith('/api/setup')) return r.fulfill({ json: { configured: false, setup_action: null, hardware: {}, backends: [], deployment_modules: [] } });
      if (path.endsWith('/system/certificates')) return r.fulfill({ json: { status: 'HEALTHY', subject: 'CN=vertep', issuer: 'CN=vertep', expires_at: '2027-01-31T10:00:00Z', pem: 'SECRET-PEM' } });
      if (path.endsWith('/integrations')) return r.fulfill({ json: { ollama: { status: 'OFFLINE' }, comfyui: { status: 'OFFLINE' }, publishers: {} } });
      if (path.endsWith('/nodes/module-catalog')) return r.fulfill({ json: { modules: [], nodes: [] } });
      if (path.endsWith('/system/modules')) return r.fulfill({ json: { system_components: ['core', 'worker'], active_modules: [], available_modules: [{ id: 'image', runtime_status: 'UNKNOWN', capabilities: [] }], module_status: { image: 'UNKNOWN' } } });
      if (path.endsWith('/settings/publishing') || path.endsWith('/settings/dispatch') || path.includes('/system/') || path.includes('/telegram')) return r.fulfill({ json: {} });
      return r.fulfill({ json: [] });
    });
    await page.goto(route);
    await page.waitForLoadState('networkidle').catch(() => {});
    const leftover = await page.evaluate(() => {
      const found: string[] = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const text = walker.currentNode.textContent?.trim() || '';
        if (/[А-Яа-яЄєІіЇї]/.test(text) && text !== 'УК') found.push(text);
      }
      return found;
    });
    expect(leftover).toEqual([]);
    expect(errors).toEqual([]);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}
