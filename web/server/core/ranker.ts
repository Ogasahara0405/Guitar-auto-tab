/**
 * 押さえ方ランカー（深層学習で学習した重み）の推論
 *
 * worker/train_ranker.py が正解タブから学習した 2層 MLP（Tanh）の重み
 * （shared/placement_ranker.json）を読み、同時発音の割当候補にスコアを
 * 付ける。特徴量の定義・順序は学習側と完全に一致させている
 * （fret_mean / fret_mean² / fret_max / fret_span / n_open /
 *   string_span / n_notes / midi_mean）。
 *
 * 人間のタブは手のポジションを5〜10F帯に保つ傾向があり、
 * 低フレット優先の手書きコストとは系統的に異なる。学習モデルは
 * その選好を fret_mean² 項の曲線として捉える。
 */
import weightsJson from "../../shared/placement_ranker.json";

export interface RankerModel {
  w1: number[][];
  b1: number[];
  w2: number[][];
  b2: number[];
}

export interface RankerWeights {
  version: number;
  feats: string[];
  mean: number[];
  std: number[];
  /** v2: ブートストラップ・アンサンブルのモデル群（スコアは平均） */
  models: RankerModel[];
}

const weights = weightsJson as unknown as RankerWeights;
export const RANKER_AVAILABLE = Array.isArray(weights?.models) && weights.models.length > 0;

/** 割当1個分（弦・フレット・音高）。弦番号の系は学習側と異なってよい（差分だけ使う） */
export interface RankNote {
  string: number;
  fret: number;
  midi: number;
}

/** 組合せ特徴量（8次元・学習側 combo_features と同一） */
export function comboFeatures(combo: RankNote[]): number[] {
  const frets = combo.filter((c) => c.fret > 0).map((c) => c.fret);
  const fMean = frets.length ? frets.reduce((a, b) => a + b, 0) / frets.length : 0;
  const strings = combo.map((c) => c.string);
  return [
    fMean,
    fMean * fMean,
    Math.max(0, ...combo.map((c) => c.fret)),
    frets.length ? Math.max(...frets) - Math.min(...frets) : 0,
    combo.filter((c) => c.fret === 0).length,
    strings.length ? Math.max(...strings) - Math.min(...strings) : 0,
    combo.length,
    combo.reduce((a, c) => a + c.midi, 0) / Math.max(combo.length, 1),
  ];
}

/** MLP（Tanh）1個分のスコア */
function modelScore(m: RankerModel, x: number[]): number {
  const h = m.b1.map((bi, j) => {
    let s = bi;
    for (let i = 0; i < x.length; i++) s += x[i] * m.w1[j][i];
    return Math.tanh(s);
  });
  let out = m.b2[0] ?? 0;
  for (let j = 0; j < h.length; j++) out += h[j] * (m.w2[0]?.[j] ?? 0);
  return out;
}

/** アンサンブル平均スコア。高いほど人間の押さえ方に近い */
export function scoreCombo(combo: RankNote[]): number {
  if (!RANKER_AVAILABLE) return 0;
  const x = comboFeatures(combo).map((v, i) => (v - (weights.mean[i] ?? 0)) / (weights.std[i] || 1));
  let total = 0;
  for (const m of weights.models) total += modelScore(m, x);
  return total / weights.models.length;
}

/** DP コストに加えるペナルティ（スコアが高いほど低コスト）。
 * スケールは映像の手がかり（slack 許容内）が覆されない程度に抑える。 */
const PENALTY_SCALE = 0.25;

export function rankerPenalty(combo: RankNote[]): number {
  return RANKER_AVAILABLE ? -PENALTY_SCALE * scoreCombo(combo) : 0;
}
