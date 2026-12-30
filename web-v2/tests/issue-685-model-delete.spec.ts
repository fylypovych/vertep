import { expect, test, type Page } from '@playwright/test';

const removed = 'smollm2:135m';
const neighbor = 'qwen2.5:0.5b';
const listPath = '/api/system/models';
const modelPath = listPath + '/' + encodeURIComponent(removed);

class OllamaFixture {
  installed = [neighbor, removed];
  reads = 0;
  deleteStatus = 404;
  deleteDetail = `Model '${removed}' not found`;
  requests: string[] = [];

  async attach(page: Page) {
    await page.addInitScript(() => {
      localStorage.setItem('vertep_ui_version', 'mc');
      localStorage.setItem('vertep_language', 'uk');
    });
    await page.route(url => !['127.0.0.1', 'localhost'].includes(url.hostname), route => route.abort());
    await page.route('**/api/**', route => {
      const url = new URL(route.request().url());
      const method = route.request().method();
      const path = url.pathname;
      this.requests.push(method + ' ' + path);
      if (method === 'DELETE' && path === '/api/models/text/' + removed) {
        this.installed = this.installed.filter(name => name !== removed);
        return route.fulfill({ json: { deleted: removed } });
      }
      if (method === 'DELETE' && path === modelPath) {
        return route.fulfill({ status: this.deleteStatus, json: { detail: this.deleteDetail } });
      }
      if (path === listPath) {
        this.reads++;
        return route.fulfill({ json: {
          local_status: 'ok', models: this.installed.map(name => ({ name })), nodes: [], active: neighbor,
        } });
      }
      const responses: Record<string, unknown> = {
        '/api/setup': { configured: true },
        '/api/session': { authenticated: true, user: 'fixture', role: 'admin', brands: [] },
        '/api/status': { system: { state: 'NORMAL' } },
        '/api/modules/navigation': { items: [] },
        '/api/system/models/nodes': { nodes: [] },
        '/api/system/models/catalog': { models: [] },
      };
      return route.fulfill({ json: responses[path] ?? [] });
    });
  }
}

test('two sessions: 404 from an already removed Ollama model refreshes the installed list', async ({ browser, page }) => {
  test.setTimeout(60000);
  const fixture = new OllamaFixture();
  const secondContext = await browser.newContext();
  try {
    await fixture.attach(page);
    const second = await secondContext.newPage();
    await fixture.attach(second);
    await page.goto('/mc/settings?tab=models');
    const card = page.getByTestId('model-row-' + removed);
    await expect(card).toBeVisible({ timeout: 20000 });
    await page.getByTestId('model-delete-' + removed).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toBeVisible();

    await second.goto(page.url());
    await expect(second.getByTestId('model-row-' + removed)).toBeVisible({ timeout: 20000 });
    const status = await second.evaluate(name => fetch('/api/models/text/' + name, { method: 'DELETE' }).then(r => r.status), removed);
    expect(status).toBe(200);
    await expect(card).toBeVisible(); // original tab still has its pre-confirmation list

    const before = fixture.reads;
    const url = page.url();
    const response = page.waitForResponse(r => r.request().method() === 'DELETE' && new URL(r.url()).pathname === modelPath);
    await dialog.getByRole('button', { name: 'Підтвердити' }).click();
    expect((await response).status()).toBe(404);

    await expect.poll(() => fixture.reads).toBeGreaterThan(before);
    await expect(card).toHaveCount(0);
    await expect(page.getByTestId('model-row-' + neighbor)).toBeVisible();
    await expect(page.getByTestId('model-active-' + neighbor)).toBeVisible();
    await expect(page.locator('app-toast-container')).toContainText('Модель уже відсутня в Ollama');
    expect(page.url()).toBe(url);
    const deleteIndex = fixture.requests.lastIndexOf('DELETE ' + modelPath);
    expect(fixture.requests.slice(deleteIndex + 1)).toContain('GET ' + listPath);
  } finally {
    await secondContext.close();
  }
});

for (const status of [502, 404]) {
  test(`deletion error ${status} does not claim that a model is already absent`, async ({ page }) => {
    const fixture = new OllamaFixture();
    fixture.deleteStatus = status;
    fixture.deleteDetail = status === 502 ? 'Ollama is unreachable' : 'Unknown node: fixture-text';
    await fixture.attach(page);
    await page.goto('/mc/settings?tab=models');
    await page.getByTestId('model-delete-' + removed).click();
    const response = page.waitForResponse(r => r.request().method() === 'DELETE' && new URL(r.url()).pathname === modelPath);
    await page.getByRole('dialog').getByRole('button', { name: 'Підтвердити' }).click();
    expect((await response).status()).toBe(status);
    await expect(page.locator('app-toast-container')).toContainText(fixture.deleteDetail);
    await expect(page.locator('app-toast-container')).not.toContainText('Модель уже відсутня в Ollama');
    await expect(page.getByTestId('model-row-' + removed)).toBeVisible();
    await expect(page.getByTestId('model-row-' + neighbor)).toBeVisible();
  });
}
