/**
 * 押さえ方ランカー（学習済みMLP）のテスト
 * 特徴量が学習側（worker/train_ranker.py の combo_features）と
 * 一致すること、スコアの向きが正しいことを検証する。
 */
import { describe, expect, it } from "vitest";
import { comboFeatures, rankerPenalty, scoreCombo, RANKER_AVAILABLE } from "../server/core/ranker";

describe("押さえ方ランカー", () => {
  it("特徴量が学習側と一致する（固定ベクトル）", () => {
    // python: combo_features([(5, 7), (4, 2)]) と一致させる
    const f = comboFeatures([
      { string: 5, fret: 7, midi: 52 },
      { string: 4, fret: 2, midi: 52 },
    ]);
    // frets>0: 7, 2 → mean 4.5, sq 20.25, max 7, span 5, open 0,
    // string_span |4-5|=1, n_notes 2, midi_mean 52
    expect(f[0]).toBeCloseTo(4.5, 6);
    expect(f[1]).toBeCloseTo(20.25, 6);
    expect(f[2]).toBeCloseTo(7, 6);
    expect(f[3]).toBeCloseTo(5, 6);
    expect(f[4]).toBeCloseTo(0, 6);
    expect(f[5]).toBeCloseTo(1, 6);
    expect(f[6]).toBeCloseTo(2, 6);
    expect(f[7]).toBeCloseTo(52, 6);
  });

  it("開放弦は fret_mean に数えず n_open に数える", () => {
    const f = comboFeatures([
      { string: 5, fret: 5, midi: 50 },
      { string: 2, fret: 0, midi: 59 },
    ]);
    expect(f[0]).toBeCloseTo(5, 6);
    expect(f[4]).toBeCloseTo(1, 6);
  });

  it("学習済みモデルはスコアを返す（未学習でも0で安全）", () => {
    const a = scoreCombo([
      { string: 5, fret: 7, midi: 52 },
      { string: 4, fret: 2, midi: 52 },
    ]);
    const b = scoreCombo([
      { string: 4, fret: 2, midi: 52 },
      { string: 3, fret: 7, midi: 52 },
    ]);
    if (RANKER_AVAILABLE) {
      expect(Number.isFinite(a)).toBe(true);
      expect(rankerPenalty([{ string: 5, fret: 7, midi: 52 }])).toBeLessThanOrEqual(0.001);
    } else {
      expect(a).toBe(0);
      expect(b).toBe(0);
    }
  });

  it("推論が学習側（python）と一致する（独立実装でパリティ検証）", () => {
    if (!RANKER_AVAILABLE) return;
    // 重み JSON を使い、ranker.ts とは別の形でアンサンブルMLPを計算して一致を確認する
    const w = require("../shared/placement_ranker.json") as {
      mean: number[];
      std: number[];
      models: { w1: number[][]; b1: number[]; w2: number[][]; b2: number[] }[];
    };
    const manualScore = (combo: { string: number; fret: number; midi: number }[]): number => {
      const f = comboFeatures(combo);
      const x = f.map((v, i) => (v - w.mean[i]) / w.std[i]);
      let total = 0;
      for (const m of w.models) {
        let out = m.b2[0];
        for (let j = 0; j < m.b1.length; j++) {
          let s = m.b1[j];
          for (let i = 0; i < x.length; i++) {
            s += m.w1[j][i] * x[i];
          }
          out += Math.tanh(s) * m.w2[0][j];
        }
        total += out;
      }
      return total / w.models.length;
    };
    const c1 = [
      { string: 5, fret: 7, midi: 52 },
      { string: 4, fret: 2, midi: 52 },
    ];
    const c2 = [
      { string: 4, fret: 2, midi: 52 },
      { string: 3, fret: 7, midi: 62 },
    ];
    expect(scoreCombo(c1)).toBeCloseTo(manualScore(c1), 6);
    expect(scoreCombo(c2)).toBeCloseTo(manualScore(c2), 6);
  });
});
