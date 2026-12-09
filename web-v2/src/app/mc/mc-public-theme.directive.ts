import { computed, Directive, inject } from '@angular/core';
import { UiVersionService } from '../core/services/ui-version.service';
import { McThemeService } from './mc-theme.service';

@Directive({
  standalone: true,
  host: { '[class]': 'classes()' },
})
export class McPublicThemeDirective {
  private readonly version = inject(UiVersionService);
  private readonly theme = inject(McThemeService);

  protected readonly classes = computed(() => this.version.version() === 'mc'
    ? ['mc-shell', 'mc-public', this.theme.theme(), ...(this.theme.isDark() ? ['mc-dark'] : [])]
    : []);
}
