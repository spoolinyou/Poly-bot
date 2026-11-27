export const STATE_STYLE: Record<string, { cls: string; label: string; help: string }> = {
  HALTED: { cls: "bg-down/[0.07] text-down border-down/35", label: "HALTED", help: "Data or system problem — no trades." },
  NO_TRADE_RISK: { cls: "bg-warn/[0.06] text-warn border-warn/30", label: "NO-TRADE: RISK", help: "Conditions too risky to trade (wide spread, chop, thin or spoof-like book). The call is still made and graded." },
  NO_TRADE_NO_EDGE: { cls: "bg-transparent text-muted border-line2", label: "NO-TRADE: NO EDGE", help: "Direction may be clear, but the price already reflects it." },
  WATCHING: { cls: "bg-transparent text-muted border-line2", label: "WATCHING", help: "Window open, gathering data." },
  UNDECIDED: { cls: "bg-transparent text-muted border-line2", label: "UNDECIDED", help: "Signals conflict or near 50/50." },
  LEAN: { cls: "bg-info/[0.05] text-info border-info/25", label: "LEAN", help: "Bias below the entry threshold (info only)." },
  CALLED: { cls: "bg-info/[0.08] text-info border-info/40", label: "CALLED", help: "Above the entry threshold; could still flip." },
  LOCKED: { cls: "bg-lock/[0.08] text-lock border-lock/45", label: "LOCKED", help: "Final call: confidence and distance thresholds met." },
  LOCKED_AT_RISK: { cls: "bg-lock/[0.05] text-warn border-warn/35", label: "LOCKED · AT RISK", help: "Locked call whose live confidence dropped; the call stands." },
  FLIPPED: { cls: "bg-warn/[0.07] text-warn border-warn/35", label: "FLIPPED", help: "A CALLED reversed. If it never flips back, the market is graded wrong whatever the outcome." },
  RESOLVED: { cls: "bg-up/[0.06] text-up border-up/30", label: "RESOLVED", help: "Settled and graded." },
};

/** How a settled market's graded call reads. A call that reversed and never came back is wrong
 *  even when the side it ended on won (the first call was wrong). */
export function resultLabel(result: string, flippedFrom?: string | null, finalSide?: string | null): { text: string; title: string } {
  if (result === "WIN" && !flippedFrom) return { text: "right", title: "" };
  if (result === "LOSS" || (result === "WIN" && flippedFrom)) {
    if (flippedFrom) {
      return {
        text: "wrong (flipped)",
        title: `The call reversed from ${flippedFrom}${finalSide ? ` to ${finalSide}` : ""} and never came back, so it is graded wrong whatever the outcome.`,
      };
    }
    return { text: "wrong", title: "" };
  }
  return {
    text: "no call",
    title: "No call to grade: confidence never reached the CALLED bar, or the market was voided. Before 12 Nov 2026, calls made while trading was paused were not recorded either.",
  };
}
