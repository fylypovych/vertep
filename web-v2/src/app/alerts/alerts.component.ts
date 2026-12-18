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
      <div class="flex items-center justify-between">
        <h3 class="text-lg font-semibold text-slate-900">{{ 'Алерти' | t }}</h3>
        <button (click)="loadAlerts()" class="text-sm text-emerald-600 hover:text-emerald-700 font-medium">{{ 'Оновити' | t }}</button>
      </div>

      @if (list.loading()) {
        <app-loading-state />
      } @else if (list.failed()) {
        <app-error-state [message]="list.error()!" (retry)="loadAlerts()" />
      } @else if (list.data().length === 0) {
        <app-empty-state message="Немає активних алертів" />
      } @else {
        <div class="space-y-2">
          @for (alert of list.data(); track alert.type + '_' + (alert.job_id || alert.node_name || alert.operation_id || $index)) {
            <div class="bg-slate-50 rounded-lg p-3 flex items-start justify-between">
              <div class="flex-1">
                <div class="flex items-center gap-2">
                  <span class="px-2 py-0.5 rounded-full text-xs font-medium"
                        [class.bg-red-50]="alert.severity === 'error'"
                        [class.text-red-700]="alert.severity === 'error'"
                        [class.bg-amber-50]="alert.severity === 'warning'"
                        [class.text-amber-700]="alert.severity === 'warning'"
                        [class.bg-blue-50]="alert.severity === 'info'"
                        [class.text-blue-700]="alert.severity === 'info'">
                    {{ (severityLabel(alert.severity)) | t }}
                  </span>
                  <span class="text-sm font-medium text-slate-900" [attr.title]="alert.type">{{ (typeLabel(alert.type)) | t }}</span>
                </div>
                @if (alert.message) {
                  <p class="text-sm text-slate-600 mt-1">{{ (alert.message) | t }}</p>
                }
                <div class="flex flex-wrap gap-3 mt-1 text-xs text-slate-500">
                  @if (alert.job_id) { <span>Job: {{ alert.job_id }}</span> }
                  @if (alert.node_name) { <span>{{ 'Вузол:' | t }} {{ alert.node_name }}</span> }
                  @if (alert.task_id) { <span>{{ 'Задача:' | t }} {{ alert.task_id }}</span> }
                  @if (alert.state) { <span>{{ 'Стан:' | t }} {{ (stateLabel(alert.state)) | t }}</span> }
                  @if (alert.updated_at) { <span>{{ alert.updated_at | vertepDate }}</span> }
                </div>
              </div>
              <div class="flex items-center gap-2 shrink-0 ml-2">
                @if (alert.job_id) {
                  <a [routerLink]="[routePrefix + '/jobs', alert.job_id]" class="text-xs text-emerald-600 hover:text-emerald-700 font-medium">{{ 'Відкрити' | t }}</a>
                }
                @if (alert.state === 'firing') {
                  <button type="button" (click)="acknowledge(alert)" [disabled]="acknowledging() === alert.id"
                          [attr.data-testid]="'alert-ack-' + alert.id"
                          class="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50">
                    {{ 'Підтвердити' | t }}
                  </button>
                }
              </div>
            </div>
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
  private pollTimer: Subscription | null = null;

  constructor(private ops: OperationsApiService, private toast: ToastService) {}

  ngOnInit(): void {
    this.loadAlerts();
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
