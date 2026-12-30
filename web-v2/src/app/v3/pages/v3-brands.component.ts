import { brandEditorForm, brandEditorPayload } from '../../brands/brand-editor';
import { ChangeDetectionStrategy, Component, OnInit, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { HttpClient, HttpContext } from '@angular/common/http';
import { map } from 'rxjs';
import { TPipe } from '../../core/i18n/t.pipe';
import { characterAvatarReference } from '../../core/presentation';
import { panelRoutePrefix, panelTestId } from '../../core/services/ui-version.service';
import { brandRosterIds, ModuleCharacter, ResourcesApiService } from '../../core/api/resources.api';
import { BaseApiService } from '../../core/api/base-api.service';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { BACKGROUND_REQUEST } from '../../core/interceptors/auth.interceptor';
import { Brand, Channel, Character } from '../../core/models';
import { RemoteState } from '../../core/state/remote-state';
import { BrandChannelsComponent } from '../../brands/brand-channels.component';
import { BrandSharedContentComponent } from '../../brands/brand-shared-content.component';
import { LoadingStateComponent } from '../../shared/loading-state.component';
import { ErrorStateComponent } from '../../shared/error-state.component';
import { PaperCardComponent } from '../ui/paper-card.component';
import { MemberListItem, MembersListCardComponent } from '../ui/members-list-card.component';

interface AccessUserSummary {
  user: string;
  role: 'admin' | 'moderator';
  brands: string[] | null;
  editable?: boolean;
  display_name: string | null;
  email: string | null;
}

@Component({
  selector: 'app-v3-brands',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    RouterModule,
    TPipe,
    BrandChannelsComponent,
    BrandSharedContentComponent,
    LoadingStateComponent,
    ErrorStateComponent,
    PaperCardComponent,
    MembersListCardComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'v3-paper-tokens block' },
  template: `
    <div class="space-y-5" [attr.data-testid]="tid('brands-page')">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p class="text-xs font-semibold uppercase tracking-wider" style="color: var(--v3-text-subtle)">{{ 'Студія' | t }}</p>
          <h2 class="text-xl font-semibold" style="color: var(--v3-text)">{{ 'Бренди' | t }}</h2>
        </div>
        <button type="button" (click)="openEditor()" [attr.data-testid]="tid('create-brand-button')"
                [disabled]="!canCreateBrand" [title]="(createBrandReason || 'Новий бренд') | t"
                class="v3-btn-primary">
          + {{ 'Новий бренд' | t }}
        </button>
      </div>

      @if (loading()) {
        <app-loading-state />
      } @else if (error()) {
        <app-error-state [message]="error()!" (retry)="loadAll()" />
      } @else if (brands().length === 0) {
        <app-v3-paper-card [testId]="tid('brands-empty')">
          <div class="text-center py-8 text-sm" style="color: var(--v3-text-muted)">{{ 'Брендів не знайдено' | t }}</div>
        </app-v3-paper-card>
      } @else {
        <div class="space-y-6">
          @for (brand of brands(); track brand.id) {
            <app-v3-paper-card [title]="brand.name" [subtitle]="brand.id" [headerDivider]="true" [testId]="tid('brand-card-' + brand.id)">
              <div card-actions class="flex flex-wrap items-center gap-2">
                <span class="px-2.5 py-0.5 rounded-full text-xs font-medium"
                      [style.background-color]="brand.enabled ? 'var(--v3-accent-soft)' : 'var(--v3-chip)'"
                      [style.color]="brand.enabled ? 'var(--v3-accent)' : 'var(--v3-text-muted)'">
                  {{ (brand.enabled ? 'Активний' : 'Неактивний') | t }}
                </span>
                <button type="button" (click)="editBrand(brand)" [disabled]="!canUpdateBrand"
                        class="v3-btn-secondary !py-1 !px-3 text-xs">{{ 'Редагувати' | t }}</button>
                <button type="button" (click)="deleteBrand(brand)" [disabled]="!canDeleteBrand"
                        [attr.data-testid]="tid('delete-brand-button')"
                        class="v3-btn-danger !py-1 !px-3 text-xs">{{ 'Видалити' | t }}</button>
              </div>

              <div class="grid grid-cols-1 lg:grid-cols-12 gap-5 pt-3">
                <!-- Team Members column: Brand Characters + (for admin) Brand Moderators -->
                <div class="lg:col-span-5 space-y-4">
                  <div class="rounded-xl border p-4" style="background-color: var(--v3-surface-subtle); border-color: var(--v3-border)">
                    @if (charactersState.loading()) {
                      <app-loading-state />
                    } @else if (charactersState.failed()) {
                      <app-error-state data-testid="brand-characters-error" [message]="'Не вдалося завантажити персонажів' | t" (retry)="loadCharacters()" />
                    } @else {
                      <app-v3-members-list
                      title="Персонажі бренду"
                      emptyText="До цього бренду ще не прив'язано персонажів"
                      [items]="charactersForBrand(brand.id)"
                      [secondaryActionDisabled]="addingRosterCharacter()"
                      (secondaryActionClick)="removeRosterCharacter(brand, $event.id)"
                      [embedded]="true"
                      [testId]="tid('brand-characters-' + brand.id)" />
                    }
                    <a [routerLink]="[panel + '/characters', 'new']" [queryParams]="{ brand: brand.id }"
                       class="v3-btn-secondary !py-1 !px-3 text-xs inline-block mt-3" [attr.data-testid]="tid('brand-new-character-' + brand.id)">+ {{ 'Новий персонаж' | t }}</a>
                  </div>

                  @if (isAdmin()) {
                    <div class="rounded-xl border p-4" style="background-color: var(--v3-surface-subtle); border-color: var(--v3-border)">
                      @if (usersState.loading()) {
                      <app-loading-state />
                    } @else if (usersState.failed()) {
                      <app-error-state data-testid="brand-moderators-error" [message]="'Не вдалося завантажити модераторів' | t" (retry)="loadUsers()" />
                    } @else {
                      <app-v3-members-list
                        title="Модератори бренду"
                        emptyText="Закріплених модераторів немає"
                        [items]="moderatorsForBrand(brand.id)"
                        [embedded]="true"
                        [testId]="tid('brand-moderators-' + brand.id)" />
                    }
                      @if (usersState.ready() && moderatorCandidates(brand.id).length) {
                        <div class="flex gap-2 mt-3">
                          <select #moderatorPick class="v3-input flex-1 min-w-0 !py-1.5 text-sm" [attr.data-testid]="tid('brand-moderator-pick-' + brand.id)">
                            @for (u of moderatorCandidates(brand.id); track u.user) {
                              <option [value]="u.user">{{ u.display_name || u.user }}</option>
                            }
                          </select>
                          <button type="button" class="v3-btn-secondary !py-1 !px-3 text-xs" (click)="addModerator(brand.id, moderatorPick.value)">{{ 'Додати' | t }}</button>
                        </div>
                      }
                    </div>
                  }
                </div>

                <!-- Channels & Shared Content column -->
                <div class="lg:col-span-7 space-y-4 min-w-0">
                  <app-brand-channels
                    [brandId]="brand.id"
                    [channels]="channelStates[brand.id]?.data() || []"
                    [loading]="channelStates[brand.id]?.loading() || false"
                    [error]="channelStates[brand.id]?.error() || null"
                    (retry)="loadChannels(brand.id)"
                    (channelAdded)="loadChannels(brand.id)"
                    (channelChanged)="loadChannels(brand.id)" />
                  <app-brand-shared-content [brandId]="brand.id" />
                </div>
              </div>
            </app-v3-paper-card>
          }
        </div>
      }

      <!-- Brand Editor Modal -->
      @if (showEditor()) {
        <div [attr.data-testid]="tid('brand-editor-modal')" class="fixed inset-0 bg-black/45 flex items-center justify-center z-50 p-4">
          <div class="v3-paper-card w-full max-w-xl p-6 max-h-[90vh] overflow-y-auto">
            <h3 class="text-lg font-semibold mb-4" style="color: var(--v3-text)">
              {{ (editingBrand() ? 'Редагувати бренд' : 'Новий бренд') | t }}
            </h3>
            <div class="space-y-4">
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">ID</label>
                <input [(ngModel)]="editorForm.id" [disabled]="!!editingBrand()" class="v3-input font-mono" placeholder="{{ 'наприклад, my_brand' | t }}">
              </div>
              <div>
                <label class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Назва' | t }}</label>
                <input [(ngModel)]="editorForm.name" class="v3-input" placeholder="{{ 'Назва бренду' | t }}">
              </div>
              <label class="inline-flex items-center gap-2 text-sm cursor-pointer" style="color: var(--v3-text)">
                <input type="checkbox" [(ngModel)]="editorForm.enabled" class="rounded">
                <span>{{ 'Бренд активний' | t }}</span>
              </label>
              <div>
                <label for="brand-publication-policy" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Режим публікації' | t }}</label>
                <select id="brand-publication-policy" [(ngModel)]="editorForm.publicationPolicy" class="v3-input">
                  <option value="approval_required">{{ 'Після погодження' | t }}</option>
                  <option value="automatic">{{ 'Автоматично' | t }}</option>
                </select>
              </div>
              <div>
                <label for="brand-watermark" class="block text-xs font-semibold uppercase tracking-wide mb-1.5" style="color: var(--v3-text-muted)">{{ 'Шлях до водяного знака на сервері' | t }}</label>
                <input id="brand-watermark" [(ngModel)]="editorForm.watermarkPath" class="v3-input">
              </div>
            </div>
            <div class="flex justify-end gap-2 mt-6">
              <button type="button" (click)="closeEditor()" class="v3-btn-secondary">{{ 'Скасувати' | t }}</button>
              <button type="button" (click)="saveBrand()" [disabled]="saving() || !canSaveBrand" class="v3-btn-primary">
                {{ (saving() ? 'Збереження...' : 'Зберегти') | t }}
              </button>
            </div>
          </div>
        </div>
      }
    </div>
  `,
})
export class V3BrandsComponent implements OnInit {
  brands = signal<Brand[]>([]);
  readonly charactersState = new RemoteState<(Character & { references?: { filename: string }[] })[]>([]);
  readonly usersState = new RemoteState<AccessUserSummary[]>([]);
  readonly characters = this.charactersState.data;
  readonly users = this.usersState.data;
  loading = signal(false);
  error = signal<string | null>(null);
  saving = signal(false);
  showEditor = signal(false);
  editingBrand = signal<Brand | null>(null);
  useModuleCharacters = signal(false);

