import clsx from "clsx";

/** The three logos (D50). Files in public/brand, made from the owner's originals at 256 and 512 px. */
export const LOGOS = {
  polycracker: { src: "/brand/polycracker", alt: "PolyCracker" },
  crackerbot: { src: "/brand/crackerbot", alt: "CrackerBot" },
  "captain-polly": { src: "/brand/captain-polly", alt: "Captain Polly" },
} as const;
export type LogoKind = keyof typeof LOGOS;

export function Logo({ kind, size, className, decorative = false }: { kind: LogoKind; size: number; className?: string; decorative?: boolean }) {
  const l = LOGOS[kind];
  return (
    <img src={`${l.src}-${size > 200 ? 512 : 256}.webp`} srcSet={`${l.src}-256.webp 256w, ${l.src}-512.webp 512w`}
         sizes={`${size}px`} width={size} height={size} alt={decorative ? "" : l.alt} loading="lazy" decoding="async"
         className={clsx("rounded-xl", className)} />
  );
}

/** The parrot mark and the wordmark in the logo's colours: Poly (white), C (lime), racker (violet). */
export function Wordmark({ size = 28, className }: { size?: number; className?: string }) {
  return (
    <span className={clsx("flex items-center gap-2 font-extrabold tracking-tight", className)}>
      <img src="/brand/mark-128.png" alt="" width={size} height={size} className="rounded-lg" style={{ width: size, height: size }} />
      <span aria-label="PolyCracker">
        <span className="text-fg">Poly</span><span className="text-up">C</span><span className="text-info">racker</span>
      </span>
    </span>
  );
}
