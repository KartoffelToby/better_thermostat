import { pageLanguage } from "../language/page-language";
import { filmLayout, frame as picture, inBox } from "./framing";
import { mayMove } from "./may-move";
import { hangsBelow, pins, shownWithin, type PinPlace } from "./pins";
import { follow, progressOf } from "./scroll";
import { canPlay, openShot, type Shot } from "./shot";
import { placeCard, type DashboardCard } from "../demo/card";
import "../diorama/diorama";
import type { RoomModel } from "../diorama/diorama";
import { homeAssistant } from "../demo/home-assistant";
import { companionOf } from "./companion";
import { track, wayOf, type Way } from "./track";
import { chapterNames, filmOver, framesPerShot, layersAt, readingLine, readyAt, restAt, valueAt, type ChapterName } from "./timeline";

const reels = import.meta.glob<string>("./film/*.reel", { query: "?url", import: "default", eager: true });
const longestFrame = 0.1;
const millisecondsToLayOut = 200;
const calm = matchMedia("(prefers-reduced-motion: reduce)");

/** The text of a chapter rises past the small card before these shares of it, and the next text after them. */
const cardHasRoom = { from: 0.28, until: 0.88 };

/** The chart beside the film shows a little longer than the card. */
const chartShows = { chapter: "steers", from: 0.04, until: 0.94 } as const;

/** The home page's story: a film that the visitor winds on by scrolling the text. */
class StoryPlayer extends HTMLElement {
  private readonly stage = this.piece("stage");
  private readonly canvas = this.piece<HTMLCanvasElement>("canvas");
  private readonly model: RoomModel = this.stage.querySelector<RoomModel>("bt-diorama")!;
  private readonly companion = this.piece("companion");
  private readonly curve = this.piece("curve");
  private readonly pins = [...this.querySelectorAll<HTMLElement>(".stage [data-pin]")];
  private readonly chapters = [...this.querySelectorAll<HTMLElement>("[data-chapter]")];
  private readonly home = homeAssistant(() => undefined, pageLanguage());
  private card: Promise<DashboardCard> | undefined;
  private shots: Shot[] = [];
  private running: AbortController | undefined;
  private frame = 0;
  private broken = false;
  private width = innerWidth;
  private reading: Element | undefined;
  /** Tells which chapter stands in the middle of the window. It still knows the old one when the window changes. */
  private readonly middle = new IntersectionObserver((entries) => {
    this.reading = entries.findLast(({ isIntersecting }) => isIntersecting)?.target ?? this.reading;
  }, { rootMargin: "-50% 0px" });
  private progress = 0;
  private shownAt = 0;

  private piece<Piece extends HTMLElement = HTMLElement>(name: string): Piece {
    const found = this.querySelector<Piece>(`[data-part="${name}"]`);
    if (!found) throw new Error(`The story has no part "${name}".`);
    return found;
  }

  /**
   * Decides at once whether the picture moves: after a change of pages the
   * browser restores the scroll position before it runs any script, and that
   * position only fits the layout the visitor left.
   */
  connectedCallback(): void {
    this.classList.toggle("live", mayMove(window, filmLayout));
    if (this.classList.contains("live")) this.start();
    for (const chapter of this.chapters) this.middle.observe(chapter);
    addEventListener("resize", this.adapt);
    calm.addEventListener("change", this.adapt);
  }

  disconnectedCallback(): void {
    this.middle.disconnect();
    removeEventListener("resize", this.adapt);
    calm.removeEventListener("change", this.adapt);
    this.stop();
  }

  /** The phone was turned, the window got another size, or the visitor asked for less motion. */
  private readonly adapt = (): void => {
    const live = !this.broken && mayMove(window, filmLayout);
    const [changes, turned] = [live !== this.classList.contains("live"), innerWidth !== this.width];
    this.width = innerWidth;
    if (changes) this.keepPlace(() => this.switchTo(live));
    else if (turned && !live) this.keepPlace(() => undefined);
  };

  private switchTo(live: boolean): void {
    this.classList.toggle("live", live);
    if (live) return this.start();
    this.classList.remove("ready");
    this.stop();
  }

  private start(): void {
    this.running = new AbortController();
    const { signal } = this.running;
    addEventListener("scroll", this.wake, { signal, passive: true });
    this.model.addEventListener("home", this.wake, { signal });
    const size = new ResizeObserver(this.wake);
    size.observe(this.stage);
    signal.addEventListener("abort", () => size.disconnect());
    this.progress = restAt(this.scrolled());
    Object.assign(this.canvas, picture);
    this.shots = chapterNames.map((name) => openShot(reels[`./film/${name}.reel`]!, { changed: this.wake, failed: this.giveUp }));
    void canPlay().then((can) => can || this.giveUp("The browser has no decoder for H.264."));
    this.wake();
  }

  /** Changes the layout and returns to the text the visitor was reading. */
  private keepPlace(change: () => void): void {
    const returnToTheText = this.rememberPlace();
    const browserKeepsThePlace = document.documentElement.style;
    browserKeepsThePlace.setProperty("overflow-anchor", "none");
    change();
    returnToTheText();
    setTimeout(() => browserKeepsThePlace.removeProperty("overflow-anchor"), millisecondsToLayOut);
  }

