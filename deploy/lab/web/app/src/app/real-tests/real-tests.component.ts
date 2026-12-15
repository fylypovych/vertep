import { Component, OnDestroy, inject, signal } from '@angular/core';
import { LabApiService } from '../lab-api.service';

/** #561: «Реальні тести» in the LAB — scenarios, start, progress and history; CORE runs the checks. */
@Component({
  selector: 'app-real-tests',
  standalone: true,
  template: `
    <h1>Реальні тести</h1>
    <section class="panel">
      <p>Перевірки виконуються на стенді через API CORE; звіт у GitHub Issue пише LAB, закриває Issue власник.</p>
      @if (error()) {
        <p class="error" data-testid="rt-error">{{ error() }}</p>
      }
      <p>
        <label>ir Issue для звіту
          <input type="number" data-testid="rt-issue" [value]="issue() ?? ''" (input)="setIssue($event)" size="6">
        </label>
        <button type="button" data-testid="rt-reload" (click)="load()">Оновити</button>
      </p>
      <table data-testid="rt-scenarios">
        <thead><tr><th>rt</th><th>Сценарій</th><th>Перевірки</th><th></th></tr></thead>
        <tbody>
          @for (item of scenarios(); track item['id']) {
            <tr [attr.data-testid]="'rt-scenario-' + item['id']">
              <td><code>{{ item['rt_id'] }}</code></td>
              <td>{{ item['name'] }}</td>
              <td>{{ (item['checks'] || []).join(', ') }}</td>
              <td><button type="button" [attr.data-testid]="'rt-run-' + item['id']" (click)="start(item['rt_id'])">
                Запустити</button></td>
            </tr>
          } @empty {
            <tr><td colspan="4" class="muted">сценарії недоступні</td></tr>
          }
        </tbody>
      </table>
      <h2>Історія прогонів</h2>
      <table data-testid="rt-runs">
        <thead><tr><th>Прогін</th><th>rt</th><th>Issue</th><th>Стан</th><th>Результат</th><th>Прогрес</th><th>Звіт</th></tr></thead>
        <tbody>
          @for (run of runs(); track run['test_run_id']) {
            <tr [attr.data-testid]="'rt-run-row-' + run['test_run_id']">
              <td><code>{{ run['test_run_id'] }}</code></td>
              <td>{{ run['rt_id'] }}</td>
              <td>{{ run['issue']?.['number'] ? '#' + run['issue']['number'] : '' }}</td>
              <td>{{ run['status'] }}</td>
              <td>{{ run['result'] }}</td>
              <td>{{ run['progress'] }}</td>
              <td>{{ run['github_report']?.['commented'] ? 'опубліковано' : (run['github_report']?.['error'] || '') }}</td>
            </tr>
          } @empty {
            <tr><td colspan="7" class="muted">прогонів немає</td></tr>
          }
        </tbody>
      </table>
    </section>
  `,
})
export class RealTestsComponent implements OnDestroy {
  private readonly api = inject(LabApiService);
  readonly scenarios = signal<Record<string, any>[]>([]);
  readonly runs = signal<Record<string, any>[]>([]);
  readonly issue = signal<number | null>(null);
  readonly error = signal('');
  private readonly timer = setInterval(() => this.loadRuns(), 5000);

  constructor() {
    this.load();
  }

  ngOnDestroy(): void {
    clearInterval(this.timer);
  }

  setIssue(event: Event): void {
    const value = (event.target as HTMLInputElement).value;
    this.issue.set(value ? Number(value) : null);
  }

  load(): void {
    this.error.set('');
    this.api.realTestScenarios().subscribe({
      next: (data) => this.scenarios.set(data['scenarios'] || []),
      error: (err) => {
        this.scenarios.set([]);
        this.error.set(String(err?.error?.detail || err?.message || err));
      },
    });
    this.loadRuns();
  }

  loadRuns(): void {
    this.api.realTestRuns().subscribe({
      next: (data) => this.runs.set(data.runs || []),
      error: () => undefined,
    });
  }

  start(rtId: string): void {
    this.error.set('');
    const issue = this.issue();
    const fail = (err: any) => this.error.set(String(err?.error?.detail || err?.message || err));
    this.api.realTestConfirmation(rtId).subscribe({
      next: (offer) => {
        if (offer['requires_confirmation']) {
          const plan = offer['plan'];
          if (!plan?.core_node_id || !offer['confirmation_token']) {
            this.error.set('Не вдалося перевірити ціль або план запуску.');
            return;
          }
          const targets = [plan.core_node_id, ...(plan.worker_node_ids || [])].join(', ');
          const checks = plan.checks.join(', ');
          if (!window.confirm(`Підтвердити деструктивний сценарій ${plan.rt_id}: ${plan.name}?
`
              + `Ціль (CORE, Workers): ${targets}
Версія: ${plan.version} (${plan.commit})
`
              + `Перевірки: ${checks}`)) {
            return;
          }
        }
        this.api.startRealTest(rtId, issue, offer['confirmation_token']).subscribe({
          next: () => this.loadRuns(), error: fail,
        });
      },
      error: fail,
    });
  }
}
