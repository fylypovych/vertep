import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnDestroy, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { finalize, Subscription } from 'rxjs';
import { LogsApiService } from '../../core/api/logs.api';
import { OperationsApiService } from '../../core/api/operations.api';
import { ToastService } from '../../core/services/toast.service';
import { LogEntry } from '../../core/models';
import { ALERT_STATE_LABELS, ALERT_TYPE_LABELS } from '../../alerts/alerts.component';
import { EmptyStateComponent } from '../../shared/empty-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { RemoteState } from '../../core/state/remote-state';

@Component({
  selector: 'app-mc-logs',
  standalone: true,
  imports: [TPipe, FormsModule, RouterModule, EmptyStateComponent, ErrorStateComponent, LoadingStateComponent, VertepDatePipe],
  template: `
    <div class="logs-page grid gap-3" data-testid="logs-page">
      <div class="logs-toolbar flex flex-col gap-3 rounded-xl border border-border bg-card p-3 lg:flex-row lg:items-end lg:justify-between">
        <div>

          <p class="mt-1 text-xs text-muted-foreground">{{ 'Події CORE і підключених вузлів' | t }}</p>
        </div>

        <form class="logs-filters grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5" (ngSubmit)="loadLogs()">
          <label class="text-xs text-muted-foreground">
            {{ 'Рівень' | t }}
            <select [ngModel]="level" (ngModelChange)="onLevelChange($event)" name="level" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm">
              <option value="">{{ 'Усі' | t }}</option>
              <option value="DEBUG">DEBUG</option>
              <option value="INFO">INFO</option>
              <option value="WARNING">WARNING</option>
              <option value="ERROR">ERROR</option>
              <option value="CRITICAL">CRITICAL</option>
            </select>
          </label>
          <label class="text-xs text-muted-foreground">
            Job ID
            <input [(ngModel)]="jobId" name="jobId" class="mt-1 w-full rounded-lg border border-border px-3 py-2 text-sm" />
          </label>
          <label class="text-xs text-muted-foreground">
            {{ 'Вузол' | t }}
            <input [(ngModel)]="nodeName" name="nodeName" class="mt-1 w-full rounded-lg border border-border px-3 py-2 text-sm" />
          </label>
          <label class="text-xs text-muted-foreground">
            {{ 'Кількість' | t }}
            <select [(ngModel)]="limit" name="limit" class="mt-1 w-full rounded-lg border border-border bg-card px-3 py-2 text-sm">
              <option [ngValue]="100">100</option>
              <option [ngValue]="200">200</option>
              <option [ngValue]="500">500</option>
              <option [ngValue]="1000">1000</option>
            </select>
          </label>
          <button type="submit" [disabled]="logsState.loading()" class="self-end rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-60">
            {{ 'Оновити' | t }}
          </button>
        </form>
      </div>

      @if (logsState.loading()) {
        <app-loading-state />
      } @else if (logsState.failed()) {
        <app-error-state [message]="logsState.error()!" (retry)="loadLogs()" />
      } @else if (!logsState.data()?.length) {
        <app-empty-state message="Логів не знайдено" />
      } @else {
        <section class="bg-card rounded-xl border border-border p-3 space-y-3" data-testid="logs-activity">
          <div class="flex flex-wrap gap-2 justify-between items-center">
            <h2 class="text-sm font-semibold">{{ 'Активність подій' | t }}</h2>
            <span class="text-xs text-muted-foreground">{{ logsState.data().length }} · {{ 'Завантажені записи' | t }}</span>
          </div>
          <div class="grid grid-cols-2 sm:grid-cols-5 gap-2">
            @for (bucket of levelSummary(); track bucket.level) {
              <div class="rounded-lg border border-border p-2">
                <div class="flex justify-between gap-1 text-xs"><span [class]="levelClass(bucket.level)">{{ bucket.level }}</span><strong>{{ bucket.count }}</strong></div>
                <div class="h-1.5 bg-secondary rounded-full mt-2 overflow-hidden"><div [style.width.%]="bucket.percent" class="h-full bg-primary rounded-full"></div></div>
              </div>
            }
          </div>
          @if (timeline(); as scale) {
            <figure data-testid="logs-timeline">
              <div class="flex h-20 items-end gap-px" role="img" [attr.aria-label]="'Кількість подій у часі' | t">
                @for (bar of scale.bars; track $index) {
                  <div class="flex h-full min-w-0 flex-1 flex-col justify-end" [title]="(bar.from | vertepDate) + ' · ' + bar.total + (bar.errors ? ' · ERROR ' + bar.errors : '')">
                    <div class="bg-destructive" [style.height.%]="bar.errors / scale.max * 100"></div>
                    <div class="bg-primary/60" [style.height.%]="(bar.total - bar.errors) / scale.max * 100"></div>
                  </div>
                }
              </div>
              <figcaption class="mt-1 flex justify-between gap-2 text-xs text-muted-foreground">
                <span>{{ scale.from | vertepDate }}</span><span class="text-center">{{ 'Червоним — помилки' | t }}</span><span class="text-right">{{ scale.to | vertepDate }}</span>
              </figcaption>
            </figure>
          }
          <label for="loaded-logs-search" class="text-xs text-muted-foreground">{{ 'Пошук у завантажених записах' | t }}</label>
          <input id="loaded-logs-search" type="search" [ngModel]="messageSearch()" (ngModelChange)="messageSearch.set($event)"
                 class="mt-1 w-full max-w-lg rounded-lg border border-border bg-background px-3 py-2 text-sm" [placeholder]="'Пошук' | t">
        </section>
        <div class="logs-table overflow-x-auto rounded-xl border border-border bg-card" data-testid="logs-table">
          <table class="min-w-full divide-y divide-border text-left text-sm">
            <thead class="bg-secondary text-xs uppercase text-muted-foreground">
              <tr>
                <th class="px-3 py-2 font-medium">{{ 'Час' | t }}</th>
                <th class="px-3 py-2 font-medium">{{ 'Рівень' | t }}</th>
                <th class="px-3 py-2 font-medium">{{ 'Джерело' | t }}</th>
                <th class="px-3 py-2 font-medium">{{ 'Повідомлення' | t }}</th>
                <th class="px-3 py-2 font-medium">{{ 'Зв\\'язок' | t }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-border">
              @for (entry of visibleLogs(); track entry.cursor || (entry.timestamp + '_' + entry.logger + '_' + entry.message)) {
                <tr class="align-top hover:bg-secondary">
                  <td class="whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">{{ entry.timestamp | vertepDate }}</td>
                  <td class="px-3 py-2">
                    <span class="rounded-full px-2 py-1 text-xs font-medium" [class]="levelClass(entry.level)">
                      {{ entry.level }}
                    </span>
                  </td>
                  <td class="px-3 py-2 text-xs text-muted-foreground">
                    @if (entry.node_name) {
                      <a [routerLink]="[routePrefix + '/workers', entry.node_name]" class="block text-primary hover:underline">{{ entry.node_name }}</a>
                    } @else {
                      <div>{{ entry.logger || 'CORE' }}</div>
                    }
                    @if (entry.actor) { <div class="text-muted-foreground">{{ 'Користувач:' | t }} {{ entry.actor }}</div> }
                  </td>
                  <td class="min-w-80 px-3 py-2 text-foreground">
                    @if (entry.alert_type; as type) {
                      <div class="font-medium" [attr.title]="type">{{ (alertTypeLabels[type] || type) | t }}</div>
                    }
                    <div class="whitespace-pre-wrap break-words">{{ (entry.message) | t }}</div>
                    @if (entry.exception) {
                      <pre class="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-destructive/10 p-2 text-xs text-destructive">{{ entry.exception }}</pre>
                    }
                  </td>
                  <td class="px-3 py-2 text-xs">
                    @if (entry.job_id) {
                      <a [routerLink]="[routePrefix + '/jobs', entry.job_id]" class="block text-primary hover:underline">Job {{ entry.job_id }}</a>
                    }
                    @if (entry.action) { <div class="text-muted-foreground">{{ entry.action }}</div> }
                    @if (entry.alert_state; as state) {
                      <div class="text-muted-foreground">{{ 'Стан:' | t }} {{ (alertStateLabels[state] || state) | t }}</div>
                    }
                    @if (entry.alert_id && entry.alert_state === 'firing') {
                      <button type="button" (click)="acknowledge(entry.alert_id)" [disabled]="acknowledging() !== null"
                              [attr.data-testid]="'alert-ack-' + entry.alert_id"
                              class="mt-1 rounded-md border border-border px-2 py-1 font-medium hover:bg-secondary disabled:opacity-50">
                        {{ 'Підтвердити' | t }}
                      </button>
                    }
                  </td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        @if (hasMore()) {
          <div class="flex justify-center">
            <button type="button" (click)="loadOlder()" [disabled]="loadingOlder()"
                    data-testid="logs-load-older"
                    class="rounded-lg border border-border bg-card px-4 py-2 text-sm font-medium text-foreground hover:bg-secondary disabled:opacity-50">
              {{ (loadingOlder() ? 'Завантаження…' : 'Показати старіші') | t }}
            </button>
          </div>
        }
      }
    </div>
  `,
})
export class McLogsComponent implements OnInit, OnDestroy {
  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }
  readonly logsState = new RemoteState<LogEntry[]>([]);
  readonly messageSearch = signal('');
  visibleLogs(): LogEntry[] {
    const term = this.messageSearch().trim().toLocaleLowerCase();
    return this.logsState.data().filter(e => !term || [e.message,e.node_name,e.job_id,e.logger,e.actor,e.level].some(v => v?.toLocaleLowerCase().includes(term)));
  }
  levelSummary() {
    const entries = this.logsState.data();
    return ['DEBUG','INFO','WARNING','ERROR','CRITICAL'].map(level => {
      const count = entries.filter(e => e.level.toUpperCase() === level).length;
      return {level,count,percent:entries.length ? count / entries.length * 100 : 0};
    });
  }
  /** Loaded records split into equal time slots; null when they all share one moment. */
  readonly timeline = computed(() => {
    const events = this.logsState.data()
      .map(entry => ({ at: new Date(entry.timestamp ?? '').getTime(), error: ['ERROR', 'CRITICAL'].includes(entry.level.toUpperCase()) }))
      .filter(event => !isNaN(event.at));
    const from = events.reduce((least, event) => Math.min(least, event.at), Infinity);
    const to = events.reduce((most, event) => Math.max(most, event.at), -Infinity);
    if (!(to > from)) return null;
    const slots = 30;
    const step = (to - from) / slots;
    const bars = Array.from({ length: slots }, (_, index) => ({ from: new Date(from + index * step), total: 0, errors: 0 }));
    for (const event of events) {
      const bar = bars[Math.min(slots - 1, Math.floor((event.at - from) / step))];
      bar.total++;
      if (event.error) bar.errors++;
    }
    return { bars, from: new Date(from), to: new Date(to), max: Math.max(...bars.map(bar => bar.total)) };
  });
  readonly loadingOlder = signal(false);
  readonly hasMore = signal(false);
  readonly acknowledging = signal<string | null>(null);
  readonly alertStateLabels = ALERT_STATE_LABELS;
  readonly alertTypeLabels = ALERT_TYPE_LABELS;
  private readonly operations = inject(OperationsApiService);
  private readonly toast = inject(ToastService);

  level = '';
  jobId = '';
  nodeName = '';
  limit = 200;

  constructor(private readonly logsApi: LogsApiService) {}

  ngOnInit(): void {
    this.loadLogs();
  }

  private latestRequest?: Subscription;
  private olderRequest?: Subscription;
  private appliedQuery?: ReturnType<McLogsComponent['query']>;

  ngOnDestroy(): void {
    this.latestRequest?.unsubscribe();
    this.olderRequest?.unsubscribe();
  }

  onLevelChange(level: string): void {
    this.level = level;
    this.loadLogs();
  }

  loadLogs(): void {
    // A previous page belongs to its original filter/cursor, never to the new list.
    this.latestRequest?.unsubscribe();
    this.olderRequest?.unsubscribe();
    this.hasMore.set(false);
    this.logsState.phase.set('loading');
    this.logsState.error.set(null);
    const query = this.appliedQuery = this.query();
    this.latestRequest = this.logsApi.logs(query).subscribe({
      next: (entries) => {
        this.logsState.data.set(entries);
        this.logsState.phase.set('success');
        this.hasMore.set(entries.length >= query.limit);
      },
      error: (error) => {
        this.logsState.error.set(this.errorMessage(error, 'Не вдалося завантажити логи'));
        this.logsState.phase.set('error');
      },
    });
  }

  loadOlder(): void {
    const current = this.logsState.data();
    if (current.length === 0 || this.loadingOlder() || this.logsState.loading()) {
      return;
    }
    const last = current[current.length - 1];
    const oldest = last.cursor || last.timestamp;
    this.loadingOlder.set(true);
    const query = this.appliedQuery ?? this.query();
    this.olderRequest = this.logsApi.logs({ ...query, before: oldest }).pipe(finalize(() => this.loadingOlder.set(false))).subscribe({
      next: (older) => {
        const identity = (entry: LogEntry) => entry.cursor || `${entry.timestamp}_${entry.logger}_${entry.message}`;
        const seen = new Set(current.map(identity));
        const appended = older.filter((entry) => !seen.has(identity(entry)));
        this.logsState.data.set([...current, ...appended]);
        this.hasMore.set(older.length >= query.limit && appended.length > 0);
      },
      error: (error) => this.logsState.error.set(this.errorMessage(error, 'Не вдалося завантажити старіші логи')),
    });
  }

  acknowledge(id: string): void {
    this.acknowledging.set(id);
    this.operations.acknowledgeAlert(id).pipe(finalize(() => this.acknowledging.set(null))).subscribe({
      next: (alert) => this.logsState.data.update(entries => entries.map(entry =>
        entry.alert_id === id ? { ...entry, alert_state: alert.state } : entry)),
      error: () => this.toast.show('Не вдалося підтвердити алерт', 'error'),
    });
  }

  private errorMessage(error: unknown, fallback: string): string {
    if (typeof error === 'string') {
      return error || fallback;
    }

    const payload = (error as { error?: unknown })?.error;
    if (typeof payload === 'string' && payload.trim()) {
      return payload;
    }
    if (payload && typeof payload === 'object') {
      const detail = (payload as { detail?: unknown }).detail;
      if (typeof detail === 'string' && detail.trim()) {
        return detail;
      }
      const message = (payload as { message?: unknown }).message;
      if (typeof message === 'string' && message.trim()) {
        return message;
      }
    }

    const message = (error as { message?: unknown })?.message;
    if (typeof message === 'string' && message.trim()) {
      return message;
    }

    return fallback;
  }

  private query() {
    return {
      limit: this.limit,
      level: this.level || undefined,
      job_id: this.jobId.trim() || undefined,
      node_name: this.nodeName.trim() || undefined,
      include_alerts: true,
    };
  }

  levelClass(level: string): string {
    switch (level.toUpperCase()) {
      case 'CRITICAL':
      case 'ERROR':
        return 'bg-destructive/10 text-destructive';
      case 'WARNING':
        return 'bg-secondary text-warning';
      case 'DEBUG':
        return 'bg-secondary text-muted-foreground';
      default:
        return 'bg-secondary text-primary';
    }
  }
}
