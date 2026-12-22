import { HttpClient } from '@angular/common/http';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';
import { TPipe } from '../../core/i18n/t.pipe';
import { I18nService } from '../../core/i18n/i18n.service';

interface Entry { name: string; directory: boolean; size: number; writable: boolean; }
interface Listing { entries: Entry[]; writable: boolean; scopes: string[]; }

@Component({
  standalone: true,
  imports: [FormsModule, MatButtonModule, TPipe],
  template: `
    <section class="space-y-4 rounded-lg border border-border bg-card p-4" data-testid="file-manager">
      <h1 class="text-xl font-semibold">{{ 'Файловий менеджер' | t }}</h1>
      <div class="flex flex-wrap gap-2">
        @for (root of scopes(); track root) {
          <button mat-button type="button" class="rounded border px-3 py-1" [disabled]="busy() || root === scope()"
                  (click)="navigate(root, '')">{{ root === 'share' ? '/vertep_share' : '/opt/vertep/' + root }}</button>
        }
      </div>
      <nav class="flex flex-wrap gap-2" [attr.aria-label]="'Шлях' | t">
        <button type="button" [disabled]="busy()" (click)="navigate(scope(), '')">{{ 'Корінь' | t }}</button>
        @for (part of path().split('/').filter(nonEmpty); track $index) {
          <span aria-hidden="true">/</span>
          <button type="button" [disabled]="busy()" (click)="navigate(scope(), path().split('/').slice(0, $index + 1).join('/'))">{{ part }}</button>
        }
      </nav>
      @if (error()) { <p role="alert" class="text-danger">{{ error() | t }}</p> }
      @if (busy()) { <p role="status">{{ 'Завантаження…' | t }}</p> }
      <div class="grid gap-3 md:grid-cols-[minmax(12rem,1fr)_3fr]">
        <aside class="space-y-1 border-r border-border p-2" [attr.aria-label]="'Теки' | t">
          @if (path()) {
            <button type="button" class="block" [disabled]="busy()" (click)="up()">↑ {{ 'На рівень вище' | t }}</button>
          }
          <div role="tree">
            @for (node of treeRows(); track node.path) {
              <button mat-button type="button" role="treeitem" class="block break-all text-left"
                      [attr.aria-level]="node.depth + 1" [style.padding-left.px]="node.depth * 16"
                      [attr.aria-expanded]="node.expanded" [attr.aria-selected]="node.path === path()"
                      [disabled]="busy()" (click)="navigate(scope(), node.path)">📁 {{ node.name }}</button>
            }
          </div>
        </aside>
        <div class="min-w-0 space-y-3">
          @if (writable()) {
            <div class="flex flex-wrap items-center gap-2">
              <input class="rounded border p-1" [placeholder]="'Назва теки' | t" [(ngModel)]="folderName" />
              <button type="button" class="rounded border px-2 py-1" [disabled]="busy() || !folderName"
                      (click)="createFolder()">{{ 'Створити теку' | t }}</button>
              <label class="rounded border px-2 py-1">
                {{ 'Завантажити файл' | t }}
                <input type="file" [disabled]="busy()" (change)="upload($event)" />
              </label>
            </div>
          }
          <ul class="divide-y divide-border">
            @for (entry of entries(); track entry.name) {
              <li class="flex flex-wrap items-center gap-2 py-2">
                @if (entry.directory) {
                  <button type="button" class="mr-auto break-all" [disabled]="busy()" (click)="navigate(scope(), child(entry.name))">📁 {{ entry.name }}</button>
                } @else {
                  <span class="mr-auto break-all">{{ entry.name }}</span><small>{{ entry.size }} B</small>
                  <button type="button" class="rounded border px-2" [disabled]="busy()" (click)="download(entry)">{{ 'Скачати' | t }}</button>
                }
                @if (entry.writable) {
                  <button type="button" class="rounded border px-2" [disabled]="busy()" (click)="startRename(entry)">{{ 'Перейменувати' | t }}</button>
                  <button type="button" class="rounded border px-2" [disabled]="busy()" (click)="pendingDelete.set(entry)">{{ 'Видалити' | t }}</button>
                }
              </li>
            } @empty { <li>{{ 'Тека порожня' | t }}</li> }
          </ul>
        </div>
      </div>
      @if (renaming()) {
        <div class="flex flex-wrap gap-2" role="group" [attr.aria-label]="'Перейменувати' | t">
          <input [(ngModel)]="newName" class="rounded border p-1" [attr.aria-label]="'Нова назва' | t" />
          <button type="button" [disabled]="busy() || !newName" (click)="confirmRename()">{{ 'Зберегти' | t }}</button>
          <button type="button" (click)="renaming.set(null)">{{ 'Скасувати' | t }}</button>
        </div>
      }
      @if (pendingDelete(); as entry) {
        <div role="alertdialog" [attr.aria-label]="'Видалити файл або порожню теку?' | t" class="rounded border p-3">
          <p>{{ 'Видалити файл або порожню теку?' | t }} {{ entry.name }}</p>
          <button type="button" class="mr-3" [disabled]="busy()" (click)="confirmDelete()">{{ 'Видалити' | t }}</button>
          <button type="button" (click)="pendingDelete.set(null)">{{ 'Скасувати' | t }}</button>
        </div>
      }
    </section>
  `
})
export class FileManagerComponent implements OnInit {
  private http = inject(HttpClient);
  private i18n = inject(I18nService);
  readonly scope = signal('share');
  readonly scopes = signal(['share']);
  readonly path = signal('');
  readonly entries = signal<Entry[]>([]);
  private readonly tree = signal<Record<string, Entry[]>>({});
  readonly treeRows = computed(() => {
    const cache = this.tree();
    const rows: { name: string; path: string; depth: number; expanded: boolean }[] = [];
    const visit = (parent: string, depth: number) => {
      for (const entry of (cache[parent] || []).filter(item => item.directory)) {
        const path = [parent, entry.name].filter(Boolean).join('/');
        const expanded = path in cache;
        rows.push({ name: entry.name, path, depth, expanded });
        if (expanded) visit(path, depth + 1);
      }
    };
    visit('', 0);
    return rows;
  });
  readonly writable = signal(false);
  readonly busy = signal(false);
  readonly error = signal('');
  readonly pendingDelete = signal<Entry | null>(null);
  readonly renaming = signal<Entry | null>(null);
  folderName = '';
  newName = '';
  nonEmpty = (value: string) => !!value;
  ngOnInit() { void this.navigate('share', ''); }
  child(name: string) { return [this.path(), name].filter(Boolean).join('/'); }
  up() { void this.navigate(this.scope(), this.path().split('/').slice(0, -1).join('/')); }

