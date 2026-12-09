import { Component } from '@angular/core';
import { SettingsComponent } from '../../settings/settings.component';

@Component({
  selector: 'app-mc-settings',
  standalone: true,
  imports: [SettingsComponent],
  template: `<app-settings [showSectionNavigation]="true" />`,
})
export class McSettingsComponent {}
