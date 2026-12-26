import { Component, Directive, OnInit, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { SettingsApiService } from '../core/api/settings.api';
import { TPipe } from '../core/i18n/t.pipe';
import { NavigationStateService } from '../core/services/navigation-state.service';
import { PolicyService } from '../core/services/policy.service';
import { ToastService } from '../core/services/toast.service';

@Directive()
export abstract class LabConnectionController implements OnInit {
  readonly showPanelSettings = input(true);
  private readonly settingsApi = inject(SettingsApiService);
  private readonly toast = inject(ToastService);
  private readonly navState = inject(NavigationStateService);
  readonly policy = inject(PolicyService);
  readonly labPanelUrl = signal('');
  labConnected = signal(false);
  labCommand = signal('');

  ngOnInit(): void {
    if (this.showPanelSettings()) {
      this.settingsApi.labPanel().subscribe({
        next: (value) => {
          if (!this.labConnected()) this.labPanelUrl.set(value.url || '');
        },
        error: () => {},
      });
    }
    this.loadConnection();
  }

  loadConnection(): void {
    this.settingsApi.labConnection().subscribe({
      next: (value) => {
        this.labConnected.set(value.connected);
        if (value.connected) {
          this.labPanelUrl.set(value.panel_url || '');
          this.labCommand.set('');
          this.navState.refreshLab();
        }
      },
      error: () => {},
    });
  }

  saveLabPanel(): void {
    this.settingsApi.saveLabPanel(this.labPanelUrl().trim()).subscribe({
      next: (saved) => {
        this.labPanelUrl.set(saved.url || '');
        this.navState.refreshLab();
        // Refresh authoritative connection state after changing the panel address.
        this.loadConnection();
        this.toast.show('Збережено', 'success');
      },
      error: (err) => this.toast.show(err.message, 'error'),
    });
  }

  /** #491: a one-time command the LAB VM runs to connect itself (token + pinned CORE certificate). */
  connectLab(): void {
    this.settingsApi.labConnectionToken().subscribe({
      next: (issued) => this.labCommand.set(
        'curl -fL https://raw.githubusercontent.com/fylypovych/vertep/main/bootstrap-lab.sh -o vertep-bootstrap-lab.sh && '
        + `sudo VERTEP_CORE_URL=${window.location.origin} VERTEP_LAB_TOKEN=${issued.token} `
        + `VERTEP_CORE_PIN=${issued.core_certificate_sha256} bash ./vertep-bootstrap-lab.sh${this.showPanelSettings() ? '' : ' --connect-only'}`),
      error: (err) => this.toast.show(err.message, 'error'),
    });
  }

  disconnectLab(): void {
    this.settingsApi.labDisconnect().subscribe({
      next: () => {
        this.labConnected.set(false);
        this.labCommand.set('');
        this.labPanelUrl.set('');
        this.navState.refreshLab();
        this.toast.show('Збережено', 'success');
      },
      error: (err) => this.toast.show(err.message, 'error'),
    });
  }

}

@Component({
  selector: 'app-lab-connection',
  standalone: true,
  imports: [FormsModule, TPipe],
  template: `
  <div class="border border-slate-200 rounded-xl p-4 max-w-xl" [class.mt-4]="showPanelSettings()" data-testid="lab-panel">
    @if (showPanelSettings()) {
    <label class="block text-sm font-semibold mb-1" for="lab-panel-url">{{ 'Адреса панелі LAB' | t }}</label>
    <p class="text-xs text-slate-500 mb-2">{{ 'Необов’язково. Окрема лабораторія на своїй VM, наприклад https://10.10.10.20:8444. Після збереження адміністратор бачить пункт «Лабораторія» й входить у LAB через Vertep. Порожнє поле вимикає підключення.' | t }}</p>
    <div class="flex gap-2">
      <input id="lab-panel-url" type="url" class="grow px-2 py-1 border border-slate-200 rounded text-sm" placeholder="https://" [ngModel]="labPanelUrl()" (ngModelChange)="labPanelUrl.set($event)" [disabled]="!policy.can('update_settings').allowed" data-testid="lab-panel-url">
      <button type="button" class="px-3 py-1 bg-emerald-600 text-white rounded text-sm disabled:opacity-50" [disabled]="!policy.can('update_settings').allowed" (click)="saveLabPanel()" data-testid="lab-panel-save">{{ 'Зберегти' | t }}</button>
    </div>
    }
    <div class="space-y-2 text-sm" [class.mt-3]="showPanelSettings()" [class.pt-3]="showPanelSettings()" [class.border-t]="showPanelSettings()" data-testid="lab-connection">
      @if (labConnected()) {
        <p class="text-emerald-700" data-testid="lab-connected">✓ {{ 'Лабораторію підключено' | t }} · {{ labPanelUrl() }}</p>
        <button type="button" class="px-3 py-1 border border-red-300 text-red-700 rounded text-sm disabled:opacity-50" [disabled]="!policy.can('update_settings').allowed" (click)="disconnectLab()" data-testid="lab-disconnect">{{ 'Відключити лабораторію' | t }}</button>
      } @else {
        <p class="text-xs text-slate-500">{{ (showPanelSettings() ? 'Виконайте одноразову команду на окремій машині LAB.' : 'Виконайте одноразову команду на машині, де вже встановлено LAB. Вона підключить LAB до Vertep і перезапустить її панель та службу керування.') | t }}</p>
        <button type="button" class="px-3 py-1 bg-emerald-600 text-white rounded text-sm disabled:opacity-50" [disabled]="!policy.can('update_settings').allowed" (click)="connectLab()" data-testid="lab-connect">{{ 'Підключити лабораторію' | t }}</button>
        @if (labCommand()) {
          <pre class="whitespace-pre-wrap break-all bg-slate-50 border border-slate-200 rounded p-2 text-xs select-all" data-testid="lab-connect-command">{{ labCommand() }}</pre>
          <button type="button" class="px-3 py-1 border border-emerald-600 text-emerald-700 hover:bg-emerald-50 rounded text-sm cursor-pointer" (click)="loadConnection()">{{ 'Перевірити підключення LAB' | t }}</button>
        }
      }
    </div>
  </div>
`,
})
export class LabConnectionComponent extends LabConnectionController {}
