import { Component, OnDestroy, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { LabApiService } from '../lab-api.service';

/** #561: live open i/ir/var Issues from GitHub, ticked ones handed to the LAB, their state. */
@Component({
  selector: 'app-github-issues',
  standalone: true,
  imports: [FormsModule],
  template: `
    <h1>Відкриті Issues з GitHub</h1>
    <section class="panel">
      <p>
        <label>Тип
          <select data-testid="gh-kind" (change)="setKind($event)">
            <option value="">усі</option>
            <option value="i">i</option>
            <option value="ir">ir</option>
            <option value="var">var</option>
          </select>
        </label>
        <button type="button" data-testid="gh-reload" (click)="load()">Оновити</button>
        <button type="button" data-testid="gh-load-contract-template" (click)="loadTemplate()">
          Шаблон Task Contract
        </button>
        <button type="button" data-testid="gh-dispatch" [disabled]="!selected().length" (click)="dispatch()">
          Передати на виконання ({{ selected().length }})
        </button>
      </p>
      @if (hasSelectedImplementation() || contractText.trim()) {
        <div class="contract-box">
          <label>Task Contract для обраних <code>i</code> Issues (Markdown або JSON):
            <textarea rows="8" style="width: 100%" data-testid="gh-task-contract"
                      [(ngModel)]="contractText"
                      placeholder="Заповніть 4 пункти lab/task_contract.md перед виконанням зміни коду"></textarea>
          </label>
        </div>
      }
      @if (unavailable()) {
        <p class="error" data-testid="gh-unavailable">{{ unavailable() }}</p>
      }
      @if (error()) {
        <p class="error" data-testid="gh-error">{{ error() }}</p>
      }
      <table data-testid="gh-issues">
        <thead>
          <tr><th></th><th>Тип</th><th>Ідентифікатор</th><th>#</th><th>Назва</th><th>GPU</th><th>Сценарії</th></tr>
        </thead>
        <tbody>
          @for (item of issues(); track item['number']) {
            <tr [attr.data-testid]="'gh-issue-' + item['number']">
              <td><input type="checkbox" [attr.data-testid]="'gh-select-' + item['number']"
                         [checked]="selected().includes(item['number'])" (change)="toggle(item['number'])"></td>
              <td>{{ item['kind'] }}</td>
              <td><code>{{ item['identifier'] }}</code></td>
              <td><a [href]="item['url']" target="_blank" rel="noopener">#{{ item['number'] }}</a></td>
              <td>{{ item['title'] }}</td>
              <td>{{ item['gpu'] }}</td>
              <td [attr.data-testid]="'gh-scenarios-' + item['number']">{{ item['scenarios'].join(', ') }}</td>
            </tr>
          } @empty {
            <tr><td colspan="7" class="muted">немає відкритих Issues</td></tr>
          }
        </tbody>
      </table>
      <h2>Передані на виконання</h2>
      <table data-testid="gh-dispatched">
        <thead><tr><th>Issue</th><th>Тип</th><th>Стан</th><th>Частини</th><th>Причина</th></tr></thead>
        <tbody>
          @for (item of dispatched(); track item['number']) {
            <tr [attr.data-testid]="'gh-dispatched-' + item['number']">
              <td><code>{{ item['identifier'] }}</code> #{{ item['number'] }}</td>
              <td>{{ item['kind'] }}</td>
              <td [attr.data-testid]="'gh-state-' + item['number']">{{ stateLabel(item['state']) }}</td>
              <td>
                @for (part of item['parts']; track part['id']) {
                  <div><code>{{ part['rt_id'] || part['role'] || part['id'] }}</code>: {{ part['state'] }}
                    @if (part['result']) { — {{ part['result'] }} }</div>
                }
              </td>
              <td>{{ item['reason'] }}</td>
            </tr>
          } @empty {
            <tr><td colspan="5" class="muted">нічого не передано</td></tr>
          }
        </tbody>
      </table>
    </section>
  `,
})
export class GithubIssuesComponent implements OnDestroy {
  private readonly api = inject(LabApiService);
  readonly issues = signal<Record<string, any>[]>([]);
  readonly dispatched = signal<Record<string, any>[]>([]);
  readonly selected = signal<number[]>([]);
  readonly unavailable = signal('');
  readonly error = signal('');
  contractText = '';
  private kind = '';
  private readonly timer = setInterval(() => this.loadDispatched(), 10000);

  constructor() {
    this.load();
  }

  ngOnDestroy(): void {
    clearInterval(this.timer);
  }

  setKind(event: Event): void {
    this.kind = (event.target as HTMLSelectElement).value;
    this.load();
  }

  load(): void {
    this.error.set('');
    this.api.githubIssues(this.kind).subscribe({
      next: (data) => {
        this.issues.set(data['issues'] || []);
        this.unavailable.set(data['available'] ? '' : data['reason'] || 'GitHub недоступний');
        const open = new Set(this.issues().map((item) => item['number']));
        this.selected.update((all) => all.filter((number) => open.has(number)));
      },
      error: (err) => {
        this.issues.set([]);
        this.unavailable.set('GitHub недоступний');
        this.error.set(String(err?.error?.detail || err?.message || err));
      },
    });
    this.loadDispatched();
  }

  loadDispatched(): void {
    this.api.dispatchedIssues().subscribe({
      next: (data) => this.dispatched.set(data.dispatched || []),
      error: () => undefined,
    });
  }

  toggle(number: number): void {
    this.selected.update((all) => all.includes(number) ? all.filter((item) => item !== number) : [...all, number]);
  }

  hasSelectedImplementation(): boolean {
    const sel = new Set(this.selected());
    return this.issues().some((item) => sel.has(item['number']) && item['kind'] === 'i');
  }

  loadTemplate(): void {
    this.api.taskContractTemplate().subscribe({
      next: (data) => {
        this.contractText = String(data['template_markdown'] || '');
      },
      error: (err) => this.error.set(String(err?.error?.detail || err?.message || err)),
    });
  }

  dispatch(): void {
    this.error.set('');
    const contract = this.contractText.trim() || null;
    this.api.dispatchIssues(this.selected(), contract).subscribe({
      next: () => {
        this.selected.set([]);
        this.contractText = '';
        this.loadDispatched();
      },
      error: (err) => this.error.set(String(err?.error?.detail || err?.message || err)),
    });
  }

  stateLabel(state: string): string {
    return ({ QUEUED: 'у черзі', RUNNING: 'виконується', PAUSED: 'призупинено', COMPLETED: 'завершено',
              FAILED: 'помилка', BLOCKED: 'заблоковано' } as Record<string, string>)[state] || state;
  }
}
