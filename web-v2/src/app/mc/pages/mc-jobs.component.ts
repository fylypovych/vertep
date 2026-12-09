import { Component } from '@angular/core';
import { JobsComponent } from '../../jobs/jobs.component';

@Component({
  selector: 'app-mc-jobs',
  standalone: true,
  imports: [JobsComponent],
  template: `<app-jobs />`,
})
export class McJobsComponent {}
