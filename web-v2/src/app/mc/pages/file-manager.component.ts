import { NgTemplateOutlet } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { Component, computed, DestroyRef, effect, ElementRef, inject, OnDestroy, OnInit, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MatMenuModule } from '@angular/material/menu';
import { firstValueFrom } from 'rxjs';
import { ActivatedRoute, Router } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { TPipe } from '../../core/i18n/t.pipe';
import { I18nService } from '../../core/i18n/i18n.service';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { BOOK_FILE, BookInfo, MediaThumbnailComponent } from './media-thumbnail.component';
import { KnowledgeCatalogComponent } from './knowledge-catalog.component';

interface Entry { name: string; directory: boolean; size: number; modified: number; writable: boolean; }
interface Listing { entries: Entry[]; writable: boolean; mkdir_allowed?: boolean; scopes: string[]; }
type SortKey = 'name' | 'size' | 'modified';
type Layout = 'list' | 'table' | 'tiles';
type MediaView = 'files' | 'gallery' | 'library' | 'knowledge';
const MEDIA_MIME: Readonly<Record<string, string>> = {
  jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp',
  gif: 'image/gif', avif: 'image/avif', mp4: 'video/mp4', webm: 'video/webm', mov: 'video/quicktime',
};
const DOCUMENT_EXTENSIONS = new Set(['pdf', 'epub', 'mobi', 'azw3', 'djvu', 'doc', 'docx', 'odt', 'rtf', 'txt', 'md', 'html', 'xlsx', 'csv', 'pptx']);
/** Opened as plain text: never rendered as markup. */
const TEXT_EXTENSIONS = new Set(['md', 'txt', 'csv', 'json', 'log']);
const TEXT_LIMIT = 4 * 1024 * 1024;
/** 24x24 stroke outlines of the toolbar. */
const ICONS: Readonly<Record<string, string>> = {
  up: 'M12 19V5M6 11l6-6 6 6', refresh: 'M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6',
  folderPlus: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM12 10v6M9 13h6',
  upload: 'M12 16V4M7 9l5-5 5 5M4 20h16', download: 'M12 4v12M7 11l5 5 5-5M4 20h16',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5', close: 'M6 6l12 12M18 6L6 18',
  checkAll: 'M4 6l1.5 1.5L8 5M4 12l1.5 1.5L8 11M4 18l1.5 1.5L8 17M12 6h8M12 12h8M12 18h8',
  more: 'M4.5 12a.5.5 0 1 0 1 0a.5.5 0 1 0-1 0M11.5 12a.5.5 0 1 0 1 0a.5.5 0 1 0-1 0M18.5 12a.5.5 0 1 0 1 0a.5.5 0 1 0-1 0', list: 'M4 6h6M4 12h6M4 18h6M14 6h6M14 12h6M14 18h6',
  table: 'M4 6h16M4 12h16M4 18h16', tiles: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
};
/** Mark and colour of a file by its type. */
const KINDS: { ext: string[]; css: string; d: string }[] = [
  { ext: ['jpg', 'jpeg', 'png', 'webp', 'gif', 'avif', 'svg', 'bmp'], css: 'text-violet-400', d: 'M8 18l3-4 2 2.5 1.5-2L16.5 18zM9.5 10.5h.01' },
  { ext: ['mp4', 'webm', 'mov', 'mkv', 'avi'], css: 'text-rose-400', d: 'M10 11v6l5-3z' },
  { ext: ['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'], css: 'text-teal-500', d: 'M10 17V11l5-1v6M10 17a1 1 0 1 1-2 0 1 1 0 0 1 2 0zM15 16a1 1 0 1 1-2 0 1 1 0 0 1 2 0z' },
  { ext: ['pdf'], css: 'text-destructive', d: 'M8.5 12h7M8.5 15h7M8.5 18h4' },
  { ext: ['xlsx', 'xls', 'csv', 'ods'], css: 'text-success', d: 'M8.5 11.5h7v6h-7zM12 11.5v6M8.5 14.5h7' },
  { ext: ['zip', '7z', 'rar', 'gz', 'tar', 'safetensors', 'gguf'], css: 'text-warning', d: 'M12 3v2M12 7v2M12 11v2M10.5 15h3v3h-3z' },
  { ext: ['json', 'yaml', 'yml', 'py', 'js', 'ts', 'sh', 'xml', 'html'], css: 'text-info', d: 'M10 12l-2 2.5 2 2.5M14 12l2 2.5-2 2.5' },
];
const DOCUMENT_KIND = { ext: [], css: 'text-info', d: 'M8.5 12h7M8.5 15h7M8.5 18h4' };
const OTHER_KIND = { ext: [], css: 'text-muted-foreground', d: 'M14 2.5V7h5' };
const PREVIEW_LIMIT = 25 * 1024 * 1024;

