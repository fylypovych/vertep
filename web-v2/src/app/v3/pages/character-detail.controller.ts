import { Directive, OnInit, computed, signal } from '@angular/core';
import { ActivatedRoute, Router } from '@angular/router';
import { forkJoin, Observable, of } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { characterAvatarReference, imageTemplateLabel } from '../../core/presentation';
import { brandRosterIds, CharacterReference, CharacterSprites, ResourcesApiService, SpriteKind } from '../../core/api/resources.api';
import { ToastService } from '../../core/services/toast.service';
import { ConfirmService } from '../../core/services/confirm.service';
import { PolicyService } from '../../core/services/policy.service';
import { CanComponentDeactivate } from '../../core/services/unsaved-guard.service';
import { panelRoutePrefix, panelTestId } from '../../core/services/ui-version.service';
import {
  Character,
  CharacterGeneration,
  CharacterPublishing,
  CharacterVisual,
  CharacterVoice,
  Brand,
  Workflow,
} from '../../core/models';
import type { ProfileBadge, ProfileStat } from '../ui/entity-profile-layout.component';

@Directive()
export abstract class CharacterDetailController implements OnInit, CanComponentDeactivate {
  loading = signal(true);
  tab = signal<'profile' | 'references' | 'memory' | 'history'>('profile');
  readonly tabs = [{ id: 'profile', label: 'Профіль' }, { id: 'references', label: 'Референси' }, { id: 'memory', label: 'Пам\'ять' }, { id: 'history', label: 'Історія версій' }] as const;
  error = signal<string | null>(null);
  saving = signal(false);
  isEdit = signal(false);
  useModuleApi = signal(false);
  references = signal<CharacterReference[]>([]);
  primaryReference = signal<string | undefined>(undefined);
  /** null: the installed Characters module has no sprites yet. */
  sprites = signal<CharacterSprites | null>(null);
  /** Picked before the first save: the module accepts references only for an existing character. */
  pendingReferences = signal<File[]>([]);
  brands = signal<Brand[]>([]);
  workflows = signal<Workflow[]>([]);
  hasBrand(id: string): boolean { return this.brands().some(b => b.id === id); }
  readonly templateLabel = imageTemplateLabel;
  hasWorkflow(path: string): boolean { return this.workflows().some(w => w.path === path); }

  formId = '';
  name = '';
  language = 'uk';
  ownerBrandId = '';
  rosterBrandId = '';
  readonly savingBrandRoster = signal(false);

  linkedBrands(): Brand[] {
    return this.brands().filter(brand => brand.id !== this.ownerBrandId && brandRosterIds(brand).includes(this.formId));
  }

  availableRosterBrands(): Brand[] {
    return this.brands().filter(brand => brand.id !== this.ownerBrandId &&
      !brandRosterIds(brand).includes(this.formId) && this.policy.can('update_brand', brand.id).allowed);
  }

  updateBrandRoster(brandId: string, linked: boolean): void {
    const allowed = linked ? this.availableRosterBrands() : this.linkedBrands();
    if (!this.isEdit() || !this.formId || this.savingBrandRoster() ||
        !allowed.some(brand => brand.id === brandId) ||
        !this.policy.can('update_brand', brandId).allowed) return;
    this.savingBrandRoster.set(true);
    this.resources.changeBrandRoster(brandId, this.formId, linked).subscribe({
      next: brand => {
        this.brands.update(items => items.map(item => item.id === brand.id ? brand : item));
        this.rosterBrandId = '';
        this.savingBrandRoster.set(false);
      },
      error: () => {
        this.savingBrandRoster.set(false);
        this.toast.show('Помилка збереження', 'error');
      },
    });
  }

  enabled = true;
  /** Module activation status; the list card shows the same value. */
  active: boolean | undefined;
  workflow = '';
  systemPrompt = '';
  voice: CharacterVoice = { provider: 'none', voice: '' };
  visual: CharacterVisual = { style: '', aspect_ratio: '16:9', output_preset: 'youtube' };
  generation: CharacterGeneration = { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 };
  publishing: CharacterPublishing = { enabled: false, channels: '' };
  private originalSnapshot = '';

