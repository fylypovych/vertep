import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { ProviderMatrixEntry, SettingsApiService } from '../../core/api/settings.api';
import { IntegrationStatus } from '../../core/models';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

type Tone = 'green' | 'yellow' | 'red' | 'neutral';

interface ServiceProbe {
  status?: string;
  http_status?: number;
  detail?: string;
  error?: string;
}

interface Integration {
  key: string; label: string; group: string; tone: Tone; status: string; detail?: string; link: string; tab: string;
}

@Component({
  selector: 'app-settings-integrations',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterLink, LoadingStateComponent, ErrorStateComponent],
  template: `<div class="bg-card rounded-xl border border-border p-4" data-testid="settings-integrations">
    <p class="text-sm text-muted-foreground mb-3">{{ 'Стан підключень' | t }}</p>
    <p class="text-sm text-muted-foreground mb-4">{{ 'Ключі й паролі змінюються в розділі «Налаштування → Інтеграції та ключі»; збережений ключ сам по собі не підтверджує готовність сервісу.' | t }}</p>
    <p class="text-sm text-muted-foreground mb-4">{{ 'Служби, з якими працює Vertep. Канали публікації та їхній стан — у «Бренди → Канали».' | t }}</p>
    <button type="button" (click)="ngOnInit()" [disabled]="loading()" data-testid="publisher-test" class="px-3 py-2 rounded-lg bg-primary text-primary-foreground mb-3 disabled:opacity-50">{{ 'Перевірити підключення' | t }}</button>
    <app-loading-state *ngIf="loading()" /><app-error-state *ngIf="error()" [message]="error()!" />
    @if (!loading() && !error()) {
      <div class="flex flex-wrap gap-2 mb-3">
        <label class="text-xs text-muted-foreground">{{ 'Категорія' | t }}
          <select data-testid="integrations-category" class="mt-1 block rounded-lg border border-border bg-background px-3 py-2 text-sm" [ngModel]="category()" (ngModelChange)="category.set($event)">
            <option value="">{{ 'Усі' | t }}</option>
            @for (name of categories; track name) { <option [value]="name">{{ name | t }}</option> }
          </select>
        </label>
        <label class="text-xs text-muted-foreground">{{ 'Стан' | t }}
          <select data-testid="integrations-state" class="mt-1 block rounded-lg border border-border bg-background px-3 py-2 text-sm" [ngModel]="onlyProblems()" (ngModelChange)="onlyProblems.set($event)">
            <option [ngValue]="false">{{ 'Усі' | t }}</option><option [ngValue]="true">{{ 'Потребують уваги' | t }}</option>
          </select>
        </label>
      </div>
      @for (group of visibleGroups(); track group.name) {
        <h3 class="mt-4 mb-2 text-sm font-semibold">{{ group.name | t }}</h3>
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="integrations-group">
          @for (item of group.items; track item.key) {
            <div class="bg-card border border-border rounded-xl min-w-0 p-4" [attr.data-tone]="item.tone" [attr.data-testid]="'service-status-' + item.key">
              <div class="flex flex-wrap justify-between items-center gap-2">
                <span class="font-semibold">{{ item.label | t }}</span>
                <span class="rounded-full px-2 py-1 text-xs font-medium" [ngClass]="toneClass(item.tone)">{{ item.status | t }}</span>
              </div>
              @if (item.detail) { <p class="text-xs text-muted-foreground mt-1">{{ item.detail | t }}</p> }
              <a class="inline-block mt-2 text-sm text-primary hover:underline" [routerLink]="item.link" [queryParams]="item.tab ? { tab: item.tab } : null">{{ 'Налаштувати' | t }}</a>
            </div>
          }
        </div>
      } @empty { <p class="text-sm text-muted-foreground">{{ 'Нічого не знайдено' | t }}</p> }
    }
  </div>`,
})
export class IntegrationsSectionComponent implements OnInit {
  integrations = signal<IntegrationStatus | null>(null);
  secrets = signal<Record<string, boolean> | null>(null);
  matrix = signal<Record<string, ProviderMatrixEntry> | null>(null);
  readonly categories = ['Моделі', 'Мовлення і відео', 'Зв’язок і публікація'];
  readonly category = signal('');
  readonly onlyProblems = signal(false);
  loading = signal(false);
  error = signal<string | null>(null);

