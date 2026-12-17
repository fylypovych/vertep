import { HttpClient, HttpContext } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, Input, OnChanges, OnDestroy, inject, signal } from '@angular/core';
import { Subscription } from 'rxjs';
import { BaseApiService } from '../core/api/base-api.service';
import { TPipe } from '../core/i18n/t.pipe';
import { BACKGROUND_REQUEST } from '../core/interceptors/auth.interceptor';

type Mode = 'simple' | 'advanced';
type State = { mode: Mode; epoch: number };

@Component({
  selector: 'app-character-mode',
  standalone: true,
  imports: [TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="space-y-2 rounded-lg border p-3" data-testid="character-engine-mode" aria-label="{{ 'Режим Character Engine' | t }}">
      <h3 class="font-semibold">{{ 'Режим Character Engine' | t }}</h3>
      @if (state(); as current) {
        <p>{{ 'Поточний:' | t }} {{ (current.mode === 'simple' ? 'Простий' : 'Розширений') | t }}</p>
        <label class="block">{{ 'Новий режим' | t }}
          <select class="rounded border bg-transparent p-1" [value]="selected()" [disabled]="busy()"
                  (change)="choose($any($event.target).value)" data-testid="character-mode-select">
            <option value="simple">{{ 'Простий (за замовчуванням)' | t }}</option>
            <option value="advanced">{{ 'Розширений' | t }}</option>
          </select>
        </label>
        <button type="button" class="rounded border px-2 py-1 disabled:opacity-50"
                [disabled]="busy() || selected() === current.mode" (click)="save()"
                data-testid="character-mode-save">{{ 'Зберегти режим' | t }}</button>
      }
      @if (message()) {
        <p role="status">{{ message() | t }}</p>
        @if (!busy()) { <button type="button" class="rounded border px-2 py-1" (click)="load()">{{ 'Оновити режим' | t }}</button> }
      }
    </section>
  `,
})
export class CharacterModeComponent implements OnChanges, OnDestroy {
  @Input({ required: true }) brand!: string;
  @Input({ required: true }) character!: string;
  private http = inject(HttpClient);
  private base = inject(BaseApiService);
  private request?: Subscription;
  readonly state = signal<State | null>(null);
  readonly selected = signal<Mode>('simple');
  readonly message = signal('');
  readonly busy = signal(false);

  private url(): string {
    return `${this.base.url}/modules/character_engine/v1/modes/${this.base.enc(this.brand)}/${this.base.enc(this.character)}`;
  }

  private accept(state: State): boolean {
    if (!state || !['simple', 'advanced'].includes(state.mode) ||
        !Number.isSafeInteger(state.epoch) || state.epoch < 0) return false;
    this.state.set(state);
    this.selected.set(state.mode);
    return true;
  }

  ngOnChanges(): void { this.load(); }
  ngOnDestroy(): void { this.request?.unsubscribe(); }
  choose(value: string): void {
    if (value === 'simple' || value === 'advanced') this.selected.set(value);
  }

  load(): void {
    this.request?.unsubscribe();
    this.state.set(null);
    this.busy.set(false);
    this.message.set('');
    if (![this.brand, this.character].every(id => /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(id))) {
      this.message.set('Режим недоступний для цього персонажа.');
      return;
    }
    this.busy.set(true);
    this.message.set('Завантаження режиму…');
    this.request = this.http.get<State>(this.url(), {
      headers: this.base.headers(), context: new HttpContext().set(BACKGROUND_REQUEST, true),
    }).subscribe({
      next: value => {
        this.busy.set(false);
        this.message.set(this.accept(value) ? '' : 'Не вдалося прочитати режим.');
      },
      error: () => {
        this.busy.set(false);
        this.message.set('Режим недоступний. Перевірте, чи підключений Character Engine.');
      },
    });
  }

  save(): void {
    const current = this.state();
    const mode = this.selected();
    if (!current || this.busy() || mode === current.mode) return;
    this.busy.set(true);
    this.message.set('');
    this.request = this.http.put<State>(this.url(), { mode, expected_epoch: current.epoch }, {
      headers: this.base.headers(), context: new HttpContext().set(BACKGROUND_REQUEST, true),
    }).subscribe({
      next: value => {
        this.busy.set(false);
        if (this.accept(value)) {
          this.message.set('Режим збережено.');
        } else {
          this.state.set(null);
          this.message.set('Не вдалося підтвердити збереження. Оновіть режим.');
        }
      },
      error: error => {
        this.busy.set(false);
        this.state.set(null);
        this.message.set(error.status === 409
          ? 'Режим уже змінено. Оновіть його перед повторною спробою.'
          : 'Не вдалося підтвердити збереження. Оновіть режим.');
      },
    });
  }
}
