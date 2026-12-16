import { expect, test } from '@playwright/test';

const address = 'https://monitor.example:8444/observability/grafana/';
for (const configured of [true, false]) {
  test(`MC health: Grafana ${configured ? 'configured' : 'unconfigured'}, no duplicate job summaries`, async ({ page }) => {
    await page.route('**/api/**', route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === '/api/session') return route.fulfill({ json: {
        authenticated: true, user: 'reader', role: 'moderator', brands: ['brand-a'],
      } });
      if (pathname === '/api/setup') return route.fulfill({ json: { configured: true, roles: {}, hardware: {} } });
      if (pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
      if (pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
      if (pathname === '/api/monitoring/grafana-link') return route.fulfill({ json: { url: configured ? address : null } });
      if (pathname === '/api/health') return route.fulfill({ json: { status: 'HEALTHY', service: 'core', jobs: 234, checks: {} } });
      if (pathname === '/api/health/history') return route.fulfill({ json: { history: [] } });
      if (pathname === '/api/metrics') return route.fulfill({ json: {
        jobs_total: 456, jobs_by_status: { READY: 123 }, queue_ready: 7, queue_inflight: 8, workers_online: 9,
      } });
      return route.fulfill({ json: [] });
    });
    await page.goto('/mc/health');
    const health = page.getByTestId('health-page');
    await expect(health.getByText('Загальний стан', { exact: true })).toBeVisible();
    await expect(health.getByText('Готові до виконання', { exact: true })).toBeVisible();
    await expect(health.getByText('В обробці', { exact: true })).toBeVisible();
    await expect(health.getByText('Воркери онлайн', { exact: true })).toBeVisible();
    for (const label of ['Активних завдань', 'Всього завдань', 'Завдання за станом']) {
      await expect(health.getByText(label, { exact: true })).toHaveCount(0);
    }
    const link = health.getByRole('link', { name: 'Grafana', exact: true });
    if (configured) {
      await expect(link).toHaveAttribute('href', address);
      await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    } else {
      await expect(health.getByText('Посилання на Grafana недоступне')).toBeVisible();
      await expect(link).toHaveCount(0);
    }
  });
}
