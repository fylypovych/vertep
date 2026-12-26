import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { CommonModule } from '@angular/common';
import { FormBuilder, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';
import { TPipe } from '../../core/i18n/t.pipe';
import { AuthApiService } from '../../core/api/auth.api';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { panelTestId } from '../../core/services/ui-version.service';
import { DEFAULT_PASSWORD_POLICY } from '../../core/session-identity';
import { Brand, ChangePasswordRequest, UpdateProfileRequest, UserProfile } from '../../core/models';
import { EntityProfileLayoutComponent, ProfileBadge, ProfileStat } from '../ui/entity-profile-layout.component';
import { PaperCardComponent } from '../ui/paper-card.component';

import { V3ProfileController } from './v3-profile.controller';

@Component({
  selector: 'app-v3-profile',
  standalone: true,
  imports: [CommonModule, ReactiveFormsModule, TPipe, EntityProfileLayoutComponent, PaperCardComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'v3-paper-tokens block' },
  template: `
    <app-v3-entity-profile
      [displayName]="displayName()"
      [subtitle]="'@' + (profile()?.user || 'user')"
      [description]="profile()?.email || ''"
      [statusLabel]="isAdmin() ? 'Адміністратор' : 'Модератор'"
      statusTone="ok"
      accent="emerald"
      [badges]="badges()"
      [stats]="stats()"
      [testId]="tid('profile-page')">

      <!-- Left extra card: Permitted actions -->
      <app-v3-paper-card profile-left-extra title="Дозволені дії" eyebrow="RBAC" [testId]="tid('profile-permissions')">
        <ul class="space-y-1.5 pt-1">
          @for (action of permittedActions(); track action) {
            <li class="flex items-center gap-2 text-xs py-1 px-2.5 rounded-lg" style="background-color: var(--v3-surface-subtle); color: var(--v3-text-muted)">
              <span class="w-1.5 h-1.5 rounded-full flex-shrink-0" style="background-color: var(--v3-accent)"></span>
              <span>{{ action | t }}</span>
            </li>
          }
        </ul>
      </app-v3-paper-card>

      <!-- Right column: Account details -->
      <app-v3-paper-card id="account" title="Обліковий запис" subtitle="Відображуване ім'я та контактний email" eyebrow="Профіль" [headerDivider]="true">
        <form [formGroup]="accountForm" (ngSubmit)="saveAccount()" class="space-y-4 pt-3" [attr.data-testid]="tid('account-form')">
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Логін' | t }}
              </label>
              <input type="text" [value]="profile()?.user || ''" disabled class="v3-input font-mono" [attr.data-testid]="tid('profile-login')">
            </div>
            <div>
              <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Роль' | t }}
              </label>
              <input type="text" [value]="(isAdmin() ? 'Адміністратор' : 'Модератор') | t" disabled class="v3-input" [attr.data-testid]="tid('profile-role')">
            </div>
            <div>
              <label for="v3-display-name" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Ім\\'я' | t }}
              </label>
              <input id="v3-display-name" type="text" formControlName="display_name" class="v3-input" [attr.data-testid]="tid('display-name-input')">
              @if (accountForm.controls['display_name'].touched && accountForm.controls['display_name'].invalid) {
                <p class="text-xs mt-1" style="color: var(--v3-danger)">{{ 'Ім\\'я не може бути довшим за 80 символів' | t }}</p>
              }
            </div>
            <div>
              <label for="v3-email" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                Email
              </label>
              <input id="v3-email" type="email" formControlName="email" class="v3-input" [attr.data-testid]="tid('email-input')">
              @if (accountForm.controls['email'].touched && accountForm.controls['email'].invalid) {
                <p class="text-xs mt-1" style="color: var(--v3-danger)">{{ 'Невірний формат email' | t }}</p>
              }
            </div>
          </div>

          @if (accountError()) {
            <p class="text-xs font-medium" style="color: var(--v3-danger)" [attr.data-testid]="tid('account-error')">{{ accountError()! | t }}</p>
          }

          <div class="flex justify-end pt-2">
            <button type="submit" class="v3-btn-primary" [disabled]="!profile() || accountForm.disabled || accountForm.invalid || accountSaving()" [attr.data-testid]="tid('account-save')">
              {{ (accountSaving() ? 'Збереження...' : 'Зберегти') | t }}
            </button>
          </div>
        </form>
      </app-v3-paper-card>

      <!-- Right column: Password change -->
      <app-v3-paper-card id="password" title="Зміна пароля" eyebrow="Безпека" [headerDivider]="true">
        <form [formGroup]="passwordForm" (ngSubmit)="changePassword()" class="space-y-4 pt-3" [attr.data-testid]="tid('password-form')">
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label for="v3-old-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Поточний пароль' | t }}
              </label>
              <input id="v3-old-password" type="password" formControlName="old_password" class="v3-input" [attr.data-testid]="tid('old-password-input')">
            </div>
            <div>
              <label for="v3-new-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Новий пароль' | t }}
              </label>
              <input id="v3-new-password" type="password" formControlName="new_password" class="v3-input" [attr.data-testid]="tid('new-password-input')">
            </div>
            <div>
              <label for="v3-confirm-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">
                {{ 'Підтвердження нового пароля' | t }}
              </label>
              <input id="v3-confirm-password" type="password" formControlName="confirm_password" class="v3-input" [attr.data-testid]="tid('confirm-password-input')">
            </div>
          </div>

          <p class="text-xs" style="color: var(--v3-text-subtle)" [attr.data-testid]="tid('password-policy-hint')">
            {{ 'Пароль має містити щонайменше' | t }} {{ minPasswordLength() }} {{ 'символів і відрізнятися від поточного' | t }}
          </p>

          @if (passwordForm.hasError('mismatch') && passwordForm.controls['confirm_password'].touched) {
            <p class="text-xs font-medium" style="color: var(--v3-danger)">{{ 'Паролі не співпадають' | t }}</p>
          }
          @if (passwordError()) {
            <p class="text-xs font-medium" style="color: var(--v3-danger)" [attr.data-testid]="tid('password-error')">{{ passwordError()! | t }}</p>
          }

          <div class="flex justify-end pt-1">
            <button type="submit" class="v3-btn-primary" [disabled]="passwordForm.invalid || passwordSaving()" [attr.data-testid]="tid('password-save')">
              {{ (passwordSaving() ? 'Збереження...' : 'Змінити пароль') | t }}
            </button>
          </div>
        </form>
      </app-v3-paper-card>
    </app-v3-entity-profile>
  `,
})
export class V3ProfileComponent extends V3ProfileController {}
