import { expect, test } from '@playwright/test';
import { activeModules } from './module-menu';

test.use({ timezoneId: 'UTC' });
const readySession = { authenticated: true, username: 'operator', user: 'operator', role: 'admin' };
const baseJob = { brand_id: 'brand-a', character_id: 'character-a', created_at: '2026-12-15T10:00:00Z', stages: {}, scenes: [], artifacts: [], events: [], published_to: [], publication_results: {} };

test('production dashboard uses API jobs and artifact evidence, without duplicate job requests', async ({page}) => {
  const jobs = [
    { ...baseJob, job_id: 'work', topic: 'Actual active work', priority: 8, status: 'ASSET_GENERATION', stages: { SCRIPT: { name: 'SCRIPT', status: 'READY', completed_at: '2026-12-15T10:01:00Z' }, ASSETS: { name: 'ASSETS', status: 'RUNNING' } } },
    { ...baseJob, job_id: 'approval', topic: 'Actual review', status: 'VIDEO_PENDING_APPROVAL' },
    { ...baseJob, job_id: 'done', topic: 'Actual output', status: 'READY', artifacts: [{ artifact_id: 'a', name: 'real.png', filename: 'real.png', kind: 'image', valid: true, created_at: '2026-12-15T10:02:00Z' }] },
  ];
  let jobsReads = 0;
  let paginatedReads = 0;
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/session') return route.fulfill({ json: readySession });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (url.pathname === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (url.pathname === '/api/alerts') return route.fulfill({ json: [{ id: 'a1', severity: 'error', type: 'node_offline', message: 'Worker offline', node_name: 'gpu-1' }, { id: 'a2', severity: 'critical', type: 'MODULE_UPDATE_STOPPED', message: 'Update stopped' }] });
    if (url.pathname === '/api/workers') return route.fulfill({ json: [{ node_id: 'n1', node_name: 'gpu-1', status: 'OFFLINE', capabilities: [] }] });
    if (url.pathname === '/api/brands') return route.fulfill({ json: [{ id: 'brand-a', name: 'Brand A' }, { id: 'brand-b', name: 'Brand B' }] });
    if (url.pathname === '/api/publisher/photo-posts') {
      if (url.searchParams.get('brand_id') === 'brand-b') return route.fulfill({ status: 503, json: { detail: 'unavailable' } });
      const post = { id: 'p1', filename: 'p.jpg', text: 'Upcoming post', state: 'scheduled', scheduled_at: '2999-01-01T10:00:00Z', channels: [{ platform: 'facebook' }] };
      return route.fulfill({ json: { items: [post, { ...post, id: 'p2', text: 'Past post', scheduled_at: '2020-01-01T10:00:00Z' }, { ...post, id: 'p3', text: 'Draft post', state: 'draft' }] } });
    }
    if (url.pathname === '/api/jobs') {
      if (url.searchParams.has('page')) {
        paginatedReads++;
        return route.fulfill({ json: { items: jobs, total: jobs.length, page: 1, per_page: 10, pages: 1, has_more: false } });
      }
      jobsReads++;
      return route.fulfill({ json: jobs });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc');
  const production = page.getByTestId('dashboard-production');
  await expect(production.getByText('Actual active work')).toBeVisible();
  await expect(production.getByText('Actual review')).toBeVisible();
  await expect(production.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1');
  await expect(page.getByTestId('dashboard-recent-artifacts').getByText('real.png')).toBeVisible();
  await expect(page.getByTestId('dashboard-critical-alerts').getByText('Worker offline')).toBeVisible();
  await expect(page.getByTestId('dashboard-critical-alerts').getByText('Update stopped')).toBeVisible();
  await expect(page.getByTestId('dashboard-create-job')).toBeVisible();
  await expect(page.getByTestId('dashboard-publications')).toContainText('Upcoming post');
  await expect(page.getByTestId('dashboard-publications')).toContainText('Brand A · facebook');
  await expect(page.getByTestId('dashboard-publications')).not.toContainText(/Past post|Draft post/);
  await expect(page.getByTestId('dashboard-workers')).toContainText('gpu-1');
  expect(jobsReads).toBe(1);
  await page.goto('/mc/jobs');
  await expect(page.getByTestId('jobs-table').getByText('Actual active work')).toBeVisible();
  await expect(page.getByTestId('job-priority').first()).toContainText('8');
  await expect(page.getByTestId('job-progress').first().getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1');
  await expect(page.getByTestId('jobs-summary')).toContainText('3');
  expect(paginatedReads).toBe(1);
});

test('workflow catalogue selects persisted DAG nodes and edits only their supported parameters', async ({page}) => {
  const workflow = {
    '1': { class_type: 'CheckpointLoaderSimple', inputs: { ckpt_name: 'example.safetensors' } },
    '2': { class_type: 'KSampler', inputs: { model: ['1', 0], steps: 20 } },
  };
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/api/session') return route.fulfill({ json: readySession });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/workflows') return route.fulfill({ json: [{ kind: 'image', name: 'real.json', valid: true }, { kind: 'video', name: 'other.json', valid: true }] });
    if (path.endsWith('/usage')) return route.fulfill({ json: { automatic: [], characters: [], jobs: [] } });
    if (path === '/api/workflows/image/real.json/form') return route.fulfill({ json: { kind: 'image', name: 'real.json', schema: { placeholders: [], node_types: ['CheckpointLoaderSimple', 'KSampler'], editable_inputs: [
      { node_id: '1', class_type: 'CheckpointLoaderSimple', input_name: 'ckpt_name', current_value: 'example.safetensors', type: 'str' },
      { node_id: '2', class_type: 'KSampler', input_name: 'steps', current_value: 20, type: 'int' },
    ] } } });
    if (path === '/api/workflows/validate') return route.fulfill({ json: { valid: true, errors: [], warnings: [], schema: { node_count: 2, node_types: ['CheckpointLoaderSimple', 'KSampler'], has_placeholders: [] } } });
    if (path === '/api/workflows/image/real.json') return route.fulfill({ json: { workflow, validation: { valid: true, errors: [], warnings: [], schema: { node_count: 2, node_types: ['CheckpointLoaderSimple', 'KSampler'], has_placeholders: [] } } } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/workflows');
  await page.getByRole('button', { name: 'Зображення', exact: true }).click();
  await expect(page.getByTestId('workflows-table').getByText('other.json')).toHaveCount(0);
  await page.getByTestId('workflows-table').getByRole('button', { name: 'Редагувати', exact: true }).click();
  const graph = page.getByTestId('workflow-graph');
  await graph.locator('summary').click();
  await expect(graph.locator('svg g')).toHaveCount(2);
  await expect(graph.locator('svg path')).toHaveCount(1);
  await expect(graph.locator('title').first()).toContainText('Модель');
  const editor = page.getByTestId('workflow-editor-modal');
  await expect(editor.getByRole('button', { name: 'JSON' })).toHaveCount(0);
  await expect(editor).not.toContainText('class_type');
  const form = page.getByTestId('workflow-form-view');
  await form.getByRole('button', { name: '2 · Генерація' }).click();
  const fields = form.getByTestId('workflow-field');
  await expect(fields).toHaveCount(1);
  await expect(form.getByLabel('Кількість кроків')).toHaveValue('20');
  await expect(form.getByText('Файл моделі')).toHaveCount(0);
  await fields.fill('24');
  await fields.press('Tab');
  await form.getByRole('button', { name: 'Усі кроки' }).click();
  await expect(fields).toHaveCount(2);
  const [saved] = await Promise.all([
    page.waitForRequest(request => request.method() === 'PUT' && request.url().includes('/api/workflows/image/real.json')),
    editor.getByRole('button', { name: 'Зберегти', exact: true }).click(),
  ]);
  const updated = saved.postDataJSON();
  expect(updated['2'].inputs.steps).toBe(24);
  expect(updated['1'].inputs.ckpt_name).toBe('example.safetensors');
  expect(updated['2'].inputs.model).toEqual(['1', 0]);
});

test('the last workflow edit is saved without leaving the field and the editor waits for its form schema', async ({ page }) => {
  const saved: any[] = [];
  let releaseSchema = () => {};
  const schemaGate = new Promise<void>(resolve => { releaseSchema = resolve; });
  const validation = { valid: true, errors: [], warnings: [], schema: { node_count: 1, node_types: ['KSampler'], has_placeholders: [] } };
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/session') return route.fulfill({ json: readySession });
    if (path === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (path === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (path === '/api/modules/navigation') return route.fulfill({ json: { items: [] } });
    if (path === '/api/workflows') return route.fulfill({ json: [{ kind: 'image', name: 'real.json', valid: true }] });
    if (path.endsWith('/usage')) return route.fulfill({ json: { automatic: [], characters: [], jobs: [] } });
    if (path === '/api/workflows/validate') return route.fulfill({ json: validation });
    if (path.endsWith('/real.json/form')) {
      await schemaGate;
      return route.fulfill({ json: { kind: 'image', name: 'real.json', schema: { placeholders: [], node_types: ['KSampler'], editable_inputs: [
        { node_id: '1', class_type: 'KSampler', input_name: 'steps', current_value: 20, type: 'int' }] } } });
    }
    if (path === '/api/workflows/image/real.json') {
      if (request.method() === 'PUT') saved.push(request.postDataJSON());
      return route.fulfill({ json: { workflow: { '1': { class_type: 'KSampler', inputs: { steps: 20 } } }, validation } });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/mc/workflows');
  const loaded = page.waitForRequest('**/real.json/form');
  await page.getByTestId('workflows-table').getByRole('button', { name: 'Редагувати', exact: true }).click();
  const editor = page.getByTestId('workflow-editor-modal');
  await loaded;
  await expect(editor).toHaveCount(0);
  releaseSchema();
  const field = editor.getByTestId('workflow-field');
  // Only "input" is dispatched: the browser has not reported "change" yet.
  const type = (value: string) => field.evaluate((el: HTMLInputElement, next) => {
    el.value = next;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }, value);
  const save = editor.getByRole('button', { name: 'Зберегти', exact: true });

  // The form tab is pressed and a value typed before Angular renders again: the edit must survive.
  await editor.evaluate(el => {
    const field = el.querySelector<HTMLInputElement>('[data-testid="workflow-field"]')!;
    [...el.querySelectorAll('button')].find(button => button.textContent!.trim() === 'Форма')!.click();
    field.value = '25';
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await save.click();
  await expect(editor).toHaveCount(0);
  expect(saved.splice(0)).toEqual([{ '1': { class_type: 'KSampler', inputs: { steps: 25 } } }]);
  await page.getByTestId('workflows-table').getByRole('button', { name: 'Редагувати', exact: true }).click();

  await type('');
  await save.click();
  await expect(page.getByText('Поле має містити ціле число')).toBeVisible();
  expect(saved).toEqual([]);

  await type('30');
  await save.click();
  await expect(editor).toHaveCount(0);
  expect(saved).toEqual([{ '1': { class_type: 'KSampler', inputs: { steps: 30 } } }]);
});

test('photo calendar shows selected-brand schedule and navigates weeks without mutations', async ({page}) => {
  const now = new Date();
  const monday = new Date(now);
  monday.setUTCDate(now.getUTCDate() - ((now.getUTCDay()+6)%7));
  monday.setUTCHours(10,0,0,0);
  const post = { id: 'real-1', filename: 'scheduled-photo.jpg', text: 'Real planned description', state: 'scheduled', scheduled_at: monday.toISOString(), channels: [{ id: 'c1', platform: 'facebook', status: 'pending' }] };
  const writes: string[] = [];
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    if (route.request().method() !== 'GET') writes.push(route.request().method() + ' ' + url.pathname);
    if (url.pathname === '/api/session') return route.fulfill({ json: readySession });
    if (url.pathname === '/api/setup') return route.fulfill({ json: { configured: true } });
    if (url.pathname === '/api/status') return route.fulfill({ json: { system: { state: 'NORMAL' } } });
    if (url.pathname === '/api/brands') return route.fulfill({ json: [{ id: 'brand-a', name: 'Brand A', enabled: true }] });
    if (url.pathname === '/api/brands/brand-a/channels') return route.fulfill({ json: [] });
    if (url.pathname === '/api/publisher/photo-posts') {
      expect(url.searchParams.get('brand_id')).toBe('brand-a');
      return route.fulfill({ json: { items: [post], scheduling_available: true } });
    }
    return route.fulfill({ json: [] });
  });
  await activeModules(page);
  await page.goto('/mc/published');
  await page.getByTestId('open-photo-posts').click();
  await page.getByTestId('photo-brand').selectOption('brand-a');
  const calendar = page.getByTestId('photo-calendar');
  await expect(calendar.getByText(post.filename)).toBeVisible();
  await expect(calendar.getByText('facebook')).toBeVisible();
  await calendar.getByRole('button', { name: post.filename }).click();
  await expect(page.getByTestId('photo-post')).toBeFocused();
  await calendar.getByRole('button', {name:'Наступний тиждень'}).click();
  await expect(calendar.getByText(post.filename)).toHaveCount(0);
  await calendar.getByRole('button', {name:'Попередній тиждень'}).click();
  await expect(calendar.getByText(post.filename)).toBeVisible();
  expect(writes).toEqual([]);
});
