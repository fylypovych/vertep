import { TPipe } from '../core/i18n/t.pipe';
import { Component, computed, OnDestroy, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { SetupCompleteResult, SetupOfficialModule, SetupStatus } from '../core/models';

/** Section order in the template: the model download is a separate step before health. */
const HEALTH_STEP = 8;
const MANIFEST_STEP = 9;
const BACKUP_KEY_STEP = 10;
const LAST_STEP = 11;
const DOWNLOAD_STEP = 6;

type RoleEntry = { id: string; label: string; modules: string[]; capabilities: string[] };
const HEALTH_NAMES: Record<string, string> = {
  docker: 'Docker', postgres: 'PostgreSQL', redis: 'Redis', core_api: 'API CORE',
  ollama: 'Ollama', monitoring: 'Моніторинг', gpu: 'Відеокарта', cuda: 'Обчислення GPU',
  comfyui: 'ComfyUI', gpu_worker: 'GPU Worker', tts: 'Синтез мовлення',
  publisher: 'Публікація', backup: 'Резервні копії',
};
const HOST_CHECKS = new Set(['docker', 'postgres', 'redis', 'core_api']);
const HEALTH_MESSAGES: Record<string, string> = {
  health_observation_expired: 'Результат host-перевірки застарів або має некоректний час.',
  health_observation_unavailable: 'Немає коректного результату host-перевірки. Перевірте host probe.',
  health_probe_failed: 'Перевірка залежності завершилася помилкою.',
  health_docker_unavailable: 'Docker daemon недоступний.',
  health_endpoint_unavailable: 'Вибрана служба недоступна. Перевірте її запуск і мережу.',
  health_postgres_unavailable: 'PostgreSQL не відповідає на перевірочний запит.',
  health_redis_unavailable: 'Redis не відповідає на PING.',
  health_gpu_unavailable: 'GPU недоступний у середовищі виконання.',
  health_gpu_runtime_failed: 'Обчислення GPU завершилося помилкою.',
  health_worker_not_ready: 'GPU Worker не має актуальної реєстрації та успішного self-test.',
  health_gpu_model_missing: 'Потрібна модель зображень для ComfyUI; поки її немає, не працюють лише зображення та відео.',
};
const PENDING_ENROLLMENT = 'Worker зареєструється в CORE автоматично після «Завершити налаштування»; тоді перевірка стане обов’язковою.';
/** Host deployment phases (scripts/apply-deployment.py) as one service's visible progress. */
const DEPLOYMENT_PHASES: Record<string, { label: string; percent: number }> = {
  PENDING: { label: 'Очікує розгортання', percent: 10 },
  PREPARING: { label: 'Підготовка', percent: 20 },
  PULLING: { label: 'Завантаження образів', percent: 40 },
  STARTING: { label: 'Запуск служби', percent: 70 },
  VERIFYING: { label: 'Перевірка готовності', percent: 90 },
};
type ModuleSetupProgress = { state: 'pending' | 'installing' | 'installed' | 'waiting' | 'complete' | 'failed' | 'skipped'; error?: string };
const MODULE_SETUP_LABELS: Record<ModuleSetupProgress['state'], string> = {
  pending: 'Очікує встановлення', installing: 'Встановлюється', waiting: 'Очікує готовності на вузлі',
  installed: 'Встановлено, очікує вузол',
  complete: 'Активовано', failed: 'Помилка встановлення', skipped: 'Автовстановлення пропущено',
};

type HealthRow = { name: string; status: string; required: boolean; code: string; stage: string; percent: number | null };

@Component({
  selector: 'app-setup',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule],
  templateUrl: './setup.component.html',
})
export class SetupComponent implements OnInit, OnDestroy {
  readonly steps = Array.from({ length: LAST_STEP + 1 }, (_, index) => index);
  readonly healthStep = HEALTH_STEP;
  readonly manifestStep = MANIFEST_STEP;
  readonly backupKeyStep = BACKUP_KEY_STEP;
  readonly lastStep = LAST_STEP;

