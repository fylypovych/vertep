import { Component } from '@angular/core';

@Component({
  selector: 'app-mc-brands',
  standalone: true,
  template: `
    <div class="space-y-6">
      <h1 class="text-2xl font-semibold text-foreground">Бренди</h1>
      <div class="rounded-lg border border-border bg-card p-6 text-sm text-muted-foreground">
        MC-вигляд: керування брендами.
      </div>
    </div>
  `,
})
export class McBrandsComponent {}
