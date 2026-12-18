import { TPipe } from '../../core/i18n/t.pipe';
import { ChangeDetectorRef, Component, OnInit, OnDestroy, signal } from '@angular/core';
import { Subscription, timer } from 'rxjs';
import { CommonModule } from '@angular/common';
import { WorkersApiService } from '../../core/api/workers.api';
import { ToastService } from '../../core/services/toast.service';
import { SystemModule, SystemModulesResponse } from '../../core/models';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { runtimeProblems, runtimeStatusLabel } from '../../core/presentation';

@Component({
  selector: 'app-settings-module-runtime',
  standalone: true,
  imports: [TPipe, CommonModule, LoadingStateComponent, ErrorStateComponent],
  template: `<div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-module-runtime"><h3 class="text-lg font-semibold mb-4">{{ 'Модулі вузла' | t }}</h3><app-loading-state *ngIf="loading()" /><app-error-state *ngIf="error()" [message]="error()!" /><div *ngIf="modulesResponse"><p class="mb-3 text-sm text-slate-600">{{ 'Застосовані локальні модулі:' | t }} {{ (activeModules.length ? activeModules.join(', ') : 'не налаштовано') | t }}</p><div class="mb-4" data-testid="module-runtime-status-list"><div class="text-sm font-medium text-slate-700 mb-2">{{ 'Стан модулів' | t }}</div><div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4"><div *ngFor="let module of allModules" class="border border-slate-200 rounded-xl p-4 text-sm text-slate-600"><label class="flex items-center gap-2 font-semibold text-slate-900 mb-2"><input type="checkbox" [disabled]="operationPending() || saving()" [checked]="selectedModules.includes(module.id)" (change)="toggleModule(module.id, $event)">{{ (module.label) | t }}</label><span [attr.data-testid]="'module-status-' + module.id" [class]="tileClass(module)">{{ (tileText(module)) | t }}</span><ul *ngIf="module.runtime_status === 'DEGRADED' && problems(module.runtime_evidence).length" class="mt-1 text-xs text-amber-700 list-disc pl-5" [attr.data-testid]="'module-problems-' + module.id"><li *ngFor="let problem of problems(module.runtime_evidence)">{{ problem.label | t }} {{ problem.detail }}</li></ul><p *ngIf="!activeModules.includes(module.id) && module.runtime_evidence?.nodes?.length" class="text-xs text-slate-500">{{ 'Стан віддалених вузлів; локально модуль вимкнений' | t }}: {{ statusText(module.runtime_status) | t }}</p><span *ngIf="module.runtime_evidence?.nodes?.length" class="text-xs text-slate-400">{{ 'вузлів:' | t }} {{ module.runtime_evidence!.nodes!.length }}</span></div></div></div><p role="status" data-testid="deployment-state" class="text-sm mt-3">{{ deploymentText() | t }}</p><p *ngIf="modulesResponse.deployment?.['message']" class="text-amber-700">{{ modulesResponse.deployment!['message'] | t }}</p><p *ngIf="modulesResponse.deployment?.error" class="text-red-700" data-testid="deployment-error">{{ 'Помилка застосування модулів' | t }}: {{ modulesResponse.deployment!.error }}</p><p *ngIf="hasChanges()" class="mt-4 text-sm text-amber-700" data-testid="modules-unsaved">{{ 'Є незбережені зміни: натисніть «Зберегти модулі»' | t }}</p><p *ngIf="saveMessage()" role="status" class="mt-4 text-sm text-slate-600" data-testid="modules-save-message">{{ saveMessage()! | t }}</p><button (click)="saveModules()" [disabled]="saving() || operationPending()" [class.ring-2]="hasChanges()" [class.ring-amber-400]="hasChanges()" class="mt-4 block px-3 py-1.5 text-sm bg-emerald-600 text-white rounded-lg disabled:opacity-50" data-testid="modules-save-button">{{ (saving() ? 'Збереження...' : 'Зберегти модулі') | t }}</button></div></div>`,
})
export class ModulesSectionComponent implements OnInit, OnDestroy {
  private poll?: Subscription;
  private fetching = false;
  allModules: SystemModule[] = [];
  selectedModules: string[] = [];
  /** Modules the server runs now. */
  activeModules: string[] = [];
  /** Modules already sent to the system executor but not yet applied. */
  requestedModules: string[] | null = null;
  modulesResponse: SystemModulesResponse | null = null;
  loading = signal(false);
  error = signal<string | null>(null);
  saving = signal(false);
  saveMessage = signal<string | null>(null);
  saveState = signal<string | null>(null);

  constructor(private workersApi: WorkersApiService, private toast: ToastService, private changeDetector: ChangeDetectorRef) {}

