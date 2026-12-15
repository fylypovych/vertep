import { Component, inject, signal } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { LabApiService } from '../lab-api.service';

const SECTIONS: Record<string, string> = {
  status: 'Стан лабораторії', queue: 'Черга завдань', roles: 'Ролі', gpu: 'Ресурси GPU',
  budget: 'Використання та ліміти', policy: 'Правила доступу', issues: 'Завдання GitHub',
  evidence: 'Докази перевірок', rights: 'Запити на доступ', grants: 'Надані дозволи',
  transfers: 'Передачі', notifications: 'Сповіщення', audit: 'Журнал дій',
};

const LABELS: Partial<Record<string, string>> = {
  ...SECTIONS, workspace: 'Робоче середовище', executor: 'Виконавець', configured: 'Налаштовано',
  lease: 'Резервування GPU', handoff: 'Передача роботи', root: 'Коренева папка',
  repository_url: 'Репозиторій', branch: 'Гілка', state_dir: 'Папка стану', isolated: 'Ізольовано',
  activated: 'Активовано', active_grants: 'Чинні дозволи', standing_permissions: 'Постійні дозволи',
  forbidden_actions: 'Заборонені дії', enabled: 'Увімкнено', gpu_available: 'GPU доступний',
  free_vram_mb: 'Вільна відеопам’ять, МБ', queue_depth: 'Завдань у черзі', reserved: 'Зарезервовано',
  gpu_busy: 'GPU зайнятий', active_leases: 'Активні резервування', provider: 'Провайдер',
  contract_version: 'Версія контракту', idle_sharing_enabled: 'Спільне використання під час простою',
  runs_last_hour: 'Запуски за останню годину', runs_last_day: 'Запуски за останню добу',
  tokens_last_day: 'Токени за останню добу', known_tokens_last_day: 'Враховані токени за добу',
  usage_unknown: 'Облік неповний', max_runs_per_hour: 'Ліміт запусків на годину',
  max_runs_per_day: 'Ліміт запусків на добу', max_tokens_per_day: 'Ліміт токенів на добу',
  allowed_providers: 'Дозволені провайдери', subject: 'Об’єкт дії', rule: 'Правило',
  sequence: 'Номер запису', hash: 'Хеш запису', previous_hash: 'Хеш попереднього запису',
  path: 'Шлях до журналу', grant_id: 'Ідентифікатор дозволу', approved_by: 'Хто схвалив',
  granted_at: 'Надано', environment: 'Середовище', scope_version: 'Версія обсягу дозволу',
  revoked: 'Відкликано', pause_until: 'Пауза до', created: 'Створені', closed: 'Закриті', requests: 'Запити',
  web: 'Вебпанель', telegram: 'Telegram', info: 'Інформаційні', important: 'Важливі',
  critical: 'Критичні', verification: 'Перевірка журналу', valid: 'Цілісність журналу підтверджено',
  recent: 'Останні дії', total_records: 'Усього записів', records: 'Кількість записів',
  problems: 'Проблеми', action: 'Дія', actor: 'Хто виконав', reason: 'Причина', result: 'Результат',
  decision: 'Рішення', details: 'Подробиці', timestamp: 'Час', created_at: 'Створено',
  expires_at: 'Діє до', title: 'Назва', issue: 'Завдання', role: 'Роль', state: 'Стан',
  test_results: 'Результати тестів', passed: 'Успішно', failed: 'Помилки', skipped: 'Пропущено',
};

