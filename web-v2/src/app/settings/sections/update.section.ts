import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, Input, OnDestroy, OnInit, ViewChild, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { SystemApiService } from '../../core/api/system.api';
import { WorkersApiService } from '../../core/api/workers.api';
import { Observable } from 'rxjs';
import { ConfirmService } from '../../core/services/confirm.service';
import { ToastService } from '../../core/services/toast.service';
import { PolicyService } from '../../core/services/policy.service';
import { UpdateStatus, UpdateReadiness, RollingStatus, Worker } from '../../core/models';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { systemStateLabel, updateStateLabel } from '../../core/presentation';
import { ModuleUpdatesComponent } from './module-updates.component';

@Directive()
export abstract class UpdateSectionController implements OnInit, OnDestroy {
  @Input() part: 'all' | 'system' | 'rolling' = 'all';
  @ViewChild(ModuleUpdatesComponent) private moduleUpdates?: ModuleUpdatesComponent;
  private progressTimer?: ReturnType<typeof setInterval>;
  updateStatus = signal<UpdateStatus | null>(null);
  readiness = signal<UpdateReadiness | null>(null);

  /** Preparation matters only when there is an update to install or one is running (20.11.2026). */
  showReadiness(): boolean {
    const status = this.updateStatus() as { state?: string; update_available?: boolean } | null;
    return !!status && (!!status.update_available
      || ['PENDING', 'RUNNING', 'CHECKING', 'DOWNLOADING', 'DRAINING', 'UPDATING'].includes(status.state || ''));
  }
  rollingStatus = signal<RollingStatus | null>(null);
  availableNodes = signal<Worker[]>([]);
  rollingTargetVersion = '';
  rollingSelectedNodes: string[] = [];
  rollingOrder: 'workers-first' | 'core-first' | 'custom' = 'workers-first';
  rollingCanary = false;
  rollingTimeoutSeconds = 600;
  startingRolling = signal(false);
  loading = signal(false);
  error = signal<string | null>(null);
  installing = signal(false);
  checkRequested = signal(false);

  private readonly workersApi = inject(WorkersApiService);

  constructor(private system: SystemApiService, private toast: ToastService, readonly policy: PolicyService, private confirm: ConfirmService) {}

  ngOnInit(): void {
    this.loadAll();
    this.progressTimer = setInterval(() => this.pollProgress(), 5_000);
  }

  ngOnDestroy(): void { clearInterval(this.progressTimer); }

  /** Лише активна операція; збій під час рестарту CORE не стирає останній відомий стан. */
  private pollProgress(): void {
    const updating = ['PENDING', 'RUNNING'].includes(this.updateStatus()?.state || '');
    const rolling = ['RUNNING', 'AWAITING_PROMOTION', 'ROLLING_BACK'].includes(this.rollingStatus()?.state || '');
    if (updating) this.system.updateStatus().subscribe({
      next: (status) => {
        this.updateStatus.set(status);
        if (status.phase === 'MAINTENANCE') this.loadReadiness();
      },
      error: () => {},
    });
    if (rolling) this.loadRolling();
  }

  /** The last finished operation was a check that found a newer release. */
  canInstall(): boolean {
    const status = this.updateStatus();
    return status?.action === 'check' && status.state === 'SUCCEEDED' && !!status.update_available;
  }

  checking(): boolean {
    const status = this.updateStatus();
    return this.checkRequested() || (status?.action === 'check' && ['PENDING', 'RUNNING'].includes(status.state || ''));
  }

  installHint(): string {
    const status = this.updateStatus();
    if (status?.action === 'check' && status.state === 'SUCCEEDED' && !status.update_available) return 'Встановлено найновішу версію';
    return 'Спершу перевірте оновлення';
  }

  checkUpdate(): void {
    this.checkRequested.set(true);
    this.moduleUpdates?.retryRecommendations(true);
    this.system.checkUpdate().subscribe({
      next: () => { this.checkRequested.set(false); this.loadAll(); },
      error: (err) => { this.checkRequested.set(false); this.toast.show(err.message, 'error'); },
    });
  }

  stateLabel(state?: string): string { return updateStateLabel(state); }

