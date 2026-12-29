import { TPipe } from '../core/i18n/t.pipe';
import { Directive, Component, OnInit, OnDestroy, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { characterAvatarReference, imageTemplateLabel } from '../core/presentation';
import { panelRoutePrefix } from '../core/services/ui-version.service';
import { catchError, concatMap, from, Observable, of, tap, toArray } from 'rxjs';
import { CharacterReference, ResourcesApiService, ModuleCharacter, MigrationResult } from '../core/api/resources.api';
import { ToastService } from '../core/services/toast.service';
import { ConfirmService } from '../core/services/confirm.service';
import { PolicyService } from '../core/services/policy.service';
import { Brand, Character, CharacterForm, Workflow } from '../core/models';
import { LoadingStateComponent } from '../shared/loading-state.component';
import { ErrorStateComponent } from '../shared/error-state.component';

@Directive()
export abstract class CharactersController implements OnInit {
  characters: Character[] = [];
  /** The page opens only with the Characters module READY (modulePageGuard): its API is the one library. */
  loaded = false;

  /** The module changes a character only for its owner brand (`brand_id`, #499). */
  private ownerOf(id: string): string | undefined {
    return this.characters.find((c) => c.id === id)?.owner_brand_id || this.form.owner_brand_id?.trim() || undefined;
  }

  get characterApi() {
    const api = this.resources;
    return {
      createCharacter: (p: Character) => api.moduleCreateCharacter(p, p.owner_brand_id),
      updateCharacter: (id: string, p: Character) => api.moduleUpdateCharacter(id, p, this.ownerOf(id)),
      deleteCharacter: (id: string) => api.moduleDeleteCharacter(id, this.ownerOf(id)),
      characterReferences: api.moduleCharacterReferences,
      uploadCharacterReference: (id: string, file: File) => api.moduleUploadCharacterReference(id, file, this.ownerOf(id)),
      deleteCharacterReference: (id: string, name: string) => api.moduleDeleteCharacterReference(id, name, this.ownerOf(id)),
      characterReferenceUrl: api.moduleCharacterReferenceUrl,
    };
  }
  loading = signal(false);
  error = signal<string | null>(null);
  showModal = signal(false);
  editingId: string | null = null;
  form: CharacterForm = {
    name: '', language: 'uk', enabled: true, system_prompt: '',
    voice: { provider: 'none', voice: '' },
    visual: { style: '', aspect_ratio: '16:9', output_preset: 'youtube' },
    generation: { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
    publishing: { enabled: false, channels: '' },
  };
  private originalForm: CharacterForm | null = null;
  private originalVoiceJson = '';
  private originalVisualJson = '';
  private originalGenerationJson = '';
  private originalPublishingJson = '';
  saving = signal(false);
  references = signal<CharacterReference[]>([]);
  pendingReferences = signal<{ file: File; url: string }[]>([]);
  workflows = signal<Workflow[]>([]);
  readonly templateLabel = imageTemplateLabel;
  search = '';
  page = 1;
  pageSize = 10;

  constructor(readonly resources: ResourcesApiService, private toast: ToastService, private confirm: ConfirmService, public policy: PolicyService) {}

  collaborations = signal<string[]>([]);
  newCollabBrandId = '';
  showCollabModal = signal(false);
  collabCharacterId: string | null = null;

  get canCreateCharacter(): boolean { return this.loaded && this.policy.can('create_character').allowed; }
  get createCharacterReason(): string | null { return this.policy.disabledReason('create_character'); }
  get canSaveCharacter(): boolean {
    return this.loaded && this.policy.can(this.editingId ? 'update_character' : 'create_character').allowed;
  }
  get saveCharacterReason(): string | null {
    return this.policy.disabledReason(this.editingId ? 'update_character' : 'create_character');
  }
  get canDeleteCharacter(): boolean { return this.policy.can('delete_character').allowed; }
  get deleteCharacterReason(): string | null { return this.policy.disabledReason('delete_character'); }

  /** Brands for the owner/partner pickers; without the Brands module the fields stay free text. */
  brands = signal<Brand[]>([]);
  /** A new character gets an owner by itself only when there is exactly one brand to choose. */
  private onlyBrand(): string { return this.brands().length === 1 ? this.brands()[0].id : ''; }
  hasBrand(id: string): boolean { return this.brands().some(b => b.id === id); }

  ngOnInit(): void {
    this.loadCharacters();
    this.resources.brands().subscribe({
      next: (brands) => { this.brands.set(brands); this.form.owner_brand_id ||= this.onlyBrand(); },
      error: () => this.brands.set([]),
    });
    this.resources.workflows().subscribe({
      next: (items) => this.workflows.set(items.filter((w) => w.path && w.valid !== false && (w.type === 'image' || w.type === 'video'))),
      error: () => this.workflows.set([]),
    });
  }

  hasWorkflow(path: unknown): boolean { return this.workflows().some((w) => w.path === path); }

  private readonly router = inject(Router);
  /** The list is shared by v2 and MC: profile links stay in the panel it is open in. */
  get panel(): string { return panelRoutePrefix(this.router.url); }

  selectedBrand = '';
  failedAvatars = new Set<string>();

  get brandFilters(): string[] {
    return [...new Set(this.characters.map(c => c.owner_brand_id).filter((id): id is string => !!id))].sort();
  }

  selectBrand(brand: string): void { this.selectedBrand = brand; this.page = 1; }

  isActive(c: Character): boolean { return c.active !== undefined ? c.active : c.enabled !== false; }

  avatarFor(c: Character & { references?: { filename: string }[] }): string | null {
    const filename = characterAvatarReference(c.references, c.visual?.primary_reference);
    return filename && c.id ? this.resources.moduleCharacterReferenceUrl(c.id, filename) : null;
  }

  initialsFor(c: Character): string {
    const parts = (c.name || c.id || 'C').trim().split(/\s+/);
    return (parts.length >= 2 ? parts[0][0] + parts[1][0] : parts[0]?.slice(0, 2) || 'C').toUpperCase();
  }

  get filteredCharacters(): Character[] {
    const term = this.search.trim().toLowerCase();
    return this.characters.filter(c =>
      (!this.selectedBrand || c.owner_brand_id === this.selectedBrand) &&
      (!term || (c.name || '').toLowerCase().includes(term) || (c.id || '').toLowerCase().includes(term))
    );
  }

  get pagedCharacters(): Character[] {
    const start = (this.page - 1) * this.pageSize;
    return this.filteredCharacters.slice(start, start + this.pageSize);
  }

  get pages(): number {
    return Math.max(1, Math.ceil(this.filteredCharacters.length / this.pageSize));
  }

  loadCharacters(): void {
    this.loading.set(true);
    this.error.set(null);
    const request = this.resources.moduleCharacters().pipe(tap(() => { this.loaded = true; }));
    request.subscribe({
      next: (characters) => {
        this.characters = characters.map(c => ({
          ...c,
          voice: c.voice || { provider: 'none', voice: '' },
          visual: c.visual || { style: '', aspect_ratio: '16:9', output_preset: 'youtube' },
          generation: c.generation || { workflow: c.workflow || 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
          publishing: c.publishing || { enabled: false, channels: '' },
        }));
        this.loading.set(false);
      },
      error: (err) => { this.error.set(err.message); this.loading.set(false); },
    });
  }

  private emptyForm(): CharacterForm {
    return {
      name: 'Новий персонаж', language: 'uk', enabled: true, system_prompt: '',
      voice: { provider: 'none', voice: '' },
      visual: { style: '', aspect_ratio: '16:9', output_preset: 'youtube' },
      generation: { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
      publishing: { enabled: false, channels: '' },
      owner_brand_id: this.onlyBrand(),
      active: false,
    };
  }

  openCreateModal(): void {
    this.editingId = null;
    this.form = { ...this.emptyForm(), id: this.generateId() };
    this.references.set([]);
    this.showModal.set(true);
  }

  private generateId(): string {
    return `character_${crypto.randomUUID().replace(/-/g, '').slice(0, 12)}`;
  }

  editCharacter(character: Character): void {
    this.editingId = character.id ?? null;
    this.form = {
      ...this.emptyForm(),
      ...character,
      voice: { provider: 'none', voice: '', ...(character.voice || {}) },
      visual: { style: '', aspect_ratio: '16:9', output_preset: 'youtube', ...(character.visual || {}) },
      generation: { workflow: character.workflow || 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3, ...(character.generation || {}) },
      publishing: { enabled: false, channels: '', ...(character.publishing || {}) },
    };
    this.references.set([]);
    if (this.editingId) this.loadReferences(this.editingId);
    this.showModal.set(true);
  }

  closeModal(): void {
    this.showModal.set(false);
    this.editingId = null;
    this.form = this.emptyForm();
    this.saving.set(false);
    this.references.set([]);
    this.pendingReferences().forEach((item) => URL.revokeObjectURL(item.url));
    this.pendingReferences.set([]);
  }

  private loadReferences(id: string): void {
    this.characterApi.characterReferences(id).subscribe({
      next: (items) => { if (this.editingId === id) this.references.set(items); },
      error: (err) => this.toast.show(err?.error?.detail || err.message || 'Не вдалося завантажити референси', 'error'),
    });
  }

  addReferences(event: Event): void {
    const input = event.target as HTMLInputElement;
    const files = Array.from(input.files ?? []);
    input.value = '';
    const id = this.editingId;
    if (!id) {
      // A new character does not exist on the server yet: hold the files until it is saved.
      this.pendingReferences.update((items) => [
        ...items, ...files.map((file) => ({ file, url: URL.createObjectURL(file) })),
      ]);
      return;
    }
    for (const file of files) {
      this.characterApi.uploadCharacterReference(id, file).subscribe({
        next: () => this.loadReferences(id),
        error: (err) => this.toast.show(err?.error?.detail || err.message || 'Не вдалося завантажити зображення', 'error'),
      });
    }
  }

  removePendingReference(item: { file: File; url: string }): void {
    URL.revokeObjectURL(item.url);
    this.pendingReferences.update((items) => items.filter((other) => other !== item));
  }

  deleteReference(name: string): void {
    const id = this.editingId;
    if (!id) return;
    this.characterApi.deleteCharacterReference(id, name).subscribe({
      next: () => this.loadReferences(id),
      error: (err) => this.toast.show(err?.error?.detail || err.message || 'Не вдалося видалити зображення', 'error'),
    });
  }

  /** Uploads held files one by one; a rejected file never undoes the saved character. */
  private finishSave(id: string | undefined): void {
    const files = this.pendingReferences().map((item) => item.file);
    const done = (failed: number) => {
      this.closeModal();
      this.loadCharacters();
      if (failed) this.toast.show(`Персонаж збережено, але не завантажено зображень: ${failed}`, 'error');
      else this.toast.show('Персонаж збережено', 'success');
    };
    if (!id || !files.length) { done(files.length); return; }
    from(files).pipe(
      concatMap((file) => this.characterApi.uploadCharacterReference(id, file).pipe(
        catchError(() => of(null)),
      )),
      toArray(),
    ).subscribe((results) => done(results.filter((item) => item === null).length));
  }

  saveCharacter(): void {
    if (!this.canSaveCharacter) return;
    if (!this.form.name) {
      this.toast.show('Назва є обов\'язковою', 'error');
      return;
    }
    const owner = this.form.owner_brand_id?.trim();
    if (!owner) {
      this.toast.show('Оберіть бренд', 'error');
      return;
    }
    this.saving.set(true);
    const payload = {
      id: this.form.id,
      name: this.form.name,
      language: this.form.language || 'uk',
      enabled: this.form.enabled !== false,
      workflow: this.form.workflow || undefined,
      system_prompt: this.form.system_prompt || '',
      voice: this.form.voice || { provider: 'none', voice: '' },
      visual: this.form.visual || { style: '', aspect_ratio: '16:9', output_preset: 'youtube' },
      generation: this.form.generation || { workflow: 'workflows/image/demo.json', min_vram_mb: 4096, max_retries: 3 },
      publishing: this.form.publishing || { enabled: false, channels: '' },
      owner_brand_id: owner,
      active: false,
    };

    const request: Observable<Character> = this.editingId
      ? this.characterApi.updateCharacter(this.editingId, payload)
      : this.characterApi.createCharacter(payload);

    request.subscribe({
      next: (saved) => this.finishSave(saved?.id ?? this.form.id),
      error: (err) => {
        this.error.set(err.message);
        this.saving.set(false);
        this.toast.show(err.message || 'Помилка збереження', 'error');
      },
    });
  }

  deleteCharacter(id: string): void {
    if (!this.canDeleteCharacter) return;
    this.confirm.confirm({ title: 'Видалити персонажа', message: `Ви впевнені, що хочете видалити ${id}?` }).subscribe((ok) => {
      if (!ok) return;
      this.characterApi.deleteCharacter(id).subscribe({
        next: () => {
          this.loadCharacters();
          this.toast.show('Персонаж видалено', 'success');
        },
        error: (err) => this.toast.show(err.message || 'Помилка видалення', 'error'),
      });
    });
  }

  onSearch(): void {
    this.page = 1;
  }

  prevPage(): void {
    if (this.page > 1) this.page--;
  }

  nextPage(): void {
    if (this.page < this.pages) this.page++;
  }

  activateCharacter(id: string): void {
    this.resources.moduleActivateCharacter(id, this.ownerOf(id)).subscribe({
      next: () => { this.loadCharacters(); this.toast.show('Персонаж активовано', 'success'); },
      error: (err) => this.toast.show(err.message || 'Помилка активації', 'error'),
    });
  }

  deactivateCharacter(id: string): void {
    this.resources.moduleDeactivateCharacter(id, this.ownerOf(id)).subscribe({
      next: () => { this.loadCharacters(); this.toast.show('Персонаж деактивовано', 'success'); },
      error: (err) => this.toast.show(err.message || 'Помилка деактивації', 'error'),
    });
  }

  manageCollaborations(character: any): void {
    this.collabCharacterId = character.id;
    this.resources.moduleCharacterCollaborations(character.id).subscribe({
      next: (collabs) => { this.collaborations.set(collabs); this.showCollabModal.set(true); },
      error: (err) => this.toast.show(err.message || 'Не вдалося завантажити співпрацю', 'error'),
    });
  }

  addCollaboration(): void {
    if (!this.collabCharacterId || !this.newCollabBrandId.trim()) return;
    this.resources.moduleAddCollaboration(this.collabCharacterId, this.newCollabBrandId.trim(), this.ownerOf(this.collabCharacterId)).subscribe({
      next: () => {
        this.newCollabBrandId = '';
        this.manageCollaborations({ id: this.collabCharacterId });
        this.toast.show('Співпрацю додано', 'success');
      },
      error: (err) => this.toast.show(err.message || 'Помилка додавання співпраці', 'error'),
    });
  }

  removeCollaboration(brandId: string): void {
    if (!this.collabCharacterId) return;
    this.resources.moduleRemoveCollaboration(this.collabCharacterId, brandId, this.ownerOf(this.collabCharacterId)).subscribe({
      next: () => { this.manageCollaborations({ id: this.collabCharacterId }); this.toast.show('Співпрацю видалено', 'success'); },
      error: (err) => this.toast.show(err.message || 'Помилка видалення співпраці', 'error'),
    });
  }

  pendingOwners = signal<string[]>([]);
  migrationIssues = signal<string[]>([]);

  runMigration(id?: string, owner?: string): void {
    if (id && (!owner || !this.brands().some(b => b.enabled && b.id === owner))) return;
    this.resources.moduleMigrateCharacters(id && owner ? { [id]: owner } : {}).subscribe({
      next: (result) => {
        this.pendingOwners.set(result.skipped.filter(r => r.reason === 'owner_required').map(r => r.id));
        this.migrationIssues.set([
          ...result.errors.map(r => [r.id, r.error].join(' — ')),
          ...result.skipped.filter(r => r.reason !== 'owner_required' && r.reason !== 'already exists in module database')
            .map(r => [r.id, r.reason].join(' — ')),
        ]);
        if (result.migrated.length) this.loadCharacters();
        if (!this.pendingOwners().length && !this.migrationIssues().length) {
          this.toast.show(result.migrated.length ? 'Персонажів перенесено' : 'Немає персонажів для перенесення', 'success');
        }
      },
      error: (err) => this.toast.show(err.message || 'Помилка міграції', 'error'),
    });
  }
}
