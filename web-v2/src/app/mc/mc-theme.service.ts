import { Injectable, signal, computed } from '@angular/core';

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
