import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { Component, Directive, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { SettingsApiService, ProviderMatrixEntry } from '../../core/api/settings.api';
import { PolicyService } from '../../core/services/policy.service';
import { ToastService } from '../../core/services/toast.service';
import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

const SLOT_LABELS: Record<string, string> = {
  llm: 'Генерація тексту (LLM)',
  tts: 'Синтез мовлення (TTS)',
  stt: 'Розпізнавання мовлення (STT)',
  lipsync: 'Синхронізація губ',
  compute: 'Обчислення (Compute)',
  image: 'Генерація зображень',
  video: 'Генерація відео',
  publisher: 'Публікація',
};

@Directive()
export abstract class ProvidersSectionController implements OnInit {
  private readonly settingsApi = inject(SettingsApiService);
  private readonly policy = inject(PolicyService);
  private readonly toast = inject(ToastService);
  private readonly router = inject(Router);

  readonly matrix = signal<Record<string, ProviderMatrixEntry>>({});
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);
  readonly switching = signal(false);
  readonly switchError = signal<string | null>(null);
  readonly selected: Record<string, string> = {};

  private readonly switchableSlots = new Set(['llm', 'tts', 'compute', 'image', 'video']);

  readonly canEdit = computed(() => this.policy.can('update_settings').allowed);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }

  readonly entries = computed<[string, ProviderMatrixEntry][]>(() =>
    Object.entries(this.matrix()).filter(([slot]) => slot !== 'video_engine'),
  );

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.loading.set(true);
    this.error.set(null);
    this.settingsApi.providers().subscribe({
      next: (resp) => {
        this.matrix.set(resp.matrix || {});
        this.loading.set(false);
      },
      error: (err) => {
        this.error.set(err?.error?.detail || err?.message || 'Не вдалося завантажити провайдери');
        this.loading.set(false);
      },
    });
  }

  slotLabel(slot: string): string {
    return SLOT_LABELS[slot] ?? slot;
  }

  statusLabel(slot: string): string {
    if (slot === 'stt' || slot === 'lipsync') return 'URL у CORE';
    return 'Налаштовано';
  }

  switchable(slot: string, entry: ProviderMatrixEntry | undefined): boolean {
    return !!entry && this.switchableSlots.has(slot) && Array.isArray(entry.options) && entry.options.length > 1;
  }

  choice(slot: string, entry: ProviderMatrixEntry | undefined): string {
    return this.selected[slot] || String(entry?.['selected_backend'] || entry?.backend || '');
  }

  isDirty(slot: string, entry: ProviderMatrixEntry | undefined): boolean {
    const picked = this.choice(slot, entry);
    return picked !== (entry?.['selected_backend'] || entry?.backend);
  }

  switchBackend(slot: string, backend: string): void {
    const entry = this.matrix()[slot];
    if (!this.switchable(slot, entry) || !entry?.options?.includes(backend)
        || !this.isDirty(slot, entry) || this.switching() || !this.canEdit()) return;
    this.switching.set(true);
    this.switchError.set(null);
    this.settingsApi.switchProvider(slot, backend).subscribe({
      next: (result) => {
        this.switching.set(false);
        this.selected[slot] = result.backend;
        if (result.matrix) this.matrix.set(result.matrix);
        if (result.worker_activation?.status === 'AWAITING_WORKER') {
          this.toast.show('Конфігурацію збережено; очікується підтвердження Worker.', 'info');
        } else {
          this.toast.show(`Слот ${slot}: ${result.backend}`, 'success');
        }
      },
      error: (err) => {
        this.switching.set(false);
        this.switchError.set(err?.error?.detail || err?.message || 'Не вдалося змінити бекенд');
      },
    });
  }
}

