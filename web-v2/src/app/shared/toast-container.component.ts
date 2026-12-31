import { TPipe } from '../core/i18n/t.pipe';
import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { toSignal } from '@angular/core/rxjs-interop';
import { ToastService } from '../core/services/toast.service';

@Component({
  selector: 'app-toast-container',
  standalone: true,
  imports: [TPipe, CommonModule],
  template: `
    <!-- Below the header; the opaque base keeps translucent themes readable. -->
    <div class="fixed top-20 right-4 left-4 sm:left-auto sm:max-w-md z-50 space-y-2" role="status" aria-live="polite" aria-label="{{ 'Сповіщення' | t }}">
      @for (toast of toasts(); track toast.id) {
        <div class="rounded-lg" style="background-color: hsl(var(--surface-1, 0 0% 100%))">
        <div class="px-4 py-3 rounded-lg border shadow-lg text-sm font-medium"
             [class.bg-emerald-50]="toast.type === 'success'"
             [class.border-emerald-200]="toast.type === 'success'"
             [class.text-emerald-800]="toast.type === 'success'"
             [class.bg-red-50]="toast.type === 'error'"
             [class.border-red-200]="toast.type === 'error'"
             [class.text-red-800]="toast.type === 'error'"
             [class.bg-blue-50]="toast.type === 'info'"
             [class.border-blue-200]="toast.type === 'info'"
             [class.text-blue-800]="toast.type === 'info'">
          {{ (toast.message) | t }}
        </div>
        </div>
      }
    </div>
  `,
})
export class ToastContainerComponent {
  private toastService = inject(ToastService);
  readonly toasts = toSignal(this.toastService.toasts$, { initialValue: [] });
}