  private readonly router = inject(Router);
  editorForm = brandEditorForm();
  channelStates: Record<string, RemoteState<Channel[]>> = {};

  get panel(): string { return panelRoutePrefix(this.router.url); }
  tid(id: string): string { return panelTestId(this.router.url, id); }

  constructor(
    private resources: ResourcesApiService,
    private http: HttpClient,
    private base: BaseApiService,
    private toast: ToastService,
    private confirm: ConfirmService,
    public policy: PolicyService,
  ) {}

  isAdmin(): boolean { return this.policy.userRole() === 'admin'; }
  get canCreateBrand(): boolean { return this.policy.can('create_brand').allowed; }
  get createBrandReason(): string | null { return this.policy.disabledReason('create_brand'); }
  get canUpdateBrand(): boolean { return this.policy.can('update_brand').allowed; }
  get canDeleteBrand(): boolean { return this.policy.can('delete_brand').allowed; }
  get canSaveBrand(): boolean { return this.policy.can(this.editingBrand() ? 'update_brand' : 'create_brand').allowed; }

  ngOnInit(): void {
    this.loadAll();
  }

  loadAll(): void {
    this.loading.set(true);
    this.error.set(null);

    this.resources.brands().subscribe({
      next: brands => {
        if (!Array.isArray(brands)) {
          this.brands.set([]);
          this.error.set('Не вдалося завантажити бренди');
          this.loading.set(false);
          return;
        }
        this.brands.set(brands);
        brands.forEach(b => this.loadChannels(b.id));
        this.loading.set(false);
      },
      error: err => {
        this.error.set(err?.message || 'Не вдалося завантажити бренди');
        this.loading.set(false);
      },
    });

    this.loadCharacters();
    if (this.isAdmin()) this.loadUsers();
  }

