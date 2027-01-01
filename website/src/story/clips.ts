import { clipSeconds } from "./timeline";

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const savesData = (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData ?? false;

/** Half a screen above and below the window. More clips at once would slow down the one in sight. */
const nearby = "55% 0px";
/** The share of a picture that has to be in the window before its clip starts. */
const inSight = 0.55;

/**
 * The picture of a chapter where no film runs. While the chapter is near the
 * window, its clip takes the place of the still picture. It plays once when it
 * comes into sight and rests on its last frame. Far away it gives its memory back.
 */
class ChapterClip extends HTMLElement {
  private readonly picture = this.querySelector<HTMLElement>(".picture")!;
  /** The labels in the picture, and a chart beside it. */
  private readonly pins: HTMLElement[] = [...(this.closest("[data-chapter]") ?? this).querySelectorAll<HTMLElement>("[data-moves]")];
  private readonly video = document.createElement("video");
  private watching: IntersectionObserver[] = [];
  private labels: Animation[] = [];
  private seen = false;
  private refused = savesData;

  constructor() {
    super();
    Object.assign(this.video, { muted: true, defaultMuted: true, playsInline: true, disableRemotePlayback: true, preload: "auto" });
    this.video.addEventListener("loadeddata", this.takeOver);
    this.video.addEventListener("playing", this.moveLabels);
    this.video.addEventListener("waiting", () => this.labels.forEach((label) => label.pause()));
    this.video.addEventListener("error", this.giveUp);
  }

  private get loaded(): boolean {
    return this.video.hasAttribute("src");
  }

  connectedCallback(): void {
    this.picture.querySelector("img")!.after(this.video);
    const near = new IntersectionObserver((entries) => (entries.at(-1)!.isIntersecting ? this.putIn() : this.takeOut()), { rootMargin: nearby });
    const sight = new IntersectionObserver((entries) => this.look(entries.at(-1)!.intersectionRatio), { threshold: [0, inSight] });
    this.watching = [near, sight];
    for (const watch of this.watching) watch.observe(this);
    calm.addEventListener("change", this.takeOut);
  }

  disconnectedCallback(): void {
    for (const watch of this.watching) watch.disconnect();
    calm.removeEventListener("change", this.takeOut);
    this.takeOut();
  }

  private look(share: number): void {
    this.seen = share >= inSight;
    if (this.seen) this.play();
    else if (share === 0) this.rewind();
  }

  private putIn(): void {
    if (this.loaded || this.refused || calm.matches) return;
    this.video.src = this.dataset.clip!;
    if (this.seen) this.play();
  }

  private readonly takeOut = (): void => {
    this.video.classList.remove("shown");
    for (const label of this.labels) label.cancel();
    this.labels = [];
    if (!this.loaded) return;
    this.video.removeAttribute("src");
    this.video.load();
  };

  /** The clip lies over the still picture, and its labels go back to where the clip begins. */
  private readonly takeOver = (): void => {
    if (this.labels.length > 0) return;
    this.video.classList.add("shown");
    this.labels = this.pins.map((pin) => {
      const label = pin.animate(JSON.parse(pin.dataset.moves!), { duration: clipSeconds * 1000, fill: "both" });
      label.pause();
      return label;
    });
  };

  /** The still picture with its labels stays: the clip did not arrive, or the phone saves its battery and plays nothing. */
  private readonly giveUp = (): void => {
    if (!this.loaded) return;
    this.refused = true;
    this.takeOut();
  };

  private play(): void {
    if (!this.loaded || this.video.ended) return;
    this.video.play().catch((reason: unknown) => {
      if (reason instanceof DOMException && reason.name === "NotAllowedError") this.giveUp();
    });
  }

  private rewind(): void {
    if (!this.loaded) return;
    this.video.pause();
    this.video.currentTime = 0;
    for (const label of this.labels) {
      label.pause();
      label.currentTime = 0;
    }
  }

  private readonly moveLabels = (): void => {
    this.takeOver();
    for (const label of this.labels) {
      label.currentTime = this.video.currentTime * 1000;
      label.play();
    }
  };
}

customElements.define("bt-clip", ChapterClip);
