import { Component } from '@angular/core';
import { ProfileComponent } from '../../profile/profile.component';

@Component({
  selector: 'app-mc-profile',
  standalone: true,
  imports: [ProfileComponent],
  template: `<app-profile />`,
})
export class McProfileComponent {}
