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
  template: `<div class="bg-card rounded-xl border border-border p-4" data-testid="settings-integrations">
    <p class="text-sm text-muted-foreground mb-3">{{ 'Стан підключень' | t }}</p>
    <p class="text-sm text-muted-foreground mb-4">{{ 'Ключі й паролі змінюються в розділі «Налаштування → Інтеграції та ключі»; збережений ключ сам по собі не підтверджує готовність сервісу.' | t }}</p>
    <p class="text-sm text-muted-foreground mb-4">{{ 'Служби, з якими працює Vertep. Канали публікації та їхній стан — у «Бренди → Канали».' | t }}</p>
    <button type="button" (click)="ngOnInit()" [disabled]="loading()" data-testid="publisher-test" class="px-3 py-2 rounded-lg bg-primary text-primary-foreground mb-3 disabled:opacity-50">{{ 'Перевірити підключення' | t }}</button>
    <app-loading-state *ngIf="loading()" /><app-error-state *ngIf="error()" [message]="error()!" />
    <div *ngIf="!loading() && !error()" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      <div *ngFor="let svc of services()" class="bg-card border rounded-xl min-w-0 p-4" [attr.data-tone]="serviceTone(svc.val)" [attr.data-testid]="'service-status-' + svc.key">
        <div class="flex flex-wrap justify-between items-center gap-2">
          <span class="font-semibold">{{ svc.label }}</span>
          <span class="rounded-full px-2 py-1 text-xs font-medium" [ngClass]="toneClass(serviceTone(svc.val))">{{ serviceStatus(svc.val) | t }}</span>
        </div>
        <p *ngIf="svc.val?.detail" class="text-xs text-muted-foreground mt-1">{{ svc.val!.detail! | t }}</p>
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
      green: 'mc-health-ok-surface text-success',
      yellow: 'bg-warning/10 text-warning',
      red: 'mc-health-error-surface text-destructive',
      neutral: 'bg-secondary text-muted-foreground',
    }[tone];
  }
}
