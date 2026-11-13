/**
 * Global click feedback: adds a short-lived `tl-clicked` class to whatever
 * interactive element was pressed, so every button/link/tab shows a pulse
 * ring confirming the click. Styling lives in index.css.
 */
export const CLICKABLE =
  'button, a[href], [role="button"], [role="tab"], [role="switch"], [role="menuitem"], summary, select, label[for]';

const DURATION_MS = 450;

export function clickTarget(el: EventTarget | null): HTMLElement | null {
  if (!(el instanceof Element)) return null;
  const hit = el.closest<HTMLElement>(CLICKABLE);
  if (!hit) return null;
  if ((hit as HTMLButtonElement).disabled || hit.getAttribute("aria-disabled") === "true") return null;
  return hit;
}

export function flash(el: HTMLElement): void {
  el.classList.remove("tl-clicked");
  void el.offsetWidth; // restart the animation on rapid repeat clicks
  el.classList.add("tl-clicked");
  window.setTimeout(() => el.classList.remove("tl-clicked"), DURATION_MS);
}

export function installClickFx(root: Document = document): () => void {
  const onDown = (e: Event) => {
    const t = clickTarget(e.target);
    if (t) flash(t);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const t = clickTarget(e.target);
    if (t) flash(t);
  };
  root.addEventListener("pointerdown", onDown, { passive: true });
  root.addEventListener("keydown", onKey as EventListener);
  return () => {
    root.removeEventListener("pointerdown", onDown);
    root.removeEventListener("keydown", onKey as EventListener);
  };
}