  step = signal(0);
  error = signal<string | null>(null);
  askCode = signal(false);
  roleLocked = signal(false);
  role = signal('core');
  roles = signal<RoleEntry[]>([]);
  selectedModules = signal<string[]>([]);
  deploymentModules = signal<string[] | null>(null);
  deploymentModulePermissions = signal<Record<string, string[]>>({});
  otherOfficialModules = signal<SetupOfficialModule[]>([]);
  readonly moduleAvailability = {
    catalog: 'Доступний у каталозі модулів',
    system: 'Встановлюється разом із CORE',
    separate: 'Встановлюється окремо',
  };
  moduleOptions = computed(() => this.deploymentModules() ??
    this.roles().filter(entry => entry.id !== 'core').map(entry => entry.id));
  hardware = signal<Record<string, unknown> | null>(null);
  downloadError = signal<string | null>(null);
  /** No GPU detected: the GPU module cannot start, and its failed start rolls back the other services. */
  noGpu = computed(() => (this.hardware()?.['gpu'] as Record<string, unknown> | null)?.['vendor'] === 'none');
  deploymentText = signal('');
  hardwareRows = computed(() => {
    const hardware = this.hardware();
    if (!hardware) return [];
    const gpu = hardware['gpu'] as Record<string, unknown> | null;
    const value = (item: unknown) => typeof item === 'string' && item.trim() ? item
      : typeof item === 'number' && Number.isFinite(item) ? String(item) : 'Не визначено';
    const memory = (item: unknown) => typeof item === 'number' && Number.isFinite(item) && item > 0
      ? `${Math.round(item / 1024 * 10) / 10}` : null;
    const rows = [
      { label: 'Архітектура системи', value: value(hardware['architecture']), unit: '' },
      { label: 'Логічні процесори', value: value(hardware['cpu_count']), unit: '' },
      { label: 'Оперативна пам’ять', value: memory(hardware['ram_mb']) || 'Не визначено', unit: memory(hardware['ram_mb']) ? 'ГБ' : '' },
      { label: 'Відеокарта', value: gpu?.['vendor'] === 'none' ? 'Не виявлено' : value(gpu?.['name']), unit: '' },
    ];
    if (gpu && gpu['vendor'] !== 'none') {
      rows.push({ label: 'Відеопам’ять', value: memory(gpu['vram_mb']) || 'Не визначено', unit: memory(gpu['vram_mb']) ? 'ГБ' : '' });
      if (gpu['driver']) rows.push({ label: 'Драйвер GPU', value: value(gpu['driver']), unit: '' });
      if (gpu['cuda']) rows.push({ label: 'CUDA', value: value(gpu['cuda']), unit: '' });
    }
    if (hardware['docker_version']) rows.push({ label: 'Docker', value: value(hardware['docker_version']).replace(/^Docker version\s+/i, ''), unit: '' });
    return rows;
  });
  healthText = signal('Core … OK\nAPI … OK\nWeb UI … OK\nPostgreSQL … перевіряється\nRedis … перевіряється\nWorker/GPU … згідно з конфігурацією');
  healthReady = signal(false);
  healthRows = signal<HealthRow[]>([]);
  private healthTimer?: ReturnType<typeof setInterval>;
  /** CORE is recreated while the wizard's own deployment runs: a 502/503/504 then is retried. */
  private retrySelection = false;
  private preparingHealth = false;
  private loadingHealth = false;
  private selectionPrepared = false;
  submitting = signal(false);
  result = signal<(SetupCompleteResult & Record<string, unknown>) | null>(null);
  moduleProgress = signal<Record<string, ModuleSetupProgress>>({});
  moduleProgressUnavailable = signal(false);
  moduleProgressRows = computed(() => Object.entries(this.moduleProgress()).map(([id, progress]) => ({
    id, ...progress, label: MODULE_SETUP_LABELS[progress.state],
  })));
  modulesPending = computed(() => this.moduleProgressRows().some(row =>
    ['pending', 'installing', 'installed', 'waiting'].includes(row.state)));
  moduleSetupNeedsAttention = computed(() => this.moduleProgressUnavailable() ||
    this.moduleProgressRows().some(row => row.state === 'failed' || row.state === 'skipped'));
  ollamaCatalog = signal<any[]>([]);
ollamaInstalled = signal<string[]>([]);
backendModelCustom = '';
/** Model download state (AC2). */
downloadModel = signal<string | null>(null);
downloadOperation = signal<{ operation_id: string; status: string; progress: number; error?: string } | null>(null);
downloading = signal(false);
  keyDownloaded = signal(false);
  keySaved = signal(false);