  constructor(private settings: SettingsApiService) {}

  ngOnInit(): void {
    this.error.set(null);
    this.loading.set(true);
    this.settings.secrets().subscribe({ next: data => this.secrets.set(data.secrets ?? null), error: () => this.secrets.set(null) });
    this.settings.providers().subscribe({ next: data => this.matrix.set(data.matrix ?? null), error: () => this.matrix.set(null) });
    this.settings.integrations().subscribe({
      next: (data) => { this.integrations.set(data as unknown as IntegrationStatus); this.loading.set(false); },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  private readonly items = computed<Integration[]>(() => {
    const probes = this.integrations();
    const probe = (key: 'ollama' | 'comfyui', label: string, tab: string): Integration => {
      const val = probes?.[key] as ServiceProbe | undefined;
      return { key, label, group: 'Моделі', tone: this.serviceTone(val), status: this.serviceStatus(val), detail: val?.detail, link: '/mc/settings', tab };
    };
    // A saved key or address is a fact about the settings, not a proof that the service answers.
    const saved = (key: string, label: string, group: string, configured: boolean | undefined, tab: string): Integration => ({
      key, label, group, tone: 'neutral', link: '/mc/settings', tab,
      status: configured === undefined ? 'Немає даних' : configured ? 'Налаштовано' : 'Не налаштовано',
    });
    const secret = (name: string) => this.secrets()?.[name];
    const slot = (name: string) => this.matrix()?.[name]?.configured;
    const channels = probes?.publisher && Object.values(probes.publisher);
    return [
      probe('ollama', 'Ollama', 'models'), probe('comfyui', 'ComfyUI', 'comfyui'),
      saved('external-ai', 'Зовнішній AI', 'Моделі', secret('external_ai_api_key'), 'secrets'),
      saved('tts', 'Синтез мовлення (TTS)', 'Мовлення і відео', slot('tts'), 'providers'),
      saved('stt', 'Розпізнавання мовлення (STT)', 'Мовлення і відео', slot('stt'), 'providers'),
      saved('lipsync', 'Синхронізація губ', 'Мовлення і відео', slot('lipsync'), 'providers'),
      saved('moneyprinter', 'MoneyPrinterTurbo', 'Мовлення і відео', secret('money_printer_token'), 'video-engine'),
      saved('telegram', 'Telegram-бот', 'Зв’язок і публікація', secret('telegram_bot_token'), 'telegram'),
      saved('smtp', 'Пошта (SMTP)', 'Зв’язок і публікація', secret('smtp_password'), 'secrets'),
      { ...saved('channels', 'Канали публікації', 'Зв’язок і публікація', channels?.some(channel => channel.configured), ''), link: '/mc/brands' },
    ];
  });

  visibleGroups(): { name: string; items: Integration[] }[] {
    return this.categories.filter(name => !this.category() || name === this.category())
      .map(name => ({ name, items: this.items().filter(item => item.group === name
        && (!this.onlyProblems() || item.tone === 'red' || item.tone === 'yellow')) }))
      .filter(group => group.items.length);
  }

  /** Unreachable is red; NOT_DEPLOYED is neutral; an answer with an HTTP error is yellow; a clean answer is green. */
  serviceTone(val?: ServiceProbe): Tone {
    if (val?.status === 'NOT_DEPLOYED') return 'neutral';
    if (val?.status !== 'ONLINE') return 'red';
    return (val.http_status ?? 200) >= 400 ? 'yellow' : 'green';
  }

  serviceStatus(val?: ServiceProbe): string {
    const tone = this.serviceTone(val);
    if (tone === 'neutral') return 'Не розгорнуто';
    return tone === 'red' ? 'OFFLINE' : tone === 'yellow' ? 'Відповідає з помилкою' : 'ONLINE';
  }

  toneClass(tone: Tone): string {
    return {
      green: 'mc-health-ok-surface text-success',
      yellow: 'bg-warning/10 text-warning',
      red: 'mc-health-error-surface text-destructive',
      neutral: 'bg-secondary text-muted-foreground',
    }[tone];
  }
}
