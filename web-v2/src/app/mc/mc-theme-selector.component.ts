import { Component, ElementRef, HostListener, Injector, afterNextRender, inject, signal, viewChild } from '@angular/core';
import { McThemeService, McTheme, McLayout } from './mc-theme.service';
import { TPipe } from '../core/i18n/t.pipe';

@Component({
  selector: 'app-mc-theme-selector',
  standalone: true,
  imports: [TPipe],
  template: `
    <div class="relative">
      <button #toggleButton type="button" (click)="toggle($event)" (keydown)="navigateFromToggle($event)"
              class="grid size-8 place-items-center rounded-md text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors"
              [attr.aria-label]="'Змінити тему' | t" [attr.aria-expanded]="open()"
              aria-haspopup="menu" data-testid="mc-theme-toggle" title="{{ 'Змінити тему' | t }}">
        <svg class="size-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <circle cx="8" cy="8" r="6.5" />
          <circle cx="6" cy="5.5" r="1" fill="currentColor" stroke="none" />
          <circle cx="10" cy="5.5" r="1" fill="currentColor" stroke="none" />
          <circle cx="5" cy="8.5" r="1" fill="currentColor" stroke="none" />
          <path d="M10 9.5c0 1.1-.9 2-2 2s-2-.9-2-2" />
        </svg>
      </button>

      @if (open()) {
        <div #menu class="mc-appearance-menu absolute right-0 top-full mt-1 w-52 rounded-lg bg-popover text-popover-foreground border border-border shadow-lg z-50 py-1"
             role="menu" [attr.aria-label]="'Змінити тему' | t" (keydown)="navigateMenu($event)">
          <div role="group" [attr.aria-label]="'Макет' | t">
            <div class="px-3 py-1.5">
              <span class="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">{{ 'Макет' | t }}</span>
            </div>
            @for (l of layouts; track l.id) {
              <button type="button" role="menuitemradio" [attr.aria-checked]="svc.layout() === l.id"
                      (click)="selectLayout(l.id)" [attr.data-testid]="'mc-layout-' + l.id"
                      class="flex w-full items-center gap-2.5 px-3 py-2 text-sm text-left hover:bg-secondary"
                      [class.bg-primary/10]="svc.layout() === l.id">
                <span class="size-3.5 shrink-0 rounded border border-border" [class.mc-layout-swatch]="l.id === 'glass'" aria-hidden="true"></span>
                <span class="flex-1 text-xs text-left">{{ l.label }}</span>
                @if (svc.layout() === l.id) {
                  <span class="text-primary" aria-hidden="true">✓</span>
                }
              </button>
            }
          </div>
          <div class="my-1 border-t border-border" role="separator"></div>
          <div role="group" [attr.aria-label]="'Палітра' | t">
            <div class="px-3 py-1.5">
              <span class="text-[11px] font-semibold text-muted-foreground uppercase tracking-wider">{{ 'Палітра' | t }}</span>
            </div>
            @for (p of palettes; track p.id) {
              <button type="button" role="menuitemradio" [attr.aria-checked]="svc.theme() === p.id"
                      (click)="select(p.id)" [attr.data-testid]="'mc-theme-' + p.id"
                      class="flex w-full items-center gap-2.5 px-3 py-2 text-sm text-left hover:bg-secondary"
                      [class.bg-primary/10]="svc.theme() === p.id">
                <span class="size-3.5 shrink-0 rounded-full border border-border" [style.background-color]="p.swatch" aria-hidden="true"></span>
                <span class="flex-1 text-xs text-left">{{ p.label }}</span>
                @if (svc.theme() === p.id) {
                  <span class="text-primary" aria-hidden="true">✓</span>
                }
              </button>
            }
          </div>
        </div>
      }
    </div>
  `,
})
export class McThemeSelectorComponent {
  protected readonly svc = inject(McThemeService);
  private readonly injector = inject(Injector);
  private readonly toggleButton = viewChild<ElementRef<HTMLButtonElement>>('toggleButton');
  private readonly menu = viewChild<ElementRef<HTMLElement>>('menu');
  readonly open = signal(false);

  protected readonly layouts: ReadonlyArray<{ id: McLayout; label: string }> = [
    { id: 'mc', label: 'Mission Control' },
    { id: 'glass', label: 'Glass' },
  ];
  protected readonly palettes: ReadonlyArray<{ id: McTheme; label: string; swatch: string }> = [
    { id: 'void', label: 'Void (Dark)', swatch: '#22D3EE' },
    { id: 'light', label: 'Light', swatch: '#6B7280' },
  ];

  toggle(event: Event): void {
    event.stopPropagation();
    if (this.open()) { this.close(); return; }
    this.open.set(true);
    afterNextRender(() => {
      if (this.open() && this.toggleButton()?.nativeElement === document.activeElement) this.items()[0]?.focus();
    }, { injector: this.injector });
  }

  select(id: McTheme): void { this.svc.setTheme(id); this.close(); }
  selectLayout(id: McLayout): void { this.svc.setLayout(id); this.close(); }
  private close(restoreFocus = true): void {
    this.open.set(false);
    if (restoreFocus) this.toggleButton()?.nativeElement.focus();
  }
  private items(): HTMLButtonElement[] {
    return Array.from(this.menu()?.nativeElement.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? []);
  }

  navigateFromToggle(event: KeyboardEvent): void {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    if (!this.open()) {
      event.preventDefault();
      this.open.set(true);
      afterNextRender(() => {
        const items = this.items();
        (event.key === 'ArrowUp' || event.key === 'End' ? items.at(-1) : items[0])?.focus();
      }, { injector: this.injector });
    } else {
      this.navigateMenu(event);
    }
  }

  navigateMenu(event: KeyboardEvent): void {
    const items = this.items();
    const current = items.indexOf(event.target as HTMLButtonElement);
    const targets = {
      ArrowDown: (current + 1) % items.length,
      ArrowUp: (current - 1 + items.length) % items.length,
      Home: 0,
      End: items.length - 1,
    } as Record<string, number>;
    if (event.key === 'Tab') {
      this.close(false);
      return;
    }
    if (event.key in targets && items.length) {
      event.preventDefault();
      items[targets[event.key]]?.focus();
    }
  }

  @HostListener('document:click', ['$event'])
  onDocumentClick(event: MouseEvent): void {
    if (this.open() && !(event.target as Element | null)?.closest?.('app-mc-theme-selector')) this.close(false);
  }

  @HostListener('document:keydown.escape')
  onEscape(): void { if (this.open()) this.close(); }
}
