import { LitElement, html, css, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { classMap } from 'lit/directives/class-map.js';
import { languageOf, type Language, type Words } from '../language/languages';
import { settings } from './configurator/names';
import { copiedChecklist, recommend, type SettingRow } from './configurator/recommendation';
import { WIZARD_STEPS, type Answers, type Extra, type IconId, type WizardStep } from './configurator/steps';
import { interfaceTexts as texts, selectedExtras, stepOf } from './configurator/texts';

const REQUIRED_STEP_IDS = WIZARD_STEPS.flatMap(s => (s.multiSelect ? [] : [s.id]));

@customElement('bt-configurator')
export class BtConfigurator extends LitElement {
  static styles = css`
    :host {
      display: block;
      container-type: inline-size;
      font-family: var(--__sl-font, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif);
      --_surface: var(--sl-color-gray-6, #1c2029);
      --_surface-elevated: var(--sl-color-black, #12151c);
      --_border: var(--sl-color-gray-5, #2f3545);
      --_border-strong: var(--sl-color-gray-4, #4b5368);
      --_text-strong: var(--sl-color-white, #f8fafc);
      --_text-body: var(--sl-color-text, #cbd5e1);
      --_text-muted: var(--sl-color-gray-3, #94a3b8);
      --_accent: var(--sl-color-accent, #3b82f6);
      --_accent-high: var(--sl-color-text-accent, #93c5fd);
      --_accent-low: var(--sl-color-accent-low, rgba(59, 130, 246, 0.16));
      --_green: var(--sl-color-green, #22c55e);
      --_green-high: var(--sl-color-green-high, #86efac);
      --_green-low: var(--sl-color-green-low, rgba(34, 197, 94, 0.16));
      --_orange: var(--sl-color-orange, #f59e0b);
      --_orange-high: var(--sl-color-orange-high, #fcd34d);
      --_orange-low: var(--sl-color-orange-low, rgba(245, 158, 11, 0.16));
      --_code-bg: var(--sl-color-bg-inline-code, rgba(148, 163, 184, 0.18));
    }

    *,
    *::before,
    *::after {
      box-sizing: border-box;
    }

    button {
      font: inherit;
      color: inherit;
    }

    code {
      font-family: var(--__sl-font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
      font-size: 0.85em;
      background: var(--_code-bg);
      padding: 0.12rem 0.38rem;
      border-radius: 0.3rem;
    }

    a {
      color: var(--_accent-high);
      text-decoration: underline;
      text-underline-offset: 0.18em;
    }

    a:hover {
      color: var(--_text-strong);
    }

    :where(button, a):focus-visible {
      outline: 3px solid var(--_accent);
      outline-offset: 3px;
    }

    .shell {
      background: var(--_surface);
      border: 1px solid var(--_border);
      border-radius: 1rem;
      padding: 1.5rem;
      margin: 1.5rem 0;
      color: var(--_text-body);
    }

    @container (min-width: 36rem) {
      .shell {
        padding: 2rem;
      }
    }

    /* Header progress + clickable step pills */
    .wizard-top {
      margin-bottom: 1.5rem;
    }

    .progress-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      margin-bottom: 0.55rem;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--_text-muted);
    }

    .progress-status {
      color: var(--_accent-high);
    }

    progress.wizard-progress {
      appearance: none;
      border: 0 solid;
      overflow: clip;
      display: block;
      inline-size: 100%;
      block-size: 0.45rem;
      border-radius: 999px;
      background: var(--_surface-elevated);
      margin-bottom: 1rem;
    }

    progress.wizard-progress::-webkit-progress-bar {
      background: transparent;
    }

    progress.wizard-progress::-webkit-progress-value {
      background: var(--_accent);
      border-radius: 999px;
      @media (prefers-reduced-motion: no-preference) {
        transition: inline-size 0.25s ease-out;
      }
    }

    progress.wizard-progress::-moz-progress-bar {
      background: var(--_accent);
      border-radius: 999px;
    }

    .stepper {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem;
    }

    .step-pill {
      appearance: none;
      background: var(--_surface-elevated);
      border: 1px solid var(--_border);
      border-radius: 999px;
      padding: 0.35rem 0.72rem;
      min-block-size: 2rem;
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--_text-muted);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 0.38rem;
    }

    .step-pill:hover:not(:disabled) {
      border-color: var(--_accent);
      color: var(--_text-strong);
    }

    .step-pill.answered {
      color: var(--_text-strong);
      border-color: var(--_border-strong);
    }

    .step-pill.current {
      background: var(--_accent-low);
      border-color: var(--_accent);
      color: var(--_text-strong);
    }

    .step-pill:disabled {
      opacity: 0.45;
      cursor: not-allowed;
    }

    .step-num {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      inline-size: 1.15rem;
      block-size: 1.15rem;
      border-radius: 999px;
      font-size: 0.7rem;
      background: var(--_surface);
      color: var(--_text-muted);
    }

    .step-pill.answered .step-num {
      background: var(--_green-low);
      color: var(--_green-high);
    }

    .step-pill.current .step-num {
      background: var(--_accent);
      color: #ffffff;
    }

    /* Step question & option grid */
    .step-panel {
      @media (prefers-reduced-motion: no-preference) {
        animation: panel-enter 0.2s ease-out;
      }
    }

    @keyframes panel-enter {
      from {
        opacity: 0;
        translate: 0 6px;
      }
      to {
        opacity: 1;
        translate: 0 0;
      }
    }

    .step-heading {
      font-size: 1.35rem;
      font-weight: 700;
      line-height: 1.25;
      color: var(--_text-strong);
      margin: 0 0 0.45rem 0;
    }

    .step-heading:focus {
      outline: none;
    }

    .step-subtitle {
      font-size: 0.92rem;
      line-height: 1.5;
      color: var(--_text-muted);
      margin: 0 0 1.25rem 0;
    }

    .options-grid {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: 0.75rem;
    }

    @container (min-width: 34rem) {
      .options-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
    }

    .option-card {
      appearance: none;
      background: var(--_surface-elevated);
      border: 1.5px solid var(--_border);
      border-radius: 0.85rem;
      padding: 1rem 1.05rem;
      min-block-size: 3.5rem;
      cursor: pointer;
      display: flex;
      flex-direction: column;
      align-items: stretch;
      text-align: left;
      gap: 0.45rem;
      @media (prefers-reduced-motion: no-preference) {
        transition: border-color 0.16s ease, background-color 0.16s ease, translate 0.16s ease;
      }
    }

    .option-card:hover {
      border-color: var(--_accent);
      @media (prefers-reduced-motion: no-preference) {
        translate: 0 -1px;
      }
    }

    .option-card:active {
      @media (prefers-reduced-motion: no-preference) {
        translate: 0 0;
      }
    }

    .option-card.selected {
      background: var(--_accent-low);
      border-color: var(--_accent);
    }

    .option-top {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 0.6rem;
    }

    .option-title-wrap {
      display: flex;
      align-items: center;
      gap: 0.6rem;
      min-width: 0;
    }

    .option-icon {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      inline-size: 2rem;
      block-size: 2rem;
      border-radius: 0.55rem;
      background: var(--_surface);
      color: var(--_accent-high);
      border: 1px solid var(--_border);
    }

    .option-card.selected .option-icon {
      background: var(--_accent);
      color: #ffffff;
      border-color: var(--_accent);
    }

    .option-title {
      min-width: 0;
      overflow-wrap: break-word;
      hyphens: auto;
      font-weight: 650;
      font-size: 0.96rem;
      line-height: 1.3;
      color: var(--_text-strong);
    }

    .option-meta {
      display: flex;
      align-items: center;
      gap: 0.4rem;
      flex-shrink: 0;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      padding: 0.14rem 0.48rem;
      border-radius: 999px;
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.01em;
      background: var(--_green-low);
      color: var(--_green-high);
      white-space: nowrap;
    }

    .check-indicator {
      inline-size: 1.25rem;
      block-size: 1.25rem;
      border-radius: 0.35rem;
      border: 1.5px solid var(--_border-strong);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      color: transparent;
      flex-shrink: 0;
    }

    .check-indicator.radio {
      border-radius: 999px;
    }

    .option-card.selected .check-indicator {
      background: var(--_accent);
      border-color: var(--_accent);
      color: #ffffff;
    }

    .option-desc {
      font-size: 0.84rem;
      line-height: 1.45;
      color: var(--_text-muted);
    }

    .option-card.selected .option-desc {
      color: var(--_text-body);
    }

    /* Footer nav */
    .nav-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.75rem;
      margin-top: 1.5rem;
      padding-top: 1.15rem;
      border-top: 1px solid var(--_border);
    }

    .nav-actions {
      display: flex;
      align-items: center;
      gap: 0.6rem;
      flex-wrap: wrap;
    }

    .btn {
      appearance: none;
      padding: 0.6rem 1.05rem;
      min-block-size: 2.6rem;
      border-radius: 0.65rem;
      font-weight: 600;
      font-size: 0.9rem;
      cursor: pointer;
      border: 1px solid var(--_border-strong);
      background: var(--_surface-elevated);
      color: var(--_text-strong);
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      white-space: nowrap;
    }

    .btn:hover:not(:disabled) {
      border-color: var(--_accent);
    }

    .btn:disabled {
      opacity: 0.42;
      cursor: not-allowed;
    }

    .btn-primary {
      background: var(--_accent);
      border-color: var(--_accent);
      color: #ffffff;
    }

    .btn-primary:hover:not(:disabled) {
      filter: brightness(1.08);
    }

    /* Results view */
    .summary-chips {
      display: flex;
      flex-wrap: wrap;
      gap: 0.45rem;
      margin-bottom: 1.25rem;
    }

    .summary-chip {
      appearance: none;
      background: var(--_surface-elevated);
      border: 1px solid var(--_border);
      border-radius: 0.55rem;
      padding: 0.32rem 0.62rem;
      min-block-size: 1.95rem;
      font-size: 0.78rem;
      color: var(--_text-body);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
    }

    .summary-chip:hover {
      border-color: var(--_accent);
      color: var(--_text-strong);
    }

    .summary-chip strong {
      color: var(--_text-strong);
    }

    .verdict-card {
      background: var(--_surface-elevated);
      border: 1.5px solid var(--_accent);
      border-radius: 0.9rem;
      padding: 1.25rem;
      margin-bottom: 1.15rem;
    }

    .verdict-grid {
      display: grid;
      grid-template-columns: 1fr;
      gap: 0.85rem;
      margin-bottom: 1rem;
    }

    @container (min-width: 34rem) {
      .verdict-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
    }

    .verdict-box {
      background: var(--_surface);
      border: 1px solid var(--_border);
      border-radius: 0.7rem;
      padding: 0.85rem 1rem;
    }

    .verdict-eyebrow {
      font-size: 0.74rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--_text-muted);
      margin-bottom: 0.25rem;
    }

    .verdict-value {
      font-size: 1.02rem;
      font-weight: 750;
      color: var(--_text-strong);
      line-height: 1.3;
    }

    .verdict-alt {
      margin-top: 0.35rem;
      font-size: 0.8rem;
      color: var(--_text-muted);
    }

    .why-text {
      margin: 0 0 1rem 0;
      font-size: 0.92rem;
      line-height: 1.55;
      color: var(--_text-body);
    }

    /* Benchmark bars */
    .bench-box {
      border-top: 1px solid var(--_border);
      padding-top: 0.9rem;
    }

    .bench-header {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-bottom: 0.65rem;
    }

    .bench-title {
      font-size: 0.82rem;
      font-weight: 700;
      color: var(--_text-strong);
    }

    .bench-caption {
      font-size: 0.76rem;
      color: var(--_text-muted);
    }

    .bench-bars {
      display: grid;
      grid-template-columns: 1fr;
      gap: 0.55rem;
    }

    @container (min-width: 34rem) {
      .bench-bars {
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 0.85rem;
      }
    }

    .bench-metric {
      display: flex;
      flex-direction: column;
      gap: 0.28rem;
    }

    .bench-metric-label {
      display: flex;
      justify-content: space-between;
      font-size: 0.78rem;
      color: var(--_text-body);
    }

    .bench-metric-label strong {
      color: var(--_text-strong);
    }

    progress.metric-bar {
      appearance: none;
      border: 0 solid;
      overflow: clip;
      inline-size: 100%;
      block-size: 0.42rem;
      border-radius: 999px;
      background: var(--_surface);
    }

    progress.metric-bar::-webkit-progress-bar {
      background: transparent;
    }

    progress.metric-bar::-webkit-progress-value {
      background: var(--_green);
      border-radius: 999px;
    }

    progress.metric-bar::-moz-progress-bar {
      background: var(--_green);
      border-radius: 999px;
    }

    /* Screen 1 & Screen 2 setting cards */
    .settings-card {
      background: var(--_surface-elevated);
      border: 1px solid var(--_border);
      border-radius: 0.9rem;
      padding: 1.25rem;
      margin-bottom: 1.15rem;
    }

    .card-heading {
      margin: 0 0 0.25rem 0;
      font-size: 1.08rem;
      font-weight: 700;
      color: var(--_text-strong);
      display: flex;
      align-items: center;
      gap: 0.5rem;
    }

    .card-subheading {
      margin: 0 0 0.9rem 0;
      font-size: 0.83rem;
      color: var(--_text-muted);
    }

    .setting-list {
      display: flex;
      flex-direction: column;
    }

    .setting-row {
      display: grid;
      grid-template-columns: 1fr;
      gap: 0.35rem;
      padding: 0.78rem 0;
      border-top: 1px solid var(--_border);
    }

    @container (min-width: 34rem) {
      .setting-row {
        grid-template-columns: minmax(0, 1fr) fit-content(60%);
        align-items: start;
        gap: 1rem;
      }
    }

    .setting-field {
      font-size: 0.9rem;
      font-weight: 600;
      color: var(--_text-strong);
      line-height: 1.35;
    }

    .setting-hint {
      font-size: 0.8rem;
      color: var(--_text-muted);
      line-height: 1.45;
      margin-top: 0.18rem;
    }

    .setting-pill {
      justify-self: start;
      display: inline-flex;
      align-items: center;
      padding: 0.26rem 0.65rem;
      border-radius: 0.45rem;
      font-size: 0.84rem;
      font-weight: 700;
      background: var(--_surface);
      border: 1px solid var(--_border-strong);
      color: var(--_text-strong);
    }

    @container (min-width: 34rem) {
      .setting-pill {
        justify-self: end;
        text-align: right;
      }
    }

    .setting-pill.highlight {
      background: var(--_accent-low);
      border-color: var(--_accent);
    }

    .checklist {
      margin: 0.5rem 0 0 0;
      padding-left: 1.2rem;
      display: flex;
      flex-direction: column;
      gap: 0.6rem;
    }

    .checklist li {
      font-size: 0.88rem;
      line-height: 1.5;
      color: var(--_text-body);
    }

    .checklist li strong {
      color: var(--_text-strong);
    }

    .copy-status {
      font-size: 0.84rem;
      font-weight: 600;
      color: var(--_green-high);
      min-inline-size: 1rem;
    }

    @media (pointer: coarse) {
      .step-pill {
        min-block-size: 2.4rem;
        padding: 0.45rem 0.85rem;
      }
      .btn {
        min-block-size: 2.85rem;
      }
    }
  `;

  /** The language of the page that the element stands on. */
  @property({ converter: code => languageOf(code ?? '') })
  language: Language = languageOf('');

  @state()
  private currentStep = 0;

  @state()
  private answers: Partial<Answers> = {};

  @state()
  private extras: Extra[] = [];

  @state()
  private copyFeedback?: Words;

  private get allRequiredAnswered(): boolean {
    return REQUIRED_STEP_IDS.every(id => Boolean(this.answers[id]));
  }

  private isAnswered(step: WizardStep): boolean {
    return step.multiSelect ? this.allRequiredAnswered : Boolean(this.answers[step.id]);
  }

  private get answeredStepCount(): number {
    const singleCount = REQUIRED_STEP_IDS.filter(id => Boolean(this.answers[id])).length;
    const onOrPastExtras = this.currentStep >= WIZARD_STEPS.length || (this.allRequiredAnswered && this.currentStep === WIZARD_STEPS.length - 1);
    return onOrPastExtras ? WIZARD_STEPS.length : singleCount;
  }

  private get isResultsView(): boolean {
    return this.currentStep >= WIZARD_STEPS.length;
  }

  private focusHeadingOnNextFrame() {
    if (typeof window === 'undefined') return;
    requestAnimationFrame(() => {
      const heading = this.shadowRoot?.querySelector<HTMLElement>('.step-heading');
      heading?.focus({ preventScroll: true });
    });
  }

  private goToStep(stepIndex: number) {
    this.currentStep = stepIndex;
    this.copyFeedback = undefined;
    this.focusHeadingOnNextFrame();
  }

  private selectSingleOption(stepId: keyof Answers, value: string) {
    this.answers = { ...this.answers, [stepId]: value };
    const nextIndex = this.currentStep + 1;
    this.goToStep(nextIndex);
  }

  private toggleExtra(value: Extra) {
    if (this.extras.includes(value)) {
      this.extras = this.extras.filter(item => item !== value);
    } else {
      this.extras = [...this.extras, value];
    }
  }

  private restart() {
    this.answers = {};
    this.extras = [];
    this.goToStep(0);
  }

  private async copyChecklist(text: string) {
    if (typeof navigator === 'undefined' || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(text);
      this.copyFeedback = texts.copied;
      setTimeout(() => {
        this.copyFeedback = undefined;
      }, 3500);
    } catch {
      this.copyFeedback = texts.copyFailed;
    }
  }

  private say(words: Words): string {
    return words[this.language];
  }

  private isSelected(step: WizardStep, value: string): boolean {
    return step.multiSelect ? this.extras.includes(value as Extra) : this.answers[step.id] === value;
  }

  private shortChoiceLabel(step: WizardStep): string {
    if (step.multiSelect) {
      return this.say(this.extras.length === 0 ? texts.none : selectedExtras(this.extras.length));
    }
    const chosen = step.options.find(option => this.isSelected(step, option.value));
    return chosen ? this.say(chosen.label).split(' (')[0] : '';
  }

  private renderIcon(icon: IconId): TemplateResult {
    switch (icon) {
      case 'valve':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M12 2v7"/><path d="M8 2h8"/><path d="M4 12h5"/><path d="M15 12h5"/><path d="M4 9v6"/><path d="M20 9v6"/></svg>`;
      case 'bluetooth':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m7 7 10 10-5 5V2l5 5L7 17"/></svg>`;
      case 'sliders':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="4" x2="4" y1="21" y2="14"/><line x1="4" x2="4" y1="10" y2="3"/><line x1="12" x2="12" y1="21" y2="12"/><line x1="12" x2="12" y1="8" y2="3"/><line x1="20" x2="20" y1="21" y2="16"/><line x1="20" x2="20" y1="12" y2="3"/><line x1="2" x2="6" y1="14" y2="14"/><line x1="10" x2="14" y1="8" y2="8"/><line x1="18" x2="22" y1="16" y2="16"/></svg>`;
      case 'radio':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9"/><path d="M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5"/><circle cx="12" cy="12" r="2"/><path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5"/><path d="M19.1 4.9C23 8.8 23 15.1 19.1 19"/></svg>`;
      case 'thermometer':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0Z"/></svg>`;
      case 'cpu':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/></svg>`;
      case 'radiator':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="14" x="3" y="5" rx="2"/><line x1="7" x2="7" y1="5" y2="19"/><line x1="12" x2="12" y1="5" y2="19"/><line x1="17" x2="17" y1="5" y2="19"/></svg>`;
      case 'curtain':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4h18"/><path d="M5 4v16"/><path d="M19 4v16"/><path d="M5 12c3 0 5-3 5-8"/><path d="M19 12c-3 0-5-3-5-8"/><path d="M9 20h6"/></svg>`;
      case 'grid':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="7" height="14" x="3" y="5" rx="1.5"/><rect width="7" height="14" x="14" y="5" rx="1.5"/><path d="M10 12h4"/></svg>`;
      case 'flame':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>`;
      case 'layers':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 12.5-8.97 4.08a2 2 0 0 1-1.66 0L2 12.5"/><path d="m22 17-8.97 4.08a2 2 0 0 1-1.66 0L2 17"/></svg>`;
      case 'home':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 9 9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>`;
      case 'moon':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>`;
      case 'shield':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/></svg>`;
      case 'sun':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>`;
      case 'wind':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17.7 7.7a2.5 2.5 0 1 1 1.8 4.3H2"/><path d="M9.6 4.6A2 2 0 1 1 11 8H2"/><path d="M12.6 19.4A2 2 0 1 0 14 16H2"/></svg>`;
      case 'droplet':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22a7 7 0 0 0 7-7c0-2-1-3.9-3-5.5s-3.5-4-4-6.5c-.5 2.5-2 4.9-4 6.5C6 11.1 5 13 5 15a7 7 0 0 0 7 7z"/></svg>`;
      case 'zap':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/></svg>`;
      case 'activity':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/></svg>`;
      case 'clock':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>`;
      case 'scale':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m16 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="m2 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z"/><path d="M7 21h10"/><path d="M12 3v18"/><path d="M3 7h2c2 0 5-1 7-2 2 1 5 2 7 2h2"/></svg>`;
      case 'target':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg>`;
      case 'battery':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="10" x="2" y="7" rx="2" ry="2"/><line x1="22" x2="22" y1="11" y2="13"/><line x1="6" x2="6" y1="11" y2="13"/><line x1="10" x2="10" y1="11" y2="13"/><line x1="14" x2="14" y1="11" y2="13"/></svg>`;
      case 'trending':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/></svg>`;
      case 'window':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="3" rx="2"/><line x1="12" x2="12" y1="3" y2="21"/><line x1="3" x2="21" y1="12" y2="12"/></svg>`;
      case 'door':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13 4h3a2 2 0 0 1 2 2v14"/><path d="M2 20h3"/><path d="M13 20h9"/><path d="M10 12v.01"/><path d="M13 4.562v16.157a1 1 0 0 1-1.242.97L5 20V5.562a2 2 0 0 1 1.515-1.94l4-1A2 2 0 0 1 13 4.561Z"/></svg>`;
      case 'cloud':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/></svg>`;
      case 'snowflake':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="2" x2="22" y1="12" y2="12"/><line x1="12" x2="12" y1="2" y2="22"/><path d="m20 16-4-4 4-4"/><path d="m4 8 4 4-4 4"/><path d="m16 4-4 4-4-4"/><path d="m8 20 4-4 4 4"/></svg>`;
      case 'calendar':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="18" x="3" y="4" rx="2"/><line x1="16" x2="16" y1="2" y2="6"/><line x1="8" x2="8" y1="2" y2="6"/><line x1="3" x2="21" y1="10" y2="10"/></svg>`;
      case 'pause':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="4" height="16" x="6" y="4" rx="1"/><rect width="4" height="16" x="14" y="4" rx="1"/></svg>`;
      case 'lock':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`;
      case 'plug':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/></svg>`;
      case 'check':
        return html`<svg aria-hidden="true" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
      case 'copy':
        return html`<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>`;
      case 'refresh':
        return html`<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>`;
      case 'arrowLeft':
        return html`<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>`;
      case 'arrowRight':
        return html`<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 18 6-6-6-6"/></svg>`;
      case 'info':
        return html`<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>`;
    }
  }

  private renderStepper(): TemplateResult {
    const progress = this.isResultsView ? texts.ready : stepOf(this.currentStep + 1, WIZARD_STEPS.length);

    return html`
      <div class="wizard-top">
        <div class="progress-row">
          <span id="bt-progress-label">${this.say(texts.assistant)}</span>
          <span class="progress-status">${this.say(progress)}</span>
        </div>
        <progress
          class="wizard-progress"
          max=${WIZARD_STEPS.length}
          .value=${this.answeredStepCount}
          value=${this.answeredStepCount}
          aria-labelledby="bt-progress-label"
        ></progress>
        <div class="stepper" role="group" aria-label=${this.say(texts.steps)}>
          ${WIZARD_STEPS.map((step, index) => {
            const isCurrent = this.currentStep === index;
            const isAnswered = this.isAnswered(step);
            const isReachable = index === 0 || isAnswered || this.isAnswered(WIZARD_STEPS[index - 1]);
            return html`
              <button
                type="button"
                class="step-pill ${classMap({ current: isCurrent, answered: isAnswered && !isCurrent })}"
                aria-current=${isCurrent ? 'step' : nothing}
                ?disabled=${!isReachable}
                @click=${() => this.goToStep(index)}
              >
                <span class="step-num" aria-hidden="true">
                  ${isAnswered && !isCurrent ? '✓' : index + 1}
                </span>
                ${this.say(step.shortLabel)}
              </button>
            `;
          })}
          <button
            type="button"
            class="step-pill ${classMap({ current: this.isResultsView, answered: this.allRequiredAnswered && !this.isResultsView })}"
            aria-current=${this.isResultsView ? 'step' : nothing}
            ?disabled=${!this.allRequiredAnswered}
            @click=${() => this.goToStep(WIZARD_STEPS.length)}
          >
            <span class="step-num" aria-hidden="true">★</span>
            ${this.say(texts.results)}
          </button>
        </div>
      </div>
    `;
  }

  private renderStep(): TemplateResult {
    const step = WIZARD_STEPS[this.currentStep];
    const isMulti = Boolean(step.multiSelect);

    return html`
      <div class="step-panel">
        <h2 class="step-heading" tabindex="-1">${this.say(step.title)}</h2>
        <p class="step-subtitle">${this.say(step.subtitle)}</p>

        <div class="options-grid" role="group" aria-label=${this.say(step.title)}>
          ${step.options.map(opt => {
            const isSelected = this.isSelected(step, opt.value);
            return html`
              <button
                type="button"
                class="option-card ${classMap({ selected: isSelected })}"
                aria-pressed=${isSelected ? 'true' : 'false'}
                @click=${() =>
                  step.multiSelect
                    ? this.toggleExtra(opt.value as Extra)
                    : this.selectSingleOption(step.id, opt.value)}
              >
                <div class="option-top">
                  <div class="option-title-wrap">
                    <span class="option-icon">${this.renderIcon(opt.icon)}</span>
                    <span class="option-title">${this.say(opt.label)}</span>
                  </div>
                  <div class="option-meta">
                    ${opt.badge ? html`<span class="badge">${this.say(opt.badge)}</span>` : nothing}
                    <span class="check-indicator ${classMap({ radio: !isMulti })}" aria-hidden="true">
                      ${this.renderIcon('check')}
                    </span>
                  </div>
                </div>
                <span class="option-desc">${this.say(opt.desc)}</span>
              </button>
            `;
          })}
        </div>

        <div class="nav-bar">
          <button
            type="button"
            class="btn"
            ?disabled=${this.currentStep === 0}
            @click=${() => this.goToStep(this.currentStep - 1)}
          >
            ${this.renderIcon('arrowLeft')}
            ${this.say(texts.previous)}
          </button>

          <div class="nav-actions">
            ${this.allRequiredAnswered && !isMulti
              ? html`
                  <button
                    type="button"
                    class="btn"
                    @click=${() => this.goToStep(WIZARD_STEPS.length)}
                  >
                    ${this.say(texts.jumpToResults)}
                  </button>
                `
              : nothing}
            ${isMulti
              ? html`
                  <button
                    type="button"
                    class="btn btn-primary"
                    @click=${() => this.goToStep(WIZARD_STEPS.length)}
                  >
                    ${this.say(texts.viewResults)}
                    ${this.renderIcon('arrowRight')}
                  </button>
                `
              : html`
                  <button
                    type="button"
                    class="btn btn-primary"
                    ?disabled=${!this.isAnswered(step)}
                    @click=${() => this.goToStep(this.currentStep + 1)}
                  >
                    ${this.say(texts.next)}
                    ${this.renderIcon('arrowRight')}
                  </button>
                `}
          </div>
        </div>
      </div>
    `;
  }

  private renderSettings(rows: readonly SettingRow[]): TemplateResult {
    return html`
      <div class="setting-list">
        ${rows.map(
          row => html`
            <div class="setting-row">
              <div>
                <div class="setting-field">${this.say(row.field)}</div>
                <div class="setting-hint">${this.say(row.hint)}</div>
              </div>
              <span class="setting-pill ${classMap({ highlight: row.highlight })}">
                ${this.say(row.value)}
              </span>
            </div>
          `
        )}
      </div>
    `;
  }

  private renderResults(): TemplateResult {
    const rec = recommend(this.answers as Answers, this.extras);

    return html`
      <div class="step-panel">
        <h2 class="step-heading" tabindex="-1">${this.say(texts.profile)}</h2>
        <p class="step-subtitle">${this.say(texts.profileIntro)}</p>

        <div class="summary-chips" role="group" aria-label=${this.say(texts.editAnswers)}>
          ${WIZARD_STEPS.map(
            (step, idx) => html`
              <button
                type="button"
                class="summary-chip"
                @click=${() => this.goToStep(idx)}
              >
                <span>${this.say(step.shortLabel)}:</span>
                <strong>${this.shortChoiceLabel(step)}</strong>
              </button>
            `
          )}
        </div>

        <div class="verdict-card">
          <div class="verdict-grid">
            <div class="verdict-box">
              <div class="verdict-eyebrow">${this.say(texts.calibrationTypeOnScreen2)}</div>
              <div class="verdict-value">${this.say(rec.calibrationType)}</div>
              <div class="verdict-alt">${this.say(texts.hardwareChannel)}</div>
            </div>
            <div class="verdict-box">
              <div class="verdict-eyebrow">${this.say(texts.calibrationModeOnScreen2)}</div>
              <div class="verdict-value">${this.say(rec.calibrationMode)}</div>
              <div class="verdict-alt">
                ${this.say(rec.roomSize ? settings.mpc_v2_plant_preset : texts.runnerUp)}:
                <strong>${this.say(rec.roomSize ?? rec.alternative)}</strong>
              </div>
            </div>
          </div>

          <p class="why-text">${this.say(rec.reason)}</p>

          <div class="bench-box">
            <div class="bench-header">
              <span class="bench-title">${this.say(rec.benchmark.label)}</span>
              <span class="bench-caption">${this.say(rec.benchmark.summary)}</span>
            </div>
            ${rec.benchmark.bars
              ? html`
              <div class="bench-bars">
                <div class="bench-metric">
                  <div class="bench-metric-label">
                    <span id="bm-comfort">${this.say(texts.comfort)}</span>
                    <strong>${rec.benchmark.bars.comfort} %</strong>
                  </div>
                  <progress
                    class="metric-bar"
                    max="100"
                    .value=${rec.benchmark.bars.comfort}
                    value=${rec.benchmark.bars.comfort}
                    aria-labelledby="bm-comfort"
                  ></progress>
                </div>
                <div class="bench-metric">
                  <div class="bench-metric-label">
                    <span id="bm-actuator">${this.say(texts.actuator)}</span>
                    <strong>${rec.benchmark.bars.actuator} %</strong>
                  </div>
                  <progress
                    class="metric-bar"
                    max="100"
                    .value=${rec.benchmark.bars.actuator}
                    value=${rec.benchmark.bars.actuator}
                    aria-labelledby="bm-actuator"
                  ></progress>
                </div>
                <div class="bench-metric">
                  <div class="bench-metric-label">
                    <span id="bm-energy">${this.say(texts.energy)}</span>
                    <strong>${rec.benchmark.bars.energy} %</strong>
                  </div>
                  <progress
                    class="metric-bar"
                    max="100"
                    .value=${rec.benchmark.bars.energy}
                    value=${rec.benchmark.bars.energy}
                    aria-labelledby="bm-energy"
                  ></progress>
                </div>
              </div>
              `
              : nothing}
          </div>
        </div>

        <div class="settings-card">
          <h3 class="card-heading">
            ${this.renderIcon('sliders')}
            ${this.say(texts.screen1)}
          </h3>
          <p class="card-subheading">${this.say(texts.screen1Intro)}</p>
          ${this.renderSettings(rec.screen1)}
        </div>

        <div class="settings-card">
          <h3 class="card-heading">
            ${this.renderIcon('valve')}
            ${this.say(texts.screen2)}
          </h3>
          <p class="card-subheading">${this.say(texts.screen2Intro)}</p>
          ${this.renderSettings(rec.screen2)}
        </div>

        <div class="settings-card">
          <h3 class="card-heading">
            ${this.renderIcon('info')}
            ${this.say(texts.tips)}
          </h3>
          <ul class="checklist">
            ${rec.tips.map(({ shown }) => html`<li>${shown[this.language]}</li>`)}
          </ul>
        </div>

        <div class="nav-bar">
          <button
            type="button"
            class="btn"
            @click=${() => this.goToStep(WIZARD_STEPS.length - 1)}
          >
            ${this.renderIcon('arrowLeft')}
            ${this.say(texts.editExtras)}
          </button>

          <div class="nav-actions">
            <span class="copy-status" role="status" aria-live="polite">
              ${this.copyFeedback ? this.say(this.copyFeedback) : nothing}
            </span>
            <button
              type="button"
              class="btn"
              @click=${this.restart}
            >
              ${this.renderIcon('refresh')}
              ${this.say(texts.anotherRoom)}
            </button>
            <button
              type="button"
              class="btn btn-primary"
              @click=${() => this.copyChecklist(copiedChecklist(rec, this.language))}
            >
              ${this.renderIcon('copy')}
              ${this.say(texts.copy)}
            </button>
          </div>
        </div>
      </div>
    `;
  }

  render(): TemplateResult {
    return html`
      <div class="shell">
        ${this.renderStepper()}
        ${this.isResultsView ? this.renderResults() : this.renderStep()}
      </div>
    `;
  }
}
