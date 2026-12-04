# LoL ランクマッチ勝敗予想クイズ

League of Legends のデータを使った小さな Web クイズです。過去のソロデュオランク戦から1試合を出題し、限られた情報だけで **WIN / LOSE** を推理します。ゲームデータの取得は公式の Riot Games API（ACCOUNT-V1 / MATCH-V5）と Data Dragon に限り、動かし方と仕組みはこの README にまとめています。

**公開中:** https://lol-rank-quiz.duckdns.org/

## 作ったもの（このリポジトリ）

- **ソロ** — 1人プレイ。連続正解・正答率。問題の共有URL
- **協力** — 招待URLで集合。投票は公開。多数決（同数はホスト優先）。チーム連勝
- **対戦** — 秘密投票。個人の正答率・順位。10問ごとに中間発表

あわせて、パッチノートへのリンク解決、リメイク除外、直近15問の出題クールダウン、マルチの約1.5秒ポーリング同期などがあります。

## 使っている技術

- Python / Flask / Jinja2 / Flask-SQLAlchemy
- SQLite（単一サーバー想定。データはサーバー上の DB ファイル）
- Gunicorn + Nginx + Let's Encrypt（本番）
- Riot Games API、Data Dragon
- pytest
- AWS Lightsail、DuckDNS（公開ホスト名）

フロントはサーバーレンダリングと素の JavaScript / CSS です（マルチ同期のポーリング含む）。

### 仕組み（要約）

- 試合ID一覧をキャッシュし、詳細は出題時に取得（差分更新）
- ソロは Flask session、マルチは cookie のルームトークンで参加状態を保持
- 招待・共有URLは `PUBLIC_BASE_URL` で絶対URL化（未設定時は LAN IP を推定）

## リポジトリ構成

| パス | 役割 |
|---|---|
| `app.py` | ルーティング・共有URL・パッチ解決入口 |
| `wsgi.py` | 本番 Gunicorn 入口 |
| `models.py` | players / matches / quiz_logs / rooms / room_players |
| `riot_api.py` | Riot API・差分同期・DTO・パッチURL解決 |
| `quiz_service.py` | 抽選・クールダウン・ソロ補助・統計 |
| `room_service.py` | マルチルーム（投票・協力/対戦ルール） |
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
- Personal / Production キーは申請後（公開環境では Personal を使用）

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

AWS Lightsail（Ubuntu）+ Gunicorn + Nginx + SQLite。  
HTTPS は DuckDNS 等のホスト名 + certbot。  
手順の詳細は [deploy/LIGHTSAIL.md](deploy/LIGHTSAIL.md)。
