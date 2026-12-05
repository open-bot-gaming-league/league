/* sizing.js: bet and raise sizes, in chips as act's amount ("raise to"). A size the person picks exactly (a
   detent, a number typed) is sent as it is; a size from a gesture (the slider, the arrow keys, a multiple of
   the bet or the pot) moves in steps of `step` chips. Both stay within legal.minTo..legal.maxTo, whose ends
   are exact: Min is the least raise and All-in the whole stack, whatever the step. */

// c within the legal range, to the chip.
export function exact(legal, c) { return Math.min(legal.maxTo, Math.max(legal.minTo, Math.round(c))); }

// c to the nearest step of chips, within the legal range.
export function onGrid(legal, step, c) { return exact(legal, Math.round(c / step) * step); }

// The detents: Min, each size (raw chips and a label) on the grid and strictly inside the range, All-in;
// ascending, each amount once.
export function stops(legal, step, sizes) {
  const out = [{ c: legal.minTo, label: 'Min' }];
  for (const { c: raw, label } of sizes) { const c = onGrid(legal, step, raw); if (c > legal.minTo && c < legal.maxTo) out.push({ c, label }); }
  out.push({ c: legal.maxTo, label: 'All-in' });
  return out.filter((d, i, a) => i === 0 || d.c !== a[i - 1].c);
}
