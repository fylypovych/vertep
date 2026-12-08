import { Component } from '@angular/core';

@Component({
  selector: 'app-mc-published',
  standalone: true,
  template: `
    <div class="space-y-6">
      <h1 class="text-2xl font-semibold text-foreground">Опубліковано</h1>
      <div class="rounded-lg border border-border bg-card p-6 text-sm text-muted-foreground">
        MC-вигляд: опубліковані матеріали.
      </div>
    </div>
  `,
})
export class McPublishedComponent {}
