import { panelRoutePrefix } from '../core/services/ui-version.service';
import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, OnDestroy, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { Router, RouterModule } from '@angular/router';
import { Subscription, timer } from 'rxjs';
import { OperationsApiService } from '../core/api/operations.api';
import { ToastService } from '../core/services/toast.service';
import { Alert } from '../core/models';
import { RemoteState } from '../core/state/remote-state';
import { VertepDatePipe } from '../shared/vertep-date.pipe';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';
import { EmptyStateComponent } from '../shared/empty-state.component';

export const ALERT_TYPE_LABELS: Record<string, string> = {
  MODULE_DEPLOYMENT_FAILED: 'Не вдалося розгорнути модуль', UPDATE_FAILED: 'Оновлення не вдалося',
  JOB_FAILED: 'Job завершився помилкою', WORKER_OFFLINE: 'Вузол недоступний',
  DEAD_LETTER_TASK: 'Задача в черзі невдалих', SYSTEM_STATE: 'Стан системи',
};

export const ALERT_STATE_LABELS: Record<string, string> = {
  firing: 'активне', acknowledged: 'підтверджене', resolved: 'вирішене',
};

const SEVERITY_LABELS: Record<string, string> = {
  error: 'Помилка', warning: 'Попередження', info: 'Інформація',
};

