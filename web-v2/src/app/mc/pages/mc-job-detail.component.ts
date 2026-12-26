import { Component } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';
import { JobDetailController } from '../../jobs/job-detail.controller';

@Component({
  selector: 'app-mc-job-detail',
  imports: [TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe],
  templateUrl: './mc-job-detail.component.html',
  styles: [`
    :host { display: block; min-width: 0; overflow-wrap: anywhere; }
    .mc-job-header { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); align-items: start; gap: .75rem; }
    .mc-job-header > * { min-width: 0; }
    .mc-job-header h1 { margin: 0; }
    .mc-job-control { display: flex; flex-wrap: wrap; gap: .45rem; justify-content: flex-end; }
    :where(a, button, input, select, textarea):focus-visible { outline: 2px solid currentColor; outline-offset: 3px; }
    pre { max-width: 100%; overflow: auto; }
    @media (max-width: 700px) {
      .mc-job-header { grid-template-columns: minmax(0, 1fr); }
      .mc-job-control { justify-content: flex-start; }
    }
  `],
})
export class McJobDetailComponent extends JobDetailController {
  stageSummary(): { done: number; total: number } | null {
    if (!this.job()) return null;
    const stages = this.timelineStages();
    return stages.length ? { done: stages.filter(stage => stage.status === 'READY').length, total: stages.length } : null;
  }
}