  private get deploymentForm() {
    return this.role() === 'worker'
      ? { ...this.form, backend: 'skip', backend_url: '', backend_model: '', backend_api_key: '' }
      : this.form;
  }

  selectedRole = computed(() => this.roles().find(entry => entry.id === this.role()));
  /** When "Інша модель…" is chosen, the custom-typed name is the effective model.
   *  A method, not computed(): `form` is a plain ngModel object, so computed() would cache the first model. */
  effectiveBackendModel(): string | null {
    return this.form.backend_model === '__custom__'
      ? (this.backendModelCustom || '').trim() || null : this.form.backend_model || null;
  }

  /** Returns true when the selected Ollama model is not yet installed and must be downloaded. */
  needsDownload(): boolean {
    const backend = this.deploymentForm.backend;
    if (backend !== 'ollama' || this.deploymentForm.backend_url) return false;
    const model = this.effectiveBackendModel();
    return !!model && !this.ollamaInstalled().includes(model);
  }

  async startDownload(): Promise<void> {
    const model = this.effectiveBackendModel();
    if (!model || this.downloading()) return;
    this.downloadError.set(null);
    this.downloading.set(true);
    try {
      const response = await fetch('/api/setup/models/pull', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...this.headers() },
        body: JSON.stringify({ name: model }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({ detail: response.statusText }));
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      const op = await response.json();
      this.downloadModel.set(model);
      this.downloadOperation.set({
        operation_id: op.operation_id,
        status: op.status,
        progress: op.progress ?? 0,
      });
      void this.pollDownloadProgress();
    } catch (error) {
      this.downloadError.set((error as Error).message);
      this.downloading.set(false);
    }
  }

  async cancelDownload(): Promise<void> {
    const op = this.downloadOperation();
    if (!op) return;
    try {
      await fetch(`/api/setup/models/pull/${op.operation_id}/cancel`, {
        method: 'POST', headers: this.headers(),
      });
    } catch {
      // ignore: best-effort cancel
    }
    this.downloadOperation.set(null);
    this.downloadModel.set(null);
    this.downloading.set(false);
  }

