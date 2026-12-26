import { ChangeDetectionStrategy, Directive, OnInit, computed, inject, signal } from '@angular/core';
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

@Directive()
export abstract class V3ProfileController implements OnInit {
  private readonly router = inject(Router);
  /** Shared by v3, v2 and MC: test ids follow the panel it is open in. */
  tid(id: string): string { return panelTestId(this.router.url, id); }

  profile = signal<UserProfile | null>(null);
  accessibleBrands = signal<Brand[]>([]);
  accountSaving = signal(false);
  accountError = signal<string | null>(null);
  passwordSaving = signal(false);
  passwordError = signal<string | null>(null);
  minPasswordLength = signal(DEFAULT_PASSWORD_POLICY.min_length);

  accountForm: FormGroup;
  passwordForm: FormGroup;

  isAdmin = computed(() => this.profile()?.role === 'admin');
  displayName = computed(() => this.profile()?.display_name || this.profile()?.user || 'Користувач');

  badges = computed<ProfileBadge[]>(() => {
    const p = this.profile();
    if (!p) return [];
    const list: ProfileBadge[] = [{ label: p.role === 'admin' ? 'Адміністратор' : 'Модератор', tone: p.role === 'admin' ? 'emerald' : 'sky' }];
    this.accessibleBrands().slice(0, 4).forEach(b => list.push({ label: b.name || b.id, tone: 'slate' }));
    return list;
  });

  permittedActions = computed<string[]>(() => {
    if (this.isAdmin()) {
      return [
        'Створення завдань', 'Видалення завдань', 'Затвердження завдань', 'Публікація завдань',
        'Управління воркерами', 'Створення персонажів', 'Редагування персонажів', 'Управління брендами',
        'Зміна налаштувань', 'Запуск оновлень', 'Створення бекапів', 'Управління секретами',
      ];
    }
    return [
      'Створення завдань для своїх брендів', 'Керування персонажами своїх брендів',
      'Перегляд дашборду', 'Перегляд завдань', 'Перегляд опублікованих',
      'Перегляд воркерів', 'Перегляд персонажів', 'Перегляд брендів',
      'Перегляд алертів', 'Перегляд логів', 'Перегляд стану системи',
    ];
  });

  stats = computed<ProfileStat[]>(() => {
    const brandsCount = this.isAdmin() ? 'Усі' : String(this.accessibleBrands().length);
    return [
      { label: 'Бренди', value: brandsCount },
      { label: 'Права', value: String(this.permittedActions().length) },
      { label: 'Мін. пароль', value: String(this.minPasswordLength()) },
    ];
  });

  constructor(
    private fb: FormBuilder,
    private auth: AuthApiService,
    private resources: ResourcesApiService,
    private toast: ToastService,
  ) {
    this.accountForm = this.fb.group({
      display_name: ['', [Validators.maxLength(80)]],
      email: ['', [Validators.email]],
    });
    // Do not allow edits or submission of empty defaults until the real account
    // arrives. A late initial GET must not replace a user's input or clear email.
    this.accountForm.disable({ emitEvent: false });
    this.passwordForm = this.fb.group({
      old_password: ['', Validators.required],
      new_password: ['', [Validators.required, Validators.minLength(this.minPasswordLength())]],
      confirm_password: ['', Validators.required],
    }, { validators: this.passwordMatchValidator });
  }

  ngOnInit(): void {
    this.auth.getUserProfile().subscribe({
      next: p => {
        this.profile.set(p);
        this.minPasswordLength.set(p.password_policy.min_length);
        const ctrl = this.passwordForm.controls['new_password'];
        ctrl.setValidators([Validators.required, Validators.minLength(p.password_policy.min_length)]);
        ctrl.updateValueAndValidity();
        this.accountForm.patchValue({ display_name: p.display_name ?? '', email: p.email ?? '' });
        this.accountForm.enable();
      },
      error: err => this.toast.show(err?.message || 'Не вдалося завантажити профіль', 'error'),
    });
    this.resources.brands().subscribe({
      next: items => this.accessibleBrands.set(Array.isArray(items) ? items : []),
      error: () => {},
    });
  }

  saveAccount(): void {
    if (this.accountForm.disabled || this.accountForm.invalid || this.accountSaving()) return;
    this.accountSaving.set(true);
    this.accountError.set(null);
    const payload: UpdateProfileRequest = {
      display_name: this.accountForm.value.display_name ?? '',
      email: this.accountForm.value.email ?? '',
    };
    this.auth.updateProfile(payload).subscribe({
      next: p => {
        this.profile.set(p);
        this.accountSaving.set(false);
        this.toast.show('Профіль збережено', 'success');
      },
      error: err => {
        this.accountError.set(err?.message || 'Не вдалося зберегти профіль');
        this.accountSaving.set(false);
      },
    });
  }

  changePassword(): void {
    if (this.passwordForm.invalid) return;
    this.passwordSaving.set(true);
    this.passwordError.set(null);
    const payload: ChangePasswordRequest = {
      old_password: this.passwordForm.value.old_password,
      new_password: this.passwordForm.value.new_password,
    };
    this.auth.changePassword(payload).subscribe({
      next: () => {
        this.toast.show('Пароль успішно змінено', 'success');
        this.passwordForm.reset();
        this.passwordSaving.set(false);
      },
      error: err => {
        this.passwordError.set(err?.message || 'Помилка зміни пароля');
        this.passwordSaving.set(false);
      },
    });
  }

  private passwordMatchValidator(form: FormGroup) {
    const a = form.get('new_password')?.value;
    const b = form.get('confirm_password')?.value;
    return a && b && a !== b ? { mismatch: true } : null;
  }
}
