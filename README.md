# hcdash

herdr-core（`hc`）で動いているターミナルやエージェントを一覧する TUI ダッシュボードです。

- エージェントの状態を、hc が報告する言葉のまま色分けして表示します（working・blocked・error・done・idle・finished。状態を報告しないシェルなどは live）
- 上下キー（`j` / `k` も可）でエージェントを選び、Enter でそのエージェントに接続します（`hc attach`）。`Ctrl+\` で切り離すとダッシュボードに戻ります
- working から done・idle に変わったとき、blocked や error になったときに通知音を鳴らします
- 親子関係（Launcher → Orchestrator → 各ワーカー）をツリーで表示します
- 作業ディレクトリ（ルートのターミナルの `cwd` の末尾）ごとにまとめて表示します

表示は `hc events --json` を購読して更新するため、定期的な問い合わせはしません。
`hc` に対しては読み取り（`events` / `get`）と `attach` だけを行い、送信や終了などの操作はしません。

## 必要なもの

- `hc`（herdr-core）が `PATH` にあること
- Python 3.11 以上と [uv](https://docs.astral.sh/uv/)
- 通知音には macOS の `afplay` を使います。ない環境では端末のベルを鳴らします

## 使い方

```sh
# リポジトリで直接実行
uv run hcdash

# コマンドとして入れる
uv tool install -e .
hcdash
```

### オプション

| オプション | 内容 |
|---|---|
| `--all` | 終了したターミナルも表示します |
| `--label K=V` | このラベルを持つターミナルだけ表示します（複数指定可。例: `--label multi-agent.run=ma-2375-20261207`） |
| `--no-sound` | 通知音を鳴らしません |
| `--sound-done FILE` / `--sound-blocked FILE` / `--sound-error FILE` | 通知音を差し替えます |
| `--hc PATH` | `hc` のパスを指定します（環境変数 `HCDASH_HC` でも指定可） |

### キー操作

| キー | 動作 |
|---|---|
| `↑` `↓` / `k` `j` | 選択を移動 |
| `Enter` | 選んだエージェントに接続（グループの行では開閉） |
| `o` | 見るだけで接続（`hc attach --observe`。入力しません） |
| `Space` | ツリーを開閉 |
| `f` | 終了したターミナルの表示を切り替え |
| `m` | 通知音の消音を切り替え |
| `r` | `hc events` に接続し直して全体を読み込み直す |
| `q` | 終了 |

## 通知音の規則

| 状態の変化 | 既定の音 |
|---|---|
| working → done・idle | Glass |
| blocked になった（permission / question / auth） | Ping |
| error になった | Basso |

起動直後に読み込んだ状態や、エージェントの起動時の idle では鳴りません。
1.5 秒以内に続いた通知は、より重要なもの（error > blocked > done）だけ鳴らします。

## 開発

```sh
uv sync
uv run pytest
```
