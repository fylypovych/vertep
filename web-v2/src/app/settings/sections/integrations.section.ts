import { TPipe } from '../../core/i18n/t.pipe';
import { Component, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { SettingsApiService } from '../../core/api/settings.api';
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

@Component({
  selector: 'app-settings-integrations',
  standalone: true,
  imports: [TPipe, CommonModule, LoadingStateComponent, ErrorStateComponent],
  template: `<div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-integrations">
    <h3 class="text-lg font-semibold mb-4">{{ 'Стан підключень' | t }}</h3>
    <p class="text-sm text-slate-600 mb-4">{{ 'Ключі й паролі змінюються в розділі «Налаштування → Інтеграції та ключі»; збережений ключ сам по собі не підтверджує готовність сервісу.' | t }}</p>
    <p class="text-sm text-slate-600 mb-4">{{ 'Служби, з якими працює Vertep. Канали публікації та їхній стан — у «Бренди → Канали».' | t }}</p>
    <button type="button" (click)="ngOnInit()" [disabled]="loading()" data-testid="publisher-test" class="px-3 py-2 border rounded mb-3">{{ 'Перевірити підключення' | t }}</button>
    <app-loading-state *ngIf="loading()" /><app-error-state *ngIf="error()" [message]="error()!" />
    <div *ngIf="!loading() && !error()" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      <div *ngFor="let svc of services()" class="border rounded-xl p-4" [ngClass]="toneClass(serviceTone(svc.val))" [attr.data-tone]="serviceTone(svc.val)" [attr.data-testid]="'service-status-' + svc.key">
        <div class="flex justify-between gap-2">
          <span class="font-semibold">{{ svc.label }}</span>
          <span>{{ serviceStatus(svc.val) | t }}</span>
        </div>
        <p *ngIf="svc.val?.detail" class="text-xs text-slate-500 mt-1">{{ svc.val!.detail! | t }}</p>
      </div>
    </div>
  </div>`,
})
export class IntegrationsSectionComponent implements OnInit {
  integrations = signal<IntegrationStatus | null>(null);
  loading = signal(false);
  error = signal<string | null>(null);

  constructor(private settings: SettingsApiService) {}

  ngOnInit(): void {
    this.error.set(null);
    this.loading.set(true);
    this.settings.integrations().subscribe({
      next: (data) => { this.integrations.set(data as unknown as IntegrationStatus); this.loading.set(false); },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  services(): { key: string; label: string; val?: ServiceProbe }[] {
    return [{ key: 'ollama', label: 'Ollama', val: this.integrations()?.ollama as ServiceProbe | undefined },
            { key: 'comfyui', label: 'ComfyUI', val: this.integrations()?.comfyui as ServiceProbe | undefined }];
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
      green: 'bg-emerald-50 border-emerald-300',
      yellow: 'bg-amber-50 border-amber-300',
      red: 'bg-red-50 border-red-300',
      neutral: 'bg-slate-50 border-slate-200 text-slate-600',
    }[tone];
  }
}
