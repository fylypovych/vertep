import { NgTemplateOutlet } from '@angular/common';
import { Component, OnInit, inject } from '@angular/core';
import { RouterLink } from '@angular/router';
import { TPipe } from '../../core/i18n/t.pipe';
import { PolicyService } from '../../core/services/policy.service';
import { QueueController } from '../../jobs/queue.controller';
import { VertepDatePipe } from '../../shared/vertep-date.pipe';

const TASK_LABELS = new Map([
  ['image', 'Генерація зображення'], ['video', 'Генерація відео'],
  ['script', 'Сценарій'], ['storyboard', 'Розкадрування'], ['text', 'Генерація тексту'],
  ['voice', 'Синтез голосу'], ['publish', 'Публікація'], ['assembly', 'Монтаж'],
]);

@Component({
  selector: 'app-mc-queue',
  imports: [NgTemplateOutlet, RouterLink, TPipe, VertepDatePipe],
  providers: [QueueController],
  templateUrl: './mc-queue.component.html',
  styles: [`
    :host { display: block; min-width: 0; }
    .queue-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 8.5rem), 1fr)); gap: .6rem; }
    .queue-metrics a { display: grid; min-width: 0; gap: .4rem; border-radius: .75rem; padding: 1rem; text-decoration:none; }
    .queue-metrics a strong { font-size: 1.65rem; line-height:1.2; }
    .queue-metrics a span { font-size:.8rem; color:var(--color-muted-foreground, inherit); }
    .queue-records { display: grid; gap: .5rem; }
    .queue-record { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: .5rem; min-width: 0; }
    .queue-record > :first-child { min-width: 0; overflow-wrap: anywhere; }
    :where(a, button):focus-visible { outline: 2px solid currentColor; outline-offset: 3px; }
  `],
})
export class McQueueComponent implements OnInit {
  readonly queue = inject(QueueController);
  readonly policy = inject(PolicyService);

  ngOnInit(): void { this.queue.start(); }

  taskLabel(kind: string): string { return TASK_LABELS.get(kind) ?? 'Тип завдання невідомий'; }

  retry(taskId: string): void {
    if (this.policy.can('retry_job').allowed) this.queue.retryTask(taskId);
  }
}
