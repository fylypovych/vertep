import { MC_SETTINGS_LAYOUT } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { SettingsApiService } from '../../core/api/settings.api';
import { SystemApiService } from '../../core/api/system.api';
import { TelegramStatus } from '../../core/models';
import { ToastService } from '../../core/services/toast.service';
import { PolicyService } from '../../core/services/policy.service';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { SecretGroup, SecretGroupsComponent, McSecretGroupsComponent } from './secret-groups.component';

@Directive()
export abstract class TelegramSectionController implements OnInit {
  /** The management bot's token lives with its status here, not among the integration keys. */
  readonly botGroups: SecretGroup[] = [{ id: 'telegram', label: 'Telegram-бот', names: ['telegram_bot_token'] }];
  tgStatus = signal<TelegramStatus | null>(null);
  loading = signal(false);
  error = signal<string | null>(null);
  savingAccess = signal(false);
  accessError = signal<string | null>(null);
  allowedChatIds = '';
  adminChatIds = '';

  readonly policy = inject(PolicyService);
  private readonly system = inject(SystemApiService);
  private readonly toast = inject(ToastService);

  constructor(private settings: SettingsApiService) {}

  canEdit(): boolean {
    return this.policy.can('update_settings').allowed;
  }

  ngOnInit(): void {
    this.loadStatus();
  }

  loadStatus(): void {
    this.loading.set(true);
    this.settings.telegramStatus().subscribe({
      next: (status) => {
        this.tgStatus.set(status);
        this.allowedChatIds = status.allowed_chat_ids || '';
        this.adminChatIds = status.admin_chat_ids || '';
        this.loading.set(false);
      },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  saveAccess(): void {
    if (!this.canEdit() || this.savingAccess() || !this.tgStatus()?.configured) return;
    this.savingAccess.set(true);
    this.accessError.set(null);
    this.system.saveTelegramAccess(this.allowedChatIds.trim(), this.adminChatIds.trim()).subscribe({
      next: () => {
        this.savingAccess.set(false);
        this.toast.show('Доступ до Telegram-бота збережено', 'success');
        this.loadStatus();
      },
      error: (err) => {
        this.savingAccess.set(false);
        this.accessError.set(err?.error?.detail || err?.message || 'Не вдалося зберегти доступ');
      },
    });
  }
}

@Component({
  selector: 'app-settings-telegram',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, LoadingStateComponent, ErrorStateComponent, SecretGroupsComponent],
  template: `<div class="bg-white rounded-xl border border-slate-200 p-5" data-testid="settings-telegram">
    <h3 class="text-lg font-semibold mb-4">VertepTelegramBot</h3>
    <app-loading-state *ngIf="loading()" />
    <app-error-state *ngIf="error()" [message]="error()!" />
    <div *ngIf="tgStatus()" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 text-sm">
      <p class="border border-slate-200 rounded-xl p-4">{{ 'Статус:' | t }} <span class="font-medium" [class.text-emerald-700]="tgStatus()!.configured" [class.text-red-700]="!tgStatus()!.configured">{{ (tgStatus()!.configured ? 'Налаштовано' : 'Не налаштовано') | t }}</span></p>
      <p class="border border-slate-200 rounded-xl p-4">{{ 'Ім’я бота:' | t }} {{ tgStatus()!.bot_username || '-' }}</p>
      <p class="border border-slate-200 rounded-xl p-4">{{ 'Режим:' | t }} {{ (tgStatus()!.polling_enabled ? 'Опитування' : 'Вебхук') | t }}</p>
    </div>

    <div *ngIf="tgStatus()" class="mt-6 pt-4 border-t border-slate-200" data-testid="telegram-access-form">
      <h4 class="text-base font-semibold mb-1">{{ 'Доступ до бота' | t }}</h4>
      <p class="text-sm text-slate-500 mb-3">{{ 'Бот відповідає лише вказаним Telegram-чатам. Кілька ID розділяйте комами.' | t }}</p>
      @if (!tgStatus()!.configured) {
        <p class="text-xs text-amber-700 mb-3">{{ 'Спочатку збережіть токен бота нижче, щоб налаштувати дозволені чати.' | t }}</p>
      }
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-3">
        <label class="block text-sm text-slate-700">
          <span class="block font-medium mb-1">{{ 'Чати адміністраторів (через кому)' | t }}</span>
          <input [(ngModel)]="adminChatIds" [disabled]="!canEdit() || savingAccess() || !tgStatus()!.configured"
                 placeholder="123456789" class="w-full px-3 py-2 border border-slate-200 rounded-lg text-sm" data-testid="telegram-admin-chats-input">
        </label>
        <label class="block text-sm text-slate-700">
          <span class="block font-medium mb-1">{{ 'Інші дозволені чати (через кому)' | t }}</span>
          <input [(ngModel)]="allowedChatIds" [disabled]="!canEdit() || savingAccess() || !tgStatus()!.configured"
                 placeholder="987654321" class="w-full px-3 py-2 border border-slate-200 rounded-lg text-sm" data-testid="telegram-allowed-chats-input">
        </label>
      </div>
      @if (accessError()) {
        <p class="text-sm text-red-600 mb-2" data-testid="telegram-access-error">{{ accessError()! | t }}</p>
      }
      <button type="button" (click)="saveAccess()"
              [disabled]="!canEdit() || savingAccess() || !tgStatus()!.configured"
              class="px-3 py-1.5 bg-emerald-600 text-white rounded-lg text-sm disabled:opacity-50"
              data-testid="telegram-access-save">
        {{ (savingAccess() ? 'Збереження...' : 'Зберегти доступ') | t }}
      </button>
    </div>

    <h4 class="text-base font-semibold mt-6 mb-1">{{ 'Токен бота' | t }}</h4>
    <p class="text-sm text-slate-500 mb-3">{{ 'Бот для запитів користувачів, керування Vertep і сповіщень. У канали він не публікує: канали публікації задаються в «Бренди → Канали».' | t }}</p>
    <app-secret-groups [groups]="botGroups" [inline]="true" data-testid="telegram-bot-token" />
  </div>`,
})
export class TelegramSectionComponent extends TelegramSectionController {}

@Component({
  selector: "app-mc-settings-telegram",
  standalone: true,
  host: { "data-settings-layout": "mc" },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule, LoadingStateComponent, ErrorStateComponent, McSecretGroupsComponent],
  templateUrl: "../../mc/settings/telegram.component.html",
})
export class McTelegramSectionComponent extends TelegramSectionController {}
