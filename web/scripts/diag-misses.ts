/**
 * 未検出ノートの段階別追跡（開発用の診断スクリプト）
 *
 * 使い方（web/ から）:
 *   npx vite-node scripts/diag-misses.ts <perception.json> <ref_points.json> [tol]
 *
 * 正解タブの各ノートについて、採譜パイプラインのどの段階で消えたかを分類する:
 *   OK            最終出力に存在（音高一致）
 *   ASSIGN_DROP   弦/フレット割当（tabassign）で消えた
 *   GATE_DROP     映像ゲート（gate）で消えた
 *   CLEAN_DROP    不要音クリーニング（clean）で消えた
 *   TONE_DROP     音色フィルタで消えた
 *   NEVER_DETECTED DSP（メロディ抽出）で最初から検出されていない
 */
import { readFileSync } from "node:fs";
import { cleanMelodyNotes } from "../server/core/clean";
import { gateNotes } from "../server/core/gate";
import { assignFrets } from "../server/core/tabassign";

const percPath = process.argv[2];
const refPath = process.argv[3];
const TOL = Number(process.argv[4] ?? 2.5);
if (!percPath || !refPath) {
  console.error("usage: vite-node scripts/diag-misses.ts <perception.json> <ref_points.json> [tol]");
  process.exit(1);
}

const perc = JSON.parse(readFileSync(percPath, "utf-8"));
const ref = JSON.parse(readFileSync(refPath, "utf-8"));

const OPEN: Record<number, number> = { 1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40 };

type N = { start: number; end: number; midi: number; tone?: number; evidence?: number };
const raw: N[] = perc.notes ?? [];
const toneMin = perc.separated ? 0.35 : 0.45;
const toneKept = raw.filter((n) => (n.tone ?? 0) >= toneMin);
const [cleaned] = cleanMelodyNotes(toneKept as never[]);
const gated = gateNotes(cleaned as never[], perc.play ?? null);
const assigned = assignFrets(gated.notes as never[], gated.laneHints, gated.fretHints);

const inWindow = (n: N, t: number) =>
  Math.abs(n.start - t) <= TOL || (n.start - TOL <= t && t <= n.end + TOL);
const near = (notes: N[], t: number, midi: number) =>
  notes.filter((n) => inWindow(n, t) && Math.round(n.midi) === midi);
const windowHits = (notes: N[], t: number) =>
  notes.filter((n) => inWindow(n, t)).map((n) => ({
    midi: Math.round(n.midi),
    start: +n.start.toFixed(2),
    tone: n.tone,
    ev: n.evidence,
  }));

const stageCounts = new Map<string, number>();
const lines: string[] = [];
for (const pt of ref) {
  const t = Number(pt.t);
  for (const rn of pt.notes ?? []) {
    const midi = OPEN[rn.string] + rn.fret;
    let stage: string;
    if (near(assigned as N[], t, midi).length) stage = "OK";
    else if (near(gated.notes as N[], t, midi).length) stage = "ASSIGN_DROP";
    else if (near(cleaned as N[], t, midi).length) stage = "GATE_DROP";
    else if (near(toneKept, t, midi).length) stage = "CLEAN_DROP";
    else if (near(raw, t, midi).length) stage = "TONE_DROP";
    else stage = "NEVER_DETECTED";
    stageCounts.set(stage, (stageCounts.get(stage) ?? 0) + 1);
    if (stage !== "OK") {
      const rawHits = near(raw, t, midi).map((h) => `midi${Math.round(h.midi)}@${h.start.toFixed(2)}(tone=${h.tone},ev=${h.evidence})`);
      const others = windowHits(raw, t).slice(0, 6);
      lines.push(
        `[${stage}] t=${t}s ref=(${rn.string},${rn.fret}) midi=${midi}` +
          (rawHits.length ? `  raw: ${rawHits.join(" ")}` : `  window: ${JSON.stringify(others)}`),
      );
    }
  }
}

console.log(`== stage attribution (tol=±${TOL}s) ==`);
for (const [k, v] of [...stageCounts.entries()].sort()) console.log(`  ${k}: ${v}`);
console.log("");
console.log(lines.join("\n"));
