interface While {
  signal: AbortSignal;
}

/**
 * A label of the model that waits behind a small ring. It opens while the mouse
 * is on it and when the keyboard reaches it. It closes when the mouse leaves and
 * with Escape.
 */
export function openOnInterest(label: HTMLElement, { signal }: While): void {
  const ring = label.querySelector("button")!;
  const open = (on: boolean) => ring.setAttribute("aria-expanded", String(on));
  const canHover = ({ pointerType }: PointerEvent) => pointerType !== "touch";

  label.addEventListener("pointerenter", (event) => canHover(event) && open(true), { signal });
  label.addEventListener("pointerleave", (event) => canHover(event) && open(false), { signal });
  ring.addEventListener("focus", () => open(ring.matches(":focus-visible")), { signal });
  ring.addEventListener("blur", () => open(false), { signal });
  document.addEventListener("keydown", ({ key }) => key === "Escape" && open(false), { signal });
}

/**
 * Tells when a finger comes to the model and when the last one has left it. The
 * touch events say so also while the finger scrolls the page. The pointer events
 * end as soon as the page begins to scroll.
 */
export function openWhileTouched(model: EventTarget, show: (on: boolean) => void, { signal }: While): void {
  const fingers = (event: Event) => show((event as TouchEvent).targetTouches.length > 0);
  for (const kind of ["touchstart", "touchend", "touchcancel"]) model.addEventListener(kind, fingers, { signal, passive: true });
}
