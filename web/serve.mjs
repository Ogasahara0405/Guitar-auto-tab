/**
 * サーバー監督プロセス: .output のサーバーを起動し、異常終了したら自動で再起動する。
 *
 * 経緯: 実行環境側（バックグラウンドプロセスの管理）からサーバープロセスが
 * スタックトレースなし・終了コード4で終了させられることがある（アプリのコードに
 * exit(4) は存在しない）。APIが突然応答しなくなる「APIエラー」対策として、
 * 終了を検知して2秒後に自動再起動する。
 *
 * 起動: node web/serve.mjs   （run.bat から呼ばれる）
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = process.env.GAT_ROOT || resolve(here, "..");
const server = join(here, ".output", "server", "index.mjs");

if (!existsSync(server)) {
  console.error("[serve] server build not found: " + server + " (run: npm run build)");
  process.exit(1);
}

const env = {
  ...process.env,
  GAT_ROOT: process.env.GAT_ROOT || root,
  GAT_PYTHON:
    process.env.GAT_PYTHON ||
    (process.platform === "win32"
      ? join(root, ".venv", "Scripts", "python.exe")
      : join(root, ".venv", "bin", "python")),
  PORT: process.env.PORT || "8000",
};

let stopping = false;
for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    stopping = true;
  });
}

let restarts = 0;
while (!stopping) {
  const child = spawn(process.execPath, [server], { stdio: "inherit", env });
  const code = await new Promise((res) => {
    child.on("exit", (c, sig) => res(sig ? 1 : (c ?? 0)));
    child.on("error", () => res(1));
  });
  if (stopping) break;
  restarts += 1;
  console.error(`[serve] server exited (code=${code}) -> restarting in 2s (restart #${restarts})`);
  await new Promise((r) => setTimeout(r, 2000));
}
