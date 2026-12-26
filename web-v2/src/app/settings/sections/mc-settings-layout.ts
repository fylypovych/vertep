/** Shared MC presentation for reused Settings forms. The default v2/v3 markup is unchanged. */
export type SettingsSectionLayout = 'default' | 'mc';

export const MC_SETTINGS_LAYOUT = `
  :host([data-settings-layout="mc"]) {
    display: block;
    min-inline-size: 0;
  }
  :host([data-settings-layout="mc"]) .mc-settings-surface {
    padding: clamp(.85rem, 2vw, 1.25rem);
    border: 1px solid hsl(var(--border));
    border-radius: var(--vertep-surface-radius, .75rem);
    color: hsl(var(--foreground));
    background: hsl(var(--card));
  }
  :host([data-settings-layout="mc"]) .mc-settings-surface h3 {
    color: hsl(var(--foreground));
    font-size: 1rem;
    line-height: 1.35;
    letter-spacing: -.015em;
  }
  :host([data-settings-layout="mc"]) .mc-settings-subcard {
    min-inline-size: 0;
    padding: .8rem;
    border: 1px solid hsl(var(--border));
    border-radius: .6rem;
    background: hsl(var(--surface-2));
  }
  :host([data-settings-layout="mc"]) .mc-settings-adaptive-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
    gap: .75rem;
  }
  :host([data-settings-layout="mc"]) :is(input:not([type="checkbox"]):not([type="radio"]), select, textarea) {
    max-inline-size: 100%;
    color: hsl(var(--foreground));
    background: hsl(var(--background));
    border: 1px solid hsl(var(--input));
    border-radius: .4rem;
  }
  :host([data-settings-layout="mc"]) :is(input, select, textarea, button, a):focus-visible {
    outline: 2px solid hsl(var(--ring));
    outline-offset: 2px;
  }
  :host([data-settings-layout="mc"]) .mc-settings-scroll {
    overflow-x: auto;
  }
  :host([data-settings-layout="mc"]) .mc-settings-scroll table {
    min-inline-size: 30rem;
  }
  .mc-settings-status-ok { background-color: hsl(var(--success) / .12); }
  .mc-settings-status-warn { background-color: hsl(var(--warning) / .12); }
  .mc-settings-status-error { background-color: hsl(var(--destructive) / .12); }
  :host([data-settings-layout="mc"]) .mc-settings-detail {
    overflow-wrap: anywhere;
  }
  :host([data-settings-layout="mc"]) .mc-settings-inline-actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: .45rem .7rem;
  }
  @media (max-width: 640px) {
    :host([data-settings-layout="mc"]) .mc-settings-subcard {
      padding: .65rem;
    }
  }
`;