  primaryAvatarUrl = computed(() => {
    const filename = characterAvatarReference(this.references(), this.primaryReference());
    return filename && this.formId ? this.referenceUrl(filename) : null;
  });

  badges = computed<ProfileBadge[]>(() => {
    const list: ProfileBadge[] = [{ label: (this.language || 'uk').toUpperCase(), tone: 'sky' }];
    if (this.ownerBrandId) list.push({ label: this.ownerBrandId, tone: 'coral' });
    if (this.voice.provider && this.voice.provider !== 'none') list.push({ label: this.voice.provider, tone: 'slate' });
    return list;
  });

  stats = computed<ProfileStat[]>(() => [
    { label: 'Мова', value: (this.language || 'uk').toUpperCase() },
    { label: 'Голос', value: this.voice.provider || 'none' },
    { label: 'Референси', value: String(this.references().length) },
  ]);

  constructor(
    private route: ActivatedRoute,
    private router: Router,
    readonly resources: ResourcesApiService,
    private toast: ToastService,
    private confirm: ConfirmService,
    public policy: PolicyService,
  ) {}

  /** Shared by v3, v2 and MC: links and test ids follow the panel it is open in. */
  get panel(): string { return panelRoutePrefix(this.router.url); }
  tid(id: string): string { return panelTestId(this.router.url, id); }

  get canReadHistory(): boolean {
    return this.policy.userRole() === 'admin' || (this.policy.userBrands() ?? []).includes(this.ownerBrandId);
  }
  visibleTabs() { return this.tabs.filter(item => item.id !== 'references' && (item.id !== 'history' || (this.useModuleApi() && this.canReadHistory))); }
  get canSave(): boolean { return this.policy.can(this.isEdit() ? 'update_character' : 'create_character').allowed; }
  get saveReason(): string | null { return this.policy.disabledReason(this.isEdit() ? 'update_character' : 'create_character'); }
  get canDelete(): boolean { return this.policy.can('delete_character').allowed; }
  get deleteReason(): string | null { return this.policy.disabledReason('delete_character'); }

  ngOnInit(): void {
    this.resources.brands().subscribe({
      next: brands => {
        this.brands.set(brands);
        if (!this.isEdit() && !this.ownerBrandId && brands.length === 1) {
          const clean = !this.hasUnsavedChanges();
          this.ownerBrandId = brands[0].id;
          if (clean) this.originalSnapshot = this.snapshot();
        }
      },
      error: () => this.brands.set([]),
    });
    this.resources.workflows().subscribe({
      next: items => this.workflows.set(items.filter(w => w.path && w.valid !== false && (w.type === 'image' || w.type === 'video'))),
      error: () => this.workflows.set([]),
    });
    this.reload();
  }

  reload(): void {
    const id = this.route.snapshot.paramMap.get('id');
    if (id && id !== 'new') {
      this.isEdit.set(true);
      this.tab.set(this.route.snapshot.queryParamMap.get('tab') === 'memory' ? 'memory' : 'profile');
      this.loadCharacter(id);
    } else {
      this.isEdit.set(false);
      this.ownerBrandId = this.route.snapshot.queryParamMap.get('brand') || this.ownerBrandId;
      this.originalSnapshot = this.snapshot();
      this.loading.set(false);
    }
  }

  referenceUrl(filename: string): string {
    return this.useModuleApi()
      ? this.resources.moduleCharacterReferenceUrl(this.formId, filename)
      : this.resources.characterReferenceUrl(this.formId, filename);
  }

