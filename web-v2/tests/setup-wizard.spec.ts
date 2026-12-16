import { test, expect } from '@playwright/test';

const status = { configured: false, selected_role: null, hardware: { architecture: 'x86_64' }, backends: ['ollama'],
  roles: { core: { label: 'Основний сервер', modules: ['core'], capabilities: [] },
           gpu: { label: 'GPU', modules: ['worker'], capabilities: ['image_generation'] } } };
const completed = { installation_id: 'id-1', installation_name: 'Vertep', manifest_sha256: 'abc', core_url: 'https://core',
  registration_token: 'VT-1', core_certificate: 'CERT', backup_key: 'SECRET-KEY' };

test.beforeEach(async ({ page }) => {
  await page.route('**/api/setup/models/installed', route => route.fulfill({ json: { models: ['llama3.2'] } }));
  await page.route('**/api/setup/models/catalog', route => route.fulfill({ json: { models: [] } }));
});

test('майстер проходить усі кроки, а ключ не потрапляє в маніфест', async ({ page }) => {
  let sent: Record<string, unknown> = {};
  let selection: Record<string, unknown> = {};
  let earlyPulls = 0;
  let token = '';
  await page.route('**/api/setup', route => { token = route.request().headers()['x-vertep-setup-token']; return route.fulfill({ json: status }); });
  await page.route('**/api/setup/health*', route => route.fulfill({ json: { ready: true, checks: { core: 'OK' } } }));
  await page.route('**/api/setup/models/installed', route => route.fulfill({ json: { models: [] } }));
  await page.route('**/api/setup/models/pull', route => { earlyPulls++; return route.fulfill({ status: 503 }); });
  await page.route('**/api/setup/selection', route => {
    selection = route.request().postDataJSON();
    return route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/setup/complete', route => { sent = route.request().postDataJSON(); return route.fulfill({ json: { ...completed,
    initial_modules: { permissions: { brands: [] } } } }); });
  await page.route('**/api/setup/module-progress', route => route.fulfill({ json: {
    modules: { brands: { state: 'waiting' } },
  } }));
  await page.goto('/setup?token=abc');
  const next = page.locator('#next');
  await expect(page.locator('#coreConnection')).toBeHidden();
  await expect.poll(() => token).toBe('abc');

  await next.click();
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'short');
  await page.fill('#confirmation', 'short');
  await next.click();
  await expect(page.getByTestId('setup-error')).toContainText('12');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  await next.click();
  await next.click();
  await expect(page.locator('#hardware')).toContainText('x86_64');
  await next.click();
  await page.selectOption('#backendModel', '__custom__');
  await page.fill('#backendModelCustom', 'llama3.2:1b');
  await next.click();
  await page.fill('#telegramToken', 'tg-token');
  await next.click();
  await expect(page.locator('#health')).toContainText('Готово');
  expect(selection).toMatchObject({ ai_backend: 'ollama', backend_url: null, backend_model: 'llama3.2:1b' });
  expect(earlyPulls).toBe(0);
  await expect(next).toHaveText('Завершити налаштування');
  await next.click();

  await expect(page.locator('#manifest')).toContainText('id-1');
  expect(sent['ai_backend']).toBe('ollama');
  expect(sent['backend_model']).toBe('llama3.2:1b');
  expect(sent['telegram_bot_token']).toBe('tg-token');
  const manifest = page.waitForEvent('download');
  await page.locator('#downloadManifest').click();
  const body = await (await manifest).createReadStream();
  let text = '';
  for await (const chunk of body) text += chunk;
  expect(text).not.toContain('SECRET-KEY');

  await next.click();
  await expect(next).toBeDisabled();
  await expect(page.locator('#backupKeySaved')).toBeDisabled();
  const key = page.waitForEvent('download');
  await page.locator('#backupKeyDownload').click();
  expect((await key).suggestedFilename()).toBe('vertep-backup.key');
  await page.locator('#backupKeySaved').check();
  await next.click();
  await expect(page.locator('#result')).toContainText('VT-1');
  await page.getByText('Сертифікат CORE', { exact: true }).click();
  await expect(page.locator('#certificate')).toContainText('CERT');
  await expect(next).toHaveText('Відкрити Dashboard');
  await expect(page.getByText('Очікує готовності на вузлі', { exact: false })).toBeVisible();
  await expect(next).toBeEnabled();
  await page.route(url => url.pathname === '/', route => route.fulfill({ contentType: 'text/html', body: '<h1>Dashboard</h1>' }));
  await next.click();
  await expect(page).toHaveURL(url => url.pathname === '/');
});

