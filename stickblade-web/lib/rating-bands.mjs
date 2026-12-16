/** Connected components of the closed-CI overlap graph, NOT significance tests.
 * Sweep by lower bound (not point estimate); a wide late interval may bridge
 * previously disjoint intervals. Group order and row order use rating instead.
 */
function bandLabel(index) {
  let n = index;
  let out = "";
  do {
    out = String.fromCharCode(97 + (n % 26)) + out;
    n = Math.floor(n / 26) - 1;
  } while (n >= 0);
  return out;
}

export function tieBands(rows) {
  const valid = [], unknown = [];
  for (const r of rows) {
    if (Number.isFinite(r.ci_low) && Number.isFinite(r.ci_high) && r.ci_low <= r.ci_high) valid.push(r);
    else unknown.push(r);
  }
  valid.sort((a,b) => a.ci_low-b.ci_low);
  const groups = [];
  for (const r of valid) {
    const last = groups.at(-1);
    if (last && r.ci_low <= last.max) {
      last.max = Math.max(last.max, r.ci_high); last.rows.push(r);
    } else groups.push({max:r.ci_high, rows:[r]});
  }
  groups.push(...unknown.map(r=>({rows:[r]})));
  groups.forEach(g=>g.rows.sort((a,b)=>b.rating-a.rating));
  groups.sort((a,b)=>b.rows[0].rating-a.rows[0].rating);
  return groups.map((g,i)=>({letter:bandLabel(i), rows:g.rows}));
}
