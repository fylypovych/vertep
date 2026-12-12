import { Component, HostListener, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { UiVersionService } from '../core/services/ui-version.service';
import { McThemeService, McTheme } from './mc-theme.service';
import { TPipe } from '../core/i18n/t.pipe';

interface ThemeOption { id: McTheme; label: string; dark: boolean; swatch: string; }

/**
 * Mission Control theme selector: palette button + dropdown grouped into
 * Dark / Light (plus the old v2/v3 interfaces), with swatch and checkmark for the active theme
 * (ported from MC `src/components/ui/theme-selector.tsx`, MIT).
 */
@Component({
  selector: 'app-mc-theme-selector',
  standalone: true,
  imports: [TPipe],
  template: `
    <div class="relative">
      <button type="button" (click)="toggle($event)"
              class="grid size-8 place-items-center rounded-md text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors"
              [attr.aria-label]="'Змінити тему' | t" [attr.aria-expanded]="open()"
              aria-haspopup="true" data-testid="mc-theme-toggle" title="{{ 'Змінити тему' | t }}">
        <svg class="size-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <circle cx="8" cy="8" r="6.5" />
          <circle cx="6" cy="5.5" r="1" fill="currentColor" stroke="none" />
          <circle cx="10" cy="5.5" r="1" fill="currentColor" stroke="none" />
          <circle cx="5" cy="8.5" r="1" fill="currentColor" stroke="none" />
          <path d="M10 9.5c0 1.1-.9 2-2 2s-2-.9-2-2" />
        </svg>
      </button>

      @if (open()) {
        <div class="absolute right-0 top-full mt-1 w-52 rounded-lg bg-card border border-border shadow-lg z-50 py-1 overflow-hidden" role="menu">
          <div class="px-3 py-1.5">
            <span class="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">{{ 'Темні' | t }}</span>
          </div>
          @for (t of darkThemes; track t.id) {
            <button type="button" role="menuitemradio" [attr.aria-checked]="svc.theme() === t.id"
                    (click)="select(t.id)" [attr.data-testid]="'mc-theme-' + t.id"
                    class="flex w-full items-center gap-2.5 px-3 py-1.5 text-sm text-left hover:bg-secondary"
                    [class.bg-primary/10]="svc.theme() === t.id">
              <span class="size-3.5 shrink-0 rounded-full border border-border" [style.background-color]="t.swatch"></span>
              <span class="flex-1 text-xs text-left">{{ t.label }}</span>
              @if (svc.theme() === t.id) {
                <svg class="size-3.5 shrink-0 text-primary" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 4" /></svg>
              }
            </button>
          }
          <div class="my-1 border-t border-border"></div>
          <div class="px-3 py-1.5">
            <span class="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">{{ 'Світлі' | t }}</span>
          </div>
          @for (t of lightThemes; track t.id) {
            <button type="button" role="menuitemradio" [attr.aria-checked]="svc.theme() === t.id"
                    (click)="select(t.id)" [attr.data-testid]="'mc-theme-' + t.id"
                    class="flex w-full items-center gap-2.5 px-3 py-1.5 text-sm text-left hover:bg-secondary"
                    [class.bg-primary/10]="svc.theme() === t.id">
              <span class="size-3.5 shrink-0 rounded-full border border-border" [style.background-color]="t.swatch"></span>
              <span class="flex-1 text-xs text-left">{{ t.label }}</span>
              @if (svc.theme() === t.id) {
                <svg class="size-3.5 shrink-0 text-primary" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5l3.5 3.5L13 4" /></svg>
              }
            </button>
          }
          <div class="my-1 border-t border-border"></div>
          <div class="px-3 py-1.5">
            <span class="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">{{ 'Старі' | t }}</span>
          </div>
          @for (v of oldVersions; track v) {
            <button type="button" role="menuitem" (click)="switchTo(v)" [attr.data-testid]="'switch-to-' + v"
                    class="flex w-full items-center gap-2.5 px-3 py-1.5 text-xs text-left hover:bg-secondary">
              {{ v }}
            </button>
          }
        </div>
      }
    </div>
  `,
})
export class McThemeSelectorComponent {
  svc = inject(McThemeService);
  private readonly router = inject(Router);
  private readonly uiVersion = inject(UiVersionService);
  readonly open = signal(false);
  protected readonly oldVersions = ['v2', 'v3'] as const;

  private readonly themes: ThemeOption[] = [
    { id: 'void', label: 'Void', dark: true, swatch: '#22D3EE' },
    { id: 'midnight-blue', label: 'Midnight Blue', dark: true, swatch: '#3B82F6' },
    { id: 'synthwave', label: 'Synthwave', dark: true, swatch: '#F472B6' },
    { id: 'solarized-dark', label: 'Solarized Dark', dark: true, swatch: '#B58900' },
    { id: 'catppuccin', label: 'Catppuccin Mocha', dark: true, swatch: '#CBA6F7' },
    { id: 'dracula', label: 'Dracula', dark: true, swatch: '#50FA7B' },
    { id: 'nord', label: 'Nord', dark: true, swatch: '#88C0D0' },
    { id: 'vercel', label: 'Vercel', dark: true, swatch: '#EDEDED' },
    { id: 'retro-terminal', label: 'Retro Terminal', dark: true, swatch: '#00FF41' },
    { id: 'light', label: 'Light', dark: false, swatch: '#6B7280' },
    { id: 'paper', label: 'Paper', dark: false, swatch: '#8B6914' },
  ];
  protected readonly darkThemes = this.themes.filter(t => t.dark);
  protected readonly lightThemes = this.themes.filter(t => !t.dark);

  toggle(event: Event): void {
    event.stopPropagation();
    this.open.update(v => !v);
  }

  select(id: McTheme): void {
    this.svc.setTheme(id);
    this.open.set(false);
  }

  switchTo(version: 'v2' | 'v3'): void {
    this.uiVersion.setVersion(version);
    this.open.set(false);
    this.router.navigate([version === 'v3' ? '/v3' : '/']);
  }

  @HostListener('document:click', ['$event'])
  onDocumentClick(event: MouseEvent): void {
    if (this.open() && !(event.target as HTMLElement).closest('app-mc-theme-selector')) {
      this.open.set(false);
    }
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.open.set(false);
  }
}
