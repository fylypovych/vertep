import { Component } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { TPipe } from '../../core/i18n/t.pipe';
import { LabConnectionController } from '../../lab/lab-connection.component';

@Component({
  selector: 'app-mc-lab-connection',
  standalone: true,
  imports: [FormsModule, TPipe],
  templateUrl: './lab-connection.component.html',
})
export class McLabConnectionComponent extends LabConnectionController {}
