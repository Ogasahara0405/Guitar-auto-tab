/**
 * 映像ゲート（gate.ts）のテスト
 * 旧: tests/test_pipeline.py の test_video_gate（選別・声の絞り込み・レーン反映）と
 *     test_fret_markers（フレット推定の反映）を、合成 play データで移植
 * （映像からの play 生成そのものは Python 側 test_dsp.py が検証する）。
 */
import { describe, expect, it } from "vitest";
import { fretAt, gateChords, gateNotes } from "../server/core/gate";
import type { PlayData, PerceptionNote } from "../shared/schema";

function synthPlay(overrides: Partial<PlayData> = {}): PlayData {
  const times: number[] = [];
  const energy: number[] = [];
  for (let i = 0; i < 48; i++) {
    const t = i / 12;
    times.push(t);
    // 動作バースト1: 0.5〜0.9秒 / バースト2: 1.8〜2.2秒 / 2.6〜3.6秒は無動作
    const burst = (t >= 0.5 && t < 0.9) || (t >= 1.8 && t < 2.2);
    energy.push(burst ? 0.2 : 0.0);
  }
  return {
    times,
    energy,
    events: [
      { t: 0.7, strength: 0.2, y: 40, width: 8, units: 0.5 },
      { t: 2.0, strength: 0.2, y: 200, width: 8, units: 0.5 },
    ],
    band: [20, 220],
    p90: 0.15,
    neck_xs: times.map(() => null),
    neck_ys: times.map(() => null),
    fret_map: null,
    hands: null,
    ...overrides,
  };
}

