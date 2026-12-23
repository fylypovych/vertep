import { NgTemplateOutlet } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatMenuModule } from '@angular/material/menu';
import { firstValueFrom } from 'rxjs';
import { TPipe } from '../../core/i18n/t.pipe';
import { I18nService } from '../../core/i18n/i18n.service';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';

interface Entry { name: string; directory: boolean; size: number; modified: number; writable: boolean; }
interface Listing { entries: Entry[]; writable: boolean; mkdir_allowed?: boolean; scopes: string[]; }
type SortKey = 'name' | 'size' | 'modified';

@Component({
  standalone: true,
  imports: [FormsModule, MatMenuModule, NgTemplateOutlet, TPipe, VertepDatePipe],
  template: `
    <section class="overflow-hidden rounded-xl border border-border bg-card text-sm" data-testid="file-manager">
      <ng-template #folderIcon>
        <svg class="h-5 w-5 shrink-0 text-warning" fill="currentColor" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 5.5A1.5 1.5 0 0 1 3.5 4h4l2 2h7A1.5 1.5 0 0 1 18 7.5v7a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 14.5z"/></svg>
      </ng-template>
      <header class="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
        <h1 class="font-semibold text-foreground">{{ 'Файловий менеджер' | t }}</h1>
        <div class="flex flex-wrap gap-1 rounded-lg bg-accent p-1">
          @for (root of scopes(); track root) {
            <button type="button" class="rounded-md px-3 py-1 text-xs font-medium" [disabled]="busy()"
                    [class.bg-card]="root === scope()" [class.text-foreground]="root === scope()"
                    [class.text-muted-foreground]="root !== scope()" [attr.aria-pressed]="root === scope()"
                    (click)="navigate(root, '')">{{ rootName(root) }}</button>
          }
        </div>
      </header>
      <div class="flex min-h-[3.25rem] flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
        <nav class="flex min-w-0 flex-wrap items-center gap-1.5" [attr.aria-label]="'Шлях' | t">
          <button type="button" class="hover:text-foreground" [class.text-muted-foreground]="path()" [class.font-medium]="!path()"
                  [disabled]="busy()" (click)="navigate(scope(), '')">{{ 'Корінь' | t }}</button>
          @for (part of path().split('/').filter(nonEmpty); track $index; let last = $last) {
            <span class="text-muted-foreground" aria-hidden="true">/</span>
            <button type="button" class="break-all hover:text-foreground" [class.text-muted-foreground]="!last" [class.font-medium]="last"
                    [disabled]="busy()" (click)="navigate(scope(), path().split('/').slice(0, $index + 1).join('/'))">{{ part }}</button>
          }
          @if (busy()) { <span role="status" class="ml-2 text-xs text-muted-foreground">{{ 'Завантаження…' | t }}</span> }
        </nav>
        @if (writable() || mkdirAllowed()) {
          <div class="flex flex-wrap gap-2">
            @if (mkdirAllowed()) {
              <button type="button" class="rounded-lg border border-border px-3 py-1.5 hover:bg-accent disabled:opacity-50"
                      [disabled]="busy()" (click)="creating.set(true)">{{ 'Створити теку' | t }}</button>
            }
            @if (writable()) {
            <label class="cursor-pointer rounded-lg bg-primary px-3 py-1.5 font-medium text-primary-foreground focus-within:outline-2 focus-within:outline-offset-2 hover:opacity-90"
                   [class.opacity-50]="busy()">
              {{ 'Завантажити файл' | t }}
              <input type="file" class="sr-only" [disabled]="busy()" (change)="upload($event)" />
            </label>
            }
          </div>
        }
      </div>
      @if (error()) { <p role="alert" class="border-b border-border px-4 py-2 text-destructive">{{ error() | t }}</p> }
      <div class="grid md:grid-cols-[15rem_minmax(0,1fr)]">
        <aside class="hidden border-r border-border p-2 md:block" [attr.aria-label]="'Теки' | t">
          <div role="tree" class="flex flex-col gap-0.5">
            @for (node of treeRows(); track node.path) {
              <button type="button" role="treeitem"
                      class="flex w-full min-w-0 items-center gap-1.5 rounded-md py-1.5 pr-2 text-left hover:bg-accent"
                      [class.bg-accent]="node.path === path()" [class.font-medium]="node.path === path()"
                      [attr.aria-level]="node.depth + 1" [style.padding-left.px]="6 + node.depth * 16"
                      [attr.aria-expanded]="node.expanded" [attr.aria-selected]="node.path === path()"
                      [disabled]="busy()" (click)="navigate(scope(), node.path)">
                <svg class="h-3 w-3 shrink-0 text-muted-foreground" [class.rotate-90]="node.expanded" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2l4 4-4 4"/></svg>
                <ng-container [ngTemplateOutlet]="folderIcon" /><span class="truncate" [title]="node.name">{{ node.name }}</span>
              </button>
            }
          </div>
        </aside>
        <table class="w-full table-fixed self-start text-left">
          <thead class="border-b border-border bg-accent text-xs text-muted-foreground">
            <tr>
              @for (column of columns; track column.key) {
                <th scope="col" class="px-4 py-2 font-medium" [class]="column.css"
                    [attr.aria-sort]="sort().key !== column.key ? null : sort().down ? 'descending' : 'ascending'">
                  <button type="button" class="hover:text-foreground" (click)="sortBy(column.key)">{{ column.label | t }}
                    <span aria-hidden="true">{{ sort().key !== column.key ? '' : sort().down ? '↓' : '↑' }}</span></button>
                </th>
              }
              <th scope="col" class="w-14"><span class="sr-only">{{ 'Дії' | t }}</span></th>
            </tr>
          </thead>
          <tbody class="divide-y divide-border">
            @if (creating()) {
              <tr><td colspan="3" class="px-4 py-2">
                <form class="flex flex-wrap items-center gap-2" (ngSubmit)="createFolder()">
                  <ng-container [ngTemplateOutlet]="folderIcon" />
                  <input class="min-w-0 flex-1 rounded-lg border border-border px-3 py-1" name="folderName"
                         [placeholder]="'Назва теки' | t" [attr.aria-label]="'Назва теки' | t" [(ngModel)]="folderName" />
                  <button type="submit" class="rounded-lg bg-primary px-3 py-1 text-xs font-medium text-primary-foreground disabled:opacity-50" [disabled]="busy() || !folderName">{{ 'Зберегти' | t }}</button>
                  <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="creating.set(false)">{{ 'Скасувати' | t }}</button>
                </form>
              </td><td class="hidden sm:table-cell"></td></tr>
            }
            @for (entry of sorted(); track entry.name) {
              <tr class="h-11 hover:bg-accent/50">
                @if (renaming() === entry) {
                  <td colspan="3" class="px-4 py-1.5">
                    <form class="flex flex-wrap items-center gap-2" (ngSubmit)="confirmRename()">
                      <input [(ngModel)]="newName" name="newName" class="min-w-0 flex-1 rounded-lg border border-border px-3 py-1" [attr.aria-label]="'Нова назва' | t" />
                      <button type="submit" class="rounded-lg bg-primary px-3 py-1 text-xs font-medium text-primary-foreground disabled:opacity-50" [disabled]="busy() || !newName">{{ 'Зберегти' | t }}</button>
                      <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="renaming.set(null)">{{ 'Скасувати' | t }}</button>
                    </form>
                  </td><td class="hidden sm:table-cell"></td>
                } @else if (pendingDelete() === entry) {
                  <td colspan="3" class="px-4 py-1.5">
                    <div role="alertdialog" class="flex flex-wrap items-center gap-2" [attr.aria-label]="'Видалити файл або порожню теку?' | t">
                      <span class="mr-auto min-w-0 break-all">{{ 'Видалити файл або порожню теку?' | t }} <b>{{ entry.name }}</b></span>
                      <button type="button" class="rounded-lg border border-destructive px-3 py-1 text-xs text-destructive hover:bg-destructive/10" [disabled]="busy()" (click)="confirmDelete()">{{ 'Видалити' | t }}</button>
                      <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="pendingDelete.set(null)">{{ 'Скасувати' | t }}</button>
                    </div>
                  </td><td class="hidden sm:table-cell"></td>
                } @else {
                  <td class="px-4 py-1.5">
                    @if (entry.directory) {
                      <button type="button" class="flex max-w-full items-center gap-2 text-left font-medium hover:underline" [disabled]="busy()" (click)="navigate(scope(), child(entry.name))">
                        <ng-container [ngTemplateOutlet]="folderIcon" /><span class="break-all">{{ entry.name }}</span>
                      </button>
                    } @else {
                      <span class="flex items-center gap-2">
                        <svg class="h-5 w-5 shrink-0 text-muted-foreground" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 20 20" aria-hidden="true"><path stroke-linejoin="round" d="M5 2.5h6.5L15 6v11.5H5zM11.5 2.5V6H15"/></svg>
                        <span class="break-all">{{ entry.name }}</span>
                      </span>
                    }
                  </td>
                  <td class="px-4 py-1.5 text-right tabular-nums text-muted-foreground">{{ entry.directory ? '—' : size(entry.size) }}</td>
                  <td class="hidden px-4 py-1.5 tabular-nums text-muted-foreground sm:table-cell">{{ date(entry.modified) | vertepDate }}</td>
                  <td class="px-2 text-center">
                    @if (!entry.directory || entry.writable) {
                      <button type="button" class="rounded-md px-2 py-1 text-muted-foreground hover:bg-accent hover:text-foreground" [disabled]="busy()"
                              [matMenuTriggerFor]="menu" [attr.aria-label]="('Дії' | t) + ': ' + entry.name">⋯</button>
                      <mat-menu #menu="matMenu" class="file-actions" xPosition="before">
                        @if (!entry.directory) { <button mat-menu-item type="button" (click)="download(entry)">{{ 'Скачати' | t }}</button> }
                        @if (entry.writable) {
                          <button mat-menu-item type="button" (click)="startRename(entry)">{{ 'Перейменувати' | t }}</button>
                          <button mat-menu-item type="button" (click)="startDelete(entry)"><span class="text-destructive">{{ 'Видалити' | t }}</span></button>
                        }
                      </mat-menu>
                    }
                  </td>
                }
              </tr>
            } @empty { <tr><td colspan="3" class="px-4 py-10 text-center text-muted-foreground">{{ 'Тека порожня' | t }}</td><td class="hidden sm:table-cell"></td></tr> }
          </tbody>
        </table>
      </div>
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
        const expanded = path in cache && (this.path() + '/').startsWith(path + '/');
        rows.push({ name: entry.name, path, depth, expanded });
        if (expanded) visit(path, depth + 1);
      }
    };
    visit('', 0);
    return rows;
  });
  readonly writable = signal(false);
  readonly mkdirAllowed = signal(false);
  readonly busy = signal(false);
  readonly error = signal('');
  readonly pendingDelete = signal<Entry | null>(null);
  readonly renaming = signal<Entry | null>(null);
  readonly creating = signal(false);
  readonly sort = signal<{ key: SortKey; down: boolean }>({ key: 'name', down: false });
  readonly columns: { key: SortKey; label: string; css: string }[] = [
    { key: 'name', label: 'Назва', css: '' },
    { key: 'size', label: 'Розмір', css: 'w-24 text-right' },
    { key: 'modified', label: 'Змінено', css: 'hidden w-48 sm:table-cell' }
  ];
  readonly sorted = computed(() => {
    const { key, down } = this.sort();
    return [...this.entries()].sort((a, b) => Number(b.directory) - Number(a.directory) ||
      (down ? -1 : 1) * (key === 'name' ? a.name.localeCompare(b.name) : a[key] - b[key]));
  });
  folderName = '';
  newName = '';
  nonEmpty = (value: string) => !!value;
  ngOnInit() { void this.navigate('share', ''); }
  child(name: string) { return [this.path(), name].filter(Boolean).join('/'); }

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
      this.mkdirAllowed.set(result.mkdir_allowed ?? result.writable);
      this.pendingDelete.set(null);
      this.renaming.set(null);
      this.creating.set(false);
    } catch (error) {
      this.error.set(this.messageFor(error));
    } finally { this.busy.set(false); }
  }

  private messageFor(error: unknown): string {
    const message = (error as Error).message;
    return message?.includes('Knowledge file is linked')
      ? 'Файл використовується іншим персонажем. Спочатку від’єднайте спільне джерело.' : message;
  }

  private async mutate(action: string, body: object, params?: { path: string; scope: string }) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    try {
      await firstValueFrom(this.http.post('/api/files/' + action, body, { params }));
    } catch (error) {
      this.error.set(this.messageFor(error));
      return;
    } finally { this.busy.set(false); }
    await this.navigate(this.scope(), this.path());
  }
  async createFolder() {
    await this.mutate('mkdir', { path: this.child(this.folderName), scope: this.scope() });
    if (!this.error()) this.folderName = '';
  }
  size(bytes: number) {
    const unit = Math.min(3, Math.floor(Math.log2(Math.max(bytes, 1)) / 10));
    return `${+(bytes / 1024 ** unit).toFixed(1)} ${['B', 'KB', 'MB', 'GB'][unit]}`;
  }
  date(seconds: number) { return seconds ? new Date(seconds * 1000) : null; }
  rootName(root: string) { return root === 'share' ? '/vertep_share' : root === 'opt' ? '/opt/vertep' : '/opt/vertep/' + root; }
  sortBy(key: SortKey) { this.sort.update(sort => ({ key, down: sort.key === key && !sort.down })); }
  startRename(entry: Entry) { this.pendingDelete.set(null); this.renaming.set(entry); this.newName = entry.name; }
  startDelete(entry: Entry) { this.renaming.set(null); this.pendingDelete.set(entry); }
  async confirmRename() {
    const entry = this.renaming();
    if (entry) await this.mutate('rename', { path: this.child(entry.name), name: this.newName, scope: this.scope() });
  }
  async confirmDelete() {
    const entry = this.pendingDelete();
    if (entry) await this.mutate('delete', { path: this.child(entry.name), scope: this.scope() });
  }
  async upload(event: Event) {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    if (this.entries().some(entry => entry.name === file.name) &&
        !window.confirm(this.i18n.t('Замінити наявний файл?'))) { input.value = ''; return; }
    const form = new FormData();
    form.append('file', file);
    await this.mutate('upload', form, { path: this.child(file.name), scope: this.scope() });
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
      this.error.set(this.messageFor(error));
    } finally { this.busy.set(false); }
  }
}
