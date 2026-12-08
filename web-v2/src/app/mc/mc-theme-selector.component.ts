import { Component, inject } from '@angular/core';
import { McThemeService, McTheme } from './mc-theme.service';

interface ThemeOption { id: McTheme; label: string; dark: boolean; swatch: string; }

@Component({
  selector: 'app-mc-theme-selector',
  standalone: true,
  template: `
    <select class="bg-card border border-border rounded-md px-2 py-1 text-xs text-foreground"
            [value]="svc.theme()" (change)="onChange($event)">
      @for (t of themes; track t.id) {
        <option [value]="t.id">{{ t.label }}</option>
      }
    </select>
  `,
})
export class McThemeSelectorComponent {
  svc = inject(McThemeService);
  themes: ThemeOption[] = [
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
  onChange(e: Event): void {
    const v = (e.target as HTMLSelectElement).value as McTheme;
    this.svc.setTheme(v);
  }
}