  private loadCharacter(id: string): void {
    this.loading.set(true);
    this.error.set(null);
    this.resources.moduleCharacter(id).pipe(
      catchError(() => {
        this.useModuleApi.set(false);
        return this.resources.character(id);
      }),
    ).subscribe({
      next: c => {
        const isMod = 'is_owner' in c || 'collaborations' in c;
        this.useModuleApi.set(isMod);
        this.formId = c.id ?? id;
        this.name = c.name || '';
        this.language = c.language || 'uk';
        this.ownerBrandId = c.owner_brand_id || '';
        this.enabled = c.enabled !== false;
        this.active = c.active;
        this.workflow = c.workflow || '';
        this.systemPrompt = c.system_prompt || '';
        this.voice = { provider: 'none', voice: '', ...(c.voice || {}) };
        this.visual = { style: '', aspect_ratio: '16:9', output_preset: 'youtube', ...(c.visual || {}) };
        const primary = c.visual?.primary_reference;
        this.primaryReference.set(typeof primary === 'string' ? primary : undefined);
        this.generation = { workflow: c.workflow || 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3, ...(c.generation || {}) };
        this.publishing = { enabled: false, channels: '', ...(c.publishing || {}) };
        this.sprites.set(('sprites' in c && c.sprites) || null);
        if ('references' in c && Array.isArray(c.references)) {
          this.references.set(c.references);
        } else {
          this.loadReferences(this.formId);
        }
        this.originalSnapshot = this.snapshot();
        this.loading.set(false);
      },
      error: err => {
        this.error.set(err?.message || 'Не вдалося завантажити персонажа');
        this.loading.set(false);
      },
    });
  }

  private loadReferences(id: string): void {
    const req = this.useModuleApi()
      ? this.resources.moduleCharacterReferences(id)
      : this.resources.characterReferences(id);
    req.subscribe({
      next: items => this.references.set(items),
      error: () => {},
    });
  }

  addPendingReferences(event: Event): void {
    const input = event.target as HTMLInputElement;
    this.pendingReferences.update(list => [...list, ...Array.from(input.files ?? [])]);
    input.value = '';
  }

  removePendingReference(file: File): void {
    this.pendingReferences.update(list => list.filter(f => f !== file));
  }

  uploadReferences(event: Event): void {
    const input = event.target as HTMLInputElement;
    for (const file of Array.from(input.files ?? [])) {
      const req = this.useModuleApi()
        ? this.resources.moduleUploadCharacterReference(this.formId, file, this.ownerBrandId || undefined)
        : this.resources.uploadCharacterReference(this.formId, file);
      req.subscribe({
        next: () => this.loadReferences(this.formId),
        error: err => this.toast.show(err?.error?.detail || err?.message || 'Не вдалося завантажити зображення', 'error'),
      });
    }
    input.value = '';
  }

  uploadSprite(kind: SpriteKind, event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    this.resources.moduleUploadCharacterSprite(this.formId, kind, file, this.ownerBrandId || undefined).subscribe({
      next: saved => this.sprites.update(all => ({ ...all, [kind]: saved.filename })),
      error: err => this.toast.show(err?.status === 422 && String(err?.message).includes('animated')
        ? 'У цьому файлі немає анімації. Потрібен анімований GIF, WebP або PNG.'
        : err?.status === 422 ? 'Файл не підійшов. Статичний спрайт: PNG, JPEG або WebP; динамічний: анімований GIF, WebP або PNG. До 10 МБ.'
        : err?.error?.detail || err?.message || 'Не вдалося завантажити зображення', 'error'),
    });
  }

  deleteSprite(kind: SpriteKind, filename: string): void {
    this.resources.moduleDeleteCharacterReference(this.formId, filename, this.ownerBrandId || undefined).subscribe({
      next: () => this.sprites.update(all => ({ ...all, [kind]: undefined })),
      error: err => this.toast.show(err?.error?.detail || err?.message || 'Не вдалося видалити зображення', 'error'),
    });
  }

  deleteReference(filename: string): void {
    const req = this.useModuleApi()
      ? this.resources.moduleDeleteCharacterReference(this.formId, filename, this.ownerBrandId || undefined)
      : this.resources.deleteCharacterReference(this.formId, filename);
    req.subscribe({
      next: () => {
        if (this.primaryReference() === filename) this.primaryReference.set(undefined);
        this.loadReferences(this.formId);
      },
      error: err => this.toast.show(err?.error?.detail || err?.message || 'Не вдалося видалити зображення', 'error'),
    });
  }

