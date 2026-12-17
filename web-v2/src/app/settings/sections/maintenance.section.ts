import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { Component, Directive, Input, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import {
  MaintenanceCleanupResult,
  ModuleArchiveItem,
  ModuleAuditEvent,
  SystemApiService,
  SystemSelfTestResult,
} from '../../core/api/system.api';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { ToastService } from '../../core/services/toast.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

@Directive()
export abstract class MaintenanceSectionController implements OnInit {
  @Input() part: 'all' | 'cleanup' | 'self-test' | 'restart' | 'archives' = 'all';
  private readonly systemApi = inject(SystemApiService);
  private readonly confirm = inject(ConfirmService);
  private readonly policy = inject(PolicyService);
  private readonly toast = inject(ToastService);

  retentionDays = 30;
  readonly cleanupBusy = signal(false);
  readonly cleanupError = signal<string | null>(null);
  readonly cleanupResult = signal<MaintenanceCleanupResult | null>(null);

  readonly testRunning = signal(false);
  readonly testError = signal<string | null>(null);
  readonly testResult = signal<SystemSelfTestResult | null>(null);

  readonly restarting = signal(false);
  readonly restartError = signal<string | null>(null);

  readonly archives = signal<ModuleArchiveItem[]>([]);
  readonly archivesError = signal<string | null>(null);
  readonly restoringArchive = signal<string | null>(null);

  readonly auditEvents = signal<ModuleAuditEvent[]>([]);
  readonly auditLoaded = signal(false);
  readonly auditLoading = signal(false);
  readonly auditError = signal<string | null>(null);

  readonly canManageSettings = computed(() => this.policy.can('update_settings').allowed);
  readonly canStartUpdate = computed(() => this.policy.can('start_update').allowed);

  readonly testChecks = computed(() => {
    const checks = this.testResult()?.checks || {};
    return Object.entries(checks).map(([key, val]) => ({
      key,
      ok: Array.isArray(val) ? val[0] : null,
      detail: Array.isArray(val) ? val[1] : String(val ?? ''),
    }));
  });

  ngOnInit(): void {
    if (this.part === 'all' || this.part === 'archives') this.loadArchives();
  }

  runCleanup(dryRun: boolean): void {
    if (!this.canManageSettings() || this.cleanupBusy()) return;
    this.cleanupBusy.set(true);
    this.cleanupError.set(null);
    this.systemApi.maintenanceCleanup(dryRun, Number(this.retentionDays) || 30).subscribe({
      next: (res) => {
        this.cleanupBusy.set(false);
        this.cleanupResult.set(res);
        if (!dryRun) this.toast.show('Очищення системи завершено', 'success');
      },
      error: (err) => {
        this.cleanupBusy.set(false);
        this.cleanupError.set(err?.error?.detail || err?.message || 'Не вдалося виконати очищення');
      },
    });
  }

  confirmCleanup(): void {
    if (!this.canManageSettings() || this.cleanupBusy()) return;
    this.confirm.confirm({
      title: 'Очищення системи',
      message: `Видалити застарілі завершені завдання (старші ${Number(this.retentionDays) || 30} дн.) та тимчасові файли?`,
    }).subscribe((ok) => {
      if (ok) this.runCleanup(false);
    });
  }

  runTest(scope: 'quick' | 'full'): void {
    if (this.testRunning()) return;
    this.testRunning.set(true);
    this.testError.set(null);
    this.systemApi.runSystemTest(scope).subscribe({
      next: (res) => {
        this.testRunning.set(false);
        this.testResult.set(res);
      },
      error: (err) => {
        this.testRunning.set(false);
        this.testError.set(err?.error?.detail || err?.message || 'Не вдалося виконати самоперевірку');
      },
    });
  }

  restartCore(): void {
    if (!this.canStartUpdate() || this.restarting()) return;
    this.confirm.confirm({
      title: 'Перезапуск CORE',
      message: 'Службу CORE буде перезапущено. Продовжити?',
    }).subscribe((ok) => {
      if (!ok) return;
      this.restarting.set(true);
      this.restartError.set(null);
      this.systemApi.restart().subscribe({
        next: () => {
          this.restarting.set(false);
          this.toast.show('Запит на перезапуск CORE надіслано', 'success');
        },
        error: (err) => {
          this.restarting.set(false);
          this.restartError.set(err?.error?.detail || err?.message || 'Не вдалося перезапустити CORE');
        },
      });
    });
  }

  loadArchives(): void {
    this.archivesError.set(null);
    this.systemApi.moduleArchives().subscribe({
      next: (resp) => this.archives.set(resp.archives || []),
      error: (err) => this.archivesError.set(err?.error?.detail || err?.message || 'Архіви модулів недоступні'),
    });
  }

  restoreArchive(name: string): void {
    if (!this.canManageSettings() || this.restoringArchive()) return;
    this.confirm.confirm({
      title: 'Відновити модуль з архіву',
      message: `Відновити модуль з архіву ${name}?`,
    }).subscribe((ok) => {
      if (!ok) return;
      this.restoringArchive.set(name);
      this.systemApi.restoreModuleArchive(name).subscribe({
        next: () => {
          this.restoringArchive.set(null);
          this.toast.show('Модуль відновлено з архіву', 'success');
          this.loadArchives();
        },
        error: (err) => {
          this.restoringArchive.set(null);
          this.toast.show(err?.error?.detail || err?.message || 'Не вдалося відновити архів', 'error');
        },
      });
    });
  }

  loadAudit(): void {
    if (this.auditLoading()) return;
    this.auditLoading.set(true);
    this.auditError.set(null);
    this.systemApi.moduleAudit().subscribe({
      next: (resp) => {
        this.auditLoading.set(false);
        this.auditLoaded.set(true);
        const items = [...(resp.events || [])].reverse().slice(0, 50);
        this.auditEvents.set(items);
      },
      error: (err) => {
        this.auditLoading.set(false);
        this.auditError.set(err?.error?.detail || err?.message || 'Не вдалося завантажити аудит модулів');
      },
    });
  }

  formatBytes(bytes: number): string {
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  encodeUri(name: string): string {
    return encodeURIComponent(name);
  }
}

@Component({
  selector: 'app-settings-maintenance',
  standalone: true,
  imports: [CommonModule, FormsModule, TPipe, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="space-y-6" data-testid="settings-maintenance">
      <!-- 1. Очищення системи -->
      @if (part === 'all' || part === 'cleanup') {
      <section class="bg-white rounded-xl border border-slate-200 p-5" data-testid="maintenance-cleanup">
        <h3 class="text-lg font-semibold mb-1">{{ 'Очищення системи' | t }}</h3>
        <p class="text-sm text-slate-500 mb-4">{{ 'Видалення застарілих завершених завдань і залишків тимчасових файлів (.tmp / .part).' | t }}</p>
        <div class="flex flex-wrap items-end gap-3 mb-3">
          <label class="text-sm text-slate-700">
            <span class="block text-xs text-slate-500 mb-1">{{ 'Термін зберігання завершених завдань, днів' | t }}</span>
            <input type="number" min="1" max="3650" step="1" [(ngModel)]="retentionDays"
                   [disabled]="!canManageSettings() || cleanupBusy()"
                   class="w-36 px-3 py-1.5 border border-slate-200 rounded-lg text-sm" data-testid="cleanup-retention-days">
          </label>
          <button type="button" (click)="runCleanup(true)"
                  [disabled]="!canManageSettings() || cleanupBusy()"
                  class="px-3 py-1.5 border border-slate-200 rounded-lg text-sm hover:bg-slate-50 disabled:opacity-50"
                  data-testid="cleanup-dry-run">
            {{ 'Перевірити (dry-run)' | t }}
          </button>
          <button type="button" (click)="confirmCleanup()"
                  [disabled]="!canManageSettings() || cleanupBusy()"
                  class="px-3 py-1.5 bg-red-600 text-white rounded-lg text-sm hover:bg-red-700 disabled:opacity-50"
                  data-testid="cleanup-execute">
            {{ 'Виконати очищення' | t }}
          </button>
        </div>
        @if (cleanupError()) {
          <p class="text-sm text-red-600" data-testid="cleanup-error">{{ cleanupError()! | t }}</p>
        }
        @if (cleanupResult(); as res) {
          <div class="mt-2 rounded-lg bg-slate-50 border border-slate-200 p-3 text-sm space-y-1" data-testid="cleanup-result">
            <p class="font-medium text-slate-800">
              {{ (res.dry_run ? 'Попередній перегляд (без видалення)' : 'Очищення виконано') | t }}
            </p>
            <p class="text-slate-600">{{ 'Завершених завдань до очищення:' | t }} {{ res.count }} ({{ 'термін' | t }}: {{ res.retention_days }} {{ 'дн.' | t }})</p>
            <p class="text-slate-600">{{ 'Тимчасових файлів:' | t }} {{ res.temporary_files?.length ?? 0 }}</p>
          </div>
        }
      </section>
      }

      <!-- 2. Системна самоперевірка -->
      @if (part === 'all' || part === 'self-test') {
      <section class="bg-white rounded-xl border border-slate-200 p-5" data-testid="maintenance-self-test">
        <h3 class="text-lg font-semibold mb-1">{{ 'Системна самоперевірка' | t }}</h3>
        <p class="text-sm text-slate-500 mb-4">{{ 'Швидка перевірка CORE, PostgreSQL, Redis і сховища, або повна перевірка з вузлами, сертифікатами й провайдерами.' | t }}</p>
        <div class="flex flex-wrap gap-2 mb-3">
          <button type="button" (click)="runTest('quick')"
                  [disabled]="testRunning()"
                  class="px-3 py-1.5 border border-slate-200 rounded-lg text-sm hover:bg-slate-50 disabled:opacity-50"
                  data-testid="system-test-quick">
            {{ 'Швидка перевірка' | t }}
          </button>
          <button type="button" (click)="runTest('full')"
                  [disabled]="testRunning()"
                  class="px-3 py-1.5 bg-emerald-600 text-white rounded-lg text-sm hover:bg-emerald-700 disabled:opacity-50"
                  data-testid="system-test-full">
            {{ 'Повна перевірка' | t }}
          </button>
        </div>
        @if (testRunning()) {
          <app-loading-state />
        }
        @if (testError()) {
          <app-error-state [message]="testError()!" [showRetry]="false" />
        }
        @if (testResult(); as tr) {
          <div class="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm space-y-3" data-testid="system-test-result">
            <div class="flex flex-wrap items-center gap-3">
              <span class="font-semibold">{{ 'Результат:' | t }}</span>
              <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                    [class.bg-emerald-100]="tr.result === 'HEALTHY' || tr.result === 'OK'"
                    [class.text-emerald-800]="tr.result === 'HEALTHY' || tr.result === 'OK'"
                    [class.bg-red-100]="tr.result !== 'HEALTHY' && tr.result !== 'OK'"
                    [class.text-red-800]="tr.result !== 'HEALTHY' && tr.result !== 'OK'">
                {{ tr.result }}
              </span>
              <span class="text-xs text-slate-500">{{ tr.scope === 'full' ? ('Повна' | t) : ('Швидка' | t) }}</span>
            </div>
            @if (testChecks().length) {
              <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
                @for (item of testChecks(); track item.key) {
                  <div class="flex items-center justify-between bg-white rounded border border-slate-200 px-3 py-2 text-xs">
                    <span class="font-medium text-slate-700">{{ item.key }}</span>
                    <span [class.text-emerald-700]="item.ok === true" [class.text-red-700]="item.ok === false" [class.text-slate-500]="item.ok === null">
                      {{ item.detail || (item.ok === true ? 'OK' : item.ok === false ? 'FAIL' : '—') }}
                    </span>
                  </div>
                }
              </div>
            }
            @if (tr.scope === 'full') {
              <div class="grid grid-cols-1 md:grid-cols-3 gap-2 text-xs text-slate-600">
                @if (tr.nodes) {
                  <div class="bg-white rounded border border-slate-200 p-2">
                    <span class="font-semibold block text-slate-800">{{ 'Вузли:' | t }} {{ tr.nodes?.length ?? 0 }}</span>
                  </div>
                }
                @if (tr.certificates; as certs) {
                  <div class="bg-white rounded border border-slate-200 p-2">
                    <span class="font-semibold block text-slate-800">{{ 'Сертифікати:' | t }} {{ certs.total ?? 0 }}</span>
                    <span>{{ 'Прострочено:' | t }} {{ certs.expired ?? 0 }} · {{ 'Спливає:' | t }} {{ certs.expiring_soon ?? 0 }}</span>
                  </div>
                }
                @if (tr.storage; as st) {
                  <div class="bg-white rounded border border-slate-200 p-2">
                    <span class="font-semibold block text-slate-800">{{ 'Сховище:' | t }} {{ (st.writable ? 'Доступне для запису' : 'Помилка запису') | t }}</span>
                    @if (st.path) { <span class="font-mono break-all">{{ st.path }}</span> }
                  </div>
                }
                @if (tr.task_results; as tasks) {
                  <div class="bg-white rounded border border-slate-200 p-2">
                    <span class="font-semibold block text-slate-800">{{ 'Задачі:' | t }}</span>
                    <span>{{ 'Завершено:' | t }} {{ tasks.completed ?? 0 }} · {{ 'З помилкою:' | t }} {{ tasks.failed ?? 0 }} · {{ 'В очікуванні:' | t }} {{ tasks.pending ?? 0 }}</span>
                  </div>
                }
              </div>
            }
          </div>
        }
      </section>
      }

      <!-- 3. Перезапуск CORE -->
      @if (part === 'all' || part === 'restart') {
      <section class="bg-white rounded-xl border border-slate-200 p-5" data-testid="maintenance-restart">
        <h3 class="text-lg font-semibold mb-1">{{ 'Перезапуск CORE' | t }}</h3>
        <p class="text-sm text-slate-500 mb-4">{{ 'Запит на перезапуск служби CORE через агента керування без втрати даних.' | t }}</p>
        @if (restartError()) {
          <p class="text-sm text-red-600 mb-2" data-testid="core-restart-error">{{ restartError()! | t }}</p>
        }
        <button type="button" (click)="restartCore()"
                [disabled]="!canStartUpdate() || restarting()"
                class="px-3 py-1.5 border border-amber-300 text-amber-800 bg-amber-50 rounded-lg text-sm hover:bg-amber-100 disabled:opacity-50"
                data-testid="core-restart-button">
          {{ (restarting() ? 'Перезапуск...' : 'Перезапустити CORE') | t }}
        </button>
      </section>
      }

      <!-- 4. Архіви та аудит модулів -->
      @if (part === 'all' || part === 'archives') {
      <section class="bg-white rounded-xl border border-slate-200 p-5 space-y-4" data-testid="maintenance-module-archives">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 class="text-lg font-semibold">{{ 'Архіви та аудит модулів' | t }}</h3>
            <p class="text-sm text-slate-500">{{ 'Архіви модулів, збережені під час видалення, та журнал подій платформи модулів.' | t }}</p>
          </div>
          <button type="button" (click)="loadArchives()" class="px-3 py-1.5 border border-slate-200 rounded-lg text-sm hover:bg-slate-50">
            {{ 'Оновити архіви' | t }}
          </button>
        </div>

        @if (archivesError()) {
          <p class="text-sm text-amber-700" data-testid="module-archives-error">{{ archivesError()! | t }}</p>
        } @else if (!archives().length) {
          <p class="text-sm text-slate-500">{{ 'Збережених архівів модулів немає.' | t }}</p>
        } @else {
          <table class="w-full text-sm">
            <thead>
              <tr class="text-left text-slate-500">
                <th class="py-1">{{ 'Архів' | t }}</th>
                <th>{{ 'Розмір' | t }}</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              @for (item of archives(); track item.name) {
                <tr class="border-t border-slate-100" [attr.data-testid]="'module-archive-' + item.name">
                  <td class="py-2 font-mono text-xs">{{ item.name }}</td>
                  <td class="text-xs text-slate-600">{{ formatBytes(item.size) }}</td>
                  <td class="text-right whitespace-nowrap space-x-3">
                    <a [href]="'/api/nodes/module-registry/archives/' + encodeUri(item.name)"
                       [attr.download]="item.name"
                       class="text-xs text-blue-700 hover:underline">{{ 'Завантажити' | t }}</a>
                    <button type="button" (click)="restoreArchive(item.name)"
                            [disabled]="!canManageSettings() || restoringArchive() === item.name"
                            class="text-xs text-emerald-700 hover:underline disabled:opacity-50"
                            [attr.data-testid]="'restore-archive-' + item.name">
                      {{ 'Відновити' | t }}
                    </button>
                  </td>
                </tr>
              }
            </tbody>
          </table>
        }

        <div class="border-t border-slate-100 pt-4">
          <div class="flex items-center justify-between gap-2 mb-2">
            <h4 class="text-sm font-semibold text-slate-900">{{ 'Журнал аудиту модулів' | t }}</h4>
            <button type="button" (click)="loadAudit()" [disabled]="auditLoading()"
                    class="px-3 py-1 border border-slate-200 rounded text-xs hover:bg-slate-50 disabled:opacity-50"
                    data-testid="module-audit-load">
              {{ (auditLoaded() ? 'Оновити' : 'Завантажити аудит') | t }}
            </button>
          </div>
          @if (auditError()) {
            <p class="text-xs text-red-600">{{ auditError()! | t }}</p>
          }
          @if (auditLoaded()) {
            @if (!auditEvents().length) {
              <p class="text-xs text-slate-500">{{ 'Записів аудиту модулів ще немає.' | t }}</p>
            } @else {
              <div class="max-h-64 overflow-y-auto border border-slate-100 rounded-lg divide-y divide-slate-100 text-xs" data-testid="module-audit-list">
                @for (ev of auditEvents(); track $index) {
                  <div class="px-3 py-2 flex flex-wrap gap-x-3 gap-y-1">
                    <span class="text-slate-400 font-mono">{{ ev.timestamp || '—' }}</span>
                    <span class="font-medium text-slate-800">{{ ev.action || '—' }}</span>
                    @if (ev.outcome) {
                      <span [class.text-emerald-700]="ev.outcome === 'allowed'" [class.text-red-700]="ev.outcome !== 'allowed'">{{ ev.outcome }}</span>
                    }
                    @if (ev.module || ev.archive) { <span class="font-mono text-slate-600">{{ ev.module || ev.archive }}</span> }
                    @if (ev.actor) { <span class="text-slate-500">{{ ev.actor }}</span> }
                    @if (ev.reason) { <span class="text-amber-700">{{ ev.reason }}</span> }
                  </div>
                }
              </div>
            }
          }
        </div>
      </section>
      }
    </div>
  `,
})
export class MaintenanceSectionComponent extends MaintenanceSectionController {}

@Component({
  selector: "app-mc-settings-maintenance",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [CommonModule, FormsModule, TPipe, LoadingStateComponent, ErrorStateComponent],
  templateUrl: "../../mc/settings/maintenance.component.html",
})
export class McMaintenanceSectionComponent extends MaintenanceSectionController {}
