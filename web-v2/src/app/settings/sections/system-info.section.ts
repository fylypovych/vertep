import { RouterLink } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { SystemApiService } from '../../core/api/system.api';
import { ProviderMatrixEntry } from '../../core/api/settings.api';
import { SystemStatus } from '../../core/models';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';

@Component({
  selector: 'app-settings-system-info',
  standalone: true,
  imports: [TPipe, CommonModule, LoadingStateComponent, ErrorStateComponent, RouterLink],
  template: `
<div class="space-y-4 min-w-0" data-testid="settings-system-info">
  <app-loading-state *ngIf="loading()" />
  <app-error-state *ngIf="error()" [message]="error()!" (retry)="ngOnInit()" />
  @if (status(); as system) {
    <section class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3" data-testid="system-info">
      <p class="bg-card border border-border rounded-xl p-4 text-sm">
        {{ 'Стан:' | t }}
        <span class="font-semibold" [ngClass]="systemOk ? 'text-success' : 'text-destructive'">{{ systemStateLabel | t }}</span>
      </p>
      <p class="bg-card border border-border rounded-xl p-4 text-sm">{{ 'Версія:' | t }} <strong>{{ system.version || '—' }}</strong></p>
      @for (check of [
        { label: 'Ядро:', value: system.core },
        { label: 'База даних:', value: system.postgres },
        { label: 'Redis:', value: system.redis }
      ]; track check.label) {
        <p class="bg-card border border-border rounded-xl p-4 text-sm">
          {{ check.label | t }}
          <span class="font-semibold" [ngClass]="check.value === 'OK' ? 'text-success' : check.value ? 'text-destructive' : 'text-muted-foreground'">{{ (check.value || '—') | t }}</span>
        </p>
      }
      <div class="bg-card border border-border rounded-xl p-4 text-sm">
        <p>{{ 'Поточна:' | t }} <strong data-testid="status-update-current-version">{{ system.update?.['current_version'] || '—' }}</strong></p>
        <p>{{ 'Доступна:' | t }} <strong data-testid="status-update-available-version">{{ system.update?.['available_version'] || '—' }}</strong></p>
        <a routerLink="/mc/settings" [queryParams]="{tab:'update'}" class="inline-block mt-2 text-primary hover:underline">{{ 'Оновлення' | t }}</a>
      </div>
    </section>
  }
  <h2 class="text-base font-semibold">{{ 'Провайдери конвеєра' | t }}</h2>
  @if (backendsList().length) {
    <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3" data-testid="backends-table">
      @for (entry of backendsList(); track entry[0]) {
        <section class="bg-card border border-border rounded-xl p-4 min-w-0" [attr.data-testid]="'backend-row-' + entry[0]">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
            <h3 class="font-semibold text-foreground">{{ entry[0] }}</h3>
            <span class="text-xs" [class.text-success]="entry[1]?.['configured']" [class.text-muted-foreground]="!entry[1]?.['configured']">{{ 'Налаштовано' | t }}: {{ (entry[1]?.['configured'] ? 'Так' : 'Ні') | t }}</span>
          </div>
          <p class="text-sm text-muted-foreground">{{ 'Бекенд' | t }}</p>
          <div class="text-sm font-medium mb-3 break-words" [attr.data-testid]="'backend-current-' + entry[0]">{{ entry[1]?.['backend'] || '—' }}
            @if (entry[1]?.['activation_status']) { <small class="block text-warning">{{ 'Очікує Worker:' | t }} {{ entry[1]?.['selected_backend'] }}</small> }
          </div>
          <a routerLink="/mc/settings" [queryParams]="{tab:'providers'}" class="inline-block text-sm text-primary hover:underline">{{ 'Провайдери' | t }}</a>
          @if (entry[0] === 'llm' && (entry[1]?.['backend'] === 'ollama' || entry[1]?.['selected_backend'] === 'ollama')) {
            <a routerLink="/mc/settings" [queryParams]="{tab:'models'}" data-testid="ollama-models-link" class="block mt-2 text-sm text-primary hover:underline">{{ 'Налаштувати моделі Ollama' | t }}</a>
          }
          @if (entry[0] === 'image' && (entry[1]?.['backend'] === 'vertep-worker' || entry[1]?.['selected_backend'] === 'vertep-worker')) {
            <a routerLink="/mc/settings" [queryParams]="{tab:'comfyui'}" data-testid="system-comfyui-link" class="block mt-2 text-sm text-primary hover:underline">{{ 'Налаштувати модель ComfyUI' | t }}</a>
          }
        </section>
      }
    </div>
  }
  <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
    <a routerLink="/mc/settings" [queryParams]="{tab:'dispatch'}" class="block bg-card border border-border rounded-xl p-4 hover:text-primary">{{ 'Розподіл задач' | t }}</a>
    <a routerLink="/mc/settings" [queryParams]="{tab:'lab'}" class="block bg-card border border-border rounded-xl p-4 hover:text-primary">{{ 'Підключення лабораторії' | t }}</a>
  </div>
</div>`,
})
export class SystemInfoSectionComponent implements OnInit {
  status = signal<SystemStatus | null>(null);
  loading = signal(false);
  error = signal<string | null>(null);
  get systemOk(): boolean {
    const s = this.status()?.system?.state?.toUpperCase();
    return s === 'NORMAL' || s === 'OK' || s === 'HEALTHY';
  }

  get systemStateLabel(): string {
    const state = this.status()?.system?.state?.toUpperCase();
    const labels: Record<string, string> = {
      NORMAL: 'Нормальний', OK: 'Працює', HEALTHY: 'Працює',
      MAINTENANCE: 'Обслуговування', UPDATING: 'Оновлення',
      EMERGENCY: 'Аварія', FAILED: 'Помилка', ERROR: 'Помилка',
    };
    return state ? (labels[state] ?? state) : 'Невідомо';
  }

  readonly backendsList = computed<[string, ProviderMatrixEntry][]>(() => {
    const providers = this.status()?.providers;
    if (!providers) return [];
    return Object.entries(providers as unknown as Record<string, ProviderMatrixEntry>);
  });

  constructor(private systemApi: SystemApiService) {}

  ngOnInit(): void {
    this.error.set(null);
    this.loading.set(true);
    this.systemApi.status().subscribe({
      next: (s) => { this.status.set(s); this.loading.set(false); },
      error: (err) => { this.error.set(err.message || 'Не вдалося завантажити стан'); this.loading.set(false); },
    });
  }
}
