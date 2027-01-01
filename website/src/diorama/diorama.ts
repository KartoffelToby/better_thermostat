import { opacityOf, type LivingRoom, type ModelPicture } from "../demo/living-room";
import type { Size } from "../story/framing";
import { arranged, type Callout } from "./callouts";
import { openOnInterest, openWhileTouched } from "./hint";
import type { FromTheModel, ToTheModel } from "./messages";
import { moodOf } from "./mood";
import type { Angle } from "./turn";
import { seenAt, type Spot, type Touchable } from "./view";

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const thumbs = matchMedia("(pointer: coarse)");
const { connection } = navigator as Navigator & { connection?: { saveData?: boolean } };

/** The model is drawn more finely than the screen shows it. Otherwise thin lines, like the ridges of the radiator, turn into dots. */
const sharpest = 2;
const mostPixels = { screen: 3_200_000, phone: 1_400_000 };
const lightSideOnAPhone = 1024;

/** How long the film waits for the model to turn back. */
const millisecondsOfPatience = 700;

/** A label whose device stands further behind a wall does not answer. */
const plainlySeen = 0.5;

/** A finger that moves further turns the model. A shorter touch is a tap. */
const pixelsOfATap = 8;

const canDrawLive = (): boolean => "OffscreenCanvas" in window && "transferControlToOffscreen" in HTMLCanvasElement.prototype && !connection?.saveData;

const whenIdle = (work: () => void): void => {
  if ("requestIdleCallback" in window) requestIdleCallback(work, { timeout: 1200 });
  else setTimeout(work, 200);
};

/**
 * The model of the room that the card controls. It starts as a picture. As soon
 * as the browser has time for it, a live model takes its place, which can be
 * turned and touched. Where that is not possible, pictures of all states fade
 * into each other.
 *
 * It sends `tapped` with the name of a thing when the visitor taps on one, and
 * `home` when it stands as the film begins.
 */
export class RoomModel extends HTMLElement {
  private readonly canvas = document.createElement("canvas");
  private readonly labels = [...this.querySelectorAll<HTMLElement>("[data-spot]")];
  private angle: Angle = { around: 0, above: 0 };
  private readonly watching = new AbortController();
  private room: LivingRoom | undefined;
  private model: Worker | undefined;
  private inSight = false;
  private covered = 0;
  private away = false;
  private patience = 0;
  private asked = false;
  /** The labels as they stand when all of them show. Empty until a finger has come. */
  private callouts: Omit<Callout, "device">[] = [];
  private touch: { x: number; y: number; moved: number } | undefined;

  connectedCallback(): void {
    const { signal } = this.watching;
    const size = new ResizeObserver(() => this.fit());
    size.observe(this);
    signal.addEventListener("abort", () => size.disconnect());
    for (const label of this.labels) if (label.querySelector("button")) openOnInterest(label, { signal });
    openWhileTouched(this, (on) => (on ? this.showAllLabels() : this.classList.remove("touched")), { signal });
    this.addEventListener("pointerenter", ({ pointerType }) => pointerType !== "touch" && this.showSingleLabels(), { signal });
    if (!canDrawLive()) return this.showPictures();
    const sight = new IntersectionObserver((entries) => {
      this.inSight = entries.at(-1)!.isIntersecting;
      this.run();
    });
    sight.observe(this);
    signal.addEventListener("abort", () => sight.disconnect());
  }

  disconnectedCallback(): void {
    this.watching.abort();
    this.model?.terminate();
  }

  /** Lets the model look like this room. */
  show(room: LivingRoom): void {
    this.room = room;
    this.classList.toggle("airing", room.windowOpen);
    this.tell({ kind: "mood", mood: moodOf(room) });
    for (const picture of this.querySelectorAll<HTMLElement>("[data-model]")) {
      picture.style.opacity = String(opacityOf(picture.dataset.model as ModelPicture, room));
    }
    this.run();
  }