test('Character Engine is an opt-in wizard choice with both dependencies', async ({ page }) => {
  await page.route('**/api/setup', route => route.fulfill({ json: {
    ...status, deployment_modules: ['character_engine', 'characters', 'text'], selected_modules: [],
    deployment_signed_package_sha256: { character_engine: 'a'.repeat(64) },
  } }));
  await page.goto('/setup?token=abc');
  const engine = page.locator('#setup-module-character_engine');
  const characters = page.locator('#setup-module-characters');
  const text = page.locator('#setup-module-text');
  await expect(engine).toBeVisible();
  await expect(engine).not.toBeChecked();
  await engine.check();
  await expect(characters).toBeChecked();
  await expect(text).toBeChecked();
  await text.uncheck();
  await expect(engine).not.toBeChecked();
  await expect(characters).toBeChecked();
});

test('завершений майстер відкриває панель навіть зі старою cookie сесії', async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: 'vertep_session', value: 'expired', url: baseURL! }]);
  await page.route('**/api/setup', async route => {
    const cookie = (await route.request().allHeaders())['cookie'];
    return cookie?.includes('vertep_session=')
      ? route.fulfill({ status: 401, body: 'Authentication required' })
      : route.fulfill({ json: { configured: true } });
  });
  await page.route(url => url.pathname === '/', route => route.fulfill({ contentType: 'text/html', body: '<h1>Dashboard</h1>' }));
  await page.goto('/setup?token=finished');
  await expect(page).toHaveURL(url => url.pathname === '/');
});

test('без токена майстер просить одноразовий код', async ({ page }) => {
  await page.route('**/api/setup', route => route.fulfill({ status: 401, body: 'Invalid setup code' }));
  await page.goto('/setup');
  await page.fill('#setupCode', 'code-1');
  await page.getByRole('button', { name: 'Продовжити' }).click();
  await expect(page).toHaveURL(/token=code-1/);
});

test('readiness блокує завершення, відновлюється і зберігає форму при зміні backend', async ({ page }, testInfo) => {
  let daemonReady = false;
  const selections: string[] = [];
  await page.route('**/api/setup', route => route.fulfill({ json: status }));
  await page.route('**/api/setup/selection', route => {
    selections.push(route.request().postDataJSON()['ai_backend']);
    return route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/setup/health*', route => {
    const backend = new URL(route.request().url()).searchParams.get('backend');
    const required = backend === 'ollama' ? ['docker', 'ollama'] : ['docker'];
    const checks = { docker: daemonReady ? 'OK' : 'OFFLINE', ollama: backend === 'ollama' ? 'OFFLINE' : 'OPTIONAL' };
    return route.fulfill({ json: { ready: daemonReady && backend !== 'ollama', required, checks,
      details: { docker: { code: 'health_observation_expired' }, ollama: { code: 'health_endpoint_unavailable' } } } });
  });
  await page.goto('/setup?token=abc');
  const next = page.locator('#next');
  await next.click();
  await page.fill('#name', 'Мій сервер');
  await page.fill('#domain', 'vertep.example.com');
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  await next.click();
  await next.click();
  await next.click();
  await page.selectOption('#backend', 'skip');
  await next.click();
  await next.click();
  await expect(next).toBeDisabled();
  await expect(page.locator('#health')).toContainText('Обов’язкова перевірка');
  await expect(page.locator('#health')).toContainText('застарів');
  await expect(page.locator('#health')).toContainText('Не застосовується');
  await page.screenshot({ path: testInfo.outputPath('health-failed.png') });
  daemonReady = true;
  await page.getByRole('button', { name: 'Повторити перевірку' }).click();
  await expect(next).toBeEnabled();
  await page.screenshot({ path: testInfo.outputPath('health-recovered.png') });
  await page.locator('#back').click();
  await page.locator('#back').click();
  await page.selectOption('#backend', 'ollama');
  await next.click();
  await next.click();
  await expect(next).toBeDisabled();
  await expect(page.locator('#health')).toContainText('Вибрана служба недоступна');
  expect(selections).toEqual(['skip', 'skip', 'ollama']);
  for (let i = 0; i < 5; i++) await page.locator('#back').click();
  await expect(page.locator('#username')).toHaveValue('admin');
  await expect(page.locator('#password')).toHaveValue('long-enough-password');
  await page.locator('#back').click();
  await expect(page.locator('#name')).toHaveValue('Мій сервер');
  await expect(page.locator('#domain')).toHaveValue('vertep.example.com');
});

