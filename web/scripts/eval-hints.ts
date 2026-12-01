/**
 * フレットヒントの精度評価（開発用）: 正解タブ（ref_points）と突き合わせ、
 * ヒントが正解のフレット ±2 に届いているかを測る
 *
 * 使い方（web/ から）:
 *   npx vite-node scripts/eval-hints.ts <perception.json> <ref_points.json> <ours.json>
 */
import { readFileSync } from "node:fs";
import { cleanMelodyNotes } from "../server/core/clean";
import { gateNotes } from "../server/core/gate";

const perc = JSON.parse(readFileSync(process.argv[2], "utf-8"));
const ref = JSON.parse(readFileSync(process.argv[3], "utf-8"));
const ours = JSON.parse(readFileSync(process.argv[4], "utf-8"));

const kept = (perc.notes as any[]).filter((n: any) => (n.tone ?? 1) >= 0.35);
const [cleaned] = cleanMelodyNotes(kept as never[]);
const gated = gateNotes(cleaned as never[], perc.play ?? null);
const hints: [number, number][] = [...gated.fretHints.entries()].map(([t, f]) => [Number(t), Number(f)]);

const OPEN: Record<number, number> = { 1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40 };
const OPEN_SET = new Set(Object.values(OPEN));
let total = 0;
let matched = 0;
let present = 0;
let ok = 0;
let nearTotal = 0;
let nearOk = 0;
for (const pt of ref) {
  const t = Number(pt.t);
  for (const rn of pt.notes ?? []) {
    total++;
    const midi = OPEN[rn.string] + rn.fret;
    const cand = (ours.notes ?? []).filter(
      (n: any) => Math.abs(n.start - t) <= 2.5 && Math.round(n.midi) === midi,
    );
    if (!cand.length) continue;
    matched++;
    const n0 = cand[0];
    const hs = hints.filter(([ht]) => Math.abs(ht - n0.start) <= 0.3).map(([, f]) => f);
    if (!hs.length) continue;
    present++;
    const hit = hs.some((h) => Math.abs(h - rn.fret) <= 2);
    if (hit) ok++;
    // 開放弦で弾かれるノートは手の位置と無関係なので別建てで数える
    const isFrettedRef = rn.fret > 0;
    const nearAlign = Math.abs(n0.start - t) <= 0.5;
    if (isFrettedRef && nearAlign) {
      nearTotal++;
      if (hit) nearOk++;
    }
    if (!hit && present <= 15) {
      console.log(
        `  miss-hint t=${t} ref=(${rn.string},${rn.fret}) midi=${midi} ours@${n0.start.toFixed(2)} dt=${(n0.start - t).toFixed(2)} hints=${JSON.stringify(hs)}`,
      );
    }
  }
}
console.log(`ref notes: ${total}`);
console.log(`pitch-matched (our note exists ±2.5s): ${matched}`);
console.log(`of those, hint present: ${present}`);
console.log(`hint within ±2 of ref fret: ${ok} (${Math.round((100 * ok) / Math.max(present, 1))}%)`);
console.log(
  `【精度評価】押弦フレットのノート×時刻一致±0.5s: ${nearOk}/${nearTotal} = ${Math.round((100 * nearOk) / Math.max(nearTotal, 1))}%`,
);