const notes: PerceptionNote[] = [
  { start: 0.7, end: 1.0, midi: 52, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
  { start: 2.0, end: 2.3, midi: 64, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
  { start: 3.1, end: 3.4, midi: 57, evidence: 1.0, tone: 1.0, bend: null, vibrato: null }, // 映像で演奏なし
];

describe("gateNotes", () => {
  it("映像で演奏動作が確認できない位置のノートを除去する", () => {
    const play = synthPlay();
    const { notes: kept, dropped } = gateNotes(notes, play);
    expect(kept.map((n) => n.start)).toEqual([0.7, 2.0]);
    expect(dropped).toBe(1);
  });

  it("単弦ピッキングの映像に3声が乗った場合は弱い声を絞る", () => {
    const play = synthPlay();
    const voices: PerceptionNote[] = [
      { start: 0.7, end: 1.0, midi: 52, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
      { start: 0.72, end: 1.0, midi: 57, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
      { start: 0.74, end: 1.0, midi: 59, evidence: 0.3, tone: 1.0, bend: null, vibrato: null },
    ];
    const { notes: kept } = gateNotes(voices, play);
    expect(kept.map((n) => n.start)).toEqual([0.7, 0.72]);
  });

  it("単弦ピッキングの弦位置（レーン）を手がかりとして返す", () => {
    const play = synthPlay();
    const { laneHints } = gateNotes(notes, play);
    expect(laneHints.size).toBe(2);
    expect(laneHints.get(0.7)).toEqual([0, 2]);
    expect(laneHints.get(2.0)).toEqual([1, 2]);
  });

  it("映像に動きがない（情報がない）場合は選別しない（安全側）", () => {
    const play = synthPlay({ p90: 0 });
    const { notes: kept, dropped } = gateNotes(notes, play);
    expect(kept).toHaveLength(3);
    expect(dropped).toBe(0);
  });

  it("映像が無い（null）場合は選別しない", () => {
    const { notes: kept, dropped } = gateNotes(notes, null);
    expect(kept).toHaveLength(3);
    expect(dropped).toBe(0);
  });

  it("指板マーカーのフレット推定を手がかりとして返す（斜めネックの2D軸対応）", () => {
    // 30度傾いた指板軸: 原点(200,150)・スケール長500（マーカー座標640x320基準）
    const th = Math.PI / 6;
    const dxf = Math.cos(th);
    const dyf = Math.sin(th);
    const fmap = {
      a: 30, b: 500, w: 640, h: 320, cx: 200, cy: 150, dx: dxf, dy: dyf,
      inliers: 9, residual: 0.5,
    };
    const uOf = (f: number) => 30 + 500 * (1 - 2 ** (-f / 12));
    // 動作解析フレーム（320x240）の座標に変換して左手位置を模擬する
    const toMotion = (u: number): [number, number] => [
      ((200 + dxf * u) * 320) / 640,
      ((150 + dyf * u) * 240) / 320,
    ];
    const times: number[] = [];
    const energy: number[] = [];
    const neck_xs: (number | null)[] = [];
    const neck_ys: (number | null)[] = [];
    for (let i = 0; i < 48; i++) {
      const t = i / 12;
      times.push(t);
      const inBurst1 = t >= 0.5 && t < 0.9;
      const inBurst2 = t >= 1.8 && t < 2.2;
      energy.push(inBurst1 || inBurst2 ? 0.2 : 0.0);
      const u = inBurst1 ? uOf(7) : inBurst2 ? uOf(17) : null;
      const xy = u === null ? null : toMotion(u);
      neck_xs.push(xy ? xy[0] : null);
      neck_ys.push(xy ? xy[1] : null);
    }
    const play = synthPlay({ times, energy, neck_xs, neck_ys, fret_map: fmap });
    const { notes: kept, fretHints } = gateNotes(notes, play);
    expect(kept).toHaveLength(2);
    expect(Math.abs((fretHints.get(0.7) ?? 99) - 7)).toBeLessThanOrEqual(1.5);
    expect(Math.abs((fretHints.get(2.0) ?? 99) - 17)).toBeLessThanOrEqual(1.5);
  });
});

describe("fretAt", () => {
  const fmap = { a: 40, b: 580, w: 640, h: 320, cx: null, cy: null, dx: null, dy: null, inliers: 8, residual: 1.0 };
  it("指板座標をフレット番号に変換する（xのみ・後方互換）", () => {
    const x7 = 40 + 580 * (1 - 2 ** (-7 / 12));
    expect(fretAt(x7, null, fmap)).toBe(7);
    const x17 = 40 + 580 * (1 - 2 ** (-17 / 12));
    expect(fretAt(x17, null, fmap)).toBe(17);
  });
  it("ネック外・音域外は null", () => {
    expect(fretAt(10, null, fmap)).toBeNull(); // ナットより前
    expect(fretAt(619, null, fmap)).toBeNull(); // スケール長の75%以上
  });
  it("斜めの指板軸（2D）でもフレット番号に変換できる", () => {
    // 30度傾いた指板軸: 原点 (200, 150)、方向 (cos30, sin30)
    const th = Math.PI / 6;
    const dxf = Math.cos(th);
    const dyf = Math.sin(th);
    const diag = { a: 30, b: 500, w: 640, h: 320, cx: 200, cy: 150, dx: dxf, dy: dyf, inliers: 9, residual: 0.5 };
    for (const f of [3, 7, 12, 17]) {
      const u = 30 + 500 * (1 - 2 ** (-f / 12));
      const x = 200 + dxf * u;
      const y = 150 + dyf * u;
      expect(fretAt(x, y, diag), `fret ${f}`).toBe(f);
    }
  });
});

describe("gateChords", () => {
  it("ストラムが見えない区間のコードを出さない", () => {
    const play = synthPlay();
    const chords = [
      { start: 0.7, end: 1.5, label: "Am" },
      { start: 3.1, end: 3.9, label: "E" }, // 映像で演奏なし
    ];
    const { chords: kept, dropped } = gateChords(chords, play);
    expect(kept.map((c) => c.label)).toEqual(["Am"]);
    expect(dropped).toBe(1);
  });
});

describe("hands（深層学習の手の追跡）のヒント", () => {
  const obs = (fret: number | null, lane: number | null, conf = 0.9) => ({
    x: 0.5,
    y: 0.4,
    fret,
    string_lane: lane,
    string_lanes: 6,
    conf,
  });
  const sample = (t: number, fretting: ReturnType<typeof obs> | null) => ({ t, fretting, picking: null });

  it("手の追跡のフレットを優先して fretHints にする（neck_xs 無しでも）", () => {
    const play = synthPlay({
      hands: {
        fps: 8,
        frames: 32,
        samples: [
          sample(0.65, obs(7, 2)),
          sample(0.75, obs(7, 2)),
          sample(1.95, obs(14, 0)),
          sample(2.05, obs(14, 0)),
        ],
      },
    });
    const { notes: kept, fretHints } = gateNotes(notes, play);
    expect(kept.map((n) => n.start)).toEqual([0.7, 2.0]);
    expect(fretHints.get(0.7)).toBe(7);
    // midi 64 の押さえ方（0/5/9/14/19F）に整合する 14 が使われる
    expect(fretHints.get(2.0)).toBe(14);
  });

  it("手の追跡の弦レーンを laneHints にする", () => {
    const play = synthPlay({
      hands: { fps: 8, frames: 32, samples: [sample(0.65, obs(5, 2)), sample(0.75, obs(5, 2))] },
    });
    const { laneHints } = gateNotes(notes, play);
    expect(laneHints.get(0.7)).toEqual([2, 6]);
  });

  it("信頼度が低い手の観測は使わず従来のヒントにフォールバックする", () => {
    const play = synthPlay({
      hands: { fps: 8, frames: 32, samples: [sample(0.65, obs(7, 2, 0.3))] },
    });
    const { fretHints, laneHints } = gateNotes(notes, play);
    expect(fretHints.get(0.7)).toBeUndefined();
    // 従来のイベント由来のレーンヒント（画面上レーン0/2）が使われる
    expect(laneHints.get(0.7)).toEqual([0, 2]);
  });

  it("コード（同時発音）には弦レーンを割り当てない", () => {
    const chord: PerceptionNote[] = [
      { start: 0.7, end: 1.0, midi: 52, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
      { start: 0.71, end: 1.0, midi: 57, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
    ];
    const play = synthPlay({
      hands: { fps: 8, frames: 32, samples: [sample(0.65, obs(5, 2)), sample(0.75, obs(5, 2))] },
    });
    const { laneHints } = gateNotes(chord, play);
    expect(laneHints.has(0.7)).toBe(false);
  });

  it("自己校正（fret未計算の観測＋fret_map）でもフレットを投影できる", () => {
    // 手の観測は fret:null（分析時は校正が未確定）だが、play.fret_map が
    // 後から付く（自己校正）ので、ヒント生成時に座標からフレットを求める
    const fmap = { a: 100, b: 300, w: 480, h: 320, cx: null, cy: null, dx: null, dy: null, inliers: 8, residual: 0.3 };
    const x7 = (100 + 300 * (1 - 2 ** (-7 / 12))) / 480;
    const play = synthPlay({
      fret_map: fmap,
      hands: {
        fps: 8,
        frames: 32,
        samples: [
          sample(0.65, { x: x7, y: 0.5, fret: null, string_lane: null, string_lanes: null, conf: 0.9 }),
          sample(0.75, { x: x7, y: 0.5, fret: null, string_lane: null, string_lanes: null, conf: 0.9 }),
        ],
      },
    });
    const { fretHints } = gateNotes(notes, play);
    expect(fretHints.get(0.7)).toBe(7);
  });

  it("指先×音高整合スキャンで弾いている指のフレットを選ぶ", () => {
    // midi 52 の押さえ方の候補フレットは 2/7/12。フレット5の指先は
    // 整合せず、フレット7の指先だけがヒントになる（弾いている指の特定）
    const fmap = { a: 100, b: 300, w: 480, h: 320, cx: null, cy: null, dx: null, dy: null, inliers: 8, residual: 0.3 };
    const x = (n: number) => (100 + 300 * (1 - 2 ** (-n / 12))) / 480;
    const obsTips = {
      x: x(5),
      y: 0.5,
      tips: [
        [x(5), 0.5],
        [x(7), 0.45],
      ],
      fret: null,
      string_lane: null,
      string_lanes: null,
      conf: 0.9,
    };
    const play = synthPlay({
      fret_map: fmap,
      hands: { fps: 8, frames: 32, samples: [sample(0.65, obsTips), sample(0.75, obsTips)] },
    });
    const oneNote: PerceptionNote[] = [
      { start: 0.7, end: 1.0, midi: 52, evidence: 1.0, tone: 1.0, bend: null, vibrato: null },
    ];
    const { fretHints } = gateNotes(oneNote, play);
    expect(fretHints.get(0.7)).toBe(7);
  });
});
