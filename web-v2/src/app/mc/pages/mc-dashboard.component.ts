import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { I18nService } from '../../core/i18n/i18n.service';
import { ChangeDetectorRef, Component, inject, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { Router, RouterModule } from '@angular/router';
import { SystemApiService } from '../../core/api/system.api';
import { WorkersApiService } from '../../core/api/workers.api';
import { JobsApiService } from '../../core/api/jobs.api';
import { Worker, Job } from '../../core/models';
import { roleLabel, computeJobStatistics } from '../../core/presentation';

const ONLINE = ['READY', 'ONLINE', 'FREE'];
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { RemoteState } from '../../core/state/remote-state';

function gigabytes(bytes: number, locale: string): string {
  const value = bytes / 1024 ** 3;
  const digits = value < 10 ? 1 : 0;
  return `${value.toLocaleString(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits })} GB`;
}

function usedOfBytes(locale: string, used?: number, total?: number): string | null {
  return used == null || !total ? null : `${gigabytes(used, locale)} | ${gigabytes(total, locale)}`;
}

function usedOfCores(used?: number, total?: number): string | null {
  return used == null || !total ? null : `${used} | ${total} CPU`;
}

@Component({
  selector: 'app-mc-dashboard',
  standalone: true,
  imports: [TPipe, CommonModule, RouterModule, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="dashboard-content space-y-6" data-testid="dashboard">
      @if (dashboardState.loading()) {
        <app-loading-state />
      } @else if (dashboardState.failed()) {
        <app-error-state [message]="dashboardState.error()!" (retry)="loadData()" />
      } @else {
        <div class="dashboard-metrics grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <div class="dashboard-metric dashboard-metric-success bg-card rounded-xl border border-border p-5" data-testid="stat-workers">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Воркери' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(onlineWorkers) | t }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'У мережі' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 bg-accent rounded-lg flex items-center justify-center text-primary">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0z"/></svg>
              </div>
            </div>
          </div>
          <a [routerLink]="jobsPath" [queryParams]="{group:'active'}" aria-label="{{ 'Відкрити активні завдання' | t }}" class="block dashboard-metric dashboard-metric-info bg-card rounded-xl border border-border p-5 hover:border-primary" data-testid="stat-active-jobs">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Активні завдання' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(activeJobs) | t }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'В процесі' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 bg-accent rounded-lg flex items-center justify-center text-primary">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z"/></svg>
              </div>
            </div>
          </a>
          <a [routerLink]="jobsPath" [queryParams]="{group:'queued'}" aria-label="{{ 'Відкрити завдання у черзі' | t }}" class="block dashboard-metric dashboard-metric-warning bg-card rounded-xl border border-border p-5 hover:border-primary" data-testid="stat-queued-jobs">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Завдань у черзі' | t }}</p>
                <p class="text-2xl font-semibold text-foreground mt-1">{{ metric(queuedJobs) | t }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ 'Очікують' | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 bg-accent rounded-lg flex items-center justify-center text-primary">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
              </div>
            </div>
          </a>
          <div class="dashboard-metric dashboard-metric-success bg-card rounded-xl border border-border p-5" data-testid="stat-system-state">
            <div class="dashboard-metric-body flex items-center justify-between">
              <div>
                <p class="text-sm text-muted-foreground">{{ 'Стан системи' | t }}</p>
                <p class="text-2xl font-semibold text-primary mt-1">{{ (systemStateLabel) | t }}</p>
                <p class="text-xs text-muted-foreground mt-1">{{ (systemReason) | t }}</p>
              </div>
              <div class="dashboard-metric-icon w-12 h-12 bg-accent rounded-lg flex items-center justify-center text-primary">
                <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
              </div>
            </div>
          </div>
        </div>

        <div class="dashboard-panels grid grid-cols-1 lg:grid-cols-2 gap-6">
          <div class="bg-card rounded-xl border border-border p-5">
            <h3 class="text-lg font-semibold text-foreground mb-4">{{ 'Архітектура системи' | t }}</h3>
            <div class="space-y-2" data-testid="architecture">
              <div class="flex items-center">
                <span class="px-3 py-1.5 bg-primary text-primary-foreground rounded-lg font-semibold text-sm">CORE</span>
                <span class="ml-2 text-sm text-muted-foreground">{{ coreModules.join(' / ') || 'Base' }}</span>
              </div>
              @if (architectureItems.length > 0) {
                <div class="ml-4 space-y-1 border-l-2 border-border pl-4">
                  @for (item of architectureItems; track item.role) {
                    <div class="flex items-center text-sm">
                      <span class="w-2 h-2 rounded-full bg-emerald-400 mr-2"></span>
                      <span class="text-slate-700">{{ (item.label) | t }}</span>
                      @if (item.capabilities.length > 0) {
                        <span class="ml-2 text-xs text-muted-foreground">({{ item.capabilities.slice(0, 3).join(', ') }}{{ item.capabilities.length > 3 ? '...' : '' }})</span>
                      }
                      <span class="ml-auto text-primary font-medium">{{ item.count }}</span>
                    </div>
                  }
                </div>
              } @else {
                <p class="text-sm text-muted-foreground ml-4">{{ 'Немає підключених вузлів' | t }}</p>
              }
            </div>
          </div>
          <div class="bg-card rounded-xl border border-border p-5">
            <h3 class="text-lg font-semibold text-foreground mb-4">{{ 'Статуси завдань' | t }}</h3>
            <div class="grid grid-cols-2 gap-4" data-testid="job-statuses">
              <div class="text-center">
                <div class="text-3xl font-bold text-primary">{{ metric(statusCounts['inProgress']) | t }}</div>
                <div class="text-sm text-muted-foreground">{{ 'В процесі' | t }}</div>
              </div>
              <div class="text-center">
                <div class="text-3xl font-bold text-primary">{{ metric(statusCounts['queued']) | t }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Очікують' | t }}</div>
              </div>
              <div class="text-center">
                <div class="text-3xl font-bold text-primary">{{ metric(statusCounts['completed']) | t }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Завершено' | t }}</div>
              </div>
              <div class="text-center">
                <div class="text-3xl font-bold text-destructive">{{ metric(statusCounts['failed']) | t }}</div>
                <div class="text-sm text-muted-foreground">{{ 'Помилки' | t }}</div>
              </div>
            </div>
            <div class="grid grid-cols-3 gap-4 mt-4">
              <div class="text-center">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts['paused']) | t }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Призупинено' | t }}</div>
              </div>
              <div class="text-center">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts['cancelled']) | t }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Скасовано' | t }}</div>
              </div>
              <div class="text-center">
                <div class="text-2xl font-bold text-muted-foreground">{{ metric(statusCounts['waiting']) | t }}</div>
                <div class="text-xs text-muted-foreground">{{ 'Очікують систему' | t }}</div>
              </div>
            </div>
          </div>
        </div>

        <div class="bg-card rounded-xl border border-border p-5" data-testid="resources">
          <h3 class="text-lg font-semibold text-foreground mb-4">{{ 'Ресурси системи' | t }}</h3>
          @if (resourcesAvailable) {
            <div class="space-y-4">
              @for (resource of resourceRows; track resource.label) {
                <div>
                  <div class="flex justify-between text-sm mb-1">
                    <span class="text-muted-foreground">{{ (resource.label) | t }}</span>
                    <span class="text-foreground font-medium">{{ (resource.value == null ? 'Немає даних' : resource.value + '%') | t }}@if (resource.value != null && resource.detail) { <span class="text-muted-foreground font-normal" [attr.data-testid]="'resource-detail-' + resource.label"> ({{ resource.detail }})</span> }</span>
                  </div>
                  <div class="w-full bg-muted rounded-full h-2">
                    @if (resource.value != null) {
                      <div class="h-2 rounded-full" [class]="resource.color" [style.width.%]="resource.value"></div>
                    }
                  </div>
                </div>
              }
            </div>
          } @else {
            <div class="text-center py-6 text-muted-foreground" data-testid="resources-empty">
              <svg class="w-8 h-8 mx-auto mb-2 text-slate-300" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z"/></svg>
              <p class="text-sm">{{ 'Немає даних про ресурси' | t }}</p>
              <p class="text-xs text-slate-300 mt-1">{{ 'Дані з\\'являться після підключення вузлів' | t }}</p>
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class McDashboardComponent implements OnInit {
  dashboardState = new RemoteState<any>({});
  loading = signal(true);
  error: string | null = null;
  onlineWorkers: number | null = null;
  activeJobs: number | null = null;
  queuedJobs: number | null = null;
  systemState = 'NORMAL';
  systemReason = 'Штатний режим';
  coreModules: string[] = [];
  architectureItems: { role: string; label: string; count: number; capabilities: string[] }[] = [];
  statusCounts: Record<string, number | null> = { inProgress: null, queued: null, completed: null, failed: null, paused: null, cancelled: null, waiting: null };
  resources: { label: string; value: number | null; color: string; detail: string | null }[] = [];
  resourcesAvailable = false;
  workers: Worker[] = [];

  private readonly router = inject(Router);
  private readonly i18n: I18nService = inject(I18nService);

  protected get jobsPath(): string {
    return panelRoutePrefix(this.router.url) + '/jobs';
  }

  private readonly systemApi: SystemApiService = inject(SystemApiService);
  private readonly workersApi: WorkersApiService = inject(WorkersApiService);
  private readonly jobsApi: JobsApiService = inject(JobsApiService);
  private readonly cdr = inject(ChangeDetectorRef);

  ngOnInit(): void {
    this.loadData();
  }

  loadData(): void {
    this.dashboardState.run(() => Promise.all([
      this.systemApi.status().toPromise(),
      this.workersApi.list().toPromise()
    ]), 'Не вдалося завантажити панель');
    this.loading.set(true);
    this.error = null;

    this.systemApi.status().subscribe({
      next: (status: any) => {
        this.systemState = status.system?.state || 'NORMAL';
        this.systemReason = status.system?.reason || 'Штатний режим';
        if (status.providers) {
          const modules: string[] = [];
          const providers = status.providers as Record<string, { configured?: boolean }>;
          if (providers['llm']?.configured) modules.push('LLM');
          if (providers['tts']?.configured) modules.push('TTS');
          if (providers['compute']?.configured) modules.push('GPU');
          if (providers['assembly']?.configured) modules.push('FFmpeg');
          if (status.telegram) modules.push('Telegram');
          this.coreModules = modules;
        }
        if (status.resources && (status.resources.cpu !== undefined || status.resources.ram !== undefined || status.resources.disk !== undefined)) {
          this.resourcesAvailable = true;
          this.resources = [
            { label: 'CPU', value: status.resources.cpu ?? null, color: 'bg-emerald-500', detail: usedOfCores(status.resources.cpu_used_cores, status.resources.cpu_cores) },
            { label: 'RAM', value: status.resources.ram ?? null, color: 'bg-blue-500', detail: usedOfBytes(this.i18n.locale, status.resources.ram_used_bytes, status.resources.ram_total_bytes) },
            { label: 'Диск', value: status.resources.disk ?? null, color: 'bg-amber-500', detail: usedOfBytes(this.i18n.locale, status.resources.disk_used_bytes, status.resources.disk_total_bytes) },
          ];
        }
        this.cdr.markForCheck();
      },
      error: (err: any) => {
        this.error = err.message || 'Не вдалося завантажити дані системи';
        this.cdr.markForCheck();
      },
    });

    this.workersApi.list().subscribe({
      next: (workers: any) => {
        this.workers = workers;
        this.onlineWorkers = workers.filter((w: any) => ['READY', 'ONLINE', 'FREE'].includes(w.status)).length;
        const groups: Record<string, { count: number; capabilities: Set<string> }> = {};
        workers.filter((w: any) => ['READY', 'ONLINE', 'FREE'].includes(w.status)).forEach((w: any) => {
          if (!groups[w.role]) {
            groups[w.role] = { count: 0, capabilities: new Set() };
          }
          groups[w.role].count++;
          (w.capabilities || []).forEach((c: any) => groups[w.role].capabilities.add(c));
        });
        this.architectureItems = Object.entries(groups).map(([role, data]) => ({
          role,
          label: roleLabel(role),
          count: data.count,
          capabilities: Array.from(data.capabilities),
        }));
        this.loading.set(false);
        this.cdr.markForCheck();
      },
      error: (err: any) => {
        this.error = err.message || 'Не вдалося завантажити воркери';
        this.loading.set(false);
        this.cdr.markForCheck();
      },
    });

    this.jobsApi.list().subscribe({
      next: (jobs: any) => {
        const stats = computeJobStatistics(jobs);
        this.activeJobs = stats.active;
        this.queuedJobs = stats.queued;
        this.statusCounts = {
          inProgress: stats.active,
          queued: stats.queued,
          completed: stats.completed,
          failed: stats.failed,
          paused: stats.paused,
          cancelled: stats.cancelled,
          waiting: stats.waiting,
        };
        this.cdr.markForCheck();
      },
      error: () => {},
    });
  }

  get systemStateLabel(): string {
    const labels: Record<string, string> = {
      'OK': 'Працює',
      'HEALTHY': 'Працює',
      'NORMAL': 'Нормальний',
      'FAILED': 'Помилка',
      'ERROR': 'Помилка',
      'OFFLINE': 'Недоступний',
      'MAINTENANCE': 'Обслуговування',
      'UPDATING': 'Оновлення',
      'EMERGENCY': 'Аварія',
    };
    return labels[this.systemState.toUpperCase()] || this.systemState;
  }

  /** CORE sees only its own host; GPUs are reported by online nodes in heartbeats. */
  get resourceRows(): { label: string; value: number | null; color: string; detail: string | null }[] {
    const gpus = this.workers.filter(w => ONLINE.includes(w.status) && (w.vram_mb || w.gpu_name));
    if (!gpus.length) return this.resources;
    const total = gpus.reduce((sum, w) => sum + (w.vram_mb || 0), 0);
    const used = gpus.reduce((sum, w) => sum + Math.max(0, (w.vram_mb || 0) - (w.free_vram_mb ?? w.vram_mb ?? 0)), 0);
    const loads = gpus.map(w => w.gpu_load).filter((v): v is number => v != null);
    const value = loads.length ? Math.round(loads.reduce((a, b) => a + b, 0) / loads.length) : total ? Math.round(used / total * 100) : null;
    const vram = total ? `${usedOfBytes(this.i18n.locale, used * 1024 ** 2, total * 1024 ** 2)} VRAM` : null;
    const detail = [vram, `${gpus.length} GPU`].filter(Boolean).join(' · ');
    return [...this.resources, { label: 'GPU', value, color: 'bg-violet-500', detail }];
  }

  roleLabel(role: string): string { return roleLabel(role); }
  metric(value: number | null): string { return value == null ? 'Немає даних' : value.toLocaleString(this.i18n.locale); }
}
