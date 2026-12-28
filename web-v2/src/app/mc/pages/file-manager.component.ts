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
import { MediaThumbnailComponent } from './media-thumbnail.component';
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
const PREVIEW_LIMIT = 25 * 1024 * 1024;

@Component({
  standalone: true,
  imports: [FormsModule, MatMenuModule, NgTemplateOutlet, TPipe, VertepDatePipe, MediaThumbnailComponent, KnowledgeCatalogComponent],
  template: `
    <div class="panel-page">
      <h1 class="text-xl font-semibold text-foreground">{{ (view() === 'knowledge' ? 'Знання' : 'Медіатека') | t }}</h1>
    <section class="panel-page-card overflow-hidden rounded-xl border border-border bg-card text-sm" data-testid="file-manager">
      <ng-template #folderIcon>
        <svg class="h-5 w-5 shrink-0 text-warning" fill="currentColor" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 5.5A1.5 1.5 0 0 1 3.5 4h4l2 2h7A1.5 1.5 0 0 1 18 7.5v7a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 14.5z"/></svg>
      </ng-template>
      <header class="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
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
      <div class="flex min-h-[3.25rem] flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
        <nav class="flex min-w-0 flex-wrap items-center gap-1.5" [attr.aria-label]="'Шлях' | t">
          <button type="button" class="hover:text-foreground" [class.text-muted-foreground]="path()" [class.font-medium]="!path()"
                  [disabled]="busy()" (click)="navigate(scope(), rootPath())">{{ 'Корінь' | t }}</button>
          @for (part of crumbs(); track $index; let last = $last) {
            <span class="text-muted-foreground" aria-hidden="true">/</span>
            <button type="button" class="break-all hover:text-foreground" [class.text-muted-foreground]="!last" [class.font-medium]="last"
                    [disabled]="busy()" (click)="navigate(scope(), pathAtCrumb($index))">{{ part }}</button>
          }
          @if (busy()) { <span role="status" class="ml-2 text-xs text-muted-foreground">{{ 'Завантаження…' | t }}</span> }
        </nav>
        <div class="flex flex-wrap items-center gap-2">
          <div role="group" class="flex gap-1 rounded-lg bg-secondary/60 p-1" [attr.aria-label]="'Вигляд' | t">
            @for (item of layouts; track item.id) {
              <button type="button" class="rounded-md px-2 py-1 text-xs font-medium"
                      [class.bg-card]="layout() === item.id" [class.text-foreground]="layout() === item.id"
                      [class.text-muted-foreground]="layout() !== item.id" [attr.aria-pressed]="layout() === item.id"
                      [attr.data-testid]="'media-layout-' + item.id" (click)="setLayout(item.id)">{{ item.label | t }}</button>
            }
          </div>
          @if (visible().length) {
            <button type="button" class="rounded-lg border border-border px-3 py-1.5 hover:bg-accent disabled:opacity-50"
                    [disabled]="busy()" (click)="pickAll()">{{ 'Вибрати все' | t }}</button>
          }
        @if (view() !== 'files') {
            <input type="search" class="w-48 max-w-full rounded-lg border border-border bg-card px-3 py-1.5"
                   [attr.aria-label]="'Пошук' | t" [placeholder]="'Пошук' | t"
                   [ngModel]="search()" (ngModelChange)="search.set($event)" data-testid="media-search"/>
            <button type="button" class="rounded-lg border border-border px-3 py-1.5 hover:bg-accent disabled:opacity-50"
                    [disabled]="busy()" (click)="navigate(scope(), path())">{{ 'Оновити' | t }}</button>
        }
        @if (view() === 'files' && (writable() || mkdirAllowed())) {
            @if (mkdirAllowed()) {
              <button type="button" class="rounded-lg border border-border px-3 py-1.5 hover:bg-accent disabled:opacity-50"
                      [disabled]="busy()" (click)="startCreate()">{{ 'Створити теку' | t }}</button>
            }
            @if (writable()) {
            <label class="cursor-pointer rounded-lg bg-primary px-3 py-1.5 font-medium text-primary-foreground focus-within:outline-2 focus-within:outline-offset-2 hover:opacity-90"
                   [class.opacity-50]="busy()">
              {{ 'Завантажити файл' | t }}
              <input type="file" class="sr-only" [disabled]="busy()" (change)="upload($event)" />
            </label>
            }
        }
        </div>
      </div>
      @if (error()) { <p role="alert" class="border-b border-border px-4 py-2 text-destructive">{{ error() | t }}</p> }
      @if (creating()) {
        <form class="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2" (ngSubmit)="createFolder()">
          <ng-container [ngTemplateOutlet]="folderIcon" />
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
      } @else if (pickedEntries().length) {
        <div class="flex flex-wrap items-center gap-2 border-b border-border bg-accent/40 px-4 py-2" data-testid="media-selection">
          <span class="mr-auto" role="status">{{ 'Вибрано' | t }}: {{ pickedEntries().length }}</span>
          @if (files(pickedEntries()).length) {
            <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" [disabled]="busy()" (click)="download(pickedEntries())">{{ 'Скачати' | t }}</button>
          }
          @if (allWritable(pickedEntries())) {
            <button type="button" class="rounded-lg border border-destructive px-3 py-1 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50" [disabled]="busy()" (click)="startDelete(pickedEntries())">{{ 'Видалити' | t }}</button>
          }
          <button type="button" class="rounded-lg border border-border px-3 py-1 text-xs hover:bg-accent" (click)="picked.set(emptyPick)">{{ 'Зняти виділення' | t }}</button>
        </div>
      }
      <mat-menu #entryMenu="matMenu" class="file-actions" xPosition="before">
        <ng-template matMenuContent let-entry="entry">
          @let targets = targetsOf(entry);
          @if (targets.length === 1 && entry.directory) {
            <button mat-menu-item type="button" (click)="navigate(scope(), child(entry.name))">{{ 'Відкрити' | t }}</button>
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
        <input type="checkbox" class="size-4 shrink-0 accent-primary" [checked]="picked().has(entry.name)" [disabled]="busy()"
               [attr.aria-label]="('Вибрати' | t) + ': ' + entry.name" (change)="togglePick(entry)" />
      </ng-template>
      <ng-template #actions let-entry>
        <button type="button" class="shrink-0 rounded-md px-2 py-1 text-muted-foreground hover:bg-accent hover:text-foreground" [disabled]="busy()"
                [matMenuTriggerFor]="entryMenu" [matMenuTriggerData]="{ entry }" [attr.aria-label]="('Дії' | t) + ': ' + entry.name">⋯</button>
      </ng-template>
      <ng-template #nameButton let-entry>
        <button type="button" class="flex min-w-0 flex-1 items-center gap-2 text-left hover:underline" [class.font-medium]="entry.directory"
                [disabled]="busy()" (click)="activate(entry)" [attr.data-testid]="'media-entry-' + entry.name"
                [attr.aria-pressed]="entry.directory ? null : isActive(entry)">
          @if (entry.directory) { <ng-container [ngTemplateOutlet]="folderIcon" /> } @else {
            <svg class="h-5 w-5 shrink-0 text-muted-foreground" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 20 20" aria-hidden="true"><path stroke-linejoin="round" d="M5 2.5h6.5L15 6v11.5H5zM11.5 2.5V6H15"/></svg>
          }
          <span class="break-all">{{ entry.name }}</span>
        </button>
      </ng-template>
      <ng-template #browser>
        <div class="min-h-48 min-w-0" [matContextMenuTriggerFor]="folderMenu" [matContextMenuTriggerDisabled]="busy()" data-testid="media-items">
          @if (!visible().length) {
            @if (!busy() && !error()) {
              <p class="py-10 text-center text-sm text-muted-foreground" data-testid="media-empty">{{ (view() === 'files' ? 'Тека порожня' : 'Немає відповідних матеріалів') | t }}</p>
            }
          } @else if (layout() === 'table') {
            <table class="w-full table-fixed text-left">
              <thead class="border-b border-border bg-accent text-xs text-muted-foreground">
                <tr>
                  <th scope="col" class="w-10 pl-4"><input type="checkbox" class="size-4 accent-primary" [checked]="allPicked()" [disabled]="busy()"
                      [attr.aria-label]="'Вибрати все' | t" (change)="allPicked() ? picked.set(emptyPick) : pickAll()" /></th>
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
                @for (entry of visible(); track entry.name) {
                  <tr class="h-11 hover:bg-accent/50" [class.bg-accent]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                      [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                    <td class="pl-4"><ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                    <td class="px-4 py-1.5"><ng-container [ngTemplateOutlet]="nameButton" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                    <td class="px-4 py-1.5 text-right tabular-nums text-muted-foreground">{{ entry.directory ? '—' : size(entry.size) }}</td>
                    <td class="hidden px-4 py-1.5 tabular-nums text-muted-foreground sm:table-cell">{{ date(entry.modified) | vertepDate }}</td>
                    <td class="px-2 text-center"><ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" /></td>
                  </tr>
                }
              </tbody>
            </table>
          } @else if (layout() === 'list') {
            <div class="grid gap-x-4 p-2 sm:grid-cols-2 2xl:grid-cols-3">
              @for (entry of visible(); track entry.name) {
                <div class="flex min-w-0 items-center gap-2 rounded-md px-2 py-0.5 hover:bg-accent/50" [class.bg-accent]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                     [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                  <ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" />
                  <ng-container [ngTemplateOutlet]="nameButton" [ngTemplateOutletContext]="{ $implicit: entry }" />
                  <ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" />
                </div>
              }
            </div>
          } @else {
            <div class="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-4" [class.p-4]="view() === 'files'">
              @for (entry of visible(); track entry.name) {
                <div class="min-w-0 rounded-xl border border-border bg-card hover:bg-accent/40"
                     [class.ring-2]="isMarked(entry)" [class.ring-primary]="isMarked(entry)" (contextmenu)="$event.stopPropagation()"
                     [matContextMenuTriggerFor]="entryMenu" [matContextMenuTriggerData]="{ entry }" [matContextMenuTriggerDisabled]="busy()">
                  <div class="flex items-center justify-between px-3 pt-2">
                    <ng-container [ngTemplateOutlet]="check" [ngTemplateOutletContext]="{ $implicit: entry }" />
                    <ng-container [ngTemplateOutlet]="actions" [ngTemplateOutletContext]="{ $implicit: entry }" />
                  </div>
                  <button type="button" class="block w-full p-3 pt-1 text-left" [disabled]="busy()" (click)="activate(entry)"
                          [attr.aria-pressed]="entry.directory ? null : isActive(entry)" [attr.data-testid]="'media-entry-' + entry.name">
                    <span class="mb-2 flex aspect-video items-center justify-center rounded-lg border border-border bg-secondary/60 text-primary">
                      @if (entry.directory) {
                        <ng-container [ngTemplateOutlet]="folderIcon"/>
                      } @else {
                        <app-media-thumbnail [scope]="scope()" [path]="child(entry.name)" [name]="entry.name"
                                             [mime]="activeView() === 'library' ? '' : mediaMime(entry.name)" [bytes]="entry.size" />
                      }
                    </span>
                    <span class="block break-all font-medium text-foreground">{{ entry.name }}</span>
                    <span class="mt-1 block text-xs text-muted-foreground">{{ entry.directory ? ('Тека' | t) : size(entry.size) }}</span>
                  </button>
                </div>
              }
            </div>
          }
        </div>
      </ng-template>
      @if (view() !== 'files') {
        <div class="grid min-w-0 gap-4 p-4 xl:grid-cols-[minmax(0,1fr)_16rem]" data-testid="media-browser">
          <ng-container [ngTemplateOutlet]="browser" />
          <aside class="min-w-0 space-y-3 rounded-xl border border-border bg-card p-3" [attr.aria-label]="'Деталі' | t">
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
              <h3 class="break-all font-medium">{{ entry.name }}</h3>
              <dl class="space-y-2 border-t border-border pt-3 text-xs">
                <div class="flex justify-between gap-2"><dt>{{ 'Розмір' | t }}</dt><dd>{{ size(entry.size) }}</dd></div>
                <div class="flex justify-between gap-2"><dt>{{ 'Змінено' | t }}</dt><dd>{{ date(entry.modified) | vertepDate }}</dd></div>
              </dl>
              <button type="button" class="w-full rounded-lg bg-primary px-3 py-1.5 font-medium text-primary-foreground disabled:opacity-50"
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
                <ng-container [ngTemplateOutlet]="folderIcon" /><span class="truncate" [title]="node.name">{{ node.name }}</span>
              </button>
            }
          </div>
        </aside>
        <ng-container [ngTemplateOutlet]="browser" />
      </div>
      }
    </section>
    @if (view() === 'knowledge') { <app-knowledge-catalog /> }
    </div>
  `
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
  readonly selected = signal<Entry | null>(null);
  readonly previewUrl = signal<string | null>(null);
  readonly previewKind = signal<'image' | 'video'>('image');
  readonly previewLoading = signal(false);
  readonly previewError = signal('');
  readonly visible = computed(() => {
    if (this.view() === 'files') return this.sorted();
    const query = this.search().trim().toLowerCase();
    return this.sorted().filter(entry => {
      if (query && !entry.name.toLowerCase().includes(query)) return false;
      if (entry.directory) return true;
      const ext = this.extension(entry.name);
      return this.view() === 'gallery' ? Object.prototype.hasOwnProperty.call(MEDIA_MIME, ext) : DOCUMENT_EXTENSIONS.has(ext);
    });
  });
  readonly layouts: { id: Layout; label: string }[] = [
    {id: 'list', label: 'Список'}, {id: 'table', label: 'Таблиця'}, {id: 'tiles', label: 'Мініатюри'},
  ];
  private readonly savedLayouts = signal(this.readLayouts());
  readonly layout = computed<Layout>(() => {
    const saved = this.savedLayouts()[this.view()];
    return this.layouts.find(item => item.id === saved)?.id ?? (this.view() === 'files' ? 'table' : 'tiles');
  });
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
    { key: 'modified', label: 'Змінено', css: 'hidden w-48 sm:table-cell' }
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
    this.picked.update(names => {
      const next = new Set(names);
      if (!next.delete(entry.name)) next.add(entry.name);
      return next;
    });
  }
  pickAll() { this.picked.set(new Set(this.visible().map(entry => entry.name))); }
  /** A menu opened on one of several selected entries acts on the whole selection. */
  targetsOf(entry: Entry): Entry[] { return this.picked().has(entry.name) ? this.pickedEntries() : [entry]; }
  files(entries: Entry[]) { return entries.filter(entry => !entry.directory); }
  allWritable(entries: Entry[]) { return entries.every(entry => entry.writable); }
  names(entries: Entry[]) { return entries.map(entry => entry.name).join(', '); }
  isActive(entry: Entry) { return this.view() === 'files' ? this.picked().has(entry.name) : this.selected() === entry; }
  isMarked(entry: Entry) { return this.picked().has(entry.name) || this.selected() === entry; }
  activate(entry: Entry) {
    if (entry.directory) void this.navigate(this.scope(), this.child(entry.name));
    else if (this.view() === 'files') this.togglePick(entry);
    else void this.selectEntry(entry);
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
    this.previewLoading.set(false);
    this.previewError.set('');
  }
  async selectEntry(entry: Entry) {
    this.clearPreview();
    this.selected.set(entry);
    const ext = this.extension(entry.name);
    const mime = Object.prototype.hasOwnProperty.call(MEDIA_MIME, ext) ? MEDIA_MIME[ext] : undefined;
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
