import { ChangeDetectionStrategy, Component, Input, OnChanges, SimpleChanges, inject } from '@angular/core';
import { I18nService } from '../../core/i18n/i18n.service';
import { CommonModule } from '@angular/common';
import { TPipe } from '../../core/i18n/t.pipe';

export interface ProfileStat {
  label: string;
  value: string;
}

export interface ProfileBadge {
  label: string;
  tone?: 'emerald' | 'coral' | 'sky' | 'amber' | 'slate';
}

/**
 * Paper Dashboard two-column profile pattern adapted across Vertep entities
 * (Users and Characters): identity card on the left, structured editing forms on the right.
 */
@Component({
  selector: 'app-mc-entity-profile',
  standalone: true,
  imports: [CommonModule, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-3 items-start" [attr.data-testid]="testId || 'v3-entity-profile'">
      <!-- Left column: Identity card + optional extra block -->
      <div class="lg:col-span-4 space-y-3">
        <article class="rounded-xl border border-border bg-card overflow-hidden" data-testid="v3-profile-identity-card">
          <div class="h-16 w-full relative"
               [style.background]="coverGradient">
            @if (statusLabel) {
              <span class="absolute top-3 right-3 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-card shadow-xs"
                    [style.color]="statusTone === 'ok' ? 'hsl(var(--primary))' : statusTone === 'warn' ? 'var(--mc-text-warning)' : 'hsl(var(--muted-foreground))'"
                    data-testid="v3-profile-status">
                <span class="w-1.5 h-1.5 rounded-full"
                      [style.background-color]="statusTone === 'ok' ? 'hsl(var(--primary))' : statusTone === 'warn' ? 'var(--mc-text-warning)' : 'hsl(var(--muted-foreground))'"></span>
                {{ statusLabel | t }}
              </span>
            }
          </div>

          <div class="px-5 pb-5 text-center -mt-8 relative">
            <div class="w-16 h-16 mx-auto rounded-full border-4 border-border shadow-sm overflow-hidden flex items-center justify-center text-2xl font-bold select-none"
                 style="background-color: hsl(var(--accent)); color: hsl(var(--primary))">
              @if (avatarUrl && !avatarFailed) {
                <img [src]="avatarUrl" [alt]="displayName" (error)="avatarFailed = true"
                     class="w-full h-full object-cover" data-testid="v3-profile-avatar-img">
              } @else {
                <span data-testid="v3-profile-avatar-initials">{{ computedInitials }}</span>
              }
            </div>

            <h2 class="text-lg font-semibold mt-3 leading-snug break-words" style="color: hsl(var(--foreground))" data-testid="v3-profile-title">
              {{ displayName | t }}
            </h2>
            @if (subtitle) {
              <p class="text-xs font-mono mt-0.5 break-all" style="color: hsl(var(--muted-foreground))" data-testid="v3-profile-subtitle">{{ subtitle }}</p>
            }

            @if (badges.length) {
              <div class="flex flex-wrap justify-center gap-1.5 mt-3">
                @for (badge of badges; track badge.label) {
                  <span class="px-2.5 py-0.5 rounded-full text-xs font-medium" [style]="badgeStyle(badge.tone)">
                    {{ badge.label | t }}
                  </span>
                }
              </div>
            }

            @if (description) {
              <p class="text-xs leading-relaxed mt-3 px-2" style="color: hsl(var(--muted-foreground))">{{ description | t }}</p>
            }
          </div>

          @if (stats.length) {
            <div class="border-t px-4 py-3.5 grid gap-2 text-center"
                 [style.border-color]="'hsl(var(--border))'"
                 [style.grid-template-columns]="'repeat(' + stats.length + ', minmax(0, 1fr))'"
                 data-testid="v3-profile-stats">
              @for (stat of stats; track stat.label) {
                <div class="min-w-0">
                  <div class="text-sm font-semibold truncate" style="color: hsl(var(--foreground))">{{ stat.value | t }}</div>
                  <div class="text-[11px] truncate mt-0.5" style="color: hsl(var(--muted-foreground))">{{ stat.label | t }}</div>
                </div>
              }
            </div>
          }
        </article>

        <ng-content select="[profile-left-extra]"></ng-content>
      </div>

      <!-- Right column: Forms and editable sections -->
      <div class="lg:col-span-8 space-y-3 min-w-0">
        <ng-content></ng-content>
      </div>
    </div>
  `,
})
export class McEntityProfileComponent implements OnChanges {
  @Input({ required: true }) displayName!: string;
  @Input() subtitle = '';
  @Input() description = '';
  @Input() avatarUrl: string | null = null;
  @Input() initials = '';
  @Input() statusLabel = '';
  @Input() statusTone: 'ok' | 'warn' | 'muted' = 'ok';
  @Input() accent: 'emerald' | 'coral' | 'sky' = 'emerald';
  @Input() badges: ProfileBadge[] = [];
  @Input() stats: ProfileStat[] = [];
  @Input() testId = '';

  avatarFailed = false;
  private readonly i18n = inject(I18nService);

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['avatarUrl']) this.avatarFailed = false;
  }

  get computedInitials(): string {
    if (this.initials) return this.initials.slice(0, 2).toUpperCase();
    const parts = (this.i18n.t(this.displayName || '') || 'V').trim().split(/\s+/);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    return (parts[0]?.slice(0, 2) || 'V').toUpperCase();
  }

  get coverGradient(): string {
    if (this.accent === 'coral') {
      return 'linear-gradient(135deg, hsl(var(--card)), hsl(var(--primary) / 0.20))';
    }
    if (this.accent === 'sky') {
      return 'linear-gradient(135deg, hsl(var(--card)), hsl(var(--primary) / 0.20))';
    }
    return 'linear-gradient(135deg, hsl(var(--card)), hsl(var(--primary) / 0.20))';
  }

  badgeStyle(tone?: ProfileBadge['tone']): Record<string, string> {
    switch (tone) {
      case 'coral':   return { backgroundColor: 'hsl(var(--warning) / 0.14)',  color: 'var(--mc-text-warning)' };
      case 'sky':     return { backgroundColor: 'hsl(var(--info) / 0.14)',    color: 'var(--mc-text-info)' };
      case 'amber':   return { backgroundColor: 'hsl(var(--warning) / 0.14)',  color: 'var(--mc-text-warning)' };
      case 'slate':   return { backgroundColor: 'hsl(var(--secondary))',               color: 'hsl(var(--muted-foreground))' };
      default:        return { backgroundColor: 'hsl(var(--accent))', color: 'hsl(var(--accent-foreground))' };
    }
  }
}
