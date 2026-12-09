import { Component } from '@angular/core';
import { WorkersComponent } from '../../workers/workers.component';

@Component({
  selector: 'app-mc-workers',
  standalone: true,
  imports: [WorkersComponent],
  template: `<app-workers />`,
})
export class McWorkersComponent {}
