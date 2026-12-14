import { Component, computed, inject } from '@angular/core';
import { HealthComponent } from '../../health/health.component';
import { IntegrationsSectionComponent } from '../../settings/sections/integrations.section';
import { PolicyService } from '../../core/services/policy.service';

@Component({
  selector: 'app-mc-health',
  standalone: true,
  imports: [HealthComponent, IntegrationsSectionComponent],
  template: `
    <div class="space-y-6">
      <app-health />
      @if (isAdmin()) {
        <app-settings-integrations />
      }
    </div>
  `,
})
export class McHealthComponent {
  private readonly policy = inject(PolicyService);
  readonly isAdmin = computed(() => this.policy.userRole() === 'admin');
}
