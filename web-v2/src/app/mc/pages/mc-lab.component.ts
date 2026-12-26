import { TPipe } from '../../core/i18n/t.pipe';
import { HttpClient } from '@angular/common/http';
import { Component, OnInit, inject, signal } from '@angular/core';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';

/**
 * «Лабораторія» (#491 L2/L3): the LAB panel opens inside Vertep, in a frame.
 *
 * The page asks CORE (same origin, session cookie) for the panel address with a
 * short-lived signed assertion of the signed-in administrator and frames it; the LAB
 * lets only the connected Vertep frame it (frame-ancestors). «Відкрити окремо» keeps the
 * former full-page entry through `/api/lab/login`. The LAB panel's «Увійти через Vertep»
 * lands here too.
 */
import { LabEntryController } from '../../lab/lab-entry.controller';

@Component({
  selector: 'app-mc-lab',
  standalone: true,
  imports: [TPipe],
  template: `
    <div class="flex flex-col border border-border rounded-xl overflow-hidden bg-card h-full min-h-[calc(100vh-8rem)] text-sm text-foreground " data-testid="lab-entry">
      @if (missing()) {
        <p class="p-6" data-testid="lab-entry-missing">{{ 'Лабораторію не налаштовано: вкажіть адресу панелі LAB у «Налаштування → Загальне».' | t }}</p>
      } @else if (frame(); as src) {
        <div class="flex flex-wrap items-center gap-3 px-4 py-2 border-b border-border  text-xs text-muted-foreground">
          <span class="rounded-full bg-secondary px-2 py-1 font-semibold">{{ 'Окреме ізольоване середовище' | t }}</span>
          <span>{{ 'Якщо панель нижче порожня, браузер ще не довіряє сертифікату лабораторії — відкрийте її окремо й прийміть сертифікат один раз.' | t }}</span>
          <a class="underline text-success" [href]="separate()" target="_blank" rel="noopener" data-testid="lab-open-separately">{{ 'Відкрити окремо' | t }}</a>
        </div>
        <iframe class="flex-1 w-full border-0" [src]="src" [title]="'Лабораторія' | t" data-testid="lab-frame"
                referrerpolicy="no-referrer"></iframe>
      } @else {
        <p class="p-6">{{ 'Відкриваємо лабораторію…' | t }}</p>
      }
    </div>
  `,
})
export class McLabComponent extends LabEntryController {}
