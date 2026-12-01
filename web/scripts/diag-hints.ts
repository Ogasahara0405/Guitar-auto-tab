/**
 * ヒント経路の診断（開発用）: perception.json から
 * gateNotes の fretHints / laneHints の件数と、割当への影響を確認する
 *
 * 使い方（web/ から）:
 *   npx vite-node scripts/diag-hints.ts <perception.json>
 */
import { readFileSync } from "node:fs";
import { cleanMelodyNotes } from "../server/core/clean";
import { gateNotes } from "../server/core/gate";
import { assignFrets, type RawNote } from "../server/core/tabassign";

const perc = JSON.parse(readFileSync(process.argv[2], "utf-8"));
const kept = (perc.notes as any[]).filter((n) => (n.tone ?? 1) >= 0.35);
const [cleaned] = cleanMelodyNotes(kept as never[]);
const gated = gateNotes(cleaned as never[], perc.play ?? null);

console.log("kept/cleaned/gated notes:", kept.length, cleaned.length, gated.notes.length);
console.log("fretHints:", gated.fretHints.size, "laneHints:", gated.laneHints.size);
const fh = [...gated.fretHints.entries()].slice(0, 8);
console.log("fretHints sample:", fh);
const lh = [...gated.laneHints.entries()].slice(0, 8);
console.log("laneHints sample:", lh);

const withH = assignFrets(gated.notes as RawNote[], gated.laneHints, gated.fretHints);
const noH = assignFrets(gated.notes as RawNote[], null, null);
let diff = 0;
const examples: string[] = [];
for (let i = 0; i < withH.length && i < noH.length; i++) {
  const a = withH[i];
  const b = noH[i];
  if (a.string !== b.string || a.fret !== b.fret) {
    diff++;
    if (examples.length < 8) {
      examples.push(
        `t=${a.start.toFixed(2)} midi=${Math.round(a.midi)}: 有り(${a.string},${a.fret}) 無し(${b.string},${b.fret}) hint=${gated.fretHints.get(String(a.start).includes(".") ? a.start : a.start) ?? "?"}`,
      );
    }
  }
}
console.log("placements differing:", diff, "/", withH.length);
for (const e of examples) console.log("  ", e);