  /**
   * Tells how much of the model the film wants to cover, and returns how much it may.
   * The film begins with the model as it stood at first. So the model turns back
   * first, and the film waits for it.
   */
  coverWith(share: number): number {
    if (share !== this.covered) {
      this.covered = share;
      if (share === 0) this.away = this.isDrawn;
      else if (this.away) this.waitForTheModel();
      this.tell({ kind: "home", on: share > 0 });
      this.run();
    }
    return this.away ? 0 : share;
  }

  private waitForTheModel(): void {
    clearTimeout(this.patience);
    this.patience = window.setTimeout(() => this.comeHome(), millisecondsOfPatience);
  }

  private get isDrawn(): boolean {
    return this.classList.contains("drawn");
  }

  private fit(): void {
    if (this.clientWidth === 0) return;
    this.tell({ kind: "resize", ...this.size() });
    this.placeLabels();
  }

  /** Every sensor and every device has its label while a finger holds the model. */
  private showAllLabels(): void {
    this.classList.add("arranged", "touched");
    const silent = this.classList.contains("airing") ? "while-shut" : "while-open";
    this.callouts = this.labels.map((label) => {
      const { offsetWidth: width, offsetHeight: height } = label.querySelector<HTMLElement>(`p:not(.${silent})`)!;
      return { width, height, below: label.classList.contains("below") };
    });
    this.placeLabels();
  }

  /** With a mouse only the label under it shows, at its usual place. */
  private showSingleLabels(): void {
    this.classList.remove("arranged", "touched");
    this.callouts = [];
  }

  /** Lets the labels point at their devices. Each leans towards the middle of what is seen of the model. */
  private placeLabels(): void {
    const { box } = this.size();
    const frame = this.closest(".framed") ?? this;
    const [shift, width] = [this.getBoundingClientRect().left - frame.getBoundingClientRect().left, frame.clientWidth];
    const seen = this.labels.map((label) => seenAt(label.dataset.spot as Spot, box, this.angle));
    if (this.callouts.length > 0) this.arrange(seen, { left: -shift, right: width - shift });
    for (const [index, label] of this.labels.entries()) {
      const { x, y, share } = seen[index]!;
      Object.assign(label.style, { left: "0", top: "0", translate: `${x.toFixed(1)}px ${y.toFixed(1)}px` });
      label.style.setProperty("--seen", share.toFixed(2));
      label.inert = share < plainlySeen;
      label.style.setProperty("--lean", Math.min(1, Math.max(0, (x + shift) / width)).toFixed(3));
    }
  }

  private arrange(devices: Callout["device"][], room: { left: number; right: number }): void {
    const callouts = this.callouts.map((callout, index) => ({ ...callout, device: devices[index]! }));
    for (const [index, { left, top, long, tilt }] of arranged(callouts, room).entries()) {
      const { x, y } = devices[index]!;
      const { style } = this.labels[index]!;
      style.setProperty("--to", `${(left - x).toFixed(1)}px ${(top - y).toFixed(1)}px`);
      style.setProperty("--long", `${long.toFixed(1)}px`);
      style.setProperty("--tilt", `${tilt.toFixed(4)}rad`);
    }
  }

  private tell(message: ToTheModel, moves: Transferable[] = []): void {
    this.model?.postMessage(message, moves);
  }

  private run(): void {
    if (this.inSight && this.room && this.covered < 1 && !this.asked) {
      this.asked = true;
      whenIdle(() => this.start());
    }
    this.tell({ kind: "run", on: this.inSight && (this.covered < 1 || this.away) });
  }

  private size(): { box: Size; sharpness: number } {
    const { clientWidth: width, clientHeight: height } = this;
    const most = thumbs.matches ? mostPixels.phone : mostPixels.screen;
    return { box: { width, height }, sharpness: Math.min(sharpest, Math.sqrt(most / (width * height))) };
  }