@Component({
  selector: 'app-alerts',
  standalone: true,
  imports: [TPipe, CommonModule, RouterModule, VertepDatePipe, LoadingStateComponent, ErrorStateComponent, EmptyStateComponent],
  template: `
    <div class="space-y-4" data-testid="alerts-page">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <p class="text-sm text-muted-foreground">{{ 'Оперативні сповіщення за станом та важливістю' | t }}</p>
        <button (click)="loadAlerts()" class="rounded-lg border border-border bg-card px-3 py-2 text-sm text-foreground font-medium">{{ 'Оновити' | t }}</button>
      </div>

      @if (list.loading()) {
        <app-loading-state />
      } @else if (list.failed()) {
        <app-error-state [message]="list.error()!" (retry)="loadAlerts()" />
      } @else if (list.data().length === 0) {
        <app-empty-state message="Немає активних алертів" />
      } @else {
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="alert-summary">
          @for (tile of summary(); track tile.label) {
            <section class="bg-card rounded-xl border border-border p-3">
              <p class="text-xs text-muted-foreground">{{ tile.label | t }}</p>
              <p class="mt-1 text-2xl font-bold" [class.text-destructive]="tile.tone === 'error'" [class.text-warning]="tile.tone === 'warning'">{{ tile.count }}</p>
            </section>
          }
        </div>
        <div role="group" [attr.aria-label]="'Стан' | t" class="flex flex-wrap gap-2">
          @for (choice of filters; track choice.value) {
            <button type="button" class="px-3 py-1.5 rounded-lg border border-border text-sm"
              [class.bg-primary]="filter() === choice.value" [class.text-primary-foreground]="filter() === choice.value"
              [class.bg-card]="filter() !== choice.value" [attr.aria-pressed]="filter() === choice.value"
              (click)="filter.set(choice.value)">{{ choice.label | t }}</button>
          }
        </div>
        <div class="space-y-2">
          @for (alert of visibleAlerts(); track alert.type + '_' + (alert.job_id || alert.node_name || alert.operation_id || $index)) {
            <div class="bg-card border border-border rounded-xl p-3 flex flex-wrap items-start justify-between gap-2">
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                        [class.mc-health-error-surface]="alert.severity === 'error'"
                        [class.text-destructive]="alert.severity === 'error'"
                        [class.text-warning]="alert.severity === 'warning'"
                        [class.bg-secondary]="alert.severity !== 'error'"
                        [class.text-primary]="alert.severity === 'info'">
                    {{ (severityLabel(alert.severity)) | t }}
                  </span>
                  <span class="text-sm font-medium text-foreground" [attr.title]="alert.type">{{ (typeLabel(alert.type)) | t }}</span>
                </div>
                @if (alert.message) {
                  <p class="text-sm text-muted-foreground break-words mt-1">{{ (alert.message) | t }}</p>
                }
                <div class="flex flex-wrap gap-3 mt-1 text-xs text-muted-foreground">
                  @if (alert.job_id) { <span>Job: {{ alert.job_id }}</span> }
                  @if (alert.node_name) { <span>{{ 'Вузол:' | t }} {{ alert.node_name }}</span> }
                  @if (alert.task_id) { <span>{{ 'Задача:' | t }} {{ alert.task_id }}</span> }
                  @if (alert.state) { <span>{{ 'Стан:' | t }} {{ (stateLabel(alert.state)) | t }}</span> }
                  @if (alert.updated_at) { <span>{{ alert.updated_at | vertepDate }}</span> }
                </div>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                @if (alert.job_id) {
                  <a [routerLink]="[routePrefix + '/jobs', alert.job_id]" class="text-xs text-primary hover:underline font-medium">{{ 'Відкрити' | t }}</a>
                }
                @if (alert.state === 'firing') {
                  <button type="button" (click)="acknowledge(alert)" [disabled]="acknowledging() === alert.id"
                          [attr.data-testid]="'alert-ack-' + alert.id"
                          class="rounded-md border border-border bg-card px-2 py-1 text-xs font-medium text-foreground hover:bg-secondary disabled:opacity-50">
                    {{ 'Підтвердити' | t }}
                  </button>
                }
              </div>
            </div>
          } @empty {
            <app-empty-state message="Немає даних" />
          }
        </div>
      }
    </div>
  `,
})
export class AlertsComponent implements OnInit, OnDestroy {
  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }
  readonly list = new RemoteState<Alert[]>([]);
  readonly acknowledging = signal<string | null>(null);
  readonly filters = [
    {value:'all', label:'Усі'}, {value:'firing', label:'Активні'},
    {value:'acknowledged', label:'Підтверджені'}, {value:'resolved', label:'Завершені'},
  ] as const;
  readonly filter = signal<string>('all');
  visibleAlerts(): Alert[] {
    const filter = this.filter();
    return this.list.data().filter(a => filter === 'all' || a.state === filter);
  }
  summary() {
    const alerts = this.list.data();
    return [
      {label:'Помилка', tone:'error', count:alerts.filter(a => a.severity === 'error' && a.state !== 'resolved').length},
      {label:'Попередження', tone:'warning', count:alerts.filter(a => a.severity === 'warning' && a.state !== 'resolved').length},
      {label:'Завершені', tone:'neutral', count:alerts.filter(a => a.state === 'resolved').length},
    ];
  }
  private pollTimer: Subscription | null = null;

  constructor(private ops: OperationsApiService, private toast: ToastService) {}

  ngOnInit(): void {
    this.pollTimer = timer(0, 10000).subscribe(() => this.loadAlerts());
  }

  ngOnDestroy(): void { if (this.pollTimer) this.pollTimer.unsubscribe(); }

  loadAlerts(): void {
    this.list.run(() => this.ops.alerts(), 'Не вдалося завантажити алерти');
  }

  acknowledge(alert: Alert): void {
    if (!alert.id) { return; }
    this.acknowledging.set(alert.id);
    this.ops.acknowledgeAlert(alert.id).subscribe({
      next: () => { this.acknowledging.set(null); this.loadAlerts(); },
      error: () => { this.acknowledging.set(null); this.toast.show('Не вдалося підтвердити алерт', 'error'); },
    });
  }

  severityLabel(severity?: string): string { return SEVERITY_LABELS[severity || ''] || severity || '—'; }

  typeLabel(type?: string): string { return ALERT_TYPE_LABELS[type || ''] || type || '—'; }

  stateLabel(state?: string): string { return ALERT_STATE_LABELS[state || ''] || state || '—'; }
}
