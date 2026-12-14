import { McPublicThemeDirective } from '../mc/mc-public-theme.directive';
import { UiVersionService } from '../core/services/ui-version.service';
import { LanguageSwitchComponent } from '../shared/language-switch.component';
import { TPipe } from '../core/i18n/t.pipe';
import { Component, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormBuilder, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { AuthApiService } from '../core/api/auth.api';

@Component({
  selector: 'app-login',
  standalone: true,
  hostDirectives: [McPublicThemeDirective],
  imports: [LanguageSwitchComponent, TPipe, CommonModule, ReactiveFormsModule, RouterModule],
  template: `
    <div class="login-screen min-h-screen flex items-center justify-center bg-slate-50">
      <div class="login-panel w-full max-w-sm bg-white rounded-xl border border-slate-200 p-6">
        <div class="login-brand flex items-center gap-2 mb-6">
          <div class="w-8 h-8 bg-emerald-500 rounded-lg flex items-center justify-center text-white font-bold">V</div>
          <span class="text-lg font-semibold text-slate-800">Vertep</span>
          <span class="login-language ml-auto"><app-language-switch /></span>
        </div>
        <h2 class="text-xl font-semibold text-slate-900 mb-1">{{ 'Вхід' | t }}</h2>
        <p class="text-sm text-slate-500 mb-6">{{ 'Увійдіть до панелі адміністратора' | t }}</p>

        <form [formGroup]="form" (ngSubmit)="submit()" class="space-y-4">
          <div>
            <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Логін' | t }}</label>
            <input type="text" formControlName="login" name="username" autocomplete="username" data-testid="login-username" class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500" />
            <p class="text-xs text-red-600 mt-1" *ngIf="form.controls['login'].touched && form.controls['login'].invalid">{{ 'Обов\\'язкове поле' | t }}</p>
          </div>
          <div>
            <label class="block text-sm font-medium text-slate-700 mb-1">{{ 'Пароль' | t }}</label>
            <input type="password" formControlName="password" name="password" autocomplete="current-password" data-testid="login-password" class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500" />
            <p class="text-xs text-red-600 mt-1" *ngIf="form.controls['password'].touched && form.controls['password'].invalid">{{ 'Обов\\'язкове поле' | t }}</p>
          </div>
          <label class="flex items-center gap-2 text-sm text-slate-700">
            <input type="checkbox" formControlName="remember" data-testid="login-remember" />
            {{ 'Запам\\'ятати на цьому комп\\'ютері' | t }}
          </label>
          <div class="text-sm text-red-600" *ngIf="error()" data-testid="login-error">{{ error() }}</div>
          <button type="submit" [disabled]="loading() || form.invalid" class="w-full bg-emerald-600 text-white rounded-lg py-2 text-sm font-medium hover:bg-emerald-700 disabled:opacity-50">
            {{ (loading() ? 'Завантаження...' : 'Увійти') | t }}
          </button>
        </form>
      </div>
    </div>
  `,
})
export class LoginComponent implements OnInit {
  form: FormGroup;
  // Issue #75 S1: zoneless-режим оновлює view лише через signals — стан
  // помилки входу має бути видимим після відповіді сервера.
  loading = signal(false);
  error = signal<string | null>(null);

  constructor(private fb: FormBuilder, private auth: AuthApiService, private router: Router, private uiVersion: UiVersionService) {
    this.form = this.fb.group({
      login: ['', Validators.required],
      password: ['', Validators.required],
      remember: [false],
    });
  }

  ngOnInit(): void {
    this.auth.getSession().subscribe({
      // Переходимо в панель лише за справжньої авторизованої сесії.
      next: (session) => { if (session.authenticated) this.router.navigate([this.homePath()]); },
      error: () => {},
    });
  }

  /** After login land in the panel the user chose (v2 / v3 / mc); v2 stays the default. */
  private homePath(): string {
    const version = this.uiVersion.version();
    return version === 'mc' ? '/mc' : version === 'v3' ? '/v3' : '/';
  }

  submit(): void {
    if (this.form.invalid) return;
    this.loading.set(true);
    this.error.set(null);
    this.auth.createSession(this.form.value).subscribe({
      // Issue #75 S1: a 200 without a valid identity is not a signed-in session.
      next: (session) => {
        if (session.authenticated) {
          this.router.navigate([this.homePath()]);
          return;
        }
        this.error.set('Не вдалося підтвердити сесію');
        this.loading.set(false);
      },
      error: (err) => {
        this.error.set(err.message || 'Не вдалося увійти');
        this.loading.set(false);
      },
    });
  }
}
