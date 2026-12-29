import { ChangeDetectionStrategy, Component, EventEmitter, inject, Input, OnInit, Output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { SettingsApiService, VoiceOption } from '../core/api/settings.api';
import { TPipe } from '../core/i18n/t.pipe';
import { CharacterVoice } from '../core/models/domain';

/** Gender and voice of a character; with no voice chosen the Characters module picks a free one. */
@Component({
  selector: 'app-character-voice',
  standalone: true,
  imports: [FormsModule, TPipe],
  changeDetection: ChangeDetectionStrategy.Default,
  styles: [':host { display: contents }'],
  template: `
    <label class="block text-sm font-medium">{{ 'Стать' | t }}
      <select [ngModel]="voice.gender ?? ''" (ngModelChange)="setGender($event)" data-testid="character-gender" [class]="field">
        <option value="">{{ 'Не вказано' | t }}</option>
        <option value="male">{{ 'Чоловіча' | t }}</option>
        <option value="female">{{ 'Жіноча' | t }}</option>
      </select>
    </label>
    <label class="block text-sm font-medium">{{ 'Голос' | t }}
      <select [ngModel]="voice.voice ?? ''" (ngModelChange)="setVoice($event)" data-testid="character-voice" [class]="field">
        <option value="">{{ (voice.gender ? 'Автоматично за статтю' : 'Не вибрано') | t }}</option>
        @if (voice.voice && !listed(voice.voice)) { <option [value]="voice.voice">{{ voice.voice }}</option> }
        @for (item of options(); track item.id) { <option [value]="item.id">{{ item.name }}</option> }
      </select>
      @if (unavailable()) { <span class="text-xs text-muted-foreground">{{ 'Список голосів недоступний' | t }}</span> }
    </label>
  `,
})
export class CharacterVoiceComponent implements OnInit {
  @Input({ required: true }) voice!: CharacterVoice;
  @Output() readonly voiceChange = new EventEmitter<CharacterVoice>();
  readonly field = 'mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-sm font-normal text-foreground';
  readonly unavailable = signal(false);
  private readonly voices = signal<VoiceOption[]>([]);
  private readonly settings = inject(SettingsApiService);

  ngOnInit(): void {
    this.settings.voices().subscribe({
      next: catalog => this.voices.set((catalog.voices || []).filter(item => item.gender)),
      error: () => this.unavailable.set(true),
    });
  }

  options(): VoiceOption[] {
    return this.voices().filter(item => !this.voice.gender || item.gender === this.voice.gender);
  }

  listed(id: string): boolean { return this.options().some(item => item.id === id); }

  setGender(gender: CharacterVoice['gender']): void {
    this.voiceChange.emit(gender
      ? { ...this.voice, gender, provider: 'holos', language: 'uk', model: undefined, voice: '' }
      : { ...this.voice, gender: undefined });
  }

  setVoice(id: string): void {
    const gender = this.voices().find(item => item.id === id)?.gender;
    this.voiceChange.emit(gender
      ? { ...this.voice, gender, provider: id.startsWith('holos-') ? 'holos' : 'piper', language: 'uk', model: undefined, voice: id }
      : { ...this.voice, voice: id });
  }
}