  private start(): void {
    if (this.watching.signal.aborted || !this.room) return;
    this.append(this.canvas);
    this.model = new Worker(new URL("./model.worker.ts", import.meta.url), { type: "module" });
    this.model.addEventListener("message", ({ data }: MessageEvent<FromTheModel>) => this.hear(data));
    this.model.addEventListener("error", () => this.giveUp("The model could not be loaded."));
    const canvas = this.canvas.transferControlToOffscreen();
    const lightSide = thumbs.matches ? lightSideOnAPhone : undefined;
    this.tell({ kind: "start", canvas, ...this.size(), lightSide, calm: calm.matches, mood: moodOf(this.room) }, [canvas]);
    this.tell({ kind: "home", on: this.covered > 0 });
    this.run();
    this.listenToHands();
  }

  private hear(message: FromTheModel): void {
    if (message.kind === "ready") this.stand();
    if (message.kind === "home") this.comeHome();
    if (message.kind === "turned") this.follow(message.angle);
    if (message.kind === "failed") this.giveUp(message.reason);
    if (message.kind === "over") this.canvas.classList.toggle("over", message.thing !== undefined);
    if (message.kind === "tapped" && message.thing) this.dispatchEvent(new CustomEvent<Touchable>("tapped", { detail: message.thing }));
  }

  private follow(angle: Angle): void {
    this.angle = angle;
    this.placeLabels();
  }

  /** The live model is there and takes the place of the pictures. */
  private stand(): void {
    this.classList.add("drawn");
    this.away = this.covered === 0;
  }

  private comeHome(): void {
    clearTimeout(this.patience);
    if (this.covered === 0) return;
    this.away = false;
    this.run();
    this.dispatchEvent(new Event("home"));
  }

  private giveUp(reason: string): void {
    console.warn("The live model could not be shown, the page shows pictures of it.", reason);
    this.model?.terminate();
    this.model = undefined;
    this.away = false;
    this.canvas.remove();
    this.classList.remove("drawn");
    this.showPictures();
  }

  /** Puts in the pictures of the states that the page does not load for everybody. */
  private showPictures(): void {
    const others = this.querySelector("template");
    if (!others) return;
    others.replaceWith(others.content);
    if (this.room) this.show(this.room);
  }

  private listenToHands(): void {
    const { signal } = this.watching;
    const on = (kind: "pointerdown" | "pointermove" | "pointerup" | "pointercancel" | "pointerleave", act: (event: PointerEvent) => void) =>
      this.canvas.addEventListener(kind, act, { signal });
    on("pointerdown", (event) => this.take(event));
    on("pointermove", (event) => this.move(event));
    on("pointerup", (event) => this.letGo(event));
    on("pointercancel", (event) => this.letGo(event));
    on("pointerleave", () => this.tell({ kind: "point", at: undefined, taps: false }));
  }

  private take(event: PointerEvent): void {
    if (!event.isPrimary || event.button !== 0 || this.covered > 0) return;
    this.touch = { x: event.clientX, y: event.clientY, moved: 0 };
    this.canvas.setPointerCapture(event.pointerId);
    this.classList.add("held");
    this.tell({ kind: "hand", does: "grab" });
  }

  private move(event: PointerEvent): void {
    if (!this.touch) {
      if (event.pointerType === "mouse") this.tell({ kind: "point", at: { x: event.offsetX, y: event.offsetY }, taps: false });
      return;
    }
    const way = { x: event.clientX - this.touch.x, y: event.clientY - this.touch.y };
    this.touch = { ...this.touch, x: event.clientX, y: event.clientY, moved: this.touch.moved + Math.hypot(way.x, way.y) };
    if (this.touch.moved > pixelsOfATap) this.classList.add("turned");
    const across = this.clientWidth;
    this.tell({ kind: "drag", way: { x: way.x / across, y: event.pointerType === "mouse" ? way.y / across : 0 } });
  }

  private letGo(event: PointerEvent): void {
    if (!this.touch) return;
    const taps = event.type === "pointerup" && this.touch.moved <= pixelsOfATap;
    this.touch = undefined;
    this.classList.remove("held");
    this.tell({ kind: "hand", does: "release" });
    if (taps) this.tell({ kind: "point", at: { x: event.offsetX, y: event.offsetY }, taps });
  }
}

customElements.define("bt-diorama", RoomModel);