  loadCharacters(): void {
    this.charactersState.run(() => this.resources.characterCatalog().pipe(map(({items, source}) => {
      this.useModuleCharacters.set(source === 'module');
      return items as (ModuleCharacter | Character)[];
    })), 'Не вдалося завантажити персонажів');
  }

  loadUsers(): void {
    if (!this.isAdmin()) return;
    this.usersState.run(() => this.http.get<{ users: AccessUserSummary[] }>(`${this.base.url}/settings/users`, {
      headers: this.base.headers(),
      context: new HttpContext().set(BACKGROUND_REQUEST, true),
    }).pipe(map(res => {
      if (!Array.isArray(res?.users)) throw new Error('Не вдалося завантажити модераторів');
      return res.users;
    })), 'Не вдалося завантажити модераторів');
  }

  loadChannels(brandId: string): void {
    const state = this.channelStates[brandId] ||= new RemoteState<Channel[]>([]);
    state.run(() => this.resources.channels(brandId), 'Не вдалося завантажити канали');
  }

  readonly rosterBrand = signal<string | null>(null);
  readonly addingRosterCharacter = signal(false);
  rosterCharacterId = '';

  rosterCandidates(brand: Brand): Character[] {
    const assigned = brandRosterIds(brand);
    return this.characters().filter(c => !!c.id && c.owner_brand_id !== brand.id && !assigned.includes(c.id));
  }