@Component({
  standalone: true,
  imports: [FormsModule, MatMenuModule, NgTemplateOutlet, TPipe, VertepDatePipe, MediaThumbnailComponent, KnowledgeCatalogComponent],
  template: `
    <div class="panel-page">
      <h1 class="text-xl font-semibold text-foreground">{{ (view() === 'knowledge' ? 'Знання' : 'Медіатека') | t }}</h1>
    <section class="panel-page-card overflow-hidden rounded-xl border border-border bg-card text-sm" data-testid="file-manager">
      <ng-template #icon let-name>
        <svg class="h-[1.125rem] w-[1.125rem] shrink-0" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24" aria-hidden="true"><path [attr.d]="icons[name]"/></svg>
      </ng-template>
      <ng-template #entryIcon let-entry let-css="css">
        @if (entry.directory) {
          <svg class="shrink-0 text-amber-400" [class]="css" fill="currentColor" viewBox="0 0 20 20" aria-hidden="true"><path opacity=".65" d="M2 5.5A1.5 1.5 0 0 1 3.5 4h4l2 2h7A1.5 1.5 0 0 1 18 7.5V9H2z"/><path d="M2 8h16v6.5a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 14.5z"/></svg>
        } @else {
          @let kind = kindOf(entry.name);
          <svg class="shrink-0" [class]="css + ' ' + kind.css" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" fill-opacity=".15" d="M6 2.5h8.5L19 7v13a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 20V3.5a1 1 0 0 1 1-1z"/><path [attr.d]="kind.d"/></svg>
        }
      </ng-template>
      <header class="flex flex-wrap items-center justify-between gap-2 px-3 pt-3">
        <nav class="flex flex-wrap gap-1 rounded-lg bg-secondary/60 p-1" [attr.aria-label]="'Медіатека' | t">
          @for (item of mediaViews; track item.id) {
            <button type="button" class="rounded-md px-3 py-1.5 font-medium transition-colors disabled:opacity-50"
                    [class.bg-card]="activeView() === item.id" [class.text-foreground]="activeView() === item.id"
                    [class.text-muted-foreground]="activeView() !== item.id"
                    [disabled]="busy()" [attr.aria-pressed]="activeView() === item.id"
                    [attr.data-testid]="'media-view-' + item.id" (click)="selectView(item.id)">{{ item.label | t }}</button>
          }
        </nav>
        @if (view() === 'files') {
        <div class="flex flex-wrap gap-1 rounded-lg bg-accent p-1">
          @for (root of scopes(); track root) {
            <button type="button" class="rounded-md px-3 py-1 text-xs font-medium" [disabled]="busy()"
                    [class.bg-card]="root === scope()" [class.text-foreground]="root === scope()"
                    [class.text-muted-foreground]="root !== scope()" [attr.aria-pressed]="root === scope()"
                    (click)="navigate(root, '')">{{ rootName(root) }}</button>
          }
        </div>
        } @else if (activeView() === 'library') {
          <div class="flex flex-wrap gap-1" [attr.aria-label]="'Джерела' | t">
            <button type="button" class="rounded-md border border-border px-3 py-1.5"
                    [class.bg-accent]="view() === 'library'" [attr.aria-pressed]="view() === 'library'"
                    [disabled]="busy()" (click)="selectView('library')">{{ 'Сховище матеріалів' | t }}</button>
            <button type="button" class="rounded-md border border-border px-3 py-1.5"
                    [class.bg-accent]="view() === 'knowledge'" [attr.aria-pressed]="view() === 'knowledge'"
                    [disabled]="busy()" data-testid="media-knowledge" (click)="selectView('knowledge')">{{ 'Знання' | t }}</button>
          </div>
        }
      </header>
      <div class="flex min-h-[3.25rem] flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <button type="button" class="fm-tool" [disabled]="busy() || path() === rootPath()" (click)="navigate(scope(), parentPath())"
                      [attr.aria-label]="'На рівень вище' | t" [title]="'На рівень вище' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'up' }" /></button>
        <nav class="flex min-h-9 min-w-40 flex-1 flex-wrap items-center gap-0.5 rounded-lg bg-secondary/60 px-1.5" [attr.aria-label]="'Шлях' | t">
          <button type="button" class="rounded-md px-2 py-1 hover:bg-accent hover:text-foreground" [class.text-muted-foreground]="crumbs().length" [class.font-semibold]="!crumbs().length"
                  [disabled]="busy()" (click)="navigate(scope(), rootPath())">{{ 'Корінь' | t }}</button>
          @for (part of crumbs(); track $index; let last = $last) {
            <span class="text-muted-foreground" aria-hidden="true">›</span>
            <button type="button" class="break-all rounded-md px-2 py-1 text-left hover:bg-accent hover:text-foreground" [class.text-muted-foreground]="!last" [class.font-semibold]="last"
                    [disabled]="busy()" (click)="navigate(scope(), pathAtCrumb($index))">{{ part }}</button>
          }
          @if (busy()) { <span role="status" class="ml-auto px-2 text-xs text-muted-foreground">{{ 'Завантаження…' | t }}</span> }
        </nav>
        @if (view() !== 'files') {
          <input type="search" class="h-9 w-44 max-w-full rounded-lg border border-border bg-card px-3"
                 [attr.aria-label]="'Пошук' | t" [placeholder]="'Пошук' | t"
                 [ngModel]="search()" (ngModelChange)="search.set($event)" data-testid="media-search"/>
        }
        @if (view() === 'gallery') {
          <select class="h-9 rounded-lg border border-border bg-card px-2" [attr.aria-label]="'Тип' | t" data-testid="media-type"
                  [ngModel]="type()" (ngModelChange)="type.set($event); picked.set(emptyPick)">
            <option value="">{{ 'Усі типи' | t }}</option>
            <option value="image">{{ 'Зображення' | t }}</option>
            <option value="video">{{ 'Відео' | t }}</option>
          </select>
          <select class="h-9 rounded-lg border border-border bg-card px-2" [attr.aria-label]="'Групування' | t" data-testid="media-grouping"
                  [ngModel]="grouping()" (ngModelChange)="grouping.set($event)">
            <option value="">{{ 'Без групування' | t }}</option>
            <option value="type">{{ 'За типом' | t }}</option>
            <option value="month">{{ 'За місяцем' | t }}</option>
          </select>
        }
        <div class="flex min-h-9 flex-wrap items-center gap-1">
          @if (pickedEntries().length) {
            <div class="flex items-center gap-1 rounded-lg bg-primary/10 pl-3" data-testid="media-selection">
              <span class="mr-1 whitespace-nowrap font-medium" role="status">{{ 'Вибрано' | t }}: {{ pickedEntries().length }}</span>
              @if (files(pickedEntries()).length) {
                <button type="button" class="fm-tool" [disabled]="busy()" (click)="download(pickedEntries())"
                      [attr.aria-label]="'Скачати' | t" [title]="'Скачати' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'download' }" /></button>
              }
              @if (allWritable(pickedEntries())) {
                <button type="button" class="fm-tool text-destructive" [disabled]="busy()" (click)="startDelete(pickedEntries())"
                      [attr.aria-label]="'Видалити' | t" [title]="'Видалити' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'trash' }" /></button>
              }
              <button type="button" class="fm-tool" [disabled]="busy()" (click)="picked.set(emptyPick)"
                      [attr.aria-label]="'Зняти виділення' | t" [title]="'Зняти виділення' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'close' }" /></button>
            </div>
          } @else {
            @if (visible().length) {
              <button type="button" class="fm-tool" [disabled]="busy()" (click)="pickAll()"
                      [attr.aria-label]="'Вибрати все' | t" [title]="'Вибрати все' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'checkAll' }" /></button>
            }
            <button type="button" class="fm-tool" [disabled]="busy()" (click)="navigate(scope(), path())"
                      [attr.aria-label]="'Оновити' | t" [title]="'Оновити' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'refresh' }" /></button>
            @if (view() === 'files' && mkdirAllowed()) {
              <button type="button" class="fm-tool" [disabled]="busy()" (click)="startCreate()"
                      [attr.aria-label]="'Створити теку' | t" [title]="'Створити теку' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'folderPlus' }" /></button>
            }
          }
          <div role="group" class="ml-1 flex rounded-lg bg-secondary/60" [attr.aria-label]="'Вигляд' | t">
            @for (item of layouts; track item.id) {
              <button type="button" class="fm-tool" [attr.aria-label]="item.label | t" [title]="item.label | t" [attr.aria-pressed]="layout() === item.id"
                      [attr.data-testid]="'media-layout-' + item.id" (click)="setLayout(item.id)"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: item.id }" /></button>
            }
          </div>
          @if (view() === 'files' && writable()) {
            <label class="ml-1 flex h-9 cursor-pointer items-center gap-2 rounded-lg bg-primary px-3 font-medium text-primary-foreground focus-within:outline-2 focus-within:outline-offset-2 hover:opacity-90"
                   [class.opacity-50]="busy()">
              <ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'upload' }" />{{ 'Завантажити файл' | t }}
              <input type="file" class="sr-only" [disabled]="busy()" (change)="upload($event)" />
            </label>
          }
        </div>
      </div>
      @if (error()) { <p role="alert" class="border-b border-border px-4 py-2 text-destructive">{{ error() | t }}</p> }
      @if (creating()) {
        <form class="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2" (ngSubmit)="createFolder()">
          <ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'folderPlus' }" />
          <input #operation class="min-w-0 flex-1 rounded-lg border border-border px-3 py-1" name="folderName"
                 [placeholder]="'Назва теки' | t" [attr.aria-label]="'Назва теки' | t" [(ngModel)]="folderName" />
          <button type="submit" class="rounded-lg bg-primary px-3 py-1 text-xs font-medium text-primary-foreground disabled:opacity-50" [disabled]="busy() || !folderName">{{ 'Зберегти' | t }}</button>
          <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="creating.set(false)">{{ 'Скасувати' | t }}</button>
        </form>
      } @else if (renaming(); as entry) {
        <form class="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2" (ngSubmit)="confirmRename()">
          <span class="break-all text-muted-foreground">{{ 'Перейменувати' | t }}: {{ entry.name }}</span>
          <input #operation [(ngModel)]="newName" name="newName" class="min-w-0 flex-1 rounded-lg border border-border px-3 py-1" [attr.aria-label]="'Нова назва' | t" />
          <button type="submit" class="rounded-lg bg-primary px-3 py-1 text-xs font-medium text-primary-foreground disabled:opacity-50" [disabled]="busy() || !newName">{{ 'Зберегти' | t }}</button>
          <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="renaming.set(null)">{{ 'Скасувати' | t }}</button>
        </form>
      } @else if (pendingDelete(); as targets) {
        <div role="alertdialog" class="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2" [attr.aria-label]="deleteQuestion() | t">
          <span class="mr-auto min-w-0 break-all">{{ deleteQuestion() | t }} <b>{{ names(targets) }}</b></span>
          <button type="button" class="rounded-lg border border-destructive px-3 py-1 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50" [disabled]="busy()" (click)="confirmDelete()">{{ 'Видалити' | t }}</button>
          <button #operation type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="pendingDelete.set(null)">{{ 'Скасувати' | t }}</button>
        </div>
      }
      <mat-menu #entryMenu="matMenu" class="file-actions" xPosition="before">
        <ng-template matMenuContent let-entry="entry">
          @let targets = targetsOf(entry);
          @if (targets.length === 1 && entry.directory) {
            <button mat-menu-item type="button" (click)="navigate(scope(), child(entry.name))">{{ 'Відкрити' | t }}</button>
          }
          @if (targets.length === 1 && isText(entry)) {
            <button mat-menu-item type="button" (click)="openText(entry)">{{ 'Переглянути' | t }}</button>
          }
          @if (files(targets).length) { <button mat-menu-item type="button" (click)="download(targets)">{{ 'Скачати' | t }}</button> }
          @if (targets.length === 1 && entry.writable) {
            <button mat-menu-item type="button" (click)="startRename(entry)">{{ 'Перейменувати' | t }}</button>
          }
          @if (allWritable(targets)) {
            <button mat-menu-item type="button" (click)="startDelete(targets)"><span class="text-destructive">{{ 'Видалити' | t }}</span></button>
          }
          <button mat-menu-item type="button" (click)="togglePick(entry)">{{ (picked().has(entry.name) ? 'Зняти виділення' : 'Вибрати') | t }}</button>
        </ng-template>
      </mat-menu>
      <mat-menu #folderMenu="matMenu" class="file-actions">
        <ng-template matMenuContent>
          @if (mkdirAllowed()) { <button mat-menu-item type="button" (click)="startCreate()">{{ 'Створити теку' | t }}</button> }
          @if (writable()) { <button mat-menu-item type="button" (click)="chooseUpload()">{{ 'Завантажити файл' | t }}</button> }
          @if (visible().length) { <button mat-menu-item type="button" (click)="pickAll()">{{ 'Вибрати все' | t }}</button> }
          <button mat-menu-item type="button" (click)="navigate(scope(), path())">{{ 'Оновити' | t }}</button>
        </ng-template>
      </mat-menu>
      <ng-template #check let-entry>
        <input type="checkbox" class="fm-check" [checked]="picked().has(entry.name)" [disabled]="busy()"
               [attr.aria-label]="('Вибрати' | t) + ': ' + entry.name" (change)="togglePick(entry)" />
      </ng-template>
      <ng-template #actions let-entry>
        <button type="button" class="fm-tool fm-more" [disabled]="busy()"
                [matMenuTriggerFor]="entryMenu" [matMenuTriggerData]="{ entry }" [attr.aria-label]="('Дії' | t) + ': ' + entry.name"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'more' }" /></button>
      </ng-template>
      <ng-template #nameButton let-entry>
        <button type="button" class="fm-hit flex w-full min-w-0 flex-1 items-center gap-2.5 text-left" [title]="entry.name"
                [disabled]="busy()" (click)="activate(entry, $event)" (dblclick)="isText(entry) && openText(entry)" [attr.data-testid]="'media-entry-' + entry.name"
                [attr.aria-pressed]="entry.directory ? null : isActive(entry)">
          <ng-container [ngTemplateOutlet]="entryIcon" [ngTemplateOutletContext]="{ $implicit: entry, css: 'h-5 w-5' }" />
          <span class="truncate">{{ entry.name }}</span>
        </button>
      </ng-template>
      <ng-template #browser>
        <div class="min-h-72 min-w-0 select-none p-2" [class.fm-picking]="picked().size > 1" [matContextMenuTriggerFor]="folderMenu" [matContextMenuTriggerDisabled]="busy()" data-testid="media-items">
          @if (!visible().length) {
            @if (!busy() && !error()) {
              <p class="py-10 text-center text-sm text-muted-foreground" data-testid="media-empty">{{ (view() === 'files' ? 'Тека порожня' : 'Немає відповідних матеріалів') | t }}</p>
            }
          }
          @for (group of groups(); track group.key) {
          @if (group.label) { <h3 class="px-2.5 pb-1 pt-3 text-xs font-semibold text-muted-foreground" data-testid="media-group">{{ group.label | t }} · {{ group.entries.length }}</h3> }
          @if (layout() === 'table') {
            <table class="w-full table-fixed text-left">
              <thead class="text-xs text-muted-foreground">
                <tr class="fm-row">
                  <th scope="col" class="w-9 pl-2.5"><input type="checkbox" class="fm-check" [checked]="allPicked()" [disabled]="busy()"
                      [attr.aria-label]="'Вибрати все' | t" (change)="allPicked() ? picked.set(emptyPick) : pickAll()" /></th>
                  @for (column of columns; track column.key) {
                    <th scope="col" class="px-2 py-2 font-medium" [class]="column.css"
                        [attr.aria-sort]="sort().key !== column.key ? null : sort().down ? 'descending' : 'ascending'">
                      <button type="button" class="hover:text-foreground" (click)="sortBy(column.key)">{{ column.label | t }}
                        <span aria-hidden="true">{{ sort().key !== column.key ? '' : sort().down ? '↓' : '↑' }}</span></button>
                    </th>
                  }
                  <th scope="col" class="w-14"><span class="sr-only">{{ 'Дії' | t }}</span></th>
                </tr>
              </thead>
              <tbody>
                @for (entry of group.entries; track entry.name) {
                  <tr class="fm-row fm-entry h-9" [class.fm-marked]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                      [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                    <td class="pl-2.5"><ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                    <td class="px-2"><ng-container [ngTemplateOutlet]="nameButton" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                    <td class="px-2 text-right tabular-nums text-muted-foreground">{{ entry.directory ? '—' : size(entry.size) }}</td>
                    <td class="hidden px-2 pl-6 tabular-nums text-muted-foreground sm:table-cell">{{ date(entry.modified) | vertepDate }}</td>
                    <td class="px-2 text-center"><ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                  </tr>
                }
              </tbody>
            </table>
          } @else if (layout() === 'list') {
            <div class="grid gap-x-3 sm:grid-cols-2 2xl:grid-cols-3">
              @for (entry of group.entries; track entry.name) {
                <div class="fm-row fm-entry flex h-9 min-w-0 items-center gap-2.5 px-2.5" [class.fm-marked]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                     [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                  <ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" />
                  <ng-container [ngTemplateOutlet]="nameButton" [ngTemplateOutletContext]="{ $implicit: entry }" />
                  <ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" />
                </div>
              }
            </div>
          } @else {
            <div class="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-1.5">
              @for (entry of group.entries; track entry.name) {
                <div class="fm-row fm-entry min-w-0" [class.fm-marked]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                     [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                  <span class="absolute left-3 top-3 z-10 flex"><ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" /></span>
                  <span class="absolute right-2 top-2 z-10 flex rounded-lg bg-card/80 fm-more"><ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" /></span>
                  <button type="button" class="block w-full rounded-lg p-2 text-center" [disabled]="busy()" (click)="activate(entry, $event)" (dblclick)="isText(entry) && openText(entry)" [title]="entry.name"
                          [attr.aria-pressed]="entry.directory ? null : isActive(entry)" [attr.data-testid]="'media-entry-' + entry.name">
                    <span class="mb-2 flex aspect-[4/3] items-center justify-center overflow-hidden rounded-md">
                      @if (!entry.directory && (mediaMime(entry.name).startsWith('image/') || (view() === 'library' && isBook(entry)))) {
                        <app-media-thumbnail [scope]="scope()" [path]="child(entry.name)" [name]="entry.name"
                                             [mime]="mediaMime(entry.name)" [bytes]="entry.size" />
                      } @else {
                        <ng-container [ngTemplateOutlet]="entryIcon" [ngTemplateOutletContext]="{ $implicit: entry, css: 'h-16 w-16' }" />
                      }
                    </span>
                    <span class="line-clamp-2 [overflow-wrap:anywhere] text-[0.8125rem] leading-snug text-foreground">{{ entry.name }}</span>
                    <span class="mt-0.5 block text-xs text-muted-foreground" [class.sr-only]="entry.directory">{{ entry.directory ? ('Тека' | t) : size(entry.size) }}</span>
                  </button>
                </div>
              }
            </div>
          }
          }
        </div>
      </ng-template>
      @if (view() !== 'files') {
        <div class="grid min-w-0 xl:grid-cols-[minmax(0,1fr)_17rem]" data-testid="media-browser">
          <ng-container [ngTemplateOutlet]="browser" />
          <aside class="min-w-0 space-y-3 border-t border-border p-4 xl:border-l xl:border-t-0" [attr.aria-label]="'Деталі' | t">
            <h2 class="text-sm font-semibold text-foreground">{{ 'Деталі' | t }}</h2>
            @if (selected(); as entry) {
              @if (previewUrl(); as url) {
                @if (previewKind() === 'image') {
                  <img class="w-full rounded-lg border border-border object-contain" [src]="url" [alt]="entry.name" data-testid="media-image-preview"/>
                } @else {
                  <video class="w-full rounded-lg" [src]="url" controls preload="metadata" playsinline data-testid="media-video-preview"></video>
                }
              }
              @if (previewLoading()) { <p role="status" class="text-xs text-muted-foreground">{{ 'Завантаження…' | t }}</p> }
              @if (previewError()) { <p role="status" class="text-xs text-muted-foreground">{{ previewError() | t }}</p> }
              @if (book()?.cover && layout() !== 'tiles') {
                <img class="mx-auto max-h-64 rounded-md border border-border" [src]="book()!.cover" [alt]="entry.name" data-testid="media-book-cover"/>
              }
              <h3 class="break-all font-medium">{{ entry.name }}</h3>
              <dl class="space-y-2 border-t border-border pt-3 text-xs" data-testid="media-details">
                @if (book(); as info) {
                  @for (field of bookFields; track field.key) {
                    @if (info[field.key]; as value) {
                      <div class="flex justify-between gap-2"><dt>{{ field.label | t }}</dt><dd class="min-w-0 text-right [overflow-wrap:anywhere]">{{ value }}</dd></div>
                    }
                  }
                  @if (!hasBookData(info)) { <div><dt class="text-muted-foreground">{{ 'У файлі немає даних про книгу' | t }}</dt></div> }
                }
                <div class="flex justify-between gap-2"><dt>{{ 'Розмір' | t }}</dt><dd>{{ size(entry.size) }}</dd></div>
                <div class="flex justify-between gap-2"><dt>{{ 'Змінено' | t }}</dt><dd>{{ date(entry.modified) | vertepDate }}</dd></div>
              </dl>
              @if (isText(entry)) {
                <button type="button" class="w-full rounded-lg bg-primary px-3 py-1.5 font-medium text-primary-foreground disabled:opacity-50"
                        [disabled]="busy()" data-testid="media-open-text" (click)="openText(entry)">{{ 'Переглянути' | t }}</button>
              }
              <button type="button" class="w-full rounded-lg px-3 py-1.5 font-medium disabled:opacity-50"
                      [class]="isText(entry) ? 'border border-border' : 'bg-primary text-primary-foreground'"
                      [disabled]="busy()" (click)="download([entry])">{{ 'Скачати' | t }}</button>
              @if (entry.writable) {
                <button type="button" class="w-full rounded-lg border border-border px-3 py-1.5 disabled:opacity-50"
                        [disabled]="busy()" data-testid="media-open-files" (click)="openFilesHere()">{{ 'Файли' | t }}</button>
              }
            } @else {
              <p class="text-xs text-muted-foreground">{{ 'Виберіть матеріал для перегляду' | t }}</p>
            }
          </aside>
        </div>
      } @else {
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
                <ng-container [ngTemplateOutlet]="entryIcon" [ngTemplateOutletContext]="{ $implicit: { directory: true }, css: 'h-5 w-5' }" /><span class="truncate" [title]="node.name">{{ node.name }}</span>
              </button>
            }
          </div>
        </aside>
        <ng-container [ngTemplateOutlet]="browser" />
      </div>
      }
      <footer class="flex flex-wrap gap-x-4 border-t border-border px-4 py-2 text-xs text-muted-foreground" data-testid="media-status">
        <span>{{ 'Елементів' | t }}: {{ visible().length }}</span>
        @if (files(pickedEntries()).length) { <span>{{ 'Вибрано' | t }}: {{ size(totalSize(pickedEntries())) }}</span> }
      </footer>
    </section>
    <dialog #reader class="m-auto h-[85dvh] w-[min(56rem,94vw)] flex-col rounded-xl border border-border bg-card text-foreground backdrop:bg-black/50 open:flex"
            aria-labelledby="media-text-title" data-testid="media-text" (close)="text.set(null)">
      @if (text(); as doc) {
        <header class="flex items-center gap-2 border-b border-border px-4 py-2">
          <h2 id="media-text-title" class="min-w-0 flex-1 break-all font-semibold">{{ doc.name }}</h2>
          <button type="button" class="fm-tool" (click)="reader.close()" [attr.aria-label]="'Закрити' | t" [title]="'Закрити' | t"><ng-container [ngTemplateOutlet]="icon" [ngTemplateOutletContext]="{ $implicit: 'close' }" /></button>
        </header>
        @if (doc.cut) { <p role="status" class="border-b border-border px-4 py-2 text-xs text-muted-foreground">{{ 'Показано лише початок файлу. Щоб прочитати все, скачайте його.' | t }}</p> }
        <pre tabindex="0" class="min-h-0 flex-1 overflow-auto whitespace-pre-wrap p-4 font-sans text-sm leading-relaxed [overflow-wrap:anywhere]">{{ doc.body || ('Файл порожній' | t) }}</pre>
      }
    </dialog>
    @if (view() === 'knowledge') { <app-knowledge-catalog /> }
    </div>
  `,
  styles: `
    .fm-tool { display: inline-flex; height: 2.25rem; min-width: 2.25rem; align-items: center; justify-content: center; border-radius: 0.5rem; }
    .fm-tool:not(.text-destructive) { color: hsl(var(--muted-foreground)); }
    .fm-tool:hover:not(:disabled) { background: hsl(var(--accent)); }
    .fm-tool:not(.text-destructive):hover:not(:disabled) { color: hsl(var(--foreground)); }
    .fm-tool:disabled { opacity: 0.4; }
    .fm-tool[aria-pressed="true"] { background: hsl(var(--primary) / 0.15); color: hsl(var(--primary)); }
    .fm-row { position: relative; border-radius: 0.5rem; }
    .fm-entry:hover { background: hsl(var(--accent) / 0.6); }
    .fm-entry.fm-marked { background: hsl(var(--primary) / 0.14); }
    tr.fm-row > :first-child { border-radius: 0.5rem 0 0 0.5rem; }
    tr.fm-row > :last-child { border-radius: 0 0.5rem 0.5rem 0; }
    /* The whole row is the click target; the check box and the menu stay above it. */
    .fm-hit::after { content: ''; position: absolute; inset: 0; border-radius: 0.5rem; }
    .fm-check, .fm-row .fm-tool { position: relative; z-index: 1; }
    .fm-row .fm-tool { height: 1.75rem; min-width: 1.75rem; }
    .fm-check { appearance: none; display: block; flex: none; width: 1.125rem; height: 1.125rem; margin: 0; cursor: pointer;
      border: 1.5px solid hsl(var(--muted-foreground) / 0.7); border-radius: 0.3125rem; background: hsl(var(--card)); }
    .fm-check:checked { border-color: hsl(var(--primary)); background: hsl(var(--primary)); }
    .fm-check:checked::after { content: ''; position: absolute; left: 0.3125rem; top: 0.09rem; width: 0.3rem; height: 0.6rem;
      border: solid hsl(var(--primary-foreground)); border-width: 0 2px 2px 0; transform: rotate(45deg); }
    @media (hover: hover) {
      .fm-check, .fm-more { opacity: 0; transition: opacity 120ms; }
      .fm-row:hover :is(.fm-check, .fm-more), .fm-row:focus-within :is(.fm-check, .fm-more), .fm-picking .fm-check, .fm-check:checked { opacity: 1; }
    }
  `,
})
export class FileManagerComponent implements OnInit, OnDestroy {
  private http = inject(HttpClient);
  private i18n = inject(I18nService);
  private route = inject(ActivatedRoute);
  private router = inject(Router);
  private destroyRef = inject(DestroyRef);
  private destroyed = false;
  private previewGeneration = 0;
  private resumeFolder: string | null = null;
  private pendingView: MediaView | null = null;
  private viewInitialized = false;
  readonly view = signal<MediaView>('files');
  readonly mediaViews: {id: 'files' | 'gallery' | 'library'; label: string}[] = [
    {id: 'files', label: 'Файли'}, {id: 'gallery', label: 'Галерея'}, {id: 'library', label: 'Бібліотека'},
  ];
  readonly activeView = computed(() => this.view() === 'knowledge' ? 'library' : this.view());
  readonly rootPath = computed(() => this.view() === 'files' ? '' : this.view() === 'knowledge' ? 'knowledge' : 'library');
  readonly crumbs = computed(() => this.path().split('/').filter(Boolean).slice(this.rootPath() ? 1 : 0));
  readonly search = signal('');
  readonly type = signal<'' | 'image' | 'video'>('');
  readonly grouping = signal<'' | 'type' | 'month'>('');
  readonly book = signal<BookInfo | null>(null);
  readonly bookFields: { key: Exclude<keyof BookInfo, 'cover'>; label: string }[] = [
    {key: 'title', label: 'Назва'}, {key: 'author', label: 'Автор'}, {key: 'publisher', label: 'Видавництво'},
    {key: 'year', label: 'Рік'}, {key: 'language', label: 'Мова'}, {key: 'pages', label: 'Сторінок'},
  ];
  readonly selected = signal<Entry | null>(null);
  readonly text = signal<{ name: string; body: string; cut: boolean } | null>(null);
  private readonly reader = viewChild.required<ElementRef<HTMLDialogElement>>('reader');
  readonly previewUrl = signal<string | null>(null);
  readonly previewKind = signal<'image' | 'video'>('image');
  readonly previewLoading = signal(false);
  readonly previewError = signal('');
  readonly visible = computed(() => {
    if (this.view() === 'files') return this.sorted();
    const query = this.search().trim().toLowerCase();
    const found = this.sorted().filter(entry => {
      if (query && !entry.name.toLowerCase().includes(query)) return false;
      if (entry.directory) return true;
      const ext = this.extension(entry.name);
      return this.view() === 'gallery' ? this.mediaMime(entry.name).startsWith(this.type() || '') && !!this.mediaMime(entry.name) : DOCUMENT_EXTENSIONS.has(ext);
    });
    // Groups follow each other on screen, so a Shift selection covers what lies between two clicks.
    return this.view() === 'gallery' && this.grouping()
      ? found.sort((a, b) => Number(b.directory) - Number(a.directory) || this.compareGroups(this.groupOf(a), this.groupOf(b))) : found;
  });
  readonly groups = computed(() => {
    const groups: { key: string; label: string; entries: Entry[] }[] = [];
    for (const entry of this.visible()) {
      const key = this.view() === 'gallery' && this.grouping() ? this.groupOf(entry) : '';
      if (groups.at(-1)?.key !== key) groups.push({ key, label: this.groupLabel(key), entries: [] });
      groups.at(-1)!.entries.push(entry);
    }
    return groups;
  });
  readonly layouts: { id: Layout; label: string }[] = [
    {id: 'list', label: 'Список'}, {id: 'table', label: 'Таблиця'}, {id: 'tiles', label: 'Мініатюри'},
  ];
  private readonly savedLayouts = signal(this.readLayouts());
  readonly layout = computed<Layout>(() => {
    const saved = this.savedLayouts()[this.view()];
    return this.layouts.find(item => item.id === saved)?.id ?? (this.view() === 'files' ? 'table' : 'tiles');
  });
  readonly icons = ICONS;
  readonly parentPath = computed(() => this.pathAtCrumb(this.crumbs().length - 2));
  private pickAnchor = '';
  readonly emptyPick: ReadonlySet<string> = new Set();
  readonly picked = signal(this.emptyPick);
  readonly pickedEntries = computed(() => this.visible().filter(entry => this.picked().has(entry.name)));
  readonly allPicked = computed(() => this.pickedEntries().length === this.visible().length);
  private readonly operation = viewChild<ElementRef<HTMLElement>>('operation');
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
  readonly pendingDelete = signal<Entry[] | null>(null);
  readonly deleteQuestion = computed(() => this.pendingDelete()?.length === 1
    ? 'Видалити файл або порожню теку?' : 'Видалити вибрані файли й порожні теки?');
  readonly renaming = signal<Entry | null>(null);
  readonly creating = signal(false);
  readonly sort = signal<{ key: SortKey; down: boolean }>({ key: 'name', down: false });
  readonly columns: { key: SortKey; label: string; css: string }[] = [
    { key: 'name', label: 'Назва', css: '' },
    { key: 'size', label: 'Розмір', css: 'w-24 text-right' },
    { key: 'modified', label: 'Змінено', css: 'hidden w-48 pl-6 sm:table-cell' }
  ];
  readonly sorted = computed(() => {
    const { key, down } = this.sort();
    return [...this.entries()].sort((a, b) => Number(b.directory) - Number(a.directory) ||
      (down ? -1 : 1) * (key === 'name' ? a.name.localeCompare(b.name) : a[key] - b[key]));
  });
  folderName = '';
  newName = '';
  constructor() {
    // The form opens above the entries: bring it into view for a long folder.
    effect(() => this.operation()?.nativeElement.focus());
  }
  private readLayouts(): Record<string, unknown> {
    try { return JSON.parse(localStorage.getItem('mc-media-layout') ?? '{}') ?? {}; } catch { return {}; }
  }
  setLayout(layout: Layout) {
    this.savedLayouts.update(saved => ({ ...saved, [this.view()]: layout }));
    try { localStorage.setItem('mc-media-layout', JSON.stringify(this.savedLayouts())); } catch { /* this visit only */ }
    const entry = this.selected();
    if (entry) void this.selectEntry(entry);
  }
  togglePick(entry: Entry) {
    this.pickAnchor = entry.name;
    this.picked.update(names => {
      const next = new Set(names);
      if (!next.delete(entry.name)) next.add(entry.name);
      return next;
    });
  }
  pickAll() { this.picked.set(new Set(this.visible().map(entry => entry.name))); }
  /** A menu opened on one of several selected entries acts on the whole selection. */
  targetsOf(entry: Entry): Entry[] { return this.picked().has(entry.name) ? this.pickedEntries() : [entry]; }
  totalSize(entries: Entry[]) { return this.files(entries).reduce((sum, entry) => sum + entry.size, 0); }
  kindOf(name: string) {
    const ext = this.extension(name);
    return KINDS.find(kind => kind.ext.includes(ext)) ?? (DOCUMENT_EXTENSIONS.has(ext) ? DOCUMENT_KIND : OTHER_KIND);
  }
  files(entries: Entry[]) { return entries.filter(entry => !entry.directory); }
  allWritable(entries: Entry[]) { return entries.every(entry => entry.writable); }
  names(entries: Entry[]) { return entries.map(entry => entry.name).join(', '); }
  isActive(entry: Entry) { return this.view() === 'files' ? this.picked().has(entry.name) : this.selected() === entry; }
  isMarked(entry: Entry) { return this.picked().has(entry.name) || this.selected() === entry; }
  /** As in a desktop file manager: Ctrl adds one entry, Shift selects up to it; a plain click opens. */
  activate(entry: Entry, event: MouseEvent) {
    if (event.shiftKey) {
      const names = this.visible().map(item => item.name);
      const [from, to] = [Math.max(0, names.indexOf(this.pickAnchor)), names.indexOf(entry.name)].sort((a, b) => a - b);
      this.picked.set(new Set(names.slice(from, to + 1)));
    } else if (event.ctrlKey || event.metaKey) this.togglePick(entry);
    else if (entry.directory) void this.navigate(this.scope(), this.child(entry.name));
    else if (this.view() === 'files') { this.pickAnchor = entry.name; this.picked.set(new Set([entry.name])); }
    else { this.pickAnchor = entry.name; void this.selectEntry(entry); }
  }
  ngOnInit() {
    this.route.queryParamMap.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(params => {
      const requested = params.get('view');
      const view: MediaView = requested === 'gallery' || requested === 'library' || requested === 'knowledge' ? requested : 'files';
      if (this.viewInitialized && this.view() === view) return;
      if (this.busy()) { this.pendingView = view; return; }
      void this.changeView(view);
    });
  }
  ngOnDestroy() { this.destroyed = true; this.clearPreview(); }
  extension(name: string) { return name.includes('.') ? name.split('.').pop()!.toLowerCase() : ''; }
  mediaMime(name: string) {
    const ext = this.extension(name);
    return Object.prototype.hasOwnProperty.call(MEDIA_MIME, ext) ? MEDIA_MIME[ext] : '';
  }
  pathAtCrumb(index: number) { return [this.rootPath(), ...this.crumbs().slice(0, index + 1)].filter(Boolean).join('/'); }
  selectView(view: MediaView) {
    if (view === this.view()) return;
    void this.router.navigate([], { relativeTo: this.route, queryParams: { view: view === 'files' ? null : view }, queryParamsHandling: 'merge' });
  }
  openFilesHere() {
    this.resumeFolder = this.path();
    this.selectView('files');
  }
  private async changeView(view: MediaView) {
    this.viewInitialized = true;
    this.clearPreview();
    this.view.set(view);
    this.search.set('');
    this.picked.set(this.emptyPick);
    this.tree.set({});
    // Do not display files or write controls from another source while switching.
    this.entries.set([]);
    this.writable.set(false);
    this.mkdirAllowed.set(false);
    const root = view === 'files' && this.resumeFolder !== null ? this.resumeFolder : this.rootPath();
    this.resumeFolder = null;
    this.scope.set('share');
    this.path.set(root);
    this.creating.set(false);
    this.pendingDelete.set(null);
    this.renaming.set(null);
    await this.navigate('share', root);
  }
  private finishOperation() {
    this.busy.set(false);
    if (!this.destroyed && this.pendingView !== null) {
      const view = this.pendingView;
      this.pendingView = null;
      void this.changeView(view);
    }
  }
  private clearPreview() {
    ++this.previewGeneration;
    const url = this.previewUrl();
    if (url) URL.revokeObjectURL(url);
    this.previewUrl.set(null);
    this.selected.set(null);
    this.book.set(null);
    this.previewLoading.set(false);
    this.previewError.set('');
  }
  async selectEntry(entry: Entry) {
    this.clearPreview();
    this.selected.set(entry);
    const ext = this.extension(entry.name);
    const mime = Object.prototype.hasOwnProperty.call(MEDIA_MIME, ext) ? MEDIA_MIME[ext] : undefined;
    if (this.view() === 'library' && this.isBook(entry)) {
      const generation = this.previewGeneration;
      try {
        const book = await firstValueFrom(this.http.get<BookInfo>('/api/files/book', { params: { scope: this.scope(), path: this.child(entry.name) } }));
        if (!this.destroyed && generation === this.previewGeneration) this.book.set(book);
      } catch (error) {
        if (!this.destroyed && generation === this.previewGeneration) this.previewError.set(this.messageFor(error));
      }
      return;
    }
    if (!mime || this.view() !== 'gallery') return; // Documents are never embedded/executed.
    if (entry.size > PREVIEW_LIMIT) {
      this.previewError.set('Файл завеликий для попереднього перегляду. Скористайтеся завантаженням.');
      return;
    }
    // The tile already shows this image; other layouts have no picture of it.
    if (this.layout() === 'tiles' && mime.startsWith('image/')) return;
    const generation = this.previewGeneration;
    this.previewLoading.set(true);
    try {
      const blob = await firstValueFrom(this.http.get('/api/files/download', {
        params: { scope: this.scope(), path: this.child(entry.name) }, responseType: 'blob'
      }));
      if (this.destroyed || generation !== this.previewGeneration) return;
      if (blob.size > PREVIEW_LIMIT) {
        this.previewError.set('Файл завеликий для попереднього перегляду. Скористайтеся завантаженням.');
        return;
      }
      this.previewKind.set(mime.startsWith('image/') ? 'image' : 'video');
      this.previewUrl.set(URL.createObjectURL(new Blob([blob], { type: mime })));
    } catch (error) {
      if (!this.destroyed && generation === this.previewGeneration) this.previewError.set(this.messageFor(error));
    } finally {
      if (!this.destroyed && generation === this.previewGeneration) this.previewLoading.set(false);
    }
  }
  isBook(entry: Entry) { return !entry.directory && BOOK_FILE.test(entry.name); }
  hasBookData(info: BookInfo) { return this.bookFields.some(field => info[field.key]); }
  private groupOf(entry: Entry): string {
    if (entry.directory) return 'folders';
    if (this.grouping() === 'type') return this.mediaMime(entry.name).split('/')[0];
    const date = new Date(entry.modified * 1000);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`;
  }
  /** Newest month first; images before video. */
  private compareGroups(a: string, b: string) { return this.grouping() === 'month' ? b.localeCompare(a) : a.localeCompare(b); }
  private groupLabel(key: string): string {
    const month = /^(\d+)-(\d+)$/.exec(key);
    return month ? `${month[2]}.${month[1]}` : ({ folders: 'Теки', image: 'Зображення', video: 'Відео' } as Record<string, string>)[key] ?? '';
  }
  isText(entry: Entry) { return !entry.directory && TEXT_EXTENSIONS.has(this.extension(entry.name)); }
  async openText(entry: Entry) {
    if (this.busy()) return;
    if (entry.size > PREVIEW_LIMIT) {
      this.error.set('Файл завеликий для попереднього перегляду. Скористайтеся завантаженням.');
      return;
    }
    const problem = await this.forEach([entry], async (path, scope, name) => {
      const blob = await firstValueFrom(this.http.get('/api/files/download', { params: { scope, path }, responseType: 'blob' }));
      const body = await blob.slice(0, TEXT_LIMIT).text();
      if (this.destroyed) return;
      this.text.set({ name, body, cut: blob.size > TEXT_LIMIT });
      this.reader().nativeElement.showModal();
    });
    this.error.set(problem);
  }
  child(name: string) { return [this.path(), name].filter(Boolean).join('/'); }

  async navigate(scope: string, path: string) {
    if (this.busy()) return;
    this.clearPreview();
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
      this.picked.set(this.emptyPick);
      this.writable.set(result.writable);
      this.mkdirAllowed.set(result.mkdir_allowed ?? result.writable);
      this.pendingDelete.set(null);
      this.renaming.set(null);
      this.creating.set(false);
    } catch (error) {
      this.error.set(this.messageFor(error));
    } finally { this.finishOperation(); }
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
    } finally { this.finishOperation(); }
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
  startCreate() { this.pendingDelete.set(null); this.renaming.set(null); this.creating.set(true); }
  startRename(entry: Entry) { this.creating.set(false); this.pendingDelete.set(null); this.newName = entry.name; this.renaming.set(entry); }
  startDelete(entries: Entry[]) { this.creating.set(false); this.renaming.set(null); this.pendingDelete.set(entries); }
  async confirmRename() {
    const entry = this.renaming();
    if (entry) await this.mutate('rename', { path: this.child(entry.name), name: this.newName, scope: this.scope() });
  }
  /** Run one request per entry; report the entries that failed and continue with the rest. */
  private async forEach(entries: Entry[], action: (path: string, scope: string, name: string) => Promise<void>): Promise<string> {
    const scope = this.scope();
    const items = entries.map(entry => ({ name: entry.name, path: this.child(entry.name) }));
    const failed: string[] = [];
    let reason = '';
    this.busy.set(true);
    this.error.set('');
    for (const { name, path } of items) {
      try {
        await action(path, scope, name);
      } catch (error) {
        failed.push(name);
        reason = this.messageFor(error);
      }
    }
    this.finishOperation();
    if (!failed.length || items.length === 1) return reason;
    return `${this.i18n.t('Не вдалося обробити')}: ${failed.join(', ')}. ${this.i18n.t(reason)}`;
  }
  async confirmDelete() {
    const entries = this.pendingDelete();
    if (!entries || this.busy()) return;
    const problem = await this.forEach(entries, async (path, scope) => {
      await firstValueFrom(this.http.post('/api/files/delete', { path, scope }));
    });
    await this.navigate(this.scope(), this.path());
    if (problem) this.error.set(problem);
  }
  chooseUpload() {
    const input = document.createElement('input');
    input.type = 'file';
    input.onchange = event => void this.upload(event);
    input.click();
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
  async download(entries: Entry[]) {
    if (this.busy()) return;
    this.error.set(await this.forEach(this.files(entries), async (path, scope, name) => {
      const blob = await firstValueFrom(this.http.get('/api/files/download', { params: { scope, path }, responseType: 'blob' }));
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }));
  }
}
