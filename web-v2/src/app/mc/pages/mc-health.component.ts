import { Component, inject } from '@angular/core';
import { WorkersApiService } from '../../core/api/workers.api';
import { Worker } from '../../core/models';
import { RemoteState } from '../../core/state/remote-state';
import { percentLabel } from '../../core/presentation';
import { map } from 'rxjs';
import { TPipe } from '../../core/i18n/t.pipe';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { HealthController } from '../../health/health.controller';

@Component({
  selector: 'app-mc-health',
  standalone: true,
  imports: [TPipe, CommonModule, RouterLink, VertepDatePipe, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="mc-health-grid grid gap-4" data-testid="health-page">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <p class="text-sm text-muted-foreground">{{ 'Ресурси інфраструктури в одному огляді' | t }}</p>
        @if (grafanaUrl(); as url) {
          <a [href]="url" target="_blank" rel="noopener noreferrer" class="text-sm text-success hover:text-foreground font-medium">Grafana</a>
        } @else {
          <span class="text-sm text-muted-foreground">{{ 'Посилання на Grafana недоступне' | t }}</span>
        }
      </div>

      <section class="grid gap-3" aria-labelledby="resources-title" data-testid="health-worker-resources">
        <h2 id="resources-title" class="text-base font-semibold">{{ 'Ресурси за вузлами' | t }}</h2>
        @if (resourceState.loading() && !resourceState.data().length) {
          <app-loading-state />
        } @else if (resourceState.failed()) {
          <app-error-state [message]="resourceState.error()!" (retry)="loadResources()" />
        } @else {
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
            @for (stat of resourceSummary(); track stat.label) {
              <div class="bg-card rounded-xl border border-border p-3">
                <p class="text-xs text-muted-foreground">{{ stat.label | t }}</p>
                <p class="text-2xl font-bold mt-1">{{ percent(stat.value) }}</p>
                @if (stat.value !== null) {
                  <div class="mt-2 h-2 rounded-full bg-secondary overflow-hidden" role="progressbar"
                       [attr.aria-label]="stat.label | t" aria-valuemin="0" aria-valuemax="100" [attr.aria-valuenow]="stat.value">
                    <div class="h-full bg-primary rounded-full" [style.width.%]="stat.value"></div>
                  </div>
                }
              </div>
            }
          </div>
          <div class="bg-card rounded-xl border border-border p-3 min-w-0">
            <div class="overflow-x-auto">
              <table class="w-full text-sm text-left">
                <thead class="text-xs text-muted-foreground"><tr><th class="p-2">{{ 'Вузол' | t }}</th><th class="p-2">CPU</th><th class="p-2">GPU</th><th class="p-2">VRAM</th><th class="p-2">{{ 'RAM вільно' | t }}</th><th class="p-2">{{ 'Диск вільно' | t }}</th></tr></thead>
                <tbody class="divide-y divide-border">
                  @for (node of resourceState.data(); track node.node_id) {
                    <tr><td class="p-2 break-all"><a [routerLink]="['/mc/workers', node.node_id]" class="text-primary hover:underline">{{ node.node_name }}</a></td>
                      <td class="p-2 whitespace-nowrap">{{ percent(node.cpu_load) }}</td><td class="p-2 whitespace-nowrap">{{ percent(node.gpu_load) }}</td><td class="p-2 whitespace-nowrap">{{ percent(vramUsed(node)) }}</td>
                      <td class="p-2 whitespace-nowrap">{{ gigabytes(node.ram_mb) }}</td><td class="p-2 whitespace-nowrap">{{ gigabytes(node.disk_free_mb) }}</td></tr>
                  } @empty { <tr><td colspan="6" class="p-3 text-muted-foreground">{{ 'Немає даних' | t }}</td></tr> }
                </tbody>
              </table>
            </div>
          </div>
        }
      </section>

      @if (healthState.loading() && !healthState.data()) {
        <app-loading-state />
      } @else if (healthState.failed()) {
        <app-error-state [message]="healthState.error()!" (retry)="loadHealth()" />
      } @else {
        <div class="grid grid-cols-2 sm:grid-cols-3 gap-3 ">
          <div class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground mb-1">{{ 'Загальний стан' | t }}</p>
            <p class="text-sm font-medium" [class.text-success]="healthOk()" [class.text-destructive]="!healthOk()">{{ healthLabel(healthStatus()) | t }}</p>
          </div>
          <div class="bg-card border border-border rounded-xl p-3">
            <p class="text-xs text-muted-foreground mb-1">{{ 'Сервіс' | t }}</p>
            <p class="text-sm font-medium text-foreground">{{ (service() === 'core' ? 'Основний вузол' : service()) | t }}</p>
          </div>
        </div>

        <div class="">
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Перевірки' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            @for (check of checks(); track check.key) {
              <div class="flex flex-wrap items-center justify-between gap-2 bg-card border border-border rounded-lg p-3">
                <span class="text-sm text-foreground">{{ checkName(check.key) | t }}</span>
                <div class="flex items-center gap-2">
                  <span class="text-xs text-muted-foreground" [attr.title]="check.value[1]">{{ checkReason(check.value[1]) | t }}</span>
                  @if (check.value[1] === 'health_gpu_model_missing' && policy.userRole() === 'admin') {
                    <a [routerLink]="settingsPath()" [queryParams]="comfyuiQueryParams()" fragment="comfyui-checkpoint" class="text-xs text-success hover:underline"
                       data-testid="health-comfyui-settings">{{ 'Налаштувати модель ComfyUI' | t }}</a>
                  }
                  @if (check.required === false && check.value[0] !== null) { <span class="text-xs text-muted-foreground">{{ 'Необов’язкова перевірка' | t }}</span> }
                  <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                        [class.mc-health-ok-surface]="check.value[0] === true"
                        [class.text-success]="check.value[0] === true"
                        [class.mc-health-error-surface]="check.value[0] === false"
                        [class.text-destructive]="check.value[0] === false">
                    {{ (check.value[1] === 'health_gpu_model_missing' ? 'Потрібна модель' : checkStatus(check.value[0])) | t }}
                  </span>
                </div>
              </div>
            }
          </div>
        </div>

        <div class="">
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Метрики' | t }}</h4>
          <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'Готові до виконання' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['queue_ready'] || 0 }}</p>
            </div>
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'В обробці' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['queue_inflight'] || 0 }}</p>
            </div>
            <div class="bg-card border border-border rounded-xl p-3">
              <p class="text-xs text-muted-foreground">{{ 'Воркери онлайн' | t }}</p>
              <p class="text-xl font-bold text-foreground">{{ metrics()['workers_online'] || 0 }}</p>
            </div>
          </div>
        </div>

        <div>
          <h4 class="text-sm font-medium text-foreground mb-2">{{ 'Несправності за останню добу' | t }}</h4>
          @if (historyState.loading() && !historyState.data().length) {
            <div class="animate-pulse bg-secondary rounded-lg h-20"></div>
          } @else if (historyState.failed()) {
            <app-error-state [message]="historyState.error()!" (retry)="loadHistory()" />
          } @else if (historyState.data().length === 0) {
            <p class="text-sm text-muted-foreground">{{ 'Несправностей не зафіксовано' | t }}</p>
          } @else {
            <div class="space-y-2">
              @for (entry of historyChanges() | slice:0:10; track entry.timestamp) {
                <div class="bg-secondary rounded-lg p-3">
                  <div class="flex items-center justify-between">
                    <span class="text-xs text-muted-foreground">{{ entry.timestamp | vertepDate }}</span>
                    <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                          [class.mc-health-ok-surface]="entry.status === 'HEALTHY'"
                          [class.text-success]="entry.status === 'HEALTHY'"
                          [class.mc-health-error-surface]="entry.status !== 'HEALTHY'"
                          [class.text-destructive]="entry.status !== 'HEALTHY'">
                      {{ healthLabel(entry.status) | t }}
                    </span>
                  </div>
                  <div class="mt-1 flex flex-wrap gap-1 text-xs text-muted-foreground">
                    @for (check of objectEntries(entry.checks); track check.key) {
                      <span class="px-1.5 py-0.5 rounded" [attr.title]="check.value[1]"
                            [class.mc-health-ok-surface]="check.value[0] === true"
                            [class.text-success]="check.value[0] === true"
                            [class.mc-health-error-surface]="check.value[0] === false"
                            [class.text-destructive]="check.value[0] === false">
                        {{ checkName(check.key) | t }}: {{ checkStatus(check.value[0]) | t }}
                      </span>
                    }
                  </div>
                </div>
              }
            </div>
          }
        </div>
      }
    </div>
  `,
})
export class McHealthComponent extends HealthController {
  private readonly workersApi = inject(WorkersApiService);
  readonly resourceState = new RemoteState<Worker[]>([]);
  loadResources(): void {
    this.resourceState.run(() => this.workersApi.list().pipe(map(nodes => {
      if (!Array.isArray(nodes)) throw new Error('Не вдалося завантажити воркери');
      return nodes;
    })), 'Не вдалося завантажити воркери');
  }
  override loadHealth(): void {
    super.loadHealth();
    this.loadResources();
  }
  percent(value: number | null | undefined): string { return percentLabel(value) ?? '—'; }
  /** Nodes report the memory and disk that are still free. */
  gigabytes(megabytes?: number | null): string {
    return megabytes == null ? '—' : `${(megabytes / 1024).toFixed(megabytes < 10240 ? 1 : 0)} GB`;
  }
  vramUsed(node: Worker): number | null {
    if (!node.vram_mb || node.free_vram_mb == null) return null;
    return Math.max(0, Math.min(100, (1 - node.free_vram_mb / node.vram_mb) * 100));
  }
  resourceSummary() {
    const active = this.resourceState.data().filter(n => ['READY','ONLINE','FREE','BUSY'].includes(n.status));
    const average = (select: (node: Worker) => number | null | undefined) => {
      const values = active.map(select).filter((value): value is number => value != null && Number.isFinite(value));
      return values.length ? Math.max(0, Math.min(100, values.reduce((a,b) => a + b, 0) / values.length)) : null;
    };
    return [
      {label:'CPU · середнє', value:average(w => w.cpu_load)},
      {label:'GPU · середнє', value:average(w => w.gpu_load)},
      {label:'VRAM · використано', value:average(w => this.vramUsed(w))},
    ];
  }
}