@Component({
  selector: 'app-settings-providers',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink, TPipe, LoadingStateComponent, ErrorStateComponent],
  template: `
    <div class="mc-settings-surface bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-providers">
      <h3 class="text-lg font-semibold mb-1">{{ 'Провайдери конвеєра' | t }}</h3>
      <p class="text-sm text-slate-500 mb-4">{{ 'Тут можна обрати бекенд для етапів, які підтримують перемикання. Сервіси й облікові записи налаштовуються окремо.' | t }}</p>

      <app-loading-state *ngIf="loading()" />
      <app-error-state *ngIf="error()" [message]="error()!" (retry)="load()" />

      @if (!loading() && !error()) {
        <div class="mc-settings-adaptive-grid grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="providers-matrix">
          @for (entry of entries(); track entry[0]) {
            <section class="mc-settings-subcard border border-slate-200 rounded-xl p-4" [attr.data-testid]="'provider-slot-' + entry[0]">
              <div class="flex items-center justify-between gap-2 mb-2">
                <h4 class="font-semibold text-slate-900 text-sm">{{ slotLabel(entry[0]) | t }}</h4>
                @if (entry[0] !== 'publisher') {
                  <span class="text-xs" [class.text-emerald-700]="entry[1]?.['configured']" [class.text-slate-500]="!entry[1]?.['configured']">
                    {{ statusLabel(entry[0]) | t }}: {{ (entry[1]?.['configured'] ? 'Так' : 'Ні') | t }}
                  </span>
                }
              </div>
              <div class="text-sm font-medium mb-3" [attr.data-testid]="'provider-current-' + entry[0]">
                {{ entry[1]?.['backend'] || '-' }}
                @if (entry[1]?.['activation_status']) {
                  <small class="block text-amber-700">{{ 'Очікує Worker:' | t }} {{ entry[1]?.['selected_backend'] }}</small>
                }
              </div>
              <div class="flex flex-wrap items-center gap-2">
                @if (switchable(entry[0], entry[1])) {
                  <select class="border rounded px-2 py-1 text-sm grow"
                          [attr.data-testid]="'provider-select-' + entry[0]"
                          [ngModel]="choice(entry[0], entry[1])"
                          (ngModelChange)="selected[entry[0]] = $any($event)"
                          [disabled]="!canEdit() || switching()">
                    @for (option of entry[1]?.['options'] || []; track option) {
                      <option [value]="option">{{ option }}</option>
                    }
                  </select>
                  <button type="button"
                          class="px-3 py-1 bg-emerald-600 text-white rounded text-sm disabled:opacity-50"
                          [disabled]="!canEdit() || switching() || !isDirty(entry[0], entry[1])"
                          (click)="switchBackend(entry[0], choice(entry[0], entry[1]))"
                          [attr.data-testid]="'provider-switch-' + entry[0]">
                    {{ 'Застосувати' | t }}
                  </button>
                } @else if (entry[0] !== 'stt' && entry[0] !== 'lipsync' && entry[0] !== 'publisher') {
                  <span class="text-slate-500 text-sm">{{ 'На цьому екрані лише перегляд' | t }}</span>
                }
              </div>
              @if (entry[0] === 'stt' || entry[0] === 'lipsync') {
                <p class="text-sm text-slate-600 mt-2">
                  {{ 'Перемикача тут немає: сервіс запускає адміністратор на вузлі Worker.' | t }}
                  {{ 'Позначка URL у CORE не підтверджує готовність Worker.' | t }}
                </p>
                <p class="text-sm text-slate-600 mt-2">
                  {{ 'Профіль Docker Compose:' | t }}
                  <code>{{ entry[0] === 'stt' ? 'stt' : 'musetalk' }}</code> ·
                  {{ 'Змінна Worker:' | t }}
                  <code>{{ entry[0] === 'stt' ? 'STT_URL' : 'MUSETALK_URL' }}</code>
                  · {{ 'Можливість Worker:' | t }}
                  <code>{{ entry[0] === 'stt' ? 'speech_recognition' : 'avatar_lipsync' }}</code>
                </p>
                @if (entry[0] === 'lipsync') {
                  <p class="text-sm text-slate-600 mt-2">{{ 'MuseTalk потребує NVIDIA CUDA та файлів моделей на вузлі.' | t }}</p>
                }
                <a [routerLink]="[routePrefix + '/workers']"
                   class="inline-block mt-3 text-sm text-emerald-700 hover:underline"
                   [attr.data-testid]="'providers-worker-link-' + entry[0]">
                  {{ 'Перевірити вузли Worker' | t }}
                </a>
              }
              @if (entry[0] === 'publisher') {
                <p class="text-sm text-slate-600 mt-2">
                  {{ 'Бекенд фіксований. Канали й доступи задаються окремо для кожного бренду.' | t }}
                </p>
                <a [routerLink]="[routePrefix + '/brands']"
                   class="inline-block mt-3 text-sm text-emerald-700 hover:underline"
                   data-testid="providers-publisher-channels-link">
                  {{ 'Бренди → Канали' | t }}
                </a>
              }
              @if (entry[0] === 'llm' && (entry[1]?.['backend'] === 'ollama' || entry[1]?.['selected_backend'] === 'ollama')) {
                <a [routerLink]="[routePrefix + '/settings']" [queryParams]="{ tab: 'models' }"
                   class="inline-block mt-3 text-sm text-emerald-700 hover:underline"
                   data-testid="providers-ollama-models-link">
                  {{ 'Налаштувати моделі Ollama' | t }}
                </a>
              }
              @if (entry[0] === 'image' && (entry[1]?.['backend'] === 'vertep-worker' || entry[1]?.['selected_backend'] === 'vertep-worker')) {
                <a [routerLink]="[routePrefix + '/settings']" [queryParams]="{ tab: 'models' }" fragment="comfyui-checkpoint"
                   class="inline-block mt-3 text-sm text-emerald-700 hover:underline"
                   data-testid="providers-comfyui-models-link">
                  {{ 'Налаштувати модель ComfyUI' | t }}
                </a>
              }
            </section>
          }
        </div>
      }
      @if (switchError()) {
        <div class="text-red-600 text-sm mt-3" data-testid="provider-switch-error">{{ switchError()! | t }}</div>
      }
    </div>
  `,
})
export class ProvidersSectionComponent extends ProvidersSectionController {}

@Component({
  selector: 'app-mc-settings-providers',
  standalone: true,
  host: { 'data-settings-layout': 'mc' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [CommonModule, FormsModule, RouterLink, TPipe, LoadingStateComponent, ErrorStateComponent],
  templateUrl: '../../mc/settings/providers.component.html',
})
export class McProvidersSectionComponent extends ProvidersSectionController {
  readonly providerSearch = signal('');
  matchingProviders(): [string, ProviderMatrixEntry][] {
    const term = this.providerSearch().trim().toLocaleLowerCase();
    return this.entries().filter(([slot,entry]) => !term || [slot, this.slotLabel(slot), String(entry.backend || '')].some(v => v.toLocaleLowerCase().includes(term)));
  }
}
