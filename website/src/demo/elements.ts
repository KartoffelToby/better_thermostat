/**
 * The small parts of Home Assistant that the cards expect on the page. They
 * look and behave like the originals as far as the cards use them. The dial
 * itself is the original, see `cards/build.ts`.
 */
import {
  mdiAccountArrowRight,
  mdiAutoMode,
  mdiBed,
  mdiFire,
  mdiHome,
  mdiLeaf,
  mdiMinus,
  mdiMotionSensor,
  mdiPlus,
  mdiPower,
  mdiRocketLaunch,
  mdiSofa,
  mdiSunSnowflakeVariant,
  mdiThermometer,
  mdiThermostat,
  mdiTuneVariant,
  mdiWindowOpenVariant,
} from "@mdi/js";
import { css, html, LitElement, svg, type CSSResultGroup } from "lit";
import { property } from "lit/decorators.js";
import { pageLanguage } from "../language/page-language";

const icons: Record<string, string> = {
  "mdi:account-arrow-right": mdiAccountArrowRight,
  "mdi:auto-mode": mdiAutoMode,
  "mdi:bed": mdiBed,
  "mdi:fire": mdiFire,
  "mdi:home": mdiHome,
  "mdi:leaf": mdiLeaf,
  "mdi:minus": mdiMinus,
  "mdi:motion-sensor": mdiMotionSensor,
  "mdi:plus": mdiPlus,
  "mdi:power": mdiPower,
  "mdi:rocket-launch": mdiRocketLaunch,
  "mdi:sofa": mdiSofa,
  "mdi:sun-snowflake-variant": mdiSunSnowflakeVariant,
  "mdi:thermometer": mdiThermometer,
  "mdi:thermostat": mdiThermostat,
  "mdi:tune-variant": mdiTuneVariant,
  "mdi:window-open-variant": mdiWindowOpenVariant,
};

class SvgIcon extends LitElement {
  @property() path = "";

  static override styles = css`
    :host {
      display: inline-flex;
      vertical-align: middle;
      width: var(--mdc-icon-size, 24px);
      height: var(--mdc-icon-size, 24px);
      fill: currentcolor;
    }
    svg {
      width: 100%;
      height: 100%;
    }
  `;

  protected override render() {
    return svg`<svg viewBox="0 0 24 24" aria-hidden="true"><path d=${this.path}></path></svg>`;
  }
}

class Icon extends LitElement {
  @property() icon?: string;

  static override styles = css`
    :host {
      display: inline-flex;
    }
  `;

  protected override render() {
    return html`<ha-svg-icon .path=${icons[this.icon ?? ""] ?? mdiThermostat}></ha-svg-icon>`;
  }
}

class Card extends LitElement {
  static override styles = css`
    :host {
      position: relative;
      display: block;
      box-sizing: border-box;
      border: 1px solid var(--divider-color);
      border-radius: var(--ha-card-border-radius);
      background: var(--card-background-color);
      color: var(--primary-text-color);
    }
  `;

  protected override render() {
    return html`<slot></slot>`;
  }
}

class IconButton extends LitElement {
  @property({ type: Boolean, reflect: true }) disabled = false;
  @property() label = "";
  @property() path?: string;

  static override shadowRootOptions = { ...LitElement.shadowRootOptions, delegatesFocus: true };
  static override styles: CSSResultGroup = css`
    :host {
      display: inline-block;
      color: var(--secondary-text-color);
    }
    button {
      display: grid;
      place-items: center;
      width: var(--ha-icon-button-size, 40px);
      height: var(--ha-icon-button-size, 40px);
      padding: 0;
      border: var(--outline, none);
      border-radius: 50%;
      background: none;
      color: inherit;
      cursor: pointer;
      transition: background-color 0.15s;
    }
    button:hover {
      background: rgb(128 128 128 / 0.16);
    }
    button:focus-visible {
      outline: 2px solid var(--primary-color);
      outline-offset: 2px;
    }
  `;

  protected override render() {
    return html`<button ?disabled=${this.disabled} aria-label=${this.label || this.usualLabel}>
      ${this.path ? html`<ha-svg-icon .path=${this.path}></ha-svg-icon>` : html`<slot></slot>`}
    </button>`;
  }

  protected get usualLabel(): string {
    return { en: "More", de: "Mehr" }[pageLanguage()];
  }
}

class OutlinedIconButton extends IconButton {
  /** How far one press moves the target. The card sets it and reads it back. */
  step = 0;

  static override styles = [IconButton.styles, css`:host { --outline: 1px solid var(--secondary-text-color); }`];

  protected override get usualLabel(): string {
    return (this.step < 0 ? { en: "Colder", de: "Kälter" } : { en: "Warmer", de: "Wärmer" })[pageLanguage()];
  }
}

class BigNumber extends LitElement {
  @property({ type: Number }) value = 0;
  @property() unit = "";
  @property({ attribute: false }) formatOptions: Intl.NumberFormatOptions = {};

  static override styles = css`
    :host {
      font-size: 57px;
      line-height: 1.12;
      letter-spacing: -0.25px;
    }
    p {
      display: inline-flex;
      align-items: flex-end;
      margin: 0;
    }
    .addon {
      display: flex;
      flex-direction: column-reverse;
      padding: 4px 0;
    }
    .decimal {
      min-height: 1.33em;
      font-size: 0.42em;
      line-height: 1.33;
    }
    .unit {
      font-size: 0.33em;
      line-height: 1.2;
    }
  `;

  protected override render() {
    const [whole, point = "", tenths = ""] = new Intl.NumberFormat(pageLanguage(), this.formatOptions).format(this.value).split(/([.,])/);
    return html`<p>
      <span>${whole}</span><span class="addon"><span class="decimal">${point}${tenths}</span><span class="unit">${this.unit}</span></span>
    </p>`;
  }
}

const holdAfter = 500;

/** Tells a tap from a long press. The cards look for one such element on the page and bind their parts to it. */
class ActionHandler extends HTMLElement {
  private readonly bound = new WeakSet<HTMLElement>();

  bind(element: HTMLElement): void {
    if (this.bound.has(element)) return;
    this.bound.add(element);
    let pressedAt = 0;
    const tell = (action: "tap" | "hold"): void => {
      element.dispatchEvent(new CustomEvent("action", { detail: { action }, bubbles: true, composed: true }));
    };
    element.addEventListener("pointerdown", ({ timeStamp }) => (pressedAt = timeStamp));
    element.addEventListener("click", ({ timeStamp }) => tell(pressedAt > 0 && timeStamp - pressedAt > holdAfter ? "hold" : "tap"));
    element.addEventListener("keydown", ({ key, target }) => {
      if (key === "Enter" && target === element) tell("tap");
    });
  }
}

export function defineElements(): void {
  const elements = {
    "ha-svg-icon": SvgIcon,
    "ha-icon": Icon,
    "ha-state-icon": class extends Icon {},
    "ha-card": Card,
    "ha-icon-button": IconButton,
    "ha-outlined-icon-button": OutlinedIconButton,
    "ha-big-number": BigNumber,
    "action-handler": ActionHandler,
  };
  for (const [name, element] of Object.entries(elements)) {
    if (!customElements.get(name)) customElements.define(name, element);
  }
}
