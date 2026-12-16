import { Directive, OnInit, OnDestroy, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { panelRoutePrefix } from '../core/services/ui-version.service';
import { PolicyService } from '../core/services/policy.service';
import { Subscription, timer } from 'rxjs';
import { SystemApiService } from '../core/api/system.api';
import { HealthCheck, HealthHistoryEntry, MetricsResponse } from '../core/models';
import { checkName, checkReason, checkStatus, healthLabel, serviceChecks, stateChanges } from './health.presentation';
import { RemoteState } from '../core/state/remote-state';

@Directive()
export abstract class HealthController implements OnInit, OnDestroy {
  private readonly router = inject(Router);
  /** Settings of the panel the page is open in (MC, v3 or v2). */
  settingsPath(): string { return panelRoutePrefix(this.router.url) + '/settings'; }
  comfyuiQueryParams(): Record<string, string> | null {
    return panelRoutePrefix(this.router.url) === '/mc' ? { tab: 'models' } : null;
  }
  readonly healthState = new RemoteState<HealthCheck | null>(null);
  readonly metricsState = new RemoteState<MetricsResponse>({
    jobs_total: 0, queue_ready: 0, queue_inflight: 0, queue_dead_letter: 0, workers_online: 0, jobs_scheduled: 0, jobs_by_status: {}, scenes_by_status: {}
  });
  readonly historyState = new RemoteState<HealthHistoryEntry[]>([]);

  readonly grafanaUrl = signal<string | null>(null);
  private grafanaSubscription: Subscription | null = null;
  private pollTimer: Subscription | null = null;

  constructor(private systemApi: SystemApiService, readonly policy: PolicyService) {}

  ngOnInit(): void {
    this.grafanaSubscription = this.systemApi.grafanaLink().subscribe({
      next: ({ url }) => this.grafanaUrl.set(url || null),
      error: () => this.grafanaUrl.set(null),
    });
    this.loadHealth();
    this.loadHistory();
    this.pollTimer = timer(0, 10000).subscribe(() => {
      this.loadHealth();
      this.loadHistory();
    });
  }

  ngOnDestroy(): void {
    this.grafanaSubscription?.unsubscribe();
    if (this.pollTimer) {
      this.pollTimer.unsubscribe();
    }
  }

  loadHealth(): void {
    this.healthState.run(() => new Promise<HealthCheck>((resolve, reject) => {
      this.systemApi.health().subscribe({
        next: (health) => resolve(health),
        error: (err) => reject(err),
      });
    }), 'Не вдалося завантажити стан');
    this.systemApi.metrics().subscribe({
      next: (metrics) => this.metricsState.data.set(metrics),
      error: () => {},
    });
  }

  loadHistory(): void {
    this.historyState.run(() => new Promise<HealthHistoryEntry[]>((resolve, reject) => {
      // Unhealthy incidents of the current and previous day; repeated polling is folded.
      this.systemApi.healthHistory(100, 10).subscribe({
        next: (data) => resolve((data.history || []) as unknown as HealthHistoryEntry[]),
        error: (err) => reject(err),
      });
    }), 'Не вдалося завантажити історію');
  }

  healthStatus(): string {
    return this.healthState.data()?.status || '—';
  }

  service(): string {
    return this.healthState.data()?.service || '—';
  }

  jobsCount(): number {
    return this.healthState.data()?.jobs || 0;
  }

  checkName = checkName;
  checkReason = checkReason;
  checkStatus = checkStatus;
  healthLabel = healthLabel;
  historyChanges() { return stateChanges(this.historyState.data()); }
  checks() { return serviceChecks(this.healthState.data()?.checks || {}); }

  metrics(): MetricsResponse {
    return this.metricsState.data();
  }

  healthOk(): boolean {
    return this.healthStatus() === 'HEALTHY' || this.healthStatus() === 'OK';
  }

  jobsByStatus(): Array<{ status: string; count: number }> {
    const m = this.metricsState.data() as { jobs_by_status?: Record<string, number> };
    const byStatus = m?.jobs_by_status || {};
    return Object.entries(byStatus).map(([status, count]) => ({ status, count }));
  }

  objectEntries(obj: Record<string, unknown>) { return serviceChecks(obj || {}); }
}