  ngOnInit(): void { this.poll = timer(0, 3000).subscribe(() => this.loadModules()); }
  ngOnDestroy(): void { this.poll?.unsubscribe(); }
  operationPending(): boolean { return !!this.modulesResponse?.queued || ['QUEUED', 'APPLYING'].includes(this.modulesResponse?.deployment?.state || '') || this.requestedModules !== null; }
  deploymentText(): string {
    const state = this.modulesResponse?.deployment?.state;
    if (this.modulesResponse?.deployment?.['stalled']) return 'Потрібна перевірка системного виконавця';
    if (state === 'FAILED') return 'Застосування не вдалося';
    if (state === 'SUCCEEDED') return 'Локальне розгортання застосовано; готовність показано окремо';
    const phase = this.modulesResponse?.deployment?.['phase'] as string;
    return ({ QUEUED: 'Очікує системного виконавця', PREPARING: 'Підготовка розгортання', PULLING: 'Завантаження служб', STARTING: 'Запуск служб', VERIFYING: 'Перевірка готовності служб', STOPPING: 'Вимкнення зайвих служб' } as Record<string, string>)[phase] || (this.operationPending() ? 'Застосовується…' : '');
  }

  loadModules(): void {
    if (this.fetching) return;
    this.fetching = true;
    this.loading.set(!this.modulesResponse);
    this.error.set(null);
    this.workersApi.systemModules().subscribe({
      next: (resp) => {
        const dirty = this.hasChanges();
        this.modulesResponse = resp;
        this.allModules = resp.available_modules || [];
        this.activeModules = resp.active_modules || [];
        if (resp.requested_modules !== undefined) this.requestedModules = resp.requested_modules;
        if (['FAILED', 'SUCCEEDED'].includes(resp.deployment?.state || '') && !resp.queued) this.requestedModules = null;
        if (this.requestedModules && sameModules(this.requestedModules, this.activeModules)) this.requestedModules = null;
        if (!dirty || this.requestedModules || resp.deployment?.state === 'FAILED') this.selectedModules = [...(this.requestedModules ?? this.activeModules)];
        this.fetching = false;
        this.loading.set(false);
        this.changeDetector.markForCheck();
      },
      error: (err) => { this.fetching = false; this.error.set(err.message); this.loading.set(false); },
    });
  }

  moduleStatus(moduleId: string): string {
    return this.modulesResponse?.module_status?.[moduleId]
      || this.allModules.find((module) => module.id === moduleId)?.runtime_status
      || 'UNKNOWN';
  }

  statusText(status?: string): string { return runtimeStatusLabel(status); }

  problems = runtimeProblems;

  /** A module that is neither selected here nor enrolled elsewhere has nothing to measure. */
  moduleStatusText(moduleId: string): string {
    const status = this.moduleStatus(moduleId);
    return status === 'UNKNOWN' && !this.selectedModules.includes(moduleId) ? 'Не вибрано' : this.statusText(status);
  }

  /** What a tile says: a pending choice first, then the saved request, then the measured state. */
  tileText(module: SystemModule): string {
    const selected = this.selectedModules.includes(module.id);
    const saved = (this.requestedModules ?? this.activeModules).includes(module.id);
    if (selected !== saved) return selected ? 'Буде увімкнено після збереження' : 'Буде вимкнено після збереження';
    if (this.requestedModules && this.requestedModules.includes(module.id) !== this.activeModules.includes(module.id)) {
      return 'Застосовується…';
    }
    if (!this.activeModules.includes(module.id)) return 'Локально вимкнено';
    return this.statusText(module.runtime_status || 'UNKNOWN');
  }

  tileClass(module: SystemModule): string {
    const text = this.tileText(module);
    if (text !== this.statusText(module.runtime_status || 'UNKNOWN') && text !== 'Не вибрано') return 'text-amber-700 font-medium';
    return this.statusClass(module.runtime_status);
  }

  hasChanges(): boolean {
    return !sameModules(this.selectedModules, this.requestedModules ?? this.activeModules);
  }

  statusClass(status?: string): string {
    switch (status) {
      case 'READY': return 'text-emerald-700 font-medium';
      case 'DEGRADED': return 'text-amber-700 font-medium';
      case 'OFFLINE':
      case 'REVOKED': return 'text-red-700 font-medium';
      default: return 'text-slate-500';
    }
  }

  toggleModule(moduleId: string, event: Event): void {    const checked = (event.target as HTMLInputElement).checked;
    this.selectedModules = checked
      ? [...new Set([...this.selectedModules, moduleId])]
      : this.selectedModules.filter(r => r !== moduleId);
  }

  saveModules(): void {
    if (this.saving() || this.operationPending()) return;
    this.saving.set(true);
    this.saveMessage.set(null);
    this.workersApi.updateSystemModules(this.selectedModules).subscribe({
      next: (resp) => {
        this.saving.set(false);
        this.requestedModules = resp.state === 'QUEUED' ? [...(resp.requested_modules ?? this.selectedModules)] : null;
        this.saveMessage.set(resp.message || null);
        this.toast.show(resp.state === 'QUEUED' ? 'Модулі збережено; зміни застосовуються' : 'Модулі збережено', 'success');
        this.loadModules();
      },
      error: (err) => { this.saving.set(false); this.toast.show(err.message || 'Помилка', 'error'); },
    });
  }
}

function sameModules(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every(module => right.includes(module));
}
