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
import { McEntityProfileComponent, ProfileBadge, ProfileStat } from '../ui/mc-entity-profile.component';
import { McProfileCardComponent } from '../ui/mc-profile-card.component';

import { V3ProfileController } from '../../v3/pages/v3-profile.controller';

@Component({
  selector: 'app-mc-profile',
  standalone: true,
  imports: [CommonModule, ReactiveFormsModule, TPipe, McEntityProfileComponent, McProfileCardComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <app-mc-entity-profile
      [displayName]="displayName()"
      [avatarUrl]="avatarUrl()"
      [subtitle]="'@' + (profile()?.user || 'user')"
      [description]="profile()?.email || ''"
      [statusLabel]="isAdmin() ? 'Адміністратор' : 'Модератор'"
      statusTone="ok"
      accent="emerald"
      [badges]="badges()"
      [stats]="stats()"
      [testId]="tid('profile-page')">

      <!-- Left extra card: Permitted actions -->
      <app-mc-profile-card profile-left-extra title="Дозволені дії" eyebrow="RBAC" [testId]="tid('profile-permissions')">
        <ul class="space-y-1.5 pt-1">
          @for (action of permittedActions(); track action) {
            <li class="flex items-center gap-2 text-xs py-1 px-2.5 rounded-lg" style="background-color: hsl(var(--secondary)); color: hsl(var(--muted-foreground))">
              <span class="w-1.5 h-1.5 rounded-full flex-shrink-0" style="background-color: hsl(var(--primary))"></span>
              <span>{{ action | t }}</span>
            </li>
          }
        </ul>
      </app-mc-profile-card>

      <!-- Right column: Account details -->
      <app-mc-profile-card id="account" title="Обліковий запис" subtitle="Відображуване ім'я та контактний email" eyebrow="Профіль" [headerDivider]="true">
        <div class="space-y-2 pt-3">
          <label for="mc-profile-avatar" class="block text-xs font-semibold">{{ 'Змінити зображення профілю' | t }}</label>
          <input id="mc-profile-avatar" type="file" accept="image/png,image/jpeg,image/webp" data-testid="profile-avatar-file"
                 [disabled]="!profile() || avatarSaving()" (change)="replaceAvatar($event)">
          <p class="text-xs">{{ 'PNG, JPEG або WebP, до 2 МБ' | t }}</p>
          @if (avatarError()) { <p role="alert" data-testid="profile-avatar-error">{{ avatarError()! | t }}</p> }
          @if (avatarSaved()) { <p role="status">{{ 'Зображення профілю збережено' | t }}</p> }
        </div>
        <form [formGroup]="accountForm" (ngSubmit)="saveAccount()" class="space-y-4 pt-3" [attr.data-testid]="tid('account-form')">
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Логін' | t }}
              </label>
              <input type="text" [value]="profile()?.user || ''" disabled class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full font-mono" [attr.data-testid]="tid('profile-login')">
            </div>
            <div>
              <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Роль' | t }}
              </label>
              <input type="text" [value]="(isAdmin() ? 'Адміністратор' : 'Модератор') | t" disabled class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('profile-role')">
            </div>
            <div>
              <label for="v3-display-name" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Ім\\'я' | t }}
              </label>
              <input id="v3-display-name" type="text" formControlName="display_name" class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('display-name-input')">
              @if (accountForm.controls['display_name'].touched && accountForm.controls['display_name'].invalid) {
                <p class="text-xs mt-1" style="color: var(--mc-text-destructive)">{{ 'Ім\\'я не може бути довшим за 80 символів' | t }}</p>
              }
            </div>
            <div>
              <label for="v3-email" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                Email
              </label>
              <input id="v3-email" type="email" formControlName="email" class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('email-input')">
              @if (accountForm.controls['email'].touched && accountForm.controls['email'].invalid) {
                <p class="text-xs mt-1" style="color: var(--mc-text-destructive)">{{ 'Невірний формат email' | t }}</p>
              }
            </div>
          </div>

          @if (accountError()) {
            <p class="text-xs font-medium" style="color: var(--mc-text-destructive)" [attr.data-testid]="tid('account-error')">{{ accountError()! | t }}</p>
          }

          <div class="flex justify-end pt-2">
            <button type="submit" class="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-foreground disabled:opacity-50" [disabled]="!profile() || accountForm.disabled || accountForm.invalid || accountSaving()" [attr.data-testid]="tid('account-save')">
              {{ (accountSaving() ? 'Збереження...' : 'Зберегти') | t }}
            </button>
          </div>
        </form>
      </app-mc-profile-card>

      <!-- Right column: Password change -->
      <app-mc-profile-card id="password" title="Зміна пароля" eyebrow="Безпека" [headerDivider]="true">
        <form [formGroup]="passwordForm" (ngSubmit)="changePassword()" class="space-y-4 pt-3" [attr.data-testid]="tid('password-form')">
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label for="v3-old-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Поточний пароль' | t }}
              </label>
              <input id="v3-old-password" type="password" formControlName="old_password" class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('old-password-input')">
            </div>
            <div>
              <label for="v3-new-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Новий пароль' | t }}
              </label>
              <input id="v3-new-password" type="password" formControlName="new_password" class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('new-password-input')">
            </div>
            <div>
              <label for="v3-confirm-password" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: hsl(var(--muted-foreground))">
                {{ 'Підтвердження нового пароля' | t }}
              </label>
              <input id="v3-confirm-password" type="password" formControlName="confirm_password" class="rounded-md border border-border bg-card px-2 py-1.5 text-sm w-full" [attr.data-testid]="tid('confirm-password-input')">
            </div>
          </div>

          <p class="text-xs" style="color: hsl(var(--muted-foreground))" [attr.data-testid]="tid('password-policy-hint')">
            {{ 'Пароль має містити щонайменше' | t }} {{ minPasswordLength() }} {{ 'символів і відрізнятися від поточного' | t }}
          </p>

          @if (passwordForm.hasError('mismatch') && passwordForm.controls['confirm_password'].touched) {
            <p class="text-xs font-medium" style="color: var(--mc-text-destructive)">{{ 'Паролі не співпадають' | t }}</p>
          }
          @if (passwordError()) {
            <p class="text-xs font-medium" style="color: var(--mc-text-destructive)" [attr.data-testid]="tid('password-error')">{{ passwordError()! | t }}</p>
          }

          <div class="flex justify-end pt-1">
            <button type="submit" class="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-foreground disabled:opacity-50" [disabled]="passwordForm.invalid || passwordSaving()" [attr.data-testid]="tid('password-save')">
              {{ (passwordSaving() ? 'Збереження...' : 'Змінити пароль') | t }}
            </button>
          </div>
        </form>
      </app-mc-profile-card>
    </app-mc-entity-profile>
  `,
})
export class McProfileComponent extends V3ProfileController {
  private readonly avatarApi = inject(AuthApiService);
  private readonly avatarRevision = signal(0);
  readonly avatarSaving = signal(false);
  readonly avatarError = signal<string | null>(null);
  readonly avatarSaved = signal(false);
  readonly avatarUrl = computed(() => this.profile() ? this.avatarApi.profileAvatarUrl(this.avatarRevision()) : null);

  replaceAvatar(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file || this.avatarSaving()) return;
    this.avatarError.set(null);
    this.avatarSaved.set(false);
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      this.avatarError.set('Не вдалося прочитати зображення профілю');
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      this.avatarError.set('Зображення профілю має бути не більше 2 МБ');
      return;
    }
    this.avatarSaving.set(true);
    this.avatarApi.updateProfileAvatar(file).subscribe({
      next: () => {
        this.avatarRevision.update(value => value + 1);
        this.avatarSaving.set(false);
        this.avatarSaved.set(true);
      },
      error: err => {
        this.avatarError.set(err?.status === 422 || err?.status === 415 ? 'Не вдалося прочитати зображення профілю' :
          err?.status === 413 ? 'Зображення профілю має бути не більше 2 МБ' : 'Не вдалося зберегти зображення профілю');
        this.avatarSaving.set(false);
      },
    });
  }
}
