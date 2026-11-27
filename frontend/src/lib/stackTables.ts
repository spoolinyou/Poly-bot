/** Tables marked `rt` stack on phones: each row becomes a block of "header: value" lines, so every
 *  column fits without sideways scrolling (CSS in index.css). This copies each column's header text
 *  onto its cells as `data-label`, for every `table.rt` on the page, as tables render or change. */

export function labelTables(root: ParentNode = document): number {
  let n = 0;
  root.querySelectorAll<HTMLTableElement>("table.rt").forEach((table) => {
    const heads = [...table.querySelectorAll<HTMLTableCellElement>("thead tr:last-child th")].map((th) => th.textContent?.trim() ?? "");
    if (!heads.length) return;
    table.querySelectorAll<HTMLTableRowElement>("tbody tr").forEach((tr) => {
      let col = 0;
      for (const td of tr.cells) {
        const label = heads[col] ?? "";
        if (td.getAttribute("data-label") !== label) { td.setAttribute("data-label", label); n++; }
        col += td.colSpan || 1;
      }
    });
  });
  return n;
}

let installed = false;

export function installTableLabels(): void {
  if (installed || typeof window === "undefined" || typeof MutationObserver === "undefined") return;
  installed = true;
  let queued = false;
  const run = () => { queued = false; labelTables(); };
  new MutationObserver(() => {
    if (!queued) { queued = true; requestAnimationFrame(run); }
  }).observe(document.body, { childList: true, subtree: true, characterData: true });
  run();
}
