import { afterRenderEffect, Component, ElementRef, HostListener, inject, OnDestroy, OnInit, viewChild, signal } from '@angular/core';
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { CommonModule } from '@angular/common';
import { ActivatedRoute } from '@angular/router';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';
import { Subscription, of } from 'rxjs';
import { map, switchMap } from 'rxjs/operators';
import { TPipe } from '../core/i18n/t.pipe';
import { ModulesApiService } from '../core/api/modules.api';
import { McThemeService } from '../mc/mc-theme.service';

const MODULE_THEME_TOKENS = ['background', 'foreground', 'card', 'muted', 'muted-foreground',
  'border', 'primary', 'primary-foreground', 'ring'] as const;

type ExtensionState = 'loading' | 'ready' | 'unavailable';

/**
 * Hosts one module UI extension in a sandboxed iframe (scripts only, opaque
 * origin): it cannot read the panel DOM, cookies or session. A missing,
 * disabled or failing extension shows a notice here; the rest of the panel
 * keeps working.
 */
import { ModuleExtensionController } from './module-extension.controller';

@Component({
  selector: 'app-module-extension',
  standalone: true,
  imports: [CommonModule, TPipe],
  template: `
    <div class="p-6 space-y-4" data-testid="module-extension">
      @if (state() === 'loading') {
        <p class="text-sm text-slate-500">{{ 'Завантаження розширення модуля…' | t }}</p>
      } @else if (state() === 'unavailable') {
        <div class="rounded-lg border border-amber-300 bg-amber-50 dark:bg-amber-900/20 p-4 text-sm" data-testid="module-extension-unavailable" role="alert">
          {{ 'Розширення модуля недоступне. Інші розділи панелі працюють.' | t }}
        </div>
      } @else {
        <iframe #frame data-testid="module-extension-frame" class="w-full h-[70vh] rounded-lg border border-slate-200 dark:border-slate-700"
                sandbox="allow-scripts" referrerpolicy="no-referrer" [src]="frameUrl()" [title]="moduleId()" (load)="syncTheme()"></iframe>
      }
    </div>
  `,
})
export class ModuleExtensionComponent extends ModuleExtensionController {}
