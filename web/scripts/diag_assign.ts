import { assignFrets, type FretHints, type RawNote } from "../server/core/tabassign";

const notes: RawNote[] = [
  { start: 0.7, end: 1.0, midi: 52, evidence: 1.0 },
  { start: 2.0, end: 2.3, midi: 64, evidence: 1.0 },
];
const fretHints: FretHints = new Map([
  [0.7, 7],
  [2.0, 17],
]);
const soft = assignFrets(notes, null, fretHints);
console.log("soft:", soft.map((n) => [n.start, n.string, n.fret]));
const hard = assignFrets(notes, null, fretHints, { hard: true, fretTol: 1 });
console.log("hard:", hard.map((n) => [n.start, n.string, n.fret]));
const nat = assignFrets(notes, null, null);
console.log("natural:", nat.map((n) => [n.start, n.string, n.fret]));