test('панель не веде на старий інтерфейс', async ({ page }) => {
  await page.route('**/api/**', route => route.fulfill({ json: {} }));
  await page.goto('/login');
  await expect(page.locator('text=Класичний дизайн')).toHaveCount(0);
});

test('можна вручну вимкнути недоступну GPU роль зі збереженням даних майстра', async ({ page }) => {
  let selected: string[] = ['gpu'];
  await page.route('**/api/setup', route => route.fulfill({ json: {
    ...status, selected_role: 'core', selected_additional_roles: ['gpu'],
  } }));
  await page.route('**/api/setup/selection', route => {
    selected = route.request().postDataJSON()['additional_roles'];
    return route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/setup/health*', route => route.fulfill({ json: {
    ready: !selected.includes('gpu'), required: selected.includes('gpu') ? ['gpu'] : ['core_api'],
    checks: selected.includes('gpu') ? { gpu: 'OFFLINE' } : { core_api: 'OK' },
    details: { gpu: { code: 'health_gpu_unavailable' } },
  } }));
  await page.goto('/setup?token=abc');
  await expect(page.locator('#nodeRole')).toBeDisabled();
  await expect(page.locator('#setup-role-gpu')).toBeChecked();
  const next = page.locator('#next');
  await next.click();
  await page.fill('#name', 'Тестова VM');
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  await next.click();
  await next.click();
  await next.click();
  await page.selectOption('#backend', 'skip');
  await next.click();
  await next.click();
  await expect(next).toBeDisabled();
  await expect(page.locator('#health')).toContainText('GPU недоступний');
  for (let i = 0; i < 7; i++) await page.locator('#back').click();
  await page.locator('#setup-role-gpu').uncheck();
  await next.click();
  await expect(page.locator('#name')).toHaveValue('Тестова VM');
  await next.click();
  await expect(page.locator('#password')).toHaveValue('long-enough-password');
  for (let i = 0; i < 5; i++) await next.click();
  await expect(next).toBeEnabled();
  expect(selected).toEqual([]);
});

test('без виявленого GPU модуль зображень вимкнено, а причину розгортання видно на перевірці', async ({ page }) => {
  let selected: string[] = [];
  await page.route('**/api/setup', route => route.fulfill({ json: {
    ...status, hardware: { architecture: 'x86_64', gpu: { vendor: 'none' } },
    selected_role: 'core', deployment_modules: ['image', 'text', 'brands', 'characters', 'storyboard'], selected_modules: ['image'],
  } }));
  await page.route('**/api/setup/selection', route => {
    selected = route.request().postDataJSON()['selected_modules'];
    return route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/setup/health*', route => route.fulfill({ json: {
    ready: false, required: ['core_api'], checks: { core_api: 'OFFLINE' }, details: {},
    deployment: { state: 'FAILED', phase: 'VERIFYING', error: 'Вибрані сервіси не в робочому стані: tts' },
  } }));
  await page.goto('/setup?token=abc');
  await expect(page.locator('#setup-module-image')).toBeDisabled();
  await expect(page.locator('#setup-module-image')).not.toBeChecked();
  await page.getByRole('checkbox', { name: 'Бренди' }).check();
  await expect(page.getByRole('checkbox', { name: 'Персонажі' })).not.toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Сторіборд' })).not.toBeChecked();
  const next = page.locator('#next');
  await next.click();
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  for (let i = 0; i < 5; i++) await next.click();
  await expect(page.locator('#setup-deployment-status')).toContainText('не в робочому стані: tts');
  expect(selected).toEqual(['brands']);
});

