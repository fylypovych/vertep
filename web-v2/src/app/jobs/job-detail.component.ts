import { Component } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterModule } from '@angular/router';
import { TPipe } from '../core/i18n/t.pipe';
import { VertepDatePipe } from '../shared/vertep-date.pipe';
import { JobDetailController } from './job-detail.controller';

@Component({
  selector: 'app-job-detail',
  standalone: true,
  imports: [TPipe, CommonModule, FormsModule, RouterModule, VertepDatePipe],
  templateUrl: './job-detail.component.html',
})
export class JobDetailComponent extends JobDetailController {}
