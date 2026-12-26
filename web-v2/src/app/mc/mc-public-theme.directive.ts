import { computed, Directive, inject } from '@angular/core';
import { McThemeService, bindMcRootTheme } from './mc-theme.service';

@Directive({
  standalone: true,
  host: { '[class]': 'classes()' },
})
export class McPublicThemeDirective {
  private readonly theme = inject(McThemeService);

  constructor() { bindMcRootTheme(); }

  protected readonly classes = computed(() => [
    'mc-shell', 'mc-public', this.theme.theme(),
    ...(this.theme.isDark() ? ['mc-dark'] : []),
    ...(this.theme.layout() === 'glass' ? ['layout-glass'] : []),
  ]);
}