test('з модулем зображень GPU Worker чекає реєстрації після завершення, а не «Не застосовується»', async ({ page }) => {
  await page.route('**/api/setup', route => route.fulfill({ json: {
    ...status, hardware: { architecture: 'x86_64', gpu: { vendor: 'nvidia', name: 'RTX' } },
    selected_role: 'core', deployment_modules: ['image', 'text'], selected_modules: ['image'],
  } }));
  await page.route('**/api/setup/selection', route => route.fulfill({ json: { accepted: true } }));
  await page.route('**/api/setup/health*', route => route.fulfill({ json: {
    ready: true, required: ['docker'], checks: { docker: 'OK', gpu_worker: 'OPTIONAL', ollama: 'OPTIONAL' },
    details: { gpu_worker: { code: 'health_worker_pending_enrollment' } },
  } }));
  await page.goto('/setup?token=abc');
  await expect(page.locator('#setup-module-image')).toBeChecked();
  const next = page.locator('#next');
  await next.click();
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  for (let i = 0; i < 5; i++) await next.click();
  const worker = page.locator('#health > div').filter({ hasText: 'GPU Worker' });
  await expect(worker).toContainText('Після завершення налаштування');
  await expect(worker).toContainText('Worker зареєструється в CORE автоматично після «Завершити налаштування»');
  await expect(worker).not.toContainText('Не застосовується');
  await expect(worker).not.toContainText('Необов’язкова перевірка');
  const other = page.locator('#health > div').filter({ hasText: 'Ollama' });
  await expect(other).toContainText('Не застосовується');
  await expect(other).toContainText('Необов’язкова перевірка');
});

test('поки служби розгортаються, кожна вибрана служба показує етап і прогрес, а не помилку', async ({ page }, testInfo) => {
  await page.route('**/api/setup', route => route.fulfill({ json: status }));
  await page.route('**/api/setup/selection', route => route.fulfill({ json: { accepted: true } }));
  await page.route('**/api/setup/health*', route => route.fulfill({ json: {
    ready: false, required: ['docker', 'tts'], checks: { docker: 'OK', tts: 'OFFLINE', gpu: 'OPTIONAL' },
    details: { tts: { code: 'health_endpoint_unavailable' } },
    deployment: { state: 'APPLYING', phase: 'PULLING', error: null },
  } }));
  await page.goto('/setup?token=abc');
  const next = page.locator('#next');
  await next.click();
  await next.click();
  await page.fill('#username', 'admin');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  for (let i = 0; i < 5; i++) await next.click();
  const health = page.locator('#health');
  await expect(health).toContainText('Розгортається');
  await expect(health).toContainText('Завантаження образів · 40%');
  await expect(health).not.toContainText('Вибрана служба недоступна');
  await expect(health.getByRole('progressbar', { name: 'Синтез мовлення' })).toHaveAttribute('aria-valuenow', '40');
  await expect(health.getByRole('progressbar', { name: 'Docker' })).toHaveAttribute('aria-valuenow', '100');
  await expect(health.getByRole('progressbar')).toHaveCount(2);
  await page.screenshot({ path: testInfo.outputPath('health-deploying.png') });
});

test('універсальний вузол передає одноразовий токен на завершенні', async ({ page }) => {
  let selection: Record<string, unknown> = {};
  let completion: Record<string, unknown> = {};
  await page.route('**/api/setup', route => route.fulfill({ json: {
    ...status, deployment_modules: ['text'], selected_modules: [], roles: {
      core: status.roles.core, worker: { label: 'Приєднати вузол', modules: [], capabilities: [] },
    },
  } }));
  await page.route('**/api/setup/health*', route => route.fulfill({
    json: { ready: true, required: ['docker'], checks: { docker: 'OK' } },
  }));
  await page.route('**/api/setup/selection', route => {
    selection = route.request().postDataJSON();
    return route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/setup/complete', route => {
    completion = route.request().postDataJSON();
    return route.fulfill({ json: {
      installation_id: 'node-01', node_role: 'worker',
      core_url: 'https://core.example', installation_name: 'Node 01',
    } });
  });
  await page.goto('/setup?token=abc');
  await page.selectOption('#nodeRole', 'worker');
  await page.fill('#coreUrl', 'https://core.example');
  await page.fill('#coreCertificate', 'PEM');
  await page.fill('#registrationToken', 'VT-ONE-TIME');
  const next = page.locator('#next');
  await next.click();
  await page.fill('#name', 'Node 01');
  await next.click();
  await page.fill('#username', 'operator');
  await page.fill('#password', 'long-enough-password');
  await page.fill('#confirmation', 'long-enough-password');
  for (let step = 0; step < 3; step++) await next.click();
  await expect(page.locator('#health')).toBeVisible();
  await expect(next).toBeEnabled();
  expect(selection).toMatchObject({ node_role: 'worker', selected_modules: [], ai_backend: 'skip' });
  expect(selection).not.toHaveProperty('registration_token');
  await next.click();
  await expect(page.locator('#manifest')).toBeVisible();
  expect(completion).toMatchObject({
    node_role: 'worker', core_url: 'https://core.example',
    core_certificate: 'PEM', registration_token: 'VT-ONE-TIME', ai_backend: 'skip',
  });
});
