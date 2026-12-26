import { MC_SETTINGS_LAYOUT, SettingsSectionLayout } from './mc-settings-layout';
import { TPipe } from '../../core/i18n/t.pipe';
import { Component, Directive, Input, OnInit, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { catchError } from 'rxjs';
import { BaseApiService } from '../../core/api/base-api.service';
import { ResourcesApiService } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';

interface AccessUser {
  user: string;
  role: 'admin' | 'moderator';
  brands: string[] | null;
  display_name: string | null;
  email: string | null;
  editable: boolean;
}

/** Settings → Користувачі: the administrator manages moderators and their brands. */
@Directive()
export abstract class UsersSectionController implements OnInit {
  users = signal<AccessUser[]>([]);
  brands = signal<{ id: string; name: string }[]>([]);
  brandsState = signal<'loading' | 'ready' | 'error'>('loading');
  editForm: { user: string; role: AccessUser['role']; brands: string[] } | null = null;
  savingEdit = signal(false);
  resetForm: { user: string; password: string } | null = null;
  savingReset = signal(false);
  form = { user: '', role: 'moderator' as 'admin' | 'moderator', password: '', brands: [] as string[] };

  constructor(private http: HttpClient, private base: BaseApiService, private resources: ResourcesApiService,
              private toast: ToastService, private confirm: ConfirmService) {}

  ngOnInit(): void {
    this.load();
    this.loadBrands();
  }

  private url(path = ''): string { return `${this.base.url}/settings/users${path}`; }

  load(): void {
    this.http.get<{ users: AccessUser[] }>(this.url(), { headers: this.base.headers() }).pipe(catchError(this.base.handleError))
      .subscribe({ next: (data) => this.users.set(data.users), error: (error) => this.toast.show(error?.message || 'Помилка', 'error') });
  }

  private update(user: string, body: Record<string, unknown>) {
    return this.http.put<AccessUser>(this.url(`/${encodeURIComponent(user)}`), body, { headers: this.base.headers() })
      .pipe(catchError(this.base.handleError));
  }

  loadBrands(): void {
    this.brandsState.set('loading');
    this.resources.brands().subscribe({
      next: (items) => {
        this.brands.set(items.map(({ id, name }) => ({ id, name: name || id })));
        this.brandsState.set('ready');
      },
      error: () => this.brandsState.set('error'),
    });
  }

  assignedBrands(item: AccessUser): string {
    return (item.brands ?? []).map(id => this.brands().find(brand => brand.id === id)?.name ?? id).join(', ');
  }

  editBrandOptions(item: AccessUser): { id: string; name: string }[] {
    const brands = this.brands();
    return [...brands, ...(item.brands ?? []).filter(id => !brands.some(brand => brand.id === id))
      .map(id => ({ id, name: id }))];
  }

  edit(item: AccessUser): void {
    this.editForm = { user: item.user, role: item.role, brands: [...(item.brands ?? [])] };
  }

  toggleBrand(form: { brands: string[] }, brand: string): void {
    form.brands = form.brands.includes(brand) ? form.brands.filter(id => id !== brand) : [...form.brands, brand];
  }

  saveEdit(): void {
    const form = this.editForm;
    if (!form || this.savingEdit()) return;
    const original = this.users().find(item => item.user === form.user);
    const changedBrands = form.role === 'moderator' && this.brandsState() === 'ready'
      && (form.brands.length !== (original?.brands?.length ?? 0)
          || form.brands.some(id => !original?.brands?.includes(id)));
    const body = changedBrands ? { role: form.role, brands: form.brands } : { role: form.role };
    this.savingEdit.set(true);
    this.update(form.user, body).subscribe({
      next: (updated) => {
        this.users.update(items => items.map(item => item.user === updated.user ? updated : item));
        this.editForm = null;
        this.savingEdit.set(false);
        this.toast.show('Збережено', 'success');
      },
      error: (error) => {
        this.savingEdit.set(false);
        this.toast.show(error?.message || 'Помилка', 'error');
      },
    });
  }

  resetPassword(item: AccessUser): void {
    this.resetForm = { user: item.user, password: '' };
  }

  saveResetPassword(): void {
    const form = this.resetForm;
    if (!form || !form.password || this.savingReset()) return;
    this.savingReset.set(true);
    this.update(form.user, { password: form.password }).subscribe({
      next: () => {
        this.savingReset.set(false);
        this.resetForm = null;
        this.toast.show('Пароль оновлено', 'success');
        this.load();
      },
      error: (error) => {
        this.savingReset.set(false);
        this.toast.show(error?.message || 'Помилка', 'error');
      },
    });
  }

  remove(item: AccessUser): void {
    this.confirm.confirm({ title: 'Видалити користувача', message: `Видалити користувача ${item.user}?` }).subscribe((ok) => {
      if (!ok) return;
      this.http.delete(this.url(`/${encodeURIComponent(item.user)}`), { headers: this.base.headers() }).pipe(catchError(this.base.handleError))
        .subscribe({ next: () => this.load(), error: (error) => this.toast.show(error?.message || 'Помилка', 'error') });
    });
  }

  create(): void {
    const body = { user: this.form.user.trim(), role: this.form.role, password: this.form.password,
                   brands: this.form.role === 'moderator' ? this.form.brands : undefined };
    this.http.post<AccessUser>(this.url(), body, { headers: this.base.headers() }).pipe(catchError(this.base.handleError))
      .subscribe({
        next: () => { this.form = { user: '', role: 'moderator', password: '', brands: [] }; this.load(); },
        error: (error) => this.toast.show(error?.message || 'Помилка', 'error'),
      });
  }
}

@Component({
  selector: 'app-settings-users',
  standalone: true,
  host: { '[attr.data-settings-layout]': 'layout' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule],
  template: `<div class="mc-settings-surface bg-white rounded-xl border border-slate-200 p-5 space-y-4" data-testid="settings-users">
    <div>
      <h3 class="text-lg font-semibold mb-1">{{ 'Користувачі' | t }}</h3>
      <p class="text-sm text-slate-500">{{ 'Адміністратор має повний доступ. Модератор працює лише з обраними брендами.' | t }}</p>
    </div>
    <div [class.mc-settings-scroll]="layout === 'mc'"><table class="w-full text-sm">
      <thead><tr class="text-left text-slate-500">
        <th class="py-1">{{ 'Логін' | t }}</th><th>{{ 'Роль' | t }}</th><th>{{ 'Бренди' | t }}</th><th></th>
      </tr></thead>
      <tbody>
        @for (item of users(); track item.user) {
          <tr class="border-t border-slate-100" [attr.data-testid]="'user-' + item.user">
            <td class="py-2 font-mono">{{ item.user }}</td>
            <td>{{ (item.role === 'admin' ? 'Адміністратор' : 'Модератор') | t }}</td>
            <td>
              @if (item.role === 'moderator') {
                {{ assignedBrands(item) || ('Немає призначених брендів' | t) }}
              } @else { <span class="text-slate-400">{{ 'усі' | t }}</span> }
            </td>
            <td class="text-right whitespace-nowrap">
              @if (item.editable) {
                <button type="button" class="text-blue-600 text-xs mr-2" (click)="edit(item)" [disabled]="savingEdit()">{{ 'Редагувати' | t }}</button>
                <button type="button" class="text-blue-600 text-xs mr-2" (click)="resetPassword(item)" [disabled]="savingReset()">{{ 'Новий пароль' | t }}</button>
                <button type="button" class="text-red-600 text-xs" (click)="remove(item)">{{ 'Видалити' | t }}</button>
              }
            </td>
          </tr>
          @if (resetForm; as rForm) {
            @if (rForm.user === item.user) {
              <tr>
                <td colspan="4" class="pb-3">
                  <fieldset class="rounded bg-slate-50 p-3 flex flex-wrap items-center gap-2" [disabled]="savingReset()" data-testid="user-reset-password-form">
                    <span class="text-sm font-medium">{{ 'Новий пароль' | t }} · {{ item.user }}</span>
                    <input type="password" class="border rounded px-2 py-1 text-sm min-w-56" [(ngModel)]="rForm.password"
                           placeholder="{{ 'Новий пароль (від 12 символів)' | t }}" data-testid="user-reset-password-input">
                    <button type="button" class="px-3 py-1.5 bg-emerald-600 text-white rounded text-xs disabled:opacity-50"
                            [disabled]="!rForm.password || savingReset()" (click)="saveResetPassword()" data-testid="user-reset-password-save">{{ 'Зберегти пароль' | t }}</button>
                    <button type="button" class="text-xs text-slate-600" (click)="resetForm = null">{{ 'Скасувати' | t }}</button>
                  </fieldset>
                </td>
              </tr>
            }
          }
          @if (editForm; as form) {
            @if (form.user === item.user) {
              <tr>
                <td colspan="4" class="pb-3">
                  <fieldset class="rounded bg-slate-50 p-3 space-y-3" [disabled]="savingEdit()" data-testid="user-edit">
                    <legend class="px-1 font-medium">{{ 'Редагувати користувача' | t }} · {{ item.user }}</legend>
                    <label class="flex items-center gap-2">
                      {{ 'Роль' | t }}
                      <select class="border rounded px-2 py-1" [(ngModel)]="form.role" [attr.data-testid]="'user-role-' + item.user">
                        <option value="admin">{{ 'Адміністратор' | t }}</option>
                        <option value="moderator">{{ 'Модератор' | t }}</option>
                      </select>
                    </label>
                    @if (form.role === 'moderator') {
                      <div class="flex flex-wrap gap-2">
                        <span class="text-slate-500">{{ 'Бренди' | t }}:</span>
                        @if (brandsState() === 'ready') {
                          @for (brand of editBrandOptions(item); track brand.id) {
                            <label class="inline-flex items-center gap-1">
                              <input type="checkbox" [checked]="form.brands.includes(brand.id)"
                                     (change)="toggleBrand(form, brand.id)"
                                     [attr.data-testid]="'user-brand-' + item.user + '-' + brand.id">{{ brand.name }}
                            </label>
                          }
                        }
                        <ng-container *ngTemplateOutlet="brandAvailability" />
                      </div>
                    }
                    <div class="flex gap-3">
                      <button type="button" class="px-3 py-1.5 bg-emerald-600 text-white rounded" (click)="saveEdit()" data-testid="user-edit-save">{{ 'Зберегти' | t }}</button>
                      <button type="button" (click)="editForm = null">{{ 'Скасувати' | t }}</button>
                    </div>
                  </fieldset>
                </td>
              </tr>
            }
          }
        }
      </tbody>
    </table></div>
    <div class="border-t border-slate-100 pt-4 grid grid-cols-1 md:grid-cols-4 gap-2 items-end" data-testid="user-create">
      <input class="border rounded px-2 py-1" [(ngModel)]="form.user" placeholder="{{ 'Логін' | t }}" data-testid="user-create-login">
      <select class="border rounded px-2 py-1" [(ngModel)]="form.role">
        <option value="moderator">{{ 'Модератор' | t }}</option>
        <option value="admin">{{ 'Адміністратор' | t }}</option>
      </select>
      <input class="border rounded px-2 py-1" type="password" [(ngModel)]="form.password" placeholder="{{ 'Пароль (від 12 символів)' | t }}" data-testid="user-create-password">
      <button class="px-3 py-1.5 bg-emerald-600 text-white rounded" (click)="create()" data-testid="user-create-button">{{ 'Додати користувача' | t }}</button>
      @if (form.role === 'moderator') {
        <div class="md:col-span-4 flex flex-wrap gap-2 text-sm">
          <span class="text-slate-500">{{ 'Бренди' | t }}:</span>
          @if (brandsState() === 'ready') {
            @for (brand of brands(); track brand.id) {
              <label class="inline-flex items-center gap-1">
                <input type="checkbox" [checked]="form.brands.includes(brand.id)" (change)="toggleBrand(form, brand.id)">{{ brand.name }}
              </label>
            }
          }
          <ng-container *ngTemplateOutlet="brandAvailability" />
        </div>
      }
    </div>
    <ng-template #brandAvailability>
      @switch (brandsState()) {
        @case ('loading') { <span class="text-slate-500">{{ 'Завантаження…' | t }}</span> }
        @case ('error') {
          <span class="text-red-700">{{ 'Не вдалося завантажити бренди. Перевірте, чи активний модуль «Бренди».' | t }}</span>
          <button type="button" class="text-emerald-700" (click)="loadBrands()">{{ 'Повторити' | t }}</button>
        }
        @case ('ready') {
          @if (!brands().length) {
            <span class="text-slate-500">{{ 'Щоб призначити бренд, спочатку створіть його.' | t }}</span>
          }
        }
      }
    </ng-template>
  </div>`,
})
export class UsersSectionComponent extends UsersSectionController {
  @Input() layout: SettingsSectionLayout = 'default';
}

@Component({
  selector: 'app-mc-settings-users',
  standalone: true,
  host: { 'data-settings-layout': 'mc' },
  styles: [MC_SETTINGS_LAYOUT],
  imports: [TPipe, CommonModule, FormsModule],
  templateUrl: '../../mc/settings/users.component.html',
})
export class McUsersSectionComponent extends UsersSectionController {
  readonly userSearch = signal('');
  readonly roleFilter = signal('all');
  visibleUsers(): AccessUser[] {
    const term = this.userSearch().trim().toLocaleLowerCase();
    return this.users().filter(u => u.user === this.editForm?.user || u.user === this.resetForm?.user ||
      ((this.roleFilter() === 'all' || this.roleFilter() === u.role) &&
      (!term || [u.user, u.display_name, u.email, this.assignedBrands(u)].some(value => value?.toLocaleLowerCase().includes(term)))));
  }
}