  stageLabel(message: string): string {
    const labels: Record<string, string> = {
      'Maintenance mode; waiting for active jobs': 'Підготовка до встановлення оновлення',
      'Downloading runtime images': 'Завантаження образів служб',
      'Runtime images ready': 'Образи служб готові',
      'Resuming a verified release': 'Продовження встановлення перевіреної версії',
      'The requested release is not running. Check for updates and try again.': 'Потрібна версія не запущена. Перевірте оновлення й повторіть спробу.',
      'Waiting for PostgreSQL and Redis': 'Очікування PostgreSQL і Redis',
      'Applying database migrations': 'Застосування міграцій бази даних',
      'Restarting active Vertep services': 'Перезапуск активних служб Vertep',
      'Updating host services': 'Оновлення системних служб хоста',
      'Server restarted; waiting for health checks': 'Перевірка готовності служб',
    };
    return labels[message] ?? (message || 'Очікування операції');
  }

  activityLabel(step: string): string {
    const labels: Record<string, string> = {
      Pulling: 'Отримання образу',
      Downloading: 'Завантаження шару образу',
      Extracting: 'Розпакування шару образу',
      Creating: 'Створення контейнера',
      Recreating: 'Перестворення контейнера',
      Starting: 'Запуск контейнера',
      Stopping: 'Зупинка контейнера',
      Waiting: 'Очікування контейнера',
      Started: 'Контейнер запущено',
      Pulled: 'Образ отримано',
    };
    return labels[step] ?? step;
  }

  phaseLabel(phase?: string): string { return systemStateLabel(phase); }

