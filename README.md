# LoL ランクマッチ勝敗予想クイズ

League of Legends の過去ソロデュオランク戦から1試合を出題し、限られた情報だけで **WIN / LOSE** を推理する Web クイズです。

**公開中:** https://lol-rank-quiz.duckdns.org/

## できること

| モード | 内容 |
|---|---|
| **ソロ** | 1人プレイ。連続正解・正答率。問題の共有URL |
| **協力** | 招待URLで集合。投票は公開。多数決（同数はホスト優先）。チーム連勝 |
| **対戦** | 秘密投票。個人の正答率・順位（ビリ含む）。10問ごとに中間発表 |

そのほか:

- 出題対象の Riot ID を指定（途中変更もホスト可能）
- KDA / ロール / レベル / 構成などネタバレしないヒント表示
- パッチノートへのリンク（シーズン番号→カレンダー版の解決つき）
- マルチは約1.5秒ポーリングで画面同期
- リメイク試合の除外、直近15問の出題クールダウン

## 技術スタック

| 層 | 採用 |
|---|---|
| 言語 | Python 3 |
| Web | Flask + Jinja2 テンプレート |
| ORM / DB | Flask-SQLAlchemy / SQLite（単一サーバー想定） |
| 本番WSGI | Gunicorn |
| リバプロ / TLS | Nginx + Let's Encrypt（certbot） |
| フロント | サーバーレンダリング + 素の JS（マルチ同期）。主要レイアウトは素の CSS（CDN依存を避ける） |
| 外部API | Riot Games API（ACCOUNT-V1 / MATCH-V5）、Data Dragon |
| テスト | pytest |
| インフラ | AWS Lightsail（Ubuntu）+ DuckDNS（無料ホスト名） |

### 仕組み（要約）

- 試合ID一覧をキャッシュし、詳細は出題時に取得（差分更新で最新から既知IDまで）
- ソロは Flask session、マルチは cookie のルームトークンで参加状態を保持
- 招待・共有URLは `PUBLIC_BASE_URL`（未設定時は LAN IP 推定）で絶対URL化

## リポジトリ構成

| パス | 役割 |
|---|---|
| `app.py` | ルーティング・共有URL・パッチ解決入口 |
| `wsgi.py` | 本番 Gunicorn 入口 |
| `models.py` | players / matches / quiz_logs / rooms / room_players |
| `riot_api.py` | Riot API・差分同期・クイズ/結果DTO・パッチURL解決 |
| `quiz_service.py` | 抽選・クールダウン・ソロ補助・統計 |
| `room_service.py` | マルチルーム（投票締切・協力/対戦ルール） |
| `templates/` | UI |
| `tests/` | pytest |
| `deploy/` | systemd / Nginx / Lightsail 手順 |
| `SPEC.md` | 仕様 |
| `PRODUCT.md` | Riot Developer Portal 申請文面 |

## セットアップ（ローカル）

```powershell
cd C:\lol-rank-quiz
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

`.env` 例:

```
RIOT_API_KEY=RGAPI-xxxxx
SECRET_KEY=なんでも長い文字列
# 本番・他端末共有時
# PUBLIC_BASE_URL=https://lol-rank-quiz.duckdns.org
```

- Development APIキーは約24時間で失効
- Personal / Production キーは申請後（本公開環境では Personal を使用）

```powershell
python app.py
```

- PC: http://127.0.0.1:5000/
- 同一Wi-Fiのスマホ: `http://<PCのLAN IP>:5000/`

スキーマを大きく変えたあとは DB を作り直す:

```powershell
Remove-Item .\instance\quiz.db -ErrorAction SilentlyContinue
python app.py
```

## 遊び方

1. トップでモード選択（ソロ / 協力 / 対戦）
2. 出題対象の Riot ID を入力（マルチはニックネームも）
3. ヒントだけ見て WIN / LOSE
4. マルチは招待URLを共有。全員投票で自動締切

隠し統計: `/stats`（ナビには出ない）

## テスト

```powershell
pytest -q
```

## 本番

AWS Lightsail（安価な Ubuntu）+ Gunicorn + Nginx + SQLite。  
HTTPS は DuckDNS 等のホスト名 + certbot。  
手順の詳細は [deploy/LIGHTSAIL.md](deploy/LIGHTSAIL.md)。
