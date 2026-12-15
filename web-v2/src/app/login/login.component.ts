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
    @if (isMc()) {
      <div class="min-h-dvh bg-background text-foreground">
        <header class="flex items-center justify-between border-b border-border bg-card px-4 py-3 sm:px-6">
          <div class="flex items-center gap-2.5">
            <span class="grid size-8 place-items-center rounded-lg border border-border bg-secondary font-semibold text-primary" aria-hidden="true">V</span>
            <span class="text-sm font-semibold">Vertep</span>
          </div>
          <app-language-switch />
        </header>
        <main class="grid min-h-[calc(100dvh-3.625rem)] place-items-center px-4 py-8 sm:px-6">
          <section aria-labelledby="mc-login-title" class="w-full max-w-[25rem] rounded-xl border border-border bg-card">
            <header class="border-b border-border p-4 sm:p-5">
              <h2 id="mc-login-title" class="text-lg font-semibold">{{ 'Вхід' | t }}</h2>
              <p class="mt-1 text-xs text-muted-foreground">{{ 'Увійдіть до панелі адміністратора' | t }}</p>
            </header>
            <div class="p-4 sm:p-5">
              <ng-container *ngTemplateOutlet="loginForm; context: { mc: true }" />
            </div>
          </section>
        </main>
      </div>
    } @else {
      <div class="login-screen min-h-screen flex items-center justify-center bg-slate-50">
        <div class="login-panel w-full max-w-sm bg-white rounded-xl border border-slate-200 p-6">
          <div class="login-brand flex items-center gap-2 mb-6">
            <div class="w-8 h-8 bg-emerald-500 rounded-lg flex items-center justify-center text-white font-bold">V</div>
            <span class="text-lg font-semibold text-slate-800">Vertep</span>
            <span class="login-language ml-auto"><app-language-switch /></span>
          </div>
          <h2 class="text-xl font-semibold text-slate-900 mb-1">{{ 'Вхід' | t }}</h2>
          <p class="text-sm text-slate-500 mb-6">{{ 'Увійдіть до панелі адміністратора' | t }}</p>

          <ng-container *ngTemplateOutlet="loginForm; context: { mc: false }" />
        </div>
      </div>
    }
    <ng-template #loginForm let-mc="mc">
        <form [formGroup]="form" (ngSubmit)="submit()" [class]="mc ? 'grid gap-3' : 'space-y-4'">
          <div>
            <label [attr.for]="mc ? 'mc-login-username' : null" [class]="mc ? 'mb-1.5 block text-xs font-medium text-foreground' : 'block text-sm font-medium text-slate-700 mb-1'">{{ 'Логін' | t }}</label>
            <input type="text" formControlName="login" [attr.id]="mc ? 'mc-login-username' : null"
                   [attr.aria-invalid]="mc && form.controls['login'].touched && form.controls['login'].invalid ? 'true' : null"
                   [attr.aria-describedby]="mc && form.controls['login'].touched && form.controls['login'].invalid ? 'mc-login-username-validation' : null" name="username" autocomplete="username" data-testid="login-username" [class]="mc ? 'min-h-10 w-full rounded-md border border-border bg-card px-3 py-2 text-sm text-foreground' : 'w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500'" />
            <p [class]="mc ? 'mt-1 text-xs text-destructive' : 'text-xs text-red-600 mt-1'" *ngIf="form.controls['login'].touched && form.controls['login'].invalid" [attr.id]="mc ? 'mc-login-username-validation' : null">{{ 'Обов\\'язкове поле' | t }}</p>
          </div>
          <div>
            <label [attr.for]="mc ? 'mc-login-password' : null" [class]="mc ? 'mb-1.5 block text-xs font-medium text-foreground' : 'block text-sm font-medium text-slate-700 mb-1'">{{ 'Пароль' | t }}</label>
            <input type="password" formControlName="password" [attr.id]="mc ? 'mc-login-password' : null"
                   [attr.aria-invalid]="mc && form.controls['password'].touched && form.controls['password'].invalid ? 'true' : null"
                   [attr.aria-describedby]="mc && form.controls['password'].touched && form.controls['password'].invalid ? 'mc-login-password-validation' : null" name="password" autocomplete="current-password" data-testid="login-password" [class]="mc ? 'min-h-10 w-full rounded-md border border-border bg-card px-3 py-2 text-sm text-foreground' : 'w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-500'" />
            <p [class]="mc ? 'mt-1 text-xs text-destructive' : 'text-xs text-red-600 mt-1'" *ngIf="form.controls['password'].touched && form.controls['password'].invalid" [attr.id]="mc ? 'mc-login-password-validation' : null">{{ 'Обов\\'язкове поле' | t }}</p>
          </div>
          <label [class]="mc ? 'flex items-center gap-2 text-xs text-muted-foreground' : 'flex items-center gap-2 text-sm text-slate-700'">
            <input type="checkbox" formControlName="remember" data-testid="login-remember" />
            {{ 'Запам\\'ятати на цьому комп\\'ютері' | t }}
          </label>
          <div [class]="mc ? 'rounded-md border border-destructive/25 bg-destructive/10 p-2.5 text-xs text-destructive' : 'text-sm text-red-600'" *ngIf="error()" [attr.role]="mc ? 'alert' : null" data-testid="login-error">{{ error() }}</div>
          <button type="submit" [disabled]="loading() || form.invalid" [class]="mc ? 'mt-1 min-h-10 w-full rounded-md bg-primary px-3 py-2 text-sm font-semibold text-primary-foreground hover:opacity-90 disabled:opacity-50' : 'w-full bg-emerald-600 text-white rounded-lg py-2 text-sm font-medium hover:bg-emerald-700 disabled:opacity-50'">
            {{ (loading() ? 'Завантаження...' : 'Увійти') | t }}
          </button>
        </form>
    </ng-template>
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

  isMc(): boolean { return this.uiVersion.version() === 'mc'; }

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