  /** The page has another length in every layout. */
  private rememberPlace(): () => void {
    const [end, reading] = [this.getBoundingClientRect().bottom, this.reading];
    if (end < 0) return () => scrollBy({ top: this.getBoundingClientRect().bottom - end, behavior: "instant" });
    if (!reading || reading === this.chapters[0]) return () => undefined;
    return () => reading.scrollIntoView({ block: "center", behavior: "instant" });
  }

  private stop(): void {
    this.running?.abort();
    this.running = undefined;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    for (const shot of this.shots) shot.forget();
  }

  /** Asks for the next picture. The film rests as soon as it has caught up with the text. */
  private readonly wake = (): void => {
    if (this.frame !== 0 || !this.running) return;
    this.shownAt = performance.now();
    this.frame = requestAnimationFrame(this.next);
  };

  private readonly next = (now: number): void => {
    this.frame = 0;
    const target = restAt(this.scrolled());
    this.progress = follow(this.progress, target, Math.min(longestFrame, Math.max(0, now - this.shownAt) / 1000));
    this.shownAt = now;
    this.show();
    this.loadAround(Math.min(chapterNames.length - 1, Math.floor(this.progress)));
    if (this.progress !== target) this.frame = requestAnimationFrame(this.next);
  };

  /** Loads the shot on screen first, then the one after it and the one before it. */
  private loadAround(chapter: number): void {
    const { signal } = this.running!;
    this.shots[chapter]!.load(signal)
      .then(() => Promise.all([this.shots[chapter + 1]?.load(signal), this.shots[chapter - 1]?.load(signal)]))
      .catch((reason: unknown) => {
        if (!signal.aborted) this.giveUp(reason);
      });
  }

  private readonly giveUp = (reason: unknown): void => {
    if (this.broken) return;
    console.warn("The film could not be shown, the page shows still pictures.", reason);
    this.broken = true;
    this.adapt();
  };

  private scrolled(): number {
    const { top, height } = this.stage.getBoundingClientRect();
    const line = height === 0 ? innerHeight * readingLine : top + height * readingLine;
    return progressOf(this.chapters.map((chapter) => chapter.getBoundingClientRect()), line);
  }

  private show(): void {
    const canvas = this.canvas.getContext("2d")!;
    const layers = layersAt(this.progress);
    const ready = readyAt(this.progress);
    for (const [index, shot] of this.shots.entries()) {
      const place = ready.find((wanted) => wanted.shot === index);
      if (place) shot.prepare(place.frame);
      else shot.forget();
    }
    for (const { shot, frame, opacity } of layers) {
      if (this.shots[shot]!.draw(canvas, frame, opacity)) this.classList.add("ready");
    }
    this.style.setProperty("--film", String(this.model.coverWith(filmOver(this.progress))));
    const { shot, frame } = layers.findLast(({ opacity }) => opacity >= 0.5)!;
    this.label(shot, frame);
  }

  private label(chapter: number, frame: number): void {
    const name = chapterNames[chapter]!;
    const { sofa } = track[name];
    for (const pin of this.pins) pin.style.opacity = "0";
    for (const pin of this.pins.filter(({ dataset }) => dataset.of === name)) {
      const { pin: place, after } = pin.dataset;
      pin.style.opacity = String(shownWithin(after ? { after: Number(after) } : {}, this.progress - chapter));
      this.point(pin, wayOf(name, place as PinPlace), frame);
      const counts = pins[name]!.find((known) => known.place === place)?.counts;
      if (counts) pin.querySelector<HTMLElement>(".count")!.style.setProperty("--count", String(counts[Math.round(frame)]));
    }
    const share = this.progress - chapter;
    this.drawCurve(name === chartShows.chapter && share > chartShows.from && share < chartShows.until, frame);
    this.accompany(name, valueAt(sofa, frame), share > cardHasRoom.from && share < cardHasRoom.until);
  }

  /** Draws the chart beside the film as far as the film has come. */
  private drawCurve(shown: boolean, frame: number): void {
    this.curve.classList.toggle("shown", shown);
    this.curve.style.setProperty("--drawn", (frame / (framesPerShot - 1)).toFixed(4));
  }

  /** Lets the small card beside the film show what Better Thermostat does in this chapter. */
  private accompany(name: ChapterName, degrees: number, hasRoom: boolean): void {
    const room = companionOf(name, degrees);
    this.companion.classList.toggle("shown", room !== undefined && hasRoom);
    if (!room) return;
    this.card ??= placeCard("mini", this.companion, this.home(room));
    this.card.then((card) => (card.hass = this.home(room))).catch(() => (this.companion.hidden = true));
  }

  private point(pin: HTMLElement, way: Way, frame: number): void {
    const box = { width: this.canvas.clientWidth, height: this.canvas.clientHeight };
    const [x, y] = inBox([valueAt(way.x, frame), valueAt(way.y, frame)], box);
    pin.style.translate = `${x.toFixed(1)}px ${y.toFixed(1)}px`;
    pin.style.setProperty("--lean", (x / box.width).toFixed(3));
    pin.classList.toggle("below", hangsBelow({ below: pin.dataset.hangs === "below" }, y, box.width));
  }
}

customElements.define("bt-story", StoryPlayer);
