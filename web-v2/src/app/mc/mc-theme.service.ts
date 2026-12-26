import { DOCUMENT } from '@angular/common';
import { Injectable, effect, inject } from '@angular/core';
import { ThemeService, UiLayout, UiPalette } from '../core/services/theme.service';

export type McTheme = UiPalette;
export type McLayout = UiLayout;

/** Thin compatibility adapter for existing MC components. All persisted and
 * reactive appearance state lives in ThemeService, not in a second registry. */
@Injectable({ providedIn: 'root' })
export class McThemeService {
  private readonly appearance = inject(ThemeService);
  readonly theme = this.appearance.palette;
  readonly isDark = this.appearance.dark;
  readonly layout = this.appearance.layout;

  setTheme(t: McTheme): void { this.appearance.setPalette(t); }
  setLayout(layout: McLayout): void { this.appearance.setLayout(layout); }
}

const rootThemeOwners = new WeakMap<HTMLElement, symbol>();

/** One token contract for the dashboard, public screens and shell-external
 * overlays. A departing view must never clear its successor's preference. */
export function bindMcRootTheme(enabled: () => boolean = () => true): void {
  const { documentElement: root } = inject(DOCUMENT);
  const theme = inject(McThemeService);
  const owner = Symbol('mc-root-theme');
  effect(onCleanup => {
    if (!enabled()) return;
    rootThemeOwners.set(root, owner);
    root.setAttribute('data-vertep-mc-theme', theme.theme());
    root.toggleAttribute('data-vertep-mc-dark', theme.isDark());
    root.setAttribute('data-vertep-ui-layout', theme.layout());
    root.setAttribute('data-vertep-mc-layout', theme.layout());
    onCleanup(() => {
      if (rootThemeOwners.get(root) !== owner) return;
      rootThemeOwners.delete(root);
      root.removeAttribute('data-vertep-mc-theme');
      root.removeAttribute('data-vertep-mc-dark');
      root.removeAttribute('data-vertep-ui-layout');
      root.removeAttribute('data-vertep-mc-layout');
    });
  });
}