/** Combined configurable report; the same builder backs ``lab.cli report``. */
@Component({
  selector: 'app-reports',
  standalone: true,
  imports: [NgTemplateOutlet],
  template: `
    <h1>Комбіновані звіти</h1>
    <section class="panel">
      <p>Виберіть розділи, які потрібно включити до звіту.</p>
      <div class="choices">
        @for (section of sections; track section) {
          <label>
            <input type="checkbox" [attr.data-testid]="'report-section-' + section"
                   [checked]="picked()[section]"
                   (change)="toggle(section)">
            {{ labels[section] }}
          </label>
        }
      </div>
      <p>
        <button data-testid="report-fetch" (click)="fetch()"
                [disabled]="!pickedList().length">Сформувати звіт</button>
      </p>
      @if (error()) {
        <p class="error">{{ error() }}</p>
      }

    </section>
    @if (report(); as data) {
      <div data-testid="report-output">
        <p class="muted">Сформовано {{ display(data['generated_at']) }}</p>
        @for (key of data['sections']; track key) {
          <section class="panel">
            <h2>{{ labels[key] ?? key }}</h2>
            @let part = data['report'][key];
            <ng-container *ngTemplateOutlet="tree; context: { $implicit: keys(part).length === 1 && keys(part)[0] === key ? part[key] : part }" />
          </section>
        }
      </div>
    }
    <ng-template #tree let-value>
      @if (isList(value)) {
        @for (item of value; track $index) {
          @if (isObject(item)) {
            <details>
              <summary>{{ item.title || item.action || item.id || 'Запис ' + ($index + 1) }}</summary>
              <ng-container *ngTemplateOutlet="tree; context: { $implicit: item }" />
            </details>
          } @else {
            <span class="item">{{ display(item) }}</span>
          }
        } @empty { <span class="muted">Немає записів</span> }
      } @else if (isObject(value)) {
        <dl>
          @for (field of keys(value); track field) {
            <div [class.group]="isObject(value[field]) && !isList(value[field])">
              <dt>{{ field === 'status' ? 'Статус' : labels[field] ?? field }}</dt>
              <dd><ng-container *ngTemplateOutlet="tree; context: { $implicit: value[field] }" /></dd>
            </div>
          } @empty { <span class="muted">Немає даних</span> }
        </dl>
      } @else { {{ display(value) }} }
    </ng-template>
  `,
  styles: [`
    .choices { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr)); gap:.5rem }
    [data-testid="report-output"] { overflow-wrap:anywhere }
    h2 { margin-top:0 }
    dl, dd { margin:0 }
    dl > div { display:grid; grid-template-columns: 38% minmax(0,1fr); gap:.5rem; border-top:1px solid #253248; padding:.65rem 0 }
    dt { color:#b6c8df }
    dl > .group { display:block }
    .group > dt { color:#6ee7b7; font-weight:600; margin-bottom:.5rem }
    summary { cursor:pointer; padding:.5rem 0 }
    .item { display:inline-block; padding:.2rem .55rem; margin:.15rem; background:#1e293b; border-radius:.35rem }
    @media(max-width:600px) { dl > div { grid-template-columns:1fr } }
  `],
})
export class ReportsComponent {
  private readonly api = inject(LabApiService);
  readonly sections = Object.keys(SECTIONS);
  readonly labels = LABELS;
  readonly keys = Object.keys;
  readonly isList = Array.isArray;
  readonly dates = new Intl.DateTimeFormat('uk-UA', { dateStyle: 'medium', timeStyle: 'medium' });
  readonly picked = signal<Record<string, boolean>>(
    Object.fromEntries(this.sections.map((section) => [section, true])));
  readonly report = signal<Record<string, any> | null>(null);
  readonly error = signal('');

  pickedList(): string[] {
    return this.sections.filter((section) => this.picked()[section]);
  }

  toggle(section: string): void {
    this.picked.update((all) => ({ ...all, [section]: !all[section] }));
  }

  fetch(): void {
    this.error.set('');
    this.api.reports(this.pickedList()).subscribe({
      next: (report) => this.report.set(report),
      error: (err) => this.error.set(String(err?.message || err)),
    });
  }

  isObject(value: unknown): boolean {
    return value !== null && typeof value === 'object';
  }

  display(value: unknown): string {
    if (value == null || value === '') return 'Немає даних';
    if (typeof value === 'boolean') return value ? 'Так' : 'Ні';
    if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(value) && Number.isFinite(Date.parse(value))) {
      return this.dates.format(new Date(value));
    }
    return String(value);
  }
}
