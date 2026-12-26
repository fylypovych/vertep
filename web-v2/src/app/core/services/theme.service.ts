import { DOCUMENT } from '@angular/common';
import { Injectable, computed, inject, signal } from '@angular/core';
import { BehaviorSubject } from 'rxjs';

export type UiLayout = 'mc' | 'glass';
export type UiPalette = 'void' | 'light';
export interface Appearance { layout: UiLayout; palette: UiPalette; }

const DEFAULT_APPEARANCE: Appearance = { layout: 'mc', palette: 'void' };
const APPEARANCE_PREFIX = 'vertep_appearance.v1.';
const LEGACY_KEYS = ['vertep_ui_version', 'vertep_theme', 'vertep_mc_theme'] as const;
const LEGACY_CONSUMED = 'vertep_appearance.v1.migrated';
const LEGACY_PALETTES = [
  'void', 'midnight-blue', 'synthwave', 'solarized-dark', 'catppuccin',
  'dracula', 'nord', 'vercel', 'retro-terminal', 'light', 'paper',
] as const;

function read(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}

function write(key: string, value: string): boolean {
  try { localStorage.setItem(key, value); return true; } catch { return false; }
}

function remove(key: string): void {
  try { localStorage.removeItem(key); } catch { /* browser storage blocked */ }
}

export function normalizePalette(value: unknown): UiPalette {
  return value === 'light' || value === 'paper' ? 'light' : 'void';
}

export function normalizeLayout(value: unknown): UiLayout {
  return value === 'glass' ? 'glass' : 'mc';
}

function decodeAppearance(raw: string | null): Appearance | null {
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (!value || typeof value !== 'object') return null;
    const candidate = value as Partial<Appearance>;
    if (!['mc', 'glass'].includes(candidate.layout ?? '') || !['void', 'light'].includes(candidate.palette ?? '')) return null;
    return { layout: normalizeLayout(candidate.layout), palette: normalizePalette(candidate.palette) };
  } catch {
    return null;
  }
}

/** Translate the old unscoped preferences once. Hidden palettes are preserved in CSS,
 * but only their light/dark family is selectable. Old UI versions always become MC.
 * V2's light/dark preference wins for explicitly selected v2/v3 sessions. */
function legacyAppearance(): Appearance {
  if (read(LEGACY_CONSUMED)) return DEFAULT_APPEARANCE;
  const previous = read('vertep_ui_version');
  const simple = read('vertep_theme');
  const palette = read('vertep_mc_theme');
  const hasMcPalette = (LEGACY_PALETTES as readonly unknown[]).includes(palette);
  if ((previous === 'v2' || previous === 'v3') && (simple === 'light' || simple === 'dark')) {
    return { layout: 'mc', palette: normalizePalette(simple) };
  }
  return { layout: 'mc', palette: normalizePalette(hasMcPalette ? palette : simple) };
}

/** The one appearance registry. Layout and palette are orthogonal; selecting either
 * cannot re-route or recreate a page. An account scope is set only from the verified
 * session API, never from a login form or an untrusted browser key.
 */
@Injectable({ providedIn: 'root' })
export class ThemeService {
  private readonly document = inject(DOCUMENT);
  private readonly appearance = signal<Appearance>(legacyAppearance());
  readonly palette = computed(() => this.appearance().palette);
  readonly layout = computed(() => this.appearance().layout);
  readonly dark = computed(() => this.palette() === 'void');

  private readonly darkSubject = new BehaviorSubject<boolean>(this.dark());
  private readonly memory = new Map<string, Appearance>();
  private account: string | null = null;
  private migrated = !!read(LEGACY_CONSUMED);

  /** Compatibility for retired shared V2 components, not another theme state. */
  get dark$() { return this.darkSubject.asObservable(); }
  get isDark(): boolean { return this.dark(); }

  constructor() {
    this.apply(this.appearance());
  }

  private key(account: string): string {
    return APPEARANCE_PREFIX + 'account.' + encodeURIComponent(account);
  }

  /** Anonymous setup/login never read another account's preference. Once a session
   * has been validated, migrate the browser's old unscoped preference at most once.
   * For blocked storage, the same isolation and switching work in memory. */
  setAccount(account: string | null): void {
    if (account === this.account) return;
    this.account = account;
    if (!account) {
      this.apply(this.migrated ? DEFAULT_APPEARANCE : legacyAppearance());
      return;
    }
    const key = this.key(account);
    const persisted = decodeAppearance(read(key));
    const saved = this.memory.get(account) ?? persisted;
    const migrate = !this.migrated && !read(LEGACY_CONSUMED);
    const next = saved ?? (migrate ? legacyAppearance() : DEFAULT_APPEARANCE);
    if (migrate) {
      this.migrated = true;
      // Do not allow this old device-wide choice to migrate into another account.
      // If storage is blocked, the in-memory migrated flag still isolates sessions.
      if (write(LEGACY_CONSUMED, '1')) LEGACY_KEYS.forEach(remove);
    }
    this.apply(next);
    this.persist(next);
  }

  toggle(): void { this.set(!this.isDark); }
  set(dark: boolean): void { this.setPalette(dark ? 'void' : 'light'); }

  setPalette(palette: UiPalette): void {
    this.select({ ...this.appearance(), palette: normalizePalette(palette) });
  }

  setLayout(layout: UiLayout): void {
    this.select({ ...this.appearance(), layout: normalizeLayout(layout) });
  }

  private select(next: Appearance): void {
    this.apply(next);
    this.persist(next);
  }

  private persist(next: Appearance): void {
    if (!this.account) return;
    this.memory.set(this.account, next);
    write(this.key(this.account), JSON.stringify(next));
  }

  private apply(next: Appearance): void {
    this.appearance.set(next);
    this.darkSubject.next(next.palette === 'void');
    this.document.documentElement.classList.toggle('dark', next.palette === 'void');
  }
}
