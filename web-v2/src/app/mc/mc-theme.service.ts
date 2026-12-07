import { Injectable, signal, effect } from '@angular/core';

export type McTheme = 'void' | 'midnight-blue' | 'synthwave' | 'solarized-dark' | 'catppuccin' | 'dracula' | 'nord' | 'vercel' | 'retro-terminal' | 'light' | 'paper';

const STORAGE_KEY = 'vertep_mc_theme';
const THEME_IDS: McTheme[] = ['void','midnight-blue','synthwave','solarized-dark','catppuccin','dracula','nord','vercel','retro-terminal','light','paper'];

@Injectable({ providedIn: 'root' })
export class McThemeService {
  readonly theme = signal<McTheme>(this.readStored());

  constructor() {
    effect(() => {
      const t = this.theme();
      const root = document.documentElement;
      THEME_IDS.forEach(id => root.classList.remove(id));
      root.classList.add(t);
      const dark = !['light','paper'].includes(t);
      root.classList.toggle('dark', dark);
    });
  }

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