  toggleRoster(brand: Brand): void {
    if (this.addingRosterCharacter() || !this.policy.can('update_brand', brand.id).allowed) return;
    this.rosterCharacterId = '';
    this.rosterBrand.set(this.rosterBrand() === brand.id ? null : brand.id);
  }

  addRosterCharacter(brand: Brand): void {
    const id = this.rosterCharacterId;
    if (this.addingRosterCharacter() || this.rosterBrand() !== brand.id ||
        !this.policy.can('update_brand', brand.id).allowed ||
        !this.rosterCandidates(brand).some(c => c.id === id)) return;
    this.addingRosterCharacter.set(true);
    this.resources.changeBrandRoster(brand.id, id, true).subscribe({
      next: updated => this.rosterSaved(updated),
      error: () => this.rosterSaveError(),
    });
  }

  removeRosterCharacter(brand: Brand, id: string): void {
    if (this.addingRosterCharacter() || !this.policy.can('update_brand', brand.id).allowed ||
        !brandRosterIds(brand).includes(id) ||
        this.characters().find(character => character.id === id)?.owner_brand_id === brand.id) return;
    this.addingRosterCharacter.set(true);
    this.resources.changeBrandRoster(brand.id, id, false).subscribe({
      next: updated => this.rosterSaved(updated),
      error: () => this.rosterSaveError(),
    });
  }

  private rosterSaved(brand: Brand): void {
    this.brands.update(items => items.map(b => b.id === brand.id ? brand : b));
    this.addingRosterCharacter.set(false);
    this.rosterBrand.set(null);
    this.rosterCharacterId = '';
  }

  private rosterSaveError(): void {
    this.addingRosterCharacter.set(false);
    this.toast.show('Помилка збереження', 'error');
  }

  charactersForBrand(brandId: string): MemberListItem[] {
    const roster = brandRosterIds(this.brands().find(b => b.id === brandId));
    return this.characters()
      .filter(c => c.owner_brand_id === brandId || (!!c.id && roster.includes(c.id)))
      .map(c => {
        const id = c.id || c.name;
        const reference = characterAvatarReference(c.references, c.visual?.primary_reference);
        const avatarUrl = reference
          ? (this.useModuleCharacters()
              ? this.resources.moduleCharacterReferenceUrl(id, reference)
              : this.resources.characterReferenceUrl(id, reference))
          : null;
        const active = c.active !== undefined ? c.active : c.enabled !== false;
        return {
          id,
          name: c.name || id,
          subtitle: c.language ? `${id} · ${c.language.toUpperCase()}` : id,
          avatarUrl,
          statusLabel: active ? 'Активний' : 'Неактивний',
          statusTone: active ? 'ok' : 'muted',
          route: [this.panel + '/characters', id],
          actionLabel: 'Профіль',
          secondaryActionLabel: c.owner_brand_id !== brandId && roster.includes(id) &&
            this.policy.can('update_brand', brandId).allowed ? 'Відв’язати' : undefined,

        };
      });
  }

