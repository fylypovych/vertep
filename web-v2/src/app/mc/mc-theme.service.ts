import { DOCUMENT } from '@angular/common';
import { Injectable, signal, computed, effect, inject } from '@angular/core';

export type McTheme = 'void' | 'midnight-blue' | 'synthwave' | 'solarized-dark' | 'catppuccin' | 'dracula' | 'nord' | 'vercel' | 'retro-terminal' | 'light' | 'paper';

const STORAGE_KEY = 'vertep_mc_theme';
const THEME_IDS: McTheme[] = ['void','midnight-blue','synthwave','solarized-dark','catppuccin','dracula','nord','vercel','retro-terminal','light','paper'];

@Injectable({ providedIn: 'root' })
export class McThemeService {
  readonly theme = signal<McTheme>(this.readStored());

  readonly isDark = computed(() => !['light', 'paper'].includes(this.theme()));

  setTheme(t: McTheme): void {
    this.theme.set(t);
    try { localStorage.setItem(STORAGE_KEY, t); } catch { /* private mode */ }
  }

  private readStored(): McTheme {
    try {
      const v = localStorage.getItem(STORAGE_KEY) as McTheme | null;
      return v && THEME_IDS.includes(v) ? v : 'void';
    } catch {
      return 'void';
    }
  }
}


const rootThemeOwners = new WeakMap<HTMLElement, symbol>();

/** Apply one MC view's palette to overlays/body; a departing view cannot clear its successor's theme. */
export function bindMcRootTheme(enabled: () => boolean = () => true): void {
  const { documentElement: root } = inject(DOCUMENT);
  const theme = inject(McThemeService);
  const owner = Symbol('mc-root-theme');
  effect(onCleanup => {
    if (!enabled()) return;
    rootThemeOwners.set(root, owner);
    root.setAttribute('data-vertep-mc-theme', theme.theme());
    root.toggleAttribute('data-vertep-mc-dark', theme.isDark());
    onCleanup(() => {
      if (rootThemeOwners.get(root) !== owner) return;
      rootThemeOwners.delete(root);
      root.removeAttribute('data-vertep-mc-theme');
      root.removeAttribute('data-vertep-mc-dark');
    });
  });
}