  loadAll(): void {
    this.loading.set(true);
    this.error.set(null);
    this.system.updateStatus().subscribe({
      next: (s) => {
        this.updateStatus.set(s);
        if (!this.rollingTargetVersion && s.available_version) {
          this.rollingTargetVersion = s.available_version;
        }
        this.loading.set(false);
        this.loadReadiness();
        this.loadRolling();
      },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
    this.workersApi.nodes().subscribe({
      next: (nodes) => this.availableNodes.set((nodes || []).filter(node => !node.revoked_at)),
      error: () => {},
    });
  }

  loadReadiness(): void { this.system.readiness().subscribe({ next: (r) => this.readiness.set(r), error: () => {} }); }
  loadRolling(): void { this.system.rollingStatus().subscribe({ next: (s) => this.rollingStatus.set(s), error: () => {} }); }

  installUpdate(): void {
    if (!this.policy.can('start_update').allowed) return;
    this.confirm.confirm({
      title: 'Запустити оновлення',
      message: 'Система перейде в режим обслуговування: нові завдання чекатимуть, сервіси буде перезапущено. Продовжити?',
    }).subscribe((ok) => {
      if (!ok) return;
      this.installing.set(true);
      this.system.installUpdate().subscribe({
        next: () => { this.installing.set(false); this.loadAll(); },
        error: (err) => { this.error.set(err.message); this.installing.set(false); },
      });
    });
  }

  private confirmRolling(title: string, message: string, action: () => Observable<unknown>): void {
    this.confirm.confirm({ title, message }).subscribe((ok) => {
      if (!ok) return;
      action().subscribe({ next: () => this.loadRolling(), error: (err) => this.error.set(err.message) });
    });
  }

  cancelRolling(): void {
    this.confirmRolling('Скасувати поетапне оновлення', 'Оновлення наступних вузлів буде зупинено. Продовжити?', () => this.system.cancelRolling());
  }
  promoteCanary(): void {
    this.confirmRolling('Підтвердити canary', 'Нову версію буде поширено на решту вузлів. Продовжити?', () => this.system.promoteCanary());
  }
  rollbackCanary(): void {
    this.confirmRolling('Відкотити canary', 'Canary-вузол повернеться до попередньої версії. Продовжити?', () => this.system.rollbackCanary());
  }
  recoverToNormal(): void {
    if (!this.policy.can('start_recovery').allowed) return;
    this.system.recoverToNormal().subscribe({ next: () => { this.policy.refresh(); this.loadAll(); }, error: (err) => this.error.set(err.message) });
  }

  toggleRollingNode(nodeId: string, event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    this.rollingSelectedNodes = checked
      ? [...new Set([...this.rollingSelectedNodes, nodeId])]
      : this.rollingSelectedNodes.filter(id => id !== nodeId);
  }

  startRollingUpdate(): void {
    const version = this.rollingTargetVersion.trim();
    if (!version || !this.rollingSelectedNodes.length || this.startingRolling() || !this.policy.can('start_update').allowed) return;
    this.confirm.confirm({
      title: 'Поетапне оновлення вузлів',
      message: `Оновити вибрані вузли (${this.rollingSelectedNodes.length}) до версії ${version}?`,
    }).subscribe((ok) => {
      if (!ok) return;
      this.startingRolling.set(true);
      this.error.set(null);
      this.system.startRolling({
        target_version: version,
        node_ids: this.rollingSelectedNodes,
        order: this.rollingOrder,
        update_timeout_seconds: Number(this.rollingTimeoutSeconds) || 600,
        canary: this.rollingCanary,
      }).subscribe({
        next: () => {
          this.startingRolling.set(false);
          this.toast.show('Поетапне оновлення запущено', 'success');
          this.loadRolling();
        },
        error: (err) => {
          this.startingRolling.set(false);
          this.error.set(err?.error?.detail || err?.message || 'Не вдалося запустити поетапне оновлення');
        },
      });
    });
  }
}

@Component({
  selector: 'app-settings-update',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, LoadingStateComponent, ErrorStateComponent, ModuleUpdatesComponent],
  template: `
    <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-update">
      <h3 class="text-lg font-semibold text-slate-900 mb-4">{{ (part === 'rolling' ? 'Поетапне оновлення вузлів' : 'Оновлення') | t }}</h3>
      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadAll()" />
      } @else if (updateStatus()) {
        @if (part !== 'rolling') {
        <div class="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-2 text-sm mb-4">
          <div class="flex justify-between py-2 border-b border-slate-100">
            <span class="text-slate-500">{{ 'Поточна версія' | t }}</span>
            <span class="font-medium text-slate-900">{{ updateStatus()!.current_version || '—' }}</span>
          </div>
          <div class="flex justify-between py-2 border-b border-slate-100">
            <span class="text-slate-500">{{ 'Доступна версія' | t }}</span>
            <span class="font-medium text-slate-900">{{ updateStatus()!.available_version || '—' }}</span>
          </div>
          <div class="flex justify-between py-2 border-b border-slate-100">
            <span class="text-slate-500">{{ 'Стан' | t }}</span>
            <span class="font-medium text-slate-900">{{ (stateLabel(updateStatus()!.state)) | t }}</span>
          </div>
          <div class="flex justify-between py-2 border-b border-slate-100">
            <span class="text-slate-500">{{ 'Фаза' | t }}</span>
            <span class="font-medium text-slate-900">{{ (phaseLabel(updateStatus()!.phase)) | t }}</span>
          </div>
          <div class="flex justify-between py-2 border-b border-slate-100">
            <span class="text-slate-500">{{ 'Оновлення' | t }}</span>
            <span class="font-medium" [class.text-emerald-600]="updateStatus()!.update_available" [class.text-slate-400]="!updateStatus()!.update_available">
              {{ (updateStatus()!.update_available ? 'Доступне' : 'Немає') | t }}
            </span>
          </div>
        </div>
        <div class="mb-4" data-testid="update-progress" role="status" aria-live="polite">
          <div class="flex justify-between text-xs text-slate-600 mb-1">
            <span>{{ 'Загальний прогрес' | t }}</span>
            <span>{{ updateStatus()!.progress || 0 }}%</span>
          </div>
          <div class="h-2 rounded-full bg-slate-200 overflow-hidden" role="progressbar"
               [attr.aria-valuenow]="updateStatus()!.progress || 0" aria-valuemin="0" aria-valuemax="100">
            <div class="h-full bg-emerald-600 transition-all" [style.width.%]="updateStatus()!.progress || 0"></div>
          </div>
          <div class="mt-2 text-sm text-slate-700" data-testid="update-stage">
            <span class="font-medium">{{ 'Поточний етап' | t }}</span>
            <p class="break-words">
              @if (updateStatus()!.state === 'RUNNING' && updateStatus()!.activity; as activity) {
                {{ activityLabel(activity.step) | t }} · {{ activity.subject }}
                @if (activity.layer_percent != null) {
                  · {{ 'Шар' | t }} {{ activity.layer_percent }}%
                  ({{ activity.layer_bytes! / 1048576 | number:'1.0-0' }} /
                  {{ activity.layer_total_bytes! / 1048576 | number:'1.0-0' }} MiB)
                }
              } @else {
                {{ stageLabel(updateStatus()!.message) | t }}
              }
            </p>
            @if (updateStatus()!.state === 'RUNNING' && updateStatus()!.updated_at) {
              <p class="text-xs text-slate-500">
                {{ 'Остання зміна статусу' | t }} · {{ updateStatus()!.updated_at | date:'HH:mm:ss' }}
              </p>
            }
          </div>
          @if (updateStatus()!.state === 'FAILED' || updateStatus()!.state === 'ROLLED_BACK') {
            <p class="mt-2 text-sm text-amber-700" data-testid="update-recovery-state">
              {{ (updateStatus()!.state === 'ROLLED_BACK' ? 'Попередню версію відновлено.' : 'Оновлення зупинено. Перевірте повідомлення та запустіть відновлення.') | t }}
            </p>
          }
        </div>
        @if (readiness() && showReadiness()) {
          <div class="mb-4 p-3 rounded-lg" [class.bg-emerald-50]="readiness()!.ready" [class.bg-amber-50]="!readiness()!.ready">
            <p class="text-sm font-medium" [class.text-emerald-700]="readiness()!.ready" [class.text-amber-700]="!readiness()!.ready">
              @if (readiness()!.ready) {
                {{ 'Підготовку до встановлення завершено' | t }}
              } @else if ((readiness()!.active_jobs || []).length || readiness()!.inflight || (readiness()!.busy_workers || []).length) {
                {{ 'Очікуємо завершення завдань' | t }}
              } @else if ((readiness()!.unacknowledged_workers || []).length) {
                {{ 'Немає завдань у виконанні. Очікуємо готовності вузлів.' | t }}
              } @else {
                {{ 'Підготовку до встановлення не завершено' | t }}
              }
            </p>
            @if (!readiness()!.ready) {
              @if (!readiness()!.queue_paused) {
                <p class="text-xs text-slate-600 mt-1">{{ 'Видачу задач ще не призупинено. Підготовка виконується під час запуску оновлення.' | t }}</p>
              }
              <p class="text-xs text-slate-600 mt-1">{{ 'Активних завдань:' | t }} {{ (readiness()!.active_jobs || []).length }}{{ ', задач у виконанні:' | t }} {{ readiness()!.inflight }}{{ ', зайнятих вузлів:' | t }} {{ (readiness()!.busy_workers || []).length }}</p>
              @if ((readiness()!.unacknowledged_workers || []).length) {
                <p class="text-xs text-slate-600 mt-1">{{ 'Очікуємо підтвердження готовності до оновлення від вузлів:' | t }} {{ readiness()!.unacknowledged_workers.join(', ') }}</p>
              }
            }
          </div>
        }
        }
        @if (rollingStatus()?.total_batches) {
          <div class="mb-4 text-sm text-slate-600">
            <p>{{ 'Поетапне оновлення:' | t }} {{ (stateLabel(rollingStatus()!.state)) | t }} ({{ rollingStatus()!.current_batch || 0 }}/{{ rollingStatus()!.total_batches || 0 }})</p>
          </div>
        }
        <div class="flex flex-wrap gap-2">
          @if (part !== 'rolling') {
          <button (click)="checkUpdate()" [disabled]="checking() || !policy.can('start_update').allowed" [title]="(policy.disabledReason('start_update') || '') | t" data-testid="update-check" class="px-3 py-1.5 text-sm border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50 disabled:cursor-not-allowed">
            {{ (checking() ? 'Перевірка...' : 'Перевірити оновлення') | t }}
          </button>
          <button (click)="installUpdate()" [disabled]="installing() || !canInstall() || !policy.can('start_update').allowed" [title]="(policy.disabledReason('start_update') || installHint()) | t" data-testid="update-install" class="px-3 py-1.5 text-sm bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50 disabled:cursor-not-allowed">
            {{ (installing() ? 'Оновлення...' : 'ОНОВИТИ') | t }}
          </button>
          }
          @if (part !== 'system' && ['RUNNING', 'AWAITING_PROMOTION', 'ROLLING_BACK'].includes(rollingStatus()?.state || '')) {
            <button (click)="cancelRolling()" data-testid="update-cancel-rolling" class="px-3 py-1.5 text-sm border border-slate-200 rounded-lg hover:bg-slate-50">{{ 'Скасувати поетапне оновлення' | t }}</button>
          }
          @if (part !== 'system' && rollingStatus()?.state === 'AWAITING_PROMOTION') {
            <button (click)="promoteCanary()" data-testid="update-promote-canary" class="px-3 py-1.5 text-sm border border-slate-200 rounded-lg hover:bg-slate-50">{{ 'Підтвердити canary' | t }}</button>
            <button (click)="rollbackCanary()" data-testid="update-rollback-canary" class="px-3 py-1.5 text-sm border border-slate-200 rounded-lg hover:bg-slate-50">{{ 'Відкотити canary' | t }}</button>
          }
          @if (part !== 'rolling') {
          <button (click)="recoverToNormal()" [disabled]="!policy.can('start_recovery').allowed" [title]="(policy.disabledReason('start_recovery') || 'Відновити нормальний стан') | t" data-testid="update-recover-normal" class="px-3 py-1.5 text-sm border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50">{{ 'Відновити нормальний стан' | t }}</button>
          }
        </div>
        @if (part !== 'system' && !['RUNNING', 'AWAITING_PROMOTION', 'ROLLING_BACK'].includes(rollingStatus()?.state || '')) {
          <details class="mt-5 border-t border-slate-200 pt-4" [open]="part === 'rolling'" data-testid="rolling-update-start">
            <summary class="cursor-pointer text-sm font-semibold text-slate-900 select-none">
              {{ 'Поетапне оновлення вузлів (Rolling Update)' | t }}
            </summary>
            <div class="mt-3 space-y-3 text-sm">
              <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
                <label class="block">
                  <span class="block text-xs text-slate-500 mb-1">{{ 'Цільова версія' | t }}</span>
                  <input type="text" [(ngModel)]="rollingTargetVersion" placeholder="1.2.3"
                         class="w-full px-3 py-1.5 border border-slate-200 rounded-lg text-sm" data-testid="rolling-target-version">
                </label>
                <label class="block">
                  <span class="block text-xs text-slate-500 mb-1">{{ 'Порядок оновлення' | t }}</span>
                  <select [(ngModel)]="rollingOrder" class="w-full px-3 py-1.5 border border-slate-200 rounded-lg text-sm" data-testid="rolling-order">
                    <option value="workers-first">{{ 'Спочатку воркери' | t }}</option>
                    <option value="core-first">{{ 'Спочатку CORE' | t }}</option>
                    <option value="custom">{{ 'Довільний порядок' | t }}</option>
                  </select>
                </label>
                <label class="block">
                  <span class="block text-xs text-slate-500 mb-1">{{ 'Таймаут вузла, с' | t }}</span>
                  <input type="number" min="60" max="86400" [(ngModel)]="rollingTimeoutSeconds"
                         class="w-full px-3 py-1.5 border border-slate-200 rounded-lg text-sm" data-testid="rolling-timeout">
                </label>
              </div>
              <div>
                <span class="block text-xs text-slate-500 mb-1">{{ 'Вузли для оновлення' | t }}</span>
                @if (availableNodes().length) {
                  <div class="flex flex-wrap gap-3">
                    @for (node of availableNodes(); track node.node_id) {
                      <label class="inline-flex items-center gap-1.5">
                        <input type="checkbox" [checked]="rollingSelectedNodes.includes(node.node_id)"
                               (change)="toggleRollingNode(node.node_id, $event)"
                               [attr.data-testid]="'rolling-node-' + node.node_id">
                        <span>{{ node.node_name || node.node_id }}</span>
                      </label>
                    }
                  </div>
                } @else {
                  <p class="text-xs text-slate-500">{{ 'Немає зареєстрованих активних вузлів.' | t }}</p>
                }
              </div>
              <label class="inline-flex items-center gap-2">
                <input type="checkbox" [(ngModel)]="rollingCanary" data-testid="rolling-canary">
                <span>{{ 'Canary-режим (перевірка на першому вузлі)' | t }}</span>
              </label>
              <div>
                <button type="button" (click)="startRollingUpdate()"
                        [disabled]="!policy.can('start_update').allowed || !rollingTargetVersion.trim() || !rollingSelectedNodes.length || startingRolling()"
                        class="px-3 py-1.5 text-sm bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50"
                        data-testid="update-start-rolling">
                  {{ (startingRolling() ? 'Запуск...' : 'Запустити поетапне оновлення') | t }}
                </button>
              </div>
            </div>
          </details>
        }
      }
      @if (part !== 'rolling') {
        <app-module-updates class="block mt-6 border-t border-slate-200 pt-4" />
      }
    </div>
  `,
})
export class UpdateSectionComponent extends UpdateSectionController {}

@Component({
  selector: "app-mc-settings-update",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule, LoadingStateComponent, ErrorStateComponent, ModuleUpdatesComponent],
  templateUrl: "../../mc/settings/update.component.html",
})
export class McUpdateSectionComponent extends UpdateSectionController {}