  save(): void {
    if (!this.canSave) return;
    if (!this.formId || !this.name) {
      this.toast.show('ID та назва обов\'язкові', 'error');
      return;
    }
    const retries = this.generation.max_retries;
    if (retries !== undefined && (typeof retries !== 'number' || !Number.isInteger(retries) || retries < 0)) {
      this.toast.show('Кількість повторів має бути цілим невід’ємним числом', 'error');
      return;
    }
    if (!this.isEdit() && !this.ownerBrandId.trim()) {
      this.toast.show('Оберіть бренд', 'error');
      return;
    }
    this.saving.set(true);
    const payload: Character = {
      id: this.formId,
      name: this.name,
      language: this.language,
      enabled: this.enabled,
      owner_brand_id: this.ownerBrandId || undefined,
      workflow: this.workflow || undefined,
      system_prompt: this.systemPrompt,
      voice: this.voice,
      visual: { ...this.visual, primary_reference: this.primaryReference() },
      generation: this.generation,
      publishing: this.publishing,
    };

    const req = this.isEdit()
      ? (this.useModuleApi()
          ? this.resources.moduleUpdateCharacter(this.formId, payload, this.ownerBrandId || undefined)
          : this.resources.updateCharacter(this.formId, payload))
      : this.resources.moduleCreateCharacter(payload, this.ownerBrandId).pipe(
          catchError(() => this.resources.createCharacter(payload)),
        );

    req.subscribe({
      next: saved => {
        this.saving.set(false);
        if (saved?.voice) this.voice = { ...this.voice, ...saved.voice }; // the module may have picked the voice
        this.originalSnapshot = this.snapshot();
        this.toast.show(this.isEdit() ? 'Персонаж збережено' : 'Персонаж створено', 'success');
        if (!this.isEdit()) {
          // The route component is reused for the new id, so switch to edit mode here.
          const id = this.formId;
          this.uploadPendingReferences().subscribe(() => {
            this.isEdit.set(true);
            this.router.navigate([this.panel + '/characters', id], { replaceUrl: true });
            this.loadCharacter(id);
          });
        }
      },
      error: err => {
        this.saving.set(false);
        this.toast.show(err?.message || 'Помилка збереження', 'error');
      },
    });
  }

  private uploadPendingReferences(): Observable<unknown> {
    const owner = this.ownerBrandId;
    const uploads = this.pendingReferences().map(file =>
      this.resources.moduleUploadCharacterReference(this.formId, file, owner).pipe(catchError(err => {
        this.toast.show(err?.error?.detail || err?.message || 'Не вдалося завантажити зображення', 'error');
        return of(null);
      })));
    this.pendingReferences.set([]);
    return uploads.length ? forkJoin(uploads) : of(null);
  }

  deleteCharacter(): void {
    if (!this.canDelete) return;
    this.confirm.confirm({ title: 'Видалити персонажа', message: `Видалити ${this.formId}?` }).subscribe(ok => {
      if (!ok) return;
      const req = this.useModuleApi()
        ? this.resources.moduleDeleteCharacter(this.formId, this.ownerBrandId || undefined)
        : this.resources.deleteCharacter(this.formId);
      req.subscribe({
        next: () => {
          this.originalSnapshot = this.snapshot();
          this.toast.show('Персонаж видалено', 'success');
          this.router.navigate([this.panel + '/characters']);
        },
        error: err => this.toast.show(err?.message || 'Помилка видалення', 'error'),
      });
    });
  }

  hasUnsavedChanges(): boolean {
    return this.snapshot() !== this.originalSnapshot;
  }

  canDeactivate(): boolean {
    if (this.hasUnsavedChanges()) {
      return confirm('Є незбережені зміни. Закрити без збереження?');
    }
    return true;
  }

  get isActive(): boolean { return this.active !== undefined ? this.active : this.enabled; }

  private snapshot(): string {
    return JSON.stringify({
      id: this.formId,
      name: this.name,
      language: this.language,
      ownerBrandId: this.ownerBrandId,
      enabled: this.enabled,
      workflow: this.workflow,
      systemPrompt: this.systemPrompt,
      voice: this.voice,
      visual: { ...this.visual, primary_reference: this.primaryReference() },
      generation: this.generation,
      publishing: this.publishing,
    });
  }
}
