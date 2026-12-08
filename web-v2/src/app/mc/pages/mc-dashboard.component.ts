import { Component } from '@angular/core';
import { RouterLink } from '@angular/router';

@Component({
  selector: 'app-mc-dashboard',
  standalone: true,
  imports: [RouterLink],
  template: `
    <div class="space-y-6">
      <h1 class="text-2xl font-semibold text-foreground">Дашборд</h1>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="rounded-lg border border-border bg-card p-4 shadow-sm">
          <div class="text-xs text-muted-foreground">Завдання</div>
          <div class="text-2xl font-bold text-foreground mt-1">—</div>
        </div>
        <div class="rounded-lg border border-border bg-card p-4 shadow-sm">
          <div class="text-xs text-muted-foreground">Вузли</div>
          <div class="text-2xl font-bold text-foreground mt-1">—</div>
        </div>
        <div class="rounded-lg border border-border bg-card p-4 shadow-sm">
          <div class="text-xs text-muted-foreground">Модулі</div>
          <div class="text-2xl font-bold text-foreground mt-1">—</div>
        </div>
      </div>
      <p class="text-sm text-muted-foreground">MC-вигляд: міграція сторінок у процесі.</p>
    </div>
  `,
})
export class McDashboardComponent {}