  async navigate(scope: string, path: string) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    try {
      const result = await firstValueFrom(this.http.get<Listing>('/api/files', { params: { scope, path } }));
      if (this.scope() !== scope) this.tree.set({});
      this.tree.update(cache => ({ ...cache, [path]: result.entries }));
      this.scope.set(scope);
      this.path.set(path);
      this.scopes.set(result.scopes);
      this.entries.set(result.entries);
      this.writable.set(result.writable);
      this.pendingDelete.set(null);
      this.renaming.set(null);
    } catch (error) {
      this.error.set((error as Error).message);
    } finally { this.busy.set(false); }
  }

  private async mutate(action: string, body: object, params?: { path: string }) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    try {
      await firstValueFrom(this.http.post('/api/files/' + action, body, { params }));
    } catch (error) {
      this.error.set((error as Error).message);
      return;
    } finally { this.busy.set(false); }
    await this.navigate(this.scope(), this.path());
  }
  async createFolder() {
    await this.mutate('mkdir', { path: this.child(this.folderName) });
    if (!this.error()) this.folderName = '';
  }
  startRename(entry: Entry) { this.renaming.set(entry); this.newName = entry.name; }
  async confirmRename() {
    const entry = this.renaming();
    if (entry) await this.mutate('rename', { path: this.child(entry.name), name: this.newName });
  }
  async confirmDelete() {
    const entry = this.pendingDelete();
    if (entry) await this.mutate('delete', { path: this.child(entry.name) });
  }
  async upload(event: Event) {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    if (this.entries().some(entry => entry.name === file.name) &&
        !window.confirm(this.i18n.t('Замінити наявний файл?'))) { input.value = ''; return; }
    const form = new FormData();
    form.append('file', file);
    await this.mutate('upload', form, { path: this.child(file.name) });
    input.value = '';
  }
  async download(entry: Entry) {
    this.busy.set(true);
    this.error.set('');
    try {
      const blob = await firstValueFrom(this.http.get('/api/files/download', {
        params: { scope: this.scope(), path: this.child(entry.name) }, responseType: 'blob'
      }));
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = entry.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      this.error.set((error as Error).message);
    } finally { this.busy.set(false); }
  }
}
