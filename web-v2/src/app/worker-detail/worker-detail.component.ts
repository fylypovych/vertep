import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, OnDestroy, signal, computed, ChangeDetectionStrategy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { ActivatedRoute, Router } from '@angular/router';
import { timer, Subscription } from 'rxjs';
import { WorkersApiService } from '../core/api/workers.api';
import { ToastService } from '../core/services/toast.service';
import { PolicyService } from '../core/services/policy.service';
import { NodeDetail, NodeActionPayload, SelfTestResult, SystemRole, SystemRolesResponse } from '../core/models';
import { percentLabel, roleLabel, workerStatusLabel } from '../core/presentation';
import { VertepDatePipe } from '../shared/vertep-date.pipe';

@Component({
  selector: 'app-worker-detail',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="space-y-5" data-testid="worker-detail-page">
      <div class="flex items-center gap-4">
        <a [routerLink]="[routePrefix + '/workers']" class="text-emerald-600 hover:text-emerald-700 text-sm font-medium">{{ '&larr; Назад до воркерів' | t }}</a>
        @if (node()) {
          <h2 class="text-xl font-semibold text-slate-900">{{ node()!.node_name }}</h2>
        }
      </div>

      @if (loading()) {
        <div class="animate-pulse space-y-4">
          <div class="h-6 bg-slate-200 rounded w-3/4"></div>
          <div class="h-4 bg-slate-200 rounded w-1/2"></div>
          <div class="h-64 bg-slate-200 rounded"></div>
        </div>
      } @else if (error()) {
        <div class="bg-red-50 border border-red-200 rounded-xl p-4">
          <p class="text-red-700">{{ error() }}</p>
        </div>
      } @else if (node()) {
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
          <div class="lg:col-span-2 space-y-5">
            @if (!node()!.revoked_at) {
              <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="node-capabilities-control">
                <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Керування capabilities вузла' | t }}</h3>
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  @for (capability of knownCapabilities(); track capability) {
                    <label class="flex items-center gap-2 rounded border border-slate-200 p-2 text-sm">
                      <input type="checkbox"
                             [checked]="allowedCapabilities().includes(capability)"
                             [disabled]="capabilitiesSaving() || !policy.can('update_worker').allowed"
                             (change)="toggleCapability(capability, $event)">
                      <span>{{ capability }}</span>
                    </label>
                  }
                </div>
                <button (click)="saveCapabilities()"
                        [disabled]="capabilitiesSaving() || !policy.can('update_worker').allowed"
                        class="mt-3 px-3 py-2 bg-emerald-600 text-white rounded-lg text-sm disabled:opacity-50"
                        data-testid="node-capabilities-save">
                  {{ (capabilitiesSaving() ? 'Збереження…' : 'Зберегти capabilities') | t }}
                </button>
              </div>
            }

            @if (node()!.role === 'core') {
              <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="node-roles">
                <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Ролі цього вузла' | t }}</h3>
                <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  @for (role of availableRoles(); track role.id) {
                    <label class="flex items-start gap-2 rounded border border-slate-200 p-3 text-sm">
                      <input type="checkbox" [checked]="selectedRoles().includes(role.id)"
                             [disabled]="rolesSaving()" (change)="toggleRole(role.id, $event)">
                      <span><strong>{{ (roleName(role.id)) | t }}</strong><small class="block text-slate-500">{{ (role.capabilities || []).join(', ') }}</small></span>
                    </label>
                  }
                </div>
                <button (click)="saveRoles()" [disabled]="rolesSaving()" class="mt-3 px-3 py-2 bg-emerald-600 text-white rounded-lg text-sm disabled:opacity-50" data-testid="node-roles-save">
                  {{ (rolesSaving() ? 'Застосування…' : 'Застосувати ролі') | t }}
                </button>
              </div>
            }

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Інформація про вузол' | t }}</h3>
              <dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <div><dt class="text-slate-500">ID</dt><dd class="font-mono text-xs">{{ node()!.node_id }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Роль' | t }}</dt><dd>{{ (roleName(node()!.role)) | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Статус' | t }}</dt><dd>{{ (nodeStatus(node()!.status)) | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Runtime статус' | t }}</dt><dd>{{ (node()!.runtime_status || '—') | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Runtime версія' | t }}</dt><dd>{{ node()!.runtime_version || node()!.version || '—' }}</dd></div>
                <div><dt class="text-slate-500">GPU</dt><dd>{{ node()!.gpu_name || '—' }}</dd></div>
                <div><dt class="text-slate-500">VRAM</dt><dd>{{ node()!.vram_mb ? (node()!.vram_mb + ' MB') : '—' }}@if (node()!.free_vram_mb) { ({{ node()!.free_vram_mb }} MB вільно) }</div>
                <div><dt class="text-slate-500">{{ 'CPU навантаження' | t }}</dt><dd>{{ percent(node()!.cpu_load) }}</dd></div>
                <div><dt class="text-slate-500">{{ 'GPU навантаження' | t }}</dt><dd>{{ percent(node()!.gpu_load) }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Температура' | t }}</dt><dd>{{ node()!.temperature != null ? (node()!.temperature + '°C') : '—' }}</dd></div>
                <div><dt class="text-slate-500">RAM</dt><dd>{{ node()!.ram_mb ? (node()!.ram_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Диск вільно' | t }}</dt><dd>{{ node()!.disk_free_mb ? (node()!.disk_free_mb + ' MB') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Поточна задача' | t }}</dt><dd>{{ node()!.current_task || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Поточний job' | t }}</dt><dd>{{ node()!.current_job || '—' }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Можливості та сертифікати' | t }}</h3>
              <dl class="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <div><dt class="text-slate-500">{{ 'Можливості' | t }}</dt><dd class="text-xs">{{ (node()!.capabilities || []).length ? node()!.capabilities.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Перевірені можливості' | t }}</dt><dd class="text-xs">{{ (node()!.tested_capabilities || []).length ? (node()!.tested_capabilities || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Підтримувані workflow' | t }}</dt><dd class="text-xs">{{ (node()!.supported_workflows || []).length ? (node()!.supported_workflows || []).join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Модулі' | t }}</dt><dd class="text-xs">{{ (node()!.modules || []).length ? node()!.modules!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Сервіси' | t }}</dt><dd class="text-xs">{{ (node()!.services || []).length ? node()!.services!.join(', ') : '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Серійний номер сертифіката' | t }}</dt><dd class="font-mono text-xs">{{ node()!.certificate_serial || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Сертифікат діє до' | t }}</dt><dd>{{ node()!.certificate_expires_at | vertepDate }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Покоління credentials' | t }}</dt><dd>{{ node()!.credential_generation || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Зареєстровано' | t }}</dt><dd>{{ node()!.registered_at | vertepDate }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Відкликано' | t }}</dt><dd>{{ (node()!.revoked_at || 'Ні') | t }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="node-backends">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Движки можливостей' | t }}</h3>
              @for (entry of capabilityBackends(); track entry.capability) {
                <div class="flex justify-between gap-4 py-1 text-sm"><span>{{ entry.capability }}</span><span class="font-medium">{{ entry.backend }}</span></div>
              } @empty { <p class="text-sm text-slate-500">{{ 'Немає даних' | t }}</p> }
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Самодіагностика (self-test)' | t }}</h3>
              @if (selfTestStatus()) {
                <pre class="text-xs text-slate-700 bg-slate-50 p-3 rounded overflow-x-auto">{{ (selfTestStatus()) | t }}</pre>
              } @else {
                <p class="text-sm text-slate-500">{{ 'Немає даних про самодіагностику' | t }}</p>
              }
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Дії з вузлом' | t }}</h3>
              <div class="grid grid-cols-2 sm:grid-cols-3 gap-2">
                @for (action of availableActions(); track action.value) {
                  <button (click)="runAction({action: action.value})"
                          [disabled]="actioning()"
                          class="px-3 py-2 text-sm border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50">
                    {{ (action.label) | t }}
                  </button>
                }
              </div>
            </div>
          </div>

          <div class="space-y-5">
            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Статус онлайну' | t }}</h3>
              <div class="flex items-center gap-2 mb-2">
                <span class="w-2.5 h-2.5 rounded-full"
                      [class.bg-emerald-500]="isOnline()"
                      [class.bg-slate-400]="!isOnline()"></span>
                <span class="text-sm font-medium">{{ (statusLabel()) | t }}</span>
              </div>
              @if (heartbeatAge()) {
                <p class="text-xs text-slate-500">{{ 'Останній heartbeat:' | t }} {{ (heartbeatAge()) | t }} {{ 'тому' | t }}</p>
              }
              <button (click)="runAction({action: 'self-test'})"
                      [disabled]="actioning() || isBusy()"
                      data-testid="self-test-button"
                      class="mt-3 w-full px-3 py-2 text-sm bg-blue-600 text-white rounded-lg hover:bg-blue-700 disabled:opacity-50">
                    {{ 'Самодіагностика' | t }}
              </button>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Стан оновлення' | t }}</h3>
              <dl class="text-sm space-y-1">
                <div><dt class="text-slate-500">{{ 'Бажаний стан' | t }}</dt><dd>{{ (node()!.update_state.desired_state ? nodeStatus(node()!.update_state.desired_state!) : 'Немає') | t }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Цільова версія' | t }}</dt><dd>{{ node()!.update_state.update_target_version || '—' }}</dd></div>
                <div><dt class="text-slate-500">{{ 'Rollback версія' | t }}</dt><dd>{{ node()!.update_state.rollback_target_version || '—' }}</dd></div>
              </dl>
            </div>

            <div class="bg-white rounded-xl border border-slate-200 p-5">
              <h3 class="text-sm font-medium text-slate-500 mb-3">{{ 'Видалення вузла' | t }}</h3>
              <p class="text-xs text-slate-500 mb-3">{{ 'Відклик сертифіката та видалення з реєстру.' | t }}</p>
              <button (click)="revoke()"
                      class="w-full px-3 py-2 text-sm bg-red-600 text-white rounded-lg hover:bg-red-700">
                    {{ 'Відкликати' | t }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
export class WorkerDetailComponent implements OnInit, OnDestroy {
  node = signal<NodeDetail | null>(null);
  loading = signal(true);
  error = signal<string | null>(null);
  actioning = signal(false);
  availableRoles = signal<SystemRole[]>([]);
  selectedRoles = signal<string[]>([]);
  rolesSaving = signal(false);
  allowedCapabilities = signal<string[]>([]);
  capabilitiesSaving = signal(false);
  private pollSub: Subscription | null = null;
  private editingCapabilities = false;
  private editingRoles = false;

  readonly defaultCapabilities: string[] = [
    'image_generation', 'image_upscale', 'controlnet', 'inpainting', 'video_generation',
    'video_assembly', 'text_generation', 'speech_synthesis', 'speech_recognition',
    'lora_training', 'avatar_lipsync', 'publishing', 'backup', 'snapshot', 'archive',
    'metrics', 'logs', 'alerting',
  ];

  readonly allActions: { value: NodeActionPayload['action']; label: string }[] = [
    { value: 'drain', label: 'Завершити поточну роботу' },
    { value: 'resume', label: 'Відновити роботу' },
    { value: 'quarantine', label: 'Ізолювати' },
    { value: 'unquarantine', label: 'Зняти ізоляцію' },
    { value: 'self-test', label: 'Самодіагностика' },
    { value: 'disable', label: 'Вимкнути' },
    { value: 'enable', label: 'Увімкнути' },
    { value: 'restart', label: 'Перезапустити' },
    { value: 'logs', label: 'Переглянути логи' },
    { value: 'update', label: 'Оновити' },
  ];

  constructor(
    private route: ActivatedRoute,
    private router: Router,
    private workersApi: WorkersApiService,
    private toast: ToastService,
    readonly policy: PolicyService,
  ) {}

  ngOnInit(): void {
    this.loadNode();
    this.pollSub = timer(10000, 10000).subscribe(() => this.loadNode(true));
  }

  ngOnDestroy(): void {
    this.pollSub?.unsubscribe();
  }

  nodeOutFunc = this.node;

  isOnline = computed(() => {
    const n = this.node();
    return !!n && n.status !== 'OFFLINE';
  });

  statusLabel = computed(() => {
    const n = this.node();
    if (!n) return 'Не визначено';
    return workerStatusLabel(n.status);
  });

  roleName(role: string): string { return roleLabel(role); }
  nodeStatus(status: string): string { return workerStatusLabel(status); }
  percent(value?: number | null): string { return percentLabel(value) ?? '—'; }
  capabilityBackends(): Array<{ capability: string; backend: string }> {
    return Object.entries(this.node()?.capability_backends || {}).map(([capability, backend]) => ({ capability, backend }));
  }

  heartbeatAge = computed(() => {
    const n = this.node();
    if (!n || !n.runtime) return null;
    const lastSeen = n.runtime.last_seen;
    if (!lastSeen) return null;
    const last = new Date(lastSeen);
    const now = new Date();
    const diffSec = Math.floor((now.getTime() - last.getTime()) / 1000);
    if (diffSec < 60) return diffSec + 'c';
    const diffMin = Math.floor(diffSec / 60);
    return diffMin + 'хв';
  });

  selfTestStatus = computed(() => {
    const n = this.node();
    if (!n) return null;
    const combined = n.runtime?.self_test || n.self_test;
    if (!combined || typeof combined !== 'object') return null;
    return JSON.stringify(combined, null, 2);
  });

  isBusy = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'BUSY' || !!n.current_task);
  });

  isQuarantined = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'QUARANTINED' || n.update_state?.desired_state === 'QUARANTINED');
  });

  isDisabled = computed(() => {
    const n = this.node();
    return !!n && (n.status === 'OFFLINE' && n.update_state?.desired_state === 'DISABLED');
  });

  availableActions = computed(() => {
    const n = this.node();
    if (!n) return [];
    const status = n.status;
    const desired = n.update_state?.desired_state;
    return this.allActions.filter((a: { value: NodeActionPayload['action']; label: string }) => {
      switch (a.value) {
        case 'drain': return status !== 'DRAINING' && status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'resume': return status === 'DRAINING' || status === 'UPDATING' || desired === 'DRAINING';
        case 'quarantine': return status !== 'QUARANTINED' && status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'unquarantine': return status === 'QUARANTINED' || desired === 'QUARANTINED';
        case 'self-test': return status !== 'BUSY' && status !== 'SELF_TESTING' && status !== 'OFFLINE';
        case 'disable': return status !== 'OFFLINE' && desired !== 'DISABLED';
        case 'enable': return desired === 'DISABLED';
        case 'restart': return status !== 'OFFLINE' && status !== 'UPDATING';
        case 'update': return status !== 'OFFLINE' && status !== 'UPDATING';
        case 'logs': return true;
        default: return true;
      }
    });
  });

  loadNode(background = false): void {
    this.loading.set(!background || !this.node());
    this.error.set(null);
    this.workersApi.getNode(this.route.snapshot.paramMap.get('id') || '').subscribe({
      next: (n) => {
        this.node.set(n);
        if (!this.editingCapabilities && !this.capabilitiesSaving()) {
          this.allowedCapabilities.set([...(n.allowed_capabilities ?? n.capabilities ?? [])]);
        }
        this.loading.set(false);
        if (n.role === 'core' && !this.editingRoles && !this.rolesSaving()) this.loadRoles();
      },
      error: (err) => {
        if (!background || !this.node()) this.error.set(err.message || 'Не вдалося завантажити вузол');
        this.loading.set(false);
      },
    });
  }

  knownCapabilities(): string[] {
    const current = this.node();
    const discovered = current?.detected_capabilities ?? current?.capabilities ?? [];
    const allowed = this.allowedCapabilities();
    return Array.from(new Set([...discovered, ...allowed, ...this.defaultCapabilities]));
  }

  toggleCapability(capability: string, event: Event): void {
    this.editingCapabilities = true;
    const checked = (event.target as HTMLInputElement).checked;
    this.allowedCapabilities.update(current => checked
      ? Array.from(new Set([...current, capability]))
      : current.filter(item => item !== capability));
  }

  saveCapabilities(): void {
    const current = this.node();
    if (!current || !this.policy.can('update_worker').allowed) return;
    this.capabilitiesSaving.set(true);
    this.workersApi.updateCapabilities(current.node_id, this.allowedCapabilities()).subscribe({
      next: (updated) => {
        this.editingCapabilities = false;
        this.capabilitiesSaving.set(false);
        this.node.set(updated);
        this.allowedCapabilities.set([...(updated.allowed_capabilities ?? updated.capabilities ?? [])]);
        this.toast.show('Можливості вузла оновлено', 'success');
      },
      error: (err) => {
        this.capabilitiesSaving.set(false);
        this.toast.show(err.message || 'Не вдалося оновити можливості вузла', 'error');
      },
    });
  }

  loadRoles(): void {
    this.workersApi.systemRoles().subscribe({
      next: (response: SystemRolesResponse) => {
        this.availableRoles.set(response.available_roles || []);
        if (!this.editingRoles && !this.rolesSaving()) this.selectedRoles.set(response.active_roles || []);
      },
      error: (err) => this.toast.show(err.message || 'Не вдалося завантажити ролі вузла', 'error'),
    });
  }

  toggleRole(role: string, event: Event): void {
    this.editingRoles = true;
    const checked = (event.target as HTMLInputElement).checked;
    this.selectedRoles.update(current => checked
      ? Array.from(new Set([...current, role]))
      : current.filter(item => item !== role));
  }

  saveRoles(): void {
    this.rolesSaving.set(true);
    this.workersApi.updateSystemRoles(this.selectedRoles()).subscribe({
      next: () => {
        this.editingRoles = false;
        this.rolesSaving.set(false);
        this.toast.show('Зміни ролей передано системному виконавцю', 'success');
        this.loadRoles();
      },
      error: (err) => {
        this.rolesSaving.set(false);
        this.toast.show(err.message || 'Не вдалося змінити ролі', 'error');
      },
    });
  }

  get routePrefix(): string {
    return this.router.url.startsWith('/v3') ? '/v3' : '';
  }

  runAction(action: NodeActionPayload): void {
    if (action.action === 'logs') {
      const nodeName = this.node()?.node_name;
      if (nodeName) {
        this.router.navigate([this.routePrefix + '/logs'], { queryParams: { node_name: nodeName } });
      }
      return;
    }
    this.actioning.set(true);
    this.workersApi.action(this.route.snapshot.paramMap.get('id') || '', action).subscribe({
      next: () => {
        this.actioning.set(false);
        this.toast.show('Дія застосована', 'success');
        this.loadNode();
      },
      error: (err) => {
        this.actioning.set(false);
        this.toast.show(err.message || 'Помилка виконання дії', 'error');
      },
    });
  }

  revoke(): void {
    this.actioning.set(true);
    this.workersApi.revoke(this.route.snapshot.paramMap.get('id') || '').subscribe({
      next: () => {
        this.actioning.set(false);
        this.toast.show('Вузол відкликано', 'success');
        this.router.navigate([this.routePrefix + '/workers']);
      },
      error: (err) => {
        this.actioning.set(false);
        this.toast.show(err.message || 'Помилка відкликання', 'error');
      },
    });
  }
}
