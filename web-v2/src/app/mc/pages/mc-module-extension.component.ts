import { Component } from '@angular/core';
import { CommonModule } from '@angular/common';
import { TPipe } from '../../core/i18n/t.pipe';
import { ModuleExtensionController } from '../../modules/module-extension.controller';

@Component({
  selector: 'app-mc-module-extension',
  standalone: true,
  imports: [CommonModule, TPipe],
  template: `
    <div class="space-y-3" data-testid="module-extension">
      @if (state() === 'loading') {
        <p class="text-sm text-muted-foreground">{{ 'Завантаження розширення модуля…' | t }}</p>
      } @else if (state() === 'unavailable') {
        <div class="rounded-lg border border-warning/25 bg-warning/10  p-4 text-sm" data-testid="module-extension-unavailable" role="alert">
          {{ 'Розширення модуля недоступне. Інші розділи панелі працюють.' | t }}
        </div>
      } @else {
        <iframe #frame data-testid="module-extension-frame" class="w-full"
                [class]="contentHeight() === null ? 'h-[calc(100dvh-9.5rem)] min-h-80 rounded-xl bg-card border border-border' : 'border-0 bg-transparent'"
                [style.height.px]="contentHeight()"
                sandbox="allow-scripts" referrerpolicy="no-referrer" [src]="frameUrl()" [title]="moduleId()" (load)="syncTheme()"></iframe>
      }
    </div>
  `,
})
export class McModuleExtensionComponent extends ModuleExtensionController {}
