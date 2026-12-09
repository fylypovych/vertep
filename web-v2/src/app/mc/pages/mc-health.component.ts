import { Component } from '@angular/core';
import { HealthComponent } from '../../health/health.component';

@Component({
  selector: 'app-mc-health',
  standalone: true,
  imports: [HealthComponent],
  template: `<app-health />`,
})
export class McHealthComponent {}