  moderatorsForBrand(brandId: string): MemberListItem[] {
    if (!this.isAdmin() || !this.usersState.ready()) return [];
    return this.users()
      .filter(u => u.role === 'moderator' && Array.isArray(u.brands) && u.brands.includes(brandId))
      .map(u => ({
        id: u.user,
        name: u.display_name || u.user,
        subtitle: u.email || `@${u.user}`,
        statusLabel: 'Модератор',
        statusTone: 'ok',
        route: [this.panel + '/settings'],
        queryParams: { tab: 'users' },
        actionLabel: 'Доступ',
      }));
  }

  moderatorCandidates(brandId: string): AccessUserSummary[] {
    if (!this.isAdmin() || !this.usersState.ready()) return [];
    return this.users().filter(u => u.role === 'moderator' && u.editable !== false && !(u.brands || []).includes(brandId));
  }

  addModerator(brandId: string, username: string): void {
    const user = this.moderatorCandidates(brandId).find(u => u.user === username);
    if (!user) return;
    const brands = [...new Set([...(user.brands || []), brandId])].sort();
    this.http.put<AccessUserSummary>(`${this.base.url}/settings/users/${encodeURIComponent(username)}`, { brands }, { headers: this.base.headers() }).subscribe({
      next: updated => {
        this.users.update(list => list.map(u => u.user === username ? { ...u, ...updated } : u));
        this.toast.show('Модератора додано', 'success');
      },
      error: err => this.toast.show(err?.message || 'Помилка збереження', 'error'),
    });
  }

  openEditor(): void {
    this.editingBrand.set(null);
    this.editorForm = brandEditorForm();
    this.showEditor.set(true);
  }

  editBrand(brand: Brand): void {
    this.editingBrand.set(brand);
    this.editorForm = brandEditorForm(brand);
    this.showEditor.set(true);
  }

  closeEditor(): void {
    this.showEditor.set(false);
    this.editingBrand.set(null);
    this.saving.set(false);
  }

  saveBrand(): void {
    if (!this.canSaveBrand) return;
    if (!this.editorForm.id || !this.editorForm.name) {
      this.toast.show('ID та назва є обов\'язковими', 'error');
      return;
    }
    this.saving.set(true);
    const payload = brandEditorPayload(this.editorForm, this.editingBrand());
    const req = this.editingBrand()
      ? this.resources.updateBrand(this.editorForm.id, payload)
      : this.resources.createBrand(payload);
    req.subscribe({
      next: () => {
        this.closeEditor();
        this.loadAll();
        this.toast.show(this.editingBrand() ? 'Бренд збережено' : 'Бренд створено', 'success');
      },
      error: err => {
        this.saving.set(false);
        this.toast.show(err?.message || 'Помилка збереження', 'error');
      },
    });
  }

  /** Only the picture CORE has cleaned is shown, never an arbitrary address from the metadata. */
  brandLogo(brand: Brand | null): string | null {
    const logo = brand?.metadata?.['logo'];
    return typeof logo === 'string' && logo.startsWith('data:image/png;base64,') ? logo : null;
  }

  pickLogo(input: HTMLInputElement): void {
    const file = input.files?.[0];
    input.value = '';
    if (file) this.saveLogo(file);
  }

  saveLogo(file: File | null): void {
    const brand = this.editingBrand();
    if (!brand || this.saving() || !this.canUpdateBrand) return;
    this.saving.set(true);
    this.resources.saveBrandLogo(brand.id, file).subscribe({
      next: updated => {
        this.saving.set(false);
        this.editingBrand.set(updated);
        this.brands.update(items => items.map(item => item.id === updated.id ? updated : item));
      },
      error: err => {
        this.saving.set(false);
        this.toast.show(err?.error?.detail || err?.message || 'Помилка збереження', 'error');
      },
    });
  }

  deleteBrand(brand: Brand): void {
    if (!this.canDeleteBrand) return;
    this.confirm.confirm({ title: 'Видалити бренд', message: `Ви впевнені, що хочете видалити бренд ${brand.name} (${brand.id})?` }).subscribe(ok => {
      if (!ok) return;
      this.resources.deleteBrand(brand.id).subscribe({
        next: () => { this.loadAll(); this.toast.show('Бренд видалено', 'success'); },
        error: err => this.toast.show(err?.message || 'Помилка видалення', 'error'),
      });
    });
  }
}