  private async pollDownloadProgress(): Promise<void> {
    const op = this.downloadOperation();
    if (!op || this.downloading() === false) return;
    try {
      const response = await fetch(`/api/operations/${op.operation_id}`, {
        headers: this.headers(), signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) return;
      const data = await response.json();
      this.downloadOperation.set({
        operation_id: op.operation_id,
        status: data.status,
        progress: data.progress ?? 0,
        error: data.error,
      });
      if (data.status === 'COMPLETED' || data.status === 'FAILED' || data.status === 'CANCELLED') {
        this.downloading.set(false);
        if (data.status === 'FAILED' || data.status === 'CANCELLED') {
          this.downloadError.set(data.error || `Завантаження ${data.status.toLowerCase()}`);
        }
      } else {
        // keep polling while running
        setTimeout(() => void this.pollDownloadProgress(), 2000);
      }
    } catch {
      // transient: retry
      if (this.downloading()) setTimeout(() => void this.pollDownloadProgress(), 3000);
    }
  }
  /** #496: the administrator chooses modules; the legacy role id stays the compatible deployment detail. */
  moduleLabel(roleId: string): string {
    if (roleId === 'image') roleId = 'gpu';
    if (roleId === 'audio') roleId = 'voice';
    return ({ gpu: 'Зображення та відео (потрібен GPU)', text: 'Текст і сценарії', voice: 'Голос',
              publisher: 'Публікація', backup: 'Резервні копії', monitoring: 'Моніторинг',
              brands: 'Бренди', characters: 'Персонажі', storyboard: 'Сторіборд' } as Record<string, string>)[roleId] || roleId;
  }
  installOption(roleId: string): string {
    if (roleId === 'worker') return 'Приєднати вузол';
    return roleId === 'core' ? 'Vertep із CORE (центральна машина)' : `Приєднати вузол: ${this.moduleLabel(roleId)}`;
  }
  manifestRows = computed(() => {
    const done = this.result();
    if (!done) return [];
    const value = (item: unknown) => typeof item === 'string' && item.trim() ? item : 'Не визначено';
    const backend = done['ai_backend'] as Record<string, unknown> | null;
    const role = this.roles().find(entry => entry.id === done['node_role']);
    const created = typeof done['created_at'] === 'string' ? new Date(done['created_at']) : null;
    const rows = [
      { label: 'Назва системи', value: value(done['installation_name']) },
      { label: 'Версія', value: value(done['version']) },
      { label: 'Встановлено', value: role ? this.installOption(role.id) : value(done['node_role']) },
      { label: 'Адреса CORE', value: value(done.core_url) },
      { label: 'Домен', value: typeof done['web_domain'] === 'string' && done['web_domain'].trim() ? done['web_domain'] : 'Не налаштовано' },
      { label: 'AI Backend', value: backend?.['type'] === 'skip' ? 'Пропустити' : value(backend?.['type']) },
    ];
    if (backend?.['model']) rows.push({ label: 'Модель', value: value(backend['model']) });
    if (backend?.['url']) rows.push({ label: 'URL API', value: value(backend['url']) });
    rows.push({ label: 'Ідентифікатор інсталяції', value: done.installation_id });
    if (created && !Number.isNaN(created.getTime())) rows.push({ label: 'Дата створення', value: created.toLocaleString('uk-UA') });
    return rows;
  });
  resultRows = computed(() => {
    const done = this.result() as Record<string, unknown> | null;
    if (!done) return [];
    const rows = [{ label: 'Ідентифікатор інсталяції', value: String(done['installation_id'] || 'Не визначено') }];
    if (done['core_url']) rows.push({ label: 'Адреса CORE', value: String(done['core_url']) });
    if (done['web_domain']) rows.push({ label: 'Домен', value: String(done['web_domain']) });
    const token = done['registration_token'];
    if (typeof token === 'string' && token) {
      rows.push({ label: 'Одноразовий токен підключення', value: token });
    } else if (token && typeof token === 'object') {
      const registration = token as Record<string, unknown>;
      if (typeof registration['token'] === 'string') rows.push({ label: 'Одноразовий токен підключення', value: registration['token'] });
      if (typeof registration['role'] === 'string') {
        rows.push({ label: 'Вузол для підключення', value: registration['role'] ? this.installOption(String(registration['role'])) : registration['role'] });
      }
      if (typeof registration['expires_at'] === 'string') {
        const expires = new Date(registration['expires_at']);
        if (!Number.isNaN(expires.getTime())) rows.push({ label: 'Токен дійсний до', value: expires.toLocaleString('uk-UA') });
      }
    }
    return rows;
  });
  nextLabel = computed(() => this.step() === LAST_STEP ? (this.moduleSetupNeedsAttention() ? 'Відкрити модулі' : 'Відкрити Dashboard')
    : this.step() === HEALTH_STEP && !this.result() ? 'Завершити налаштування'
    : this.step() === DOWNLOAD_STEP ? 'Завантаження…'
    : 'Далі');
  nextDisabled = computed(() => {
    if (this.submitting()) return true;
    if (this.step() === DOWNLOAD_STEP) {
      const op = this.downloadOperation();
      return !op || op.status !== 'COMPLETED';
    }
    if (this.step() === HEALTH_STEP && !this.result()) return !this.healthReady();
    if (this.step() === LAST_STEP) return this.modulesPending() && !this.moduleProgressUnavailable();
    return this.step() === BACKUP_KEY_STEP && !!this.result()?.['backup_key'] && !this.keySaved();
  });

  form = {
    name: 'Vertep Production', domain: '', core_url: '', core_certificate: '', registration_token: '',
    username: '', password: '', confirmation: '', backend: 'ollama', backend_url: '',
    backend_model: 'llama3.2', backend_api_key: '', telegram_token: '', telegram_admins: '', telegram_allowed: '',
  };
  code = '';
  private token = new URLSearchParams(window.location.search).get('token') || '';

  ngOnInit(): void {
    this.healthTimer = setInterval(() => {
      if (this.result()) {
        if (this.modulesPending()) void this.loadModuleProgress();
        return;
      }
      if (this.step() !== HEALTH_STEP || this.submitting() || this.preparingHealth) return;
      if (this.selectionPrepared) void this.loadHealth();
      else if (this.retrySelection) void this.prepareHealth();
    }, 5000);
    fetch('/api/setup', { headers: this.headers() }).then(async response => {
      if (!response.ok) throw new Error((await response.text()) || `Помилка запиту (${response.status})`);
      return response.json() as Promise<SetupStatus>;
    }).then(status => {
      if (status.configured) { window.location.href = '/'; return; }
      const entries = Object.entries(status.roles).map(([id, role]) => ({ id, ...role }));
      this.roles.set(entries);
      this.deploymentModules.set(status.deployment_modules ?? null);
      this.deploymentModulePermissions.set(status.deployment_module_permissions ?? {});
      this.otherOfficialModules.set(status.other_official_modules ?? []);
      this.selectedModules.set(status.selected_modules ?? status.selected_additional_roles ?? []);
      if (status.selected_role && status.roles[status.selected_role]) {
        this.role.set(status.selected_role);
        this.roleLocked.set(true);
      } else if (entries.length && !status.roles[this.role()]) {
        this.role.set(entries[0].id);
      }
      this.hardware.set(status.hardware || {});
      fetch('/api/setup/models/catalog', { headers: this.headers() }).then(r => r.ok ? r.json() : []).then(c => this.ollamaCatalog.set(Array.isArray(c) ? c : (c?.models ?? []))).catch(() => {});
      fetch('/api/setup/models/installed', { headers: this.headers() }).then(r => r.ok ? r.json() : { models: [] }).then(c => this.ollamaInstalled.set(Array.isArray(c?.models) ? c.models : [])).catch(() => {});
      if (this.noGpu()) this.selectedModules.update(modules => modules.filter(id => id !== 'gpu' && id !== 'image'));
    }).catch(error => {
      if (this.token) this.error.set(`Не вдалося відкрити майстер: ${error.message}`);
      else this.askCode.set(true);
    });
  }

  ngOnDestroy(): void { clearInterval(this.healthTimer); }

  useCode(): void {
    const target = new URL(window.location.href);
    target.searchParams.set('token', this.code.trim());
    window.location.replace(target);
  }

  back(): void {
    this.error.set(null);
    if (this.role() === 'worker' && this.step() === HEALTH_STEP) { this.go(4); return; }
    let target = this.step() - 1;
    if (target === DOWNLOAD_STEP && !this.needsDownload()) target = 5;
    this.go(target);
  }

  next(): void {
    this.error.set(null);
    if (this.step() === 2 && (this.form.password !== this.form.confirmation || this.form.password.length < 12)) {
      this.error.set('Паролі мають збігатися та містити щонайменше 12 символів');
      return;
    }
    if (this.step() === DOWNLOAD_STEP) {
      const op = this.downloadOperation();
      if (!op || op.status !== 'COMPLETED') {
        if (this.downloadError()) return;
        void this.startDownload();
        return;
      }
    }
    if (this.step() === HEALTH_STEP && !this.result()) { void this.complete(); return; }
    if (this.step() === LAST_STEP) {
      if (this.modulesPending() && !this.moduleProgressUnavailable()) return;
      window.location.href = this.role() === 'worker' ? this.result()?.core_url || '/' : this.moduleSetupNeedsAttention() ? '/modules' : '/';
      return;
    }
    const nextStep = this.role() === 'worker' && this.step() === 4 ? HEALTH_STEP : this.step() + 1;
    // Skip the download step when no model needs downloading.
    if (nextStep === DOWNLOAD_STEP && !this.needsDownload()) {
      this.go(nextStep + 1);
    } else {
      this.go(nextStep);
    }
  }

  downloadManifest(): void {
    const done = this.result();
    if (!done) return;
    const { backup_key: _omitted, ...manifest } = done;
    this.save(JSON.stringify(manifest, null, 2), 'manifest.json', 'application/json');
  }

  downloadKey(): void {
    const key = this.result()?.['backup_key'];
    if (typeof key !== 'string') return;
    this.save(key, 'vertep-backup.key', 'text/plain');
    this.keyDownloaded.set(true);
  }

  private go(step: number): void {
    this.step.set(step);
    if (step === HEALTH_STEP && !this.result()) void this.prepareHealth();
    if (step === DOWNLOAD_STEP && this.needsDownload()) void this.startDownload();
  }

  toggleModule(id: string, enabled: boolean): void {
    this.selectedModules.update(modules => enabled ? [...new Set([...modules, id])] : modules.filter(module => module !== id));
    this.selectionPrepared = false;
    this.healthReady.set(false);
  }

  async prepareHealth(): Promise<void> {
    if (this.preparingHealth) return;
    this.preparingHealth = true;
    this.selectionPrepared = false;
    const retrying = this.retrySelection;
    this.retrySelection = false;
    this.healthReady.set(false);
    if (!retrying) { this.healthRows.set([]); this.healthText.set('Перевірка…'); }
    try {
      const form = this.deploymentForm;
      const response = await fetch('/api/setup/selection', {
        signal: AbortSignal.timeout(15000),
        method: 'POST', headers: { 'Content-Type': 'application/json', ...this.headers() },
        body: JSON.stringify({ node_role: this.role(), ai_backend: form.backend,
          [this.deploymentModules() ? 'selected_modules' : 'additional_roles']:
            this.role() === 'core' ? this.selectedModules() : [],
          backend_url: form.backend_url || null, backend_model: this.effectiveBackendModel(),
          core_url: form.core_url || null }),
      });
      if (!response.ok) {
        const detail = await response.json().then(body => body?.detail, () => null);
        // A proxy error page (502/503/504) has no JSON detail: name the status, not a bare failure.
        const unreachable = [502, 503, 504].includes(response.status)
          ? 'CORE тимчасово недоступний; натисніть «Повторити перевірку». ' : '';
        if (unreachable) { this.retrySelection = true; return; }  // the timer asks again in 5 s
        throw new Error(typeof detail === 'string' ? detail
          : `${unreachable}Не вдалося підготувати вибрані служби (HTTP ${response.status})`);
      }
      this.selectionPrepared = true;
      await this.loadHealth();
    } catch (error) {
      if ((error as Error).name === 'TimeoutError' || error instanceof TypeError) {
        this.retrySelection = true;  // network failure or timeout while CORE restarts: ask again
        return;
      }
      this.healthRows.set([]);
      this.healthText.set((error as Error).message || 'Не вдалося підготувати вибрані служби');
    } finally {
      this.preparingHealth = false;
    }
  }

  private async loadHealth(): Promise<void> {
    if (this.loadingHealth) return;
    this.loadingHealth = true;
    try {
      const extras = this.role() === 'core' ? this.selectedModules().join(',') : '';
      const selection = new URLSearchParams({ role: this.role(), backend: this.deploymentForm.backend,
        [this.deploymentModules() ? 'selected_modules' : 'additional_roles']: extras });
      const response = await fetch(`/api/setup/health?${selection}`, { headers: this.headers(), signal: AbortSignal.timeout(15000) });
      if ([502, 503, 504].includes(response.status)) return;  // CORE restarting: keep the last rows, the timer asks again
      if (!response.ok) throw new Error('Перевірка недоступна');
      const health = await response.json();
      if (this.step() !== HEALTH_STEP || selection.get('role') !== this.role() || selection.get('backend') !== this.deploymentForm.backend
        || extras !== (this.role() === 'core' ? this.selectedModules().join(',') : '')) return;
      const deployment = health.deployment as { state?: string; phase?: string; error?: string } | null;
      // While the host still deploys the selected services, a service that is not up yet is
      // in progress, not failed: its card shows the deployment phase instead of an error.
      const deploying = deployment?.state === 'PENDING' || deployment?.state === 'APPLYING';
      const phase = DEPLOYMENT_PHASES[deployment?.phase || deployment?.state || ''] || DEPLOYMENT_PHASES['PENDING'];
      this.healthRows.set(Object.entries(health.checks as Record<string, string>).map(([name, status]): HealthRow => {
        const required = (health.required || []).includes(name);
        const code = HEALTH_MESSAGES[health.details?.[name]?.code] || 'Перевірка залежності завершилася помилкою.';
        if (status === 'OK') return { name: HEALTH_NAMES[name] || name, status: 'Готово', required, code, stage: 'Працює', percent: 100 };
        // The GPU Worker enrolls with CORE only after the wizard completes; its check comes then.
        if (status === 'OPTIONAL' && health.details?.[name]?.code === 'health_worker_pending_enrollment')
          return { name: HEALTH_NAMES[name] || name, status: 'Після завершення налаштування', required, code: PENDING_ENROLLMENT, stage: '', percent: null };
        if (status === 'OPTIONAL') return { name: HEALTH_NAMES[name] || name, status: 'Не застосовується', required, code, stage: '', percent: null };
        // Only the services the wizard deploys are "in progress"; Docker, PostgreSQL, Redis and CORE are not.
        if (deploying && !HOST_CHECKS.has(name)) return { name: HEALTH_NAMES[name] || name, status: 'Розгортається', required, code, stage: phase.label, percent: phase.percent };
        return { name: HEALTH_NAMES[name] || name, status: 'Помилка', required, code,
          stage: deployment?.state === 'FAILED' ? 'Розгортання не вдалося' : 'Не відповідає', percent: 100 };
      }));
      this.healthText.set(Object.entries(health.checks).map(([name, value]) => `${name} … ${value}`).join('\n'));
      this.healthReady.set(!!health.ready && !deploying && deployment?.state !== 'FAILED');
      this.deploymentText.set(!deployment || health.ready || deployment.state === 'SUCCEEDED' ? ''
        : deployment.state === 'FAILED' ? `Розгортання вибраних служб не вдалося: ${deployment.error || 'невідома помилка'}`
        : `Розгортання вибраних служб триває (${phase.label.toLowerCase()}). Перевірка оновлюється автоматично.`);
    } catch (error) {
      this.healthReady.set(false);
      if ((error as Error).name === 'TimeoutError' || error instanceof TypeError) return;  // transient: keep rows
      this.healthRows.set([]);
      this.healthText.set((error as Error).message);
    } finally {
      this.loadingHealth = false;
    }
  }

  private async complete(): Promise<void> {
    this.submitting.set(true);
    const form = this.deploymentForm;
    try {
      const response = await fetch('/api/setup/complete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...this.headers() },
        body: JSON.stringify({
          node_role: this.role(), installation_name: form.name, web_domain: form.domain || null,
          core_url: form.core_url || null, core_certificate: form.core_certificate || null,
          registration_token: form.registration_token || null, username: form.username,
          password: form.password, password_confirmation: form.confirmation,           ai_backend: form.backend,
          backend_url: form.backend_url || null, backend_model: this.effectiveBackendModel() || null,
          backend_api_key: form.backend_api_key || null, telegram_bot_token: form.telegram_token || null,
          telegram_admin_chat_ids: form.telegram_admins || null, telegram_allowed_chat_ids: form.telegram_allowed || null,
        }),
      });
      if (!response.ok) {
        const failure = await response.json().catch(() => ({ detail: response.statusText }));
        this.error.set(typeof failure.detail === 'string' ? failure.detail : JSON.stringify(failure.detail));
        return;
      }
      const result = await response.json() as SetupCompleteResult & Record<string, unknown>;
      if (this.deploymentModules() && this.role() === 'core') {
        result.core_url = window.location.origin;
      }
      const initial = result['initial_modules'] as { permissions?: Record<string, string[]> } | undefined;
      this.moduleProgress.set(Object.fromEntries(
        Object.keys(initial?.permissions ?? {}).map(id => [id, { state: 'pending' as const }])));
      this.result.set(result);
      this.step.set(MANIFEST_STEP);
      if (this.modulesPending()) void this.loadModuleProgress();
    } catch (error) {
      this.error.set((error as Error).message);
    } finally {
      this.submitting.set(false);
    }
  }

  private async loadModuleProgress(): Promise<void> {
    try {
      const response = await fetch('/api/setup/module-progress',
        { headers: this.headers(), signal: AbortSignal.timeout(4500), cache: 'no-store' });
      if ([502, 503, 504].includes(response.status)) return;
      if (!response.ok) throw new Error();
      const { modules } = await response.json() as { modules: Record<string, ModuleSetupProgress> };
      this.moduleProgress.update(previous => Object.fromEntries(
        Object.entries(previous).map(([id, progress]) => [id, modules[id] ?? progress])));
      this.moduleProgressUnavailable.set(false);
    } catch {
      this.moduleProgressUnavailable.set(true);
    }
  }

  private headers(): Record<string, string> { return { 'X-Vertep-Setup-Token': this.token }; }

  private save(content: string, filename: string, type: string): void {
    const url = URL.createObjectURL(new Blob([content], { type }));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  }
}
