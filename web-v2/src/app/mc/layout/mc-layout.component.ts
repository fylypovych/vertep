import { Component, inject } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { McThemeService } from '../mc-theme.service';

@Component({
  selector: 'app-mc-layout',
  standalone: true,
  imports: [RouterOutlet],
  template: `<div class="min-h-screen bg-background text-foreground font-sans"><router-outlet /></div>`,
})
export class McLayoutComponent {
  constructor() { inject(McThemeService); }
}
