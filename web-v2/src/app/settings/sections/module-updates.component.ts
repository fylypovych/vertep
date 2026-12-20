import { Component, OnDestroy, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { HttpClient, HttpContext } from '@angular/common/http';
import { BACKGROUND_REQUEST } from '../../core/interceptors/auth.interceptor';
import { EMPTY, Observable, Subscription, TimeoutError, of } from 'rxjs';
import { catchError, finalize, switchMap, timeout } from 'rxjs/operators';
import { I18nService } from '../../core/i18n/i18n.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { BaseApiService } from '../../core/api/base-api.service';
import { ToastService } from '../../core/services/toast.service';

interface Recommendation {
  module_id: string; current: string; available: string | null; recommended: boolean; risk: string | null;
  profile?: string; current_profile?: string; urgent?: boolean; reasons: string[]; warnings?: string[];
}
interface PlanNode { node: string; status: string; checks?: Record<string, boolean>; }
interface PlanStep { kind: string; component: string; from: string; to: string; status: string; nodes?: PlanNode[]; stage?: number; new_permissions?: string[]; }
interface Plan { id: string; status: string; steps: PlanStep[]; stages: string[][]; approved_by: string | null; events?: { at: number }[]; }
interface RollbackPoint { operation: string; version: string; created_at: number; compatible: boolean; package_available: boolean; database: boolean; }
interface LogEntry { timestamp?: string; message?: string; operation_id?: string; component?: string; error?: string; }

/**
 * #515 Updates panel for modules: recommendations, execution through the Update Manager,
 * progress, suitable rollback points and the linked UPDATE journal entries.
 * Owner decision 19.12.2026: one "Оновити" button. The administrator's click plans the update,
 * grants the permissions the new version adds and starts it.
 * Every action is a call to the Manager API; nothing is decided in the browser.
 */
@Component({
  selector: 'app-module-updates',
  standalone: true,
  imports: [CommonModule, TPipe],
  template: `
    <div data-testid="module-updates">
      <h4 class="text-base font-semibold text-slate-900 mb-3">{{ 'Оновлення модулів' | t }}</h4>
      @if (error()) { <div class="text-sm text-red-600 mb-2" data-testid="module-updates-error">{{ error() }}</div> }
      @if (recommendationError()) {
        <div class="flex flex-wrap items-center gap-2 text-sm text-red-600 mb-2"
             role="alert" data-testid="module-recommendations-error">
          <span>{{ recommendationError()! | t }}</span>
          <button type="button" class="rounded border px-2 py-1" (click)="retryRecommendations()"
                  data-testid="module-recommendations-retry">{{ 'Спробувати ще раз' | t }}</button>
        </div>
      }
      <table class="w-full text-sm mb-4">
        <thead><tr class="text-left text-slate-500">
          <th>{{ 'Модуль' | t }}</th><th>{{ 'Встановлено' | t }}</th><th>{{ 'Доступно' | t }}</th><th>{{ 'Ризик' | t }}</th><th></th>
        </tr></thead>
        <tbody>
          @for (item of recommendations(); track item.module_id) {
            <tr class="border-t border-slate-100" [attr.data-testid]="'update-recommendation-' + item.module_id">
              <td class="py-2 font-medium">{{ item.module_id }}</td>
              <td>{{ item.current }}</td>
              <td>{{ item.available || '—' }}</td>
              <td [attr.data-testid]="'update-risk-' + item.module_id">{{ (item.risk || '—') | t }}@if (item.urgent) { · {{ 'безпека' | t }} }</td>
              <td class="text-right">
                @if (item.available && item.recommended) {
                  <button class="px-3 py-1 text-xs bg-emerald-600 text-white rounded-lg" (click)="update(item)" [disabled]="checking() || !!recommendationError() || starting() || inProgress(item)"
                          [attr.data-testid]="'update-module-' + item.module_id">{{ updateLabel() }}</button>
                }
              </td>
            </tr>
            @if (item.reasons.length || item.warnings?.length) {
              <tr><td colspan="5" class="text-xs text-slate-500 pb-2">
                @for (reason of item.reasons; track reason) { <div>{{ reason }}</div> }
                @for (warning of item.warnings || []; track warning) { <div class="text-amber-700">{{ warning }}</div> }
              </td></tr>
            }
          } @empty {
            <tr><td colspan="5" class="py-2 text-slate-500" aria-live="polite">
              @if (checking()) { <span data-testid="module-recommendations-loading">{{ 'Завантаження…' | t }}</span> }
              @else if (!recommendationError()) { {{ 'Немає модулів із закріпленим джерелом' | t }} }
            </td></tr>
          }
        </tbody>
      </table>

      @for (plan of plans(); track plan.id) {
        <div class="rounded-lg border p-3 mb-3" [attr.data-testid]="'update-plan-card-' + plan.id"
             [ngClass]="plan.status === 'DONE' ? 'border-success bg-success/15' : plan.status === 'FAILED' ? 'border-destructive bg-destructive/15' : 'border-slate-200'">
          <div class="flex justify-between items-center mb-2">
            <span class="text-sm font-medium">{{ 'План' | t }} {{ plan.id.slice(0, 8) }}</span>
            <span class="text-xs" data-testid="update-plan-status">{{ plan.status | t }}</span>
          </div>
          @for (step of plan.steps; track step.component) {
            <div class="text-xs py-1" [attr.data-testid]="'update-step-' + step.component">
              <b>{{ step.component }}</b> {{ step.from }} → {{ step.to }} · {{ (step.status === 'ROLLBACK_FAILED' ? 'Відкат не підтверджено' : step.status) | t }}
              @if (step.new_permissions?.length) {
                <span class="ml-2 text-amber-700" [attr.data-testid]="'update-new-permissions-' + step.component">{{ 'Нові права (погоджуються кнопкою оновлення)' | t }}: {{ step.new_permissions!.join(', ') }}</span>
              }
              @for (node of step.nodes || []; track node.node) {
                <span class="ml-2" [attr.data-testid]="'update-node-' + step.component + '-' + node.node">
                  {{ node.node }}: {{ node.status | t }}
                  @for (check of healthChecks; track check.key) {
                    @if (node.checks?.[check.key] === false) {
                      <span class="ml-1 text-red-600">{{ check.label | t }}: {{ 'Не пройдено' | t }}</span>
                    }
                  }
                </span>
              }
            </div>
          }
          <div class="mt-2 flex gap-2">
            @if (plan.status === 'PENDING_APPROVAL' || plan.status === 'APPROVED' || plan.status === 'WAITING_CORE') {
              <button class="px-3 py-1 text-xs bg-emerald-600 text-white rounded-lg" (click)="resume(plan)" [disabled]="starting()" data-testid="update-resume">{{ updateLabel() }}</button>
            }
            <button class="px-3 py-1 text-xs border rounded-lg" (click)="showLog(plan)" data-testid="update-show-log">{{ 'Журнал UPDATE' | t }}</button>
          </div>
          @if (logPlan() === plan.id) {
            <div class="mt-2 text-xs text-slate-600" data-testid="update-log">
              @for (entry of log(); track $index) {
                <div>
                  {{ entry.timestamp }} · {{ entry.message }}@if (entry.component) { · {{ entry.component }} }
                  @if (entry.error) { <div class="text-red-600 break-words" data-testid="update-log-error">{{ entry.error }}</div> }
                </div>
              }
            </div>
          }
        </div>
      }

      <div class="mt-4">
        <h5 class="text-sm font-semibold mb-2">{{ 'Точки rollback' | t }}</h5>
        <div class="flex gap-2 mb-2">
          @for (item of recommendations(); track item.module_id) {
            <button class="px-2 py-1 text-xs border rounded" (click)="loadPoints(item.module_id)" [attr.data-testid]="'rollback-points-' + item.module_id">{{ item.module_id }}</button>
          }
        </div>
        @if (rollbackLog().length) {
          <div class="mb-2 text-xs text-slate-600" data-testid="rollback-log">
            @for (entry of rollbackLog(); track $index) { <div>{{ entry.timestamp }} · {{ entry.message }}</div> }
          </div>
        }
        @for (point of points(); track point.operation) {
          <div class="text-xs flex items-center gap-2 py-1" [attr.data-testid]="'rollback-point-' + point.version">
            <span>{{ point.version }} · {{ point.created_at * 1000 | date:'yyyy-MM-dd HH:mm' }}</span>
            @if (point.compatible && point.package_available) {
              <label class="inline-flex items-center gap-1"><input type="checkbox" [checked]="acceptLoss()" (change)="acceptLoss.set($any($event.target).checked)" data-testid="rollback-accept-loss">
                {{ 'Погоджуюся з втратою пізніших записів БД' | t }}</label>
              <button class="px-2 py-1 border rounded" (click)="rollback(point)" data-testid="rollback-to-point">{{ 'Повернути' | t }}</button>
            } @else { <span class="text-slate-500">{{ 'Непридатна точка' | t }}</span> }
          </div>
        }
      </div>
    </div>
  `,
})
export class ModuleUpdatesComponent implements OnInit, OnDestroy {
  readonly healthChecks = [
    { key: 'container', label: 'Контейнер модуля' },
    { key: 'api', label: 'HTTP API' },
    { key: 'database', label: 'База даних модуля' },
    { key: 'dependencies', label: 'Залежності модуля' },
  ];
  recommendations = signal<Recommendation[]>([]);
  plans = signal<Plan[]>([]);
  points = signal<RollbackPoint[]>([]);
  pointsFor = signal<string | null>(null);
  log = signal<LogEntry[]>([]);
  logPlan = signal<string | null>(null);
  acceptLoss = signal(false);
  /** UPDATE journal of the rollback just run (its own Update Manager operation, #515). */
  rollbackLog = signal<LogEntry[]>([]);
  error = signal<string | null>(null);
  checking = signal(true);
  /** The plan → approve → execute requests of one click are still running. */
  starting = signal(false);
  recommendationError = signal<string | null>(null);
  private readonly scanWindowMs = 30_000;
  private readonly requestTimeoutMs = 8_000;
  private timer?: ReturnType<typeof setInterval>;
  private recheck?: ReturnType<typeof setTimeout>;
  private recommendationRequest?: Subscription;
  private plansRequest?: Subscription;
  private logRequest?: Subscription;
  private logRequestPlan?: string;
  private destroyed = false;
  private plansLoaded = false;

  constructor(private http: HttpClient, private base: BaseApiService, private toast: ToastService, private i18n: I18nService) {}

  /** The dictionary's «Оновити» means "Refresh" (reload data); here it installs a version. */
  updateLabel(): string { return this.i18n.language() === 'en' ? 'Update' : 'Оновити'; }

  private get api(): string { return `${this.base.url}/nodes/module-registry`; }
  /** Reads of this embedded panel never navigate away from the Update section on 401/403. */
  private get background() { return { headers: this.base.headers(), context: new HttpContext().set(BACKGROUND_REQUEST, true) }; }
  private fail = (error: { message?: string; error?: { detail?: string } }) => {
    this.error.set(error?.error?.detail || error?.message || 'Помилка');
    return [];
  };

  ngOnInit(): void {
    this.refresh();
    // Progress of running plans comes from the Manager.
    this.timer = setInterval(() => this.loadPlans(), 2000);
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.recommendationRequest?.unsubscribe();
    this.plansRequest?.unsubscribe();
    this.logRequest?.unsubscribe();
    if (this.timer) clearInterval(this.timer);
    if (this.recheck) clearTimeout(this.recheck);
  }

  refresh(): void {
    this.retryRecommendations();
    this.loadPlans();
  }

  /** ``force`` asks CORE to query the sources now instead of serving its cached list. */
  retryRecommendations(force = false): void {
    if (this.destroyed) return;
    if (this.recheck) clearTimeout(this.recheck);
    this.recommendationRequest?.unsubscribe();
    this.recommendationError.set(null);
    this.checking.set(true);
    this.loadRecommendations(Date.now() + this.scanWindowMs, force);
  }

  /** #553 AC5: poll the cache without ever blocking indefinitely on a request or a stale scan. */
  private loadRecommendations(deadline: number, force = false): void {
    if (this.destroyed) return;
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      this.failRecommendations('Перевірка оновлень модулів не завершилася вчасно');
      return;
    }
    this.recommendationRequest = this.http.get<{ recommendations: Recommendation[]; refreshing?: boolean; stale?: boolean }>(
      `${this.api}/updates/recommendations${force ? '?refresh=true' : ''}`, this.background,
    ).pipe(timeout({ first: force ? remaining : Math.min(this.requestTimeoutMs, remaining) })).subscribe({
      next: snapshot => {
        if (!Array.isArray(snapshot?.recommendations)) {
          this.failRecommendations('Не вдалося завантажити оновлення модулів');
          return;
        }
        // Keep the last usable snapshot visible but not actionable during an incomplete scan.
        if (snapshot.recommendations.length || !(snapshot.refreshing || snapshot.stale)) {
          this.recommendations.set(snapshot.recommendations);
        }
        if (snapshot.refreshing || snapshot.stale) {
          this.recheck = setTimeout(() => this.loadRecommendations(deadline), Math.max(0, Math.min(1000, deadline - Date.now())));
        } else {
          this.checking.set(false);
        }
      },
      error: error => this.failRecommendations(error instanceof TimeoutError
        ? 'Перевірка оновлень модулів не завершилася вчасно'
        : 'Не вдалося завантажити оновлення модулів'),
    });
  }

  private failRecommendations(message: string): void {
    this.checking.set(false);
    this.recommendationError.set(message);
  }

  loadPlans(): void {
    if (this.destroyed) return;
    if (!this.plansRequest || this.plansRequest.closed) {
      this.plansRequest = this.http.get<{ plans: Plan[] }>(`${this.api}/updates`, this.background)
        .pipe(timeout({ first: this.requestTimeoutMs }), catchError(() => EMPTY)).subscribe(({ plans }) => {
          if (!Array.isArray(plans) || this.destroyed) return;
          const previous = new Map(this.plans().map(plan => [plan.id, plan.status]));
          this.plans.set([...plans].reverse());
          // A terminal transition can install or restore a different version.
          if (this.plansLoaded && plans.some(plan => previous.get(plan.id) !== plan.status
            && ['DONE', 'FAILED', 'DEFERRED_NODES'].includes(plan.status))) {
            this.retryRecommendations();
          }
          this.plansLoaded = true;
        });
    }
    if (this.logPlan()) this.loadLog(this.logPlan()!);
  }

  inProgress(item: Recommendation): boolean {
    return this.plans().some(plan => (['APPROVED', 'WAITING_CORE'].includes(plan.status) || this.running(plan))
      && plan.steps.some(step => step.component === item.module_id && step.to === item.available));
  }

  /** A CORE restart leaves its plan RUNNING forever: without fresh events it must not block a new update. */
  private running(plan: Plan): boolean {
    return plan.status === 'RUNNING' && Date.now() - (plan.events?.at(-1)?.at ?? 0) * 1000 < 10 * 60_000;
  }

  update(item: Recommendation): void {
    if (this.checking() || this.recommendationError()) return;
    this.start(this.post('plan', { targets: { [item.module_id]: item.available } }));
  }

  /** Continues a plan whose update never started: an older one or one interrupted between requests. */
  resume(plan: Plan): void {
    this.start(of(plan));
  }

  private post(path: string, body: object = {}): Observable<Plan> {
    return this.http.post<Plan>(`${this.api}/updates/${path}`, body, { headers: this.base.headers() });
  }

  private start(source: Observable<Plan>): void {
    if (this.starting()) return;
    this.starting.set(true);
    this.error.set(null);
    source.pipe(
      switchMap(plan => plan.status === 'PENDING_APPROVAL' ? this.post(`${plan.id}/approve`) : of(plan)),
      switchMap(plan => this.post(`${plan.id}/execute`)),
      catchError(this.fail),
      finalize(() => { this.starting.set(false); this.loadPlans(); }),
    ).subscribe();
  }

  showLog(plan: Plan): void {
    this.logPlan.set(plan.id);
    this.loadLog(plan.id);
  }

  private loadLog(planId: string): void {
    if (this.destroyed) return;
    if (this.logRequest && !this.logRequest.closed) {
      if (this.logRequestPlan === planId) return;
      this.logRequest.unsubscribe();
    }
    this.logRequestPlan = planId;
    this.logRequest = this.http.get<LogEntry[]>(`${this.base.url}/logs?category=UPDATE&operation_id=${encodeURIComponent(planId)}&limit=200`,
      this.background).pipe(timeout({ first: this.requestTimeoutMs }), catchError(() => EMPTY))
      .subscribe(entries => this.log.set(Array.isArray(entries) ? entries : []));
  }

  loadPoints(moduleId: string): void {
    this.pointsFor.set(moduleId);
    this.http.get<{ points: RollbackPoint[] }>(`${this.api}/rollback-points/${encodeURIComponent(moduleId)}`, this.background)
      .pipe(catchError(this.fail)).subscribe((value) => this.points.set((value as { points: RollbackPoint[] }).points || []));
  }

  rollback(point: RollbackPoint): void {
    const moduleId = this.pointsFor();
    if (!moduleId) return;
    this.http.post(`${this.api}/lifecycle/rollback_point`,
      { module_id: moduleId, operation: point.operation, accept_data_loss: this.acceptLoss() }, { headers: this.base.headers() })
      .pipe(catchError((error: { message?: string; error?: { detail?: string; operation_id?: string } }) => {
        // A rollback whose restored version failed its check (#515) still has its journal.
        this.loadRollbackLog(error?.error?.operation_id);
        this.refresh();
        this.loadPoints(moduleId);
        return this.fail(error);
      })).subscribe((result) => {
        if (result && !Array.isArray(result)) {
          this.toast.show('Модуль повернуто до вибраної точки', 'success');
          this.refresh();
          this.loadPoints(moduleId);
          this.loadRollbackLog((result as { operation_id?: string }).operation_id);
        }
      });
  }

  private loadRollbackLog(operation: string | undefined): void {
    this.rollbackLog.set([]);
    if (!operation) return;
    this.http.get<LogEntry[]>(`${this.base.url}/logs?category=UPDATE&operation_id=${encodeURIComponent(operation)}&limit=50`,
      this.background).pipe(catchError(() => [])).subscribe((entries) => this.rollbackLog.set((entries as LogEntry[]) || []));
  }
}
