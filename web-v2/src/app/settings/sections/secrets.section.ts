import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { panelRoutePrefix } from '../../core/services/ui-version.service';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, Input, OnInit, ViewChild, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { SettingsApiService } from '../../core/api/settings.api';
import { ToastService } from '../../core/services/toast.service';
import { SecretGroup, SecretGroupsComponent, SecretGroupsController, McSecretGroupsComponent } from './secret-groups.component';

/** Settings → Ключі інтеграцій: keys of services Vertep itself uses; publishing lives in Бренди → Канали (#502). */
@Directive()
export abstract class SecretsSectionController implements OnInit {
  @Input() showPublishingHint = true;
  private readonly router = inject(Router);
  get routePrefix(): string { return panelRoutePrefix(this.router.url); }
  @ViewChild('groups') private groups?: SecretGroupsController;
  secretSaving = signal(false);
  extraSecretNames = signal<string[]>([]);
  newSecretName = '';
  newSecretValue = '';

  readonly serviceGroups: SecretGroup[] = [
    { id: 'moneyprinter', label: 'MoneyPrinterTurbo', names: ['money_printer_token'] },
    { id: 'ai', label: 'Зовнішній AI', names: ['external_ai_api_key'] },
    { id: 'email', label: 'Пошта (SMTP)', names: ['smtp_password'] },
    { id: 'system', label: 'Системні ключі', names: ['license_key', 'ssh_private_key'] },
  ];

  constructor(private settings: SettingsApiService, private toast: ToastService) {}

  ngOnInit(): void {
    const grouped = new Set(this.serviceGroups.flatMap(group => group.names));
    grouped.add('telegram_bot_token');
    this.settings.secrets().subscribe({
      next: (data) => {
        const available = Object.keys(data.secrets || {}).filter(name => !grouped.has(name)).sort();
        this.extraSecretNames.set(available);
      },
      error: () => {},
    });
  }

  createSecret(): void {
    if (!this.newSecretName || !this.newSecretValue) return;
    this.secretSaving.set(true);
    this.settings.updateSecret(this.newSecretName, this.newSecretValue).subscribe({
      next: () => { this.toast.show('Секрет створено', 'success'); this.newSecretName = ''; this.newSecretValue = ''; this.secretSaving.set(false); this.groups?.load(); },
      error: (err) => { this.secretSaving.set(false); this.toast.show(err.message || 'Помилка', 'error'); },
    });
  }
}

@Component({
  selector: 'app-settings-secrets',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterLink, SecretGroupsComponent],
  template: `
    <div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-secrets">
      <h3 class="text-lg font-semibold mb-4">{{ 'Ключі інтеграцій' | t }}</h3>
      <p class="text-sm text-slate-600 mb-2">{{ 'Тут зберігаються токени, API keys і паролі сервісів, з якими працює Vertep. «Збережено» означає наявність значення, а не перевірку його дійсності чи готовність підключення. Доступність сервісів показано в розділі «Стан підключень».' | t }}</p>
      @if (showPublishingHint) {
        <p class="text-sm text-slate-600 mb-4" data-testid="secrets-publishing-moved">{{ 'Облікові дані каналів публікації задаються в' | t }}
          <a [routerLink]="[routePrefix + '/brands']" class="text-blue-700">«{{ 'Бренди → Канали' | t }}»</a>, {{ 'токен бота керування — у вкладці' | t }}
          <a [routerLink]="[routePrefix + '/settings']" [queryParams]="{ tab: 'telegram' }" class="text-blue-700">«{{ 'Telegram-бот' | t }}»</a>.</p>
      }
      <app-secret-groups #groups [groups]="serviceGroups" />
      <div class="mt-4 pt-4 border-t border-slate-200">
        <h4 class="text-sm font-medium text-slate-700 mb-2">{{ 'Новий секрет' | t }}</h4>
        <p class="text-xs text-slate-500 mb-2">{{ 'Оберіть дозволену системну назву ключа (секрети каналів публікації краще задавати в «Бренди → Канали»).' | t }}</p>
        <div class="flex flex-wrap gap-2">
          <label class="sr-only" for="new-secret-name">{{ 'Назва секрету' | t }}</label>
          <select id="new-secret-name" [(ngModel)]="newSecretName"
                  class="px-3 py-2 border border-slate-200 rounded-lg text-sm min-w-56">
            <option value="">{{ 'Оберіть ключ' | t }}</option>
            @for (name of extraSecretNames(); track name) {
              <option [value]="name">{{ name }}</option>
            }
          </select>
          <label class="sr-only" for="new-secret-value">{{ 'Значення секрету' | t }}</label>
          <input id="new-secret-value" [(ngModel)]="newSecretValue" type="password" placeholder="{{ 'Значення' | t }}"
                 class="px-3 py-2 border border-slate-200 rounded-lg text-sm flex-1 min-w-48">
          <button (click)="createSecret()" [disabled]="!newSecretName || !newSecretValue || secretSaving()"
                  class="px-3 py-2 bg-emerald-600 text-white rounded-lg text-sm disabled:opacity-50">
            {{ 'Створити' | t }}
          </button>
        </div>
      </div>
    </div>`,
})
export class SecretsSectionComponent extends SecretsSectionController {}

@Component({
  selector: "app-mc-settings-secrets",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule, RouterLink, McSecretGroupsComponent],
  templateUrl: "../../mc/settings/secrets.component.html",
})
export class McSecretsSectionComponent extends SecretsSectionController {}
