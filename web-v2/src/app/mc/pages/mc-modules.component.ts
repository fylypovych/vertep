import { Component } from '@angular/core';
import { ModuleManagementComponent } from '../../modules/module-management.component';

@Component({
  selector: 'app-mc-modules',
  standalone: true,
  imports: [ModuleManagementComponent],
  template: `<app-module-management />`,
})
export class McModulesComponent {}
