# LoL ランクマッチ勝敗予想クイズ

ソロ / マルチ協力 / マルチ対戦の3モード対応。過去のソロデュオランク戦からランダム出題し、WIN / LOSE を推理します。

**公開中:** https://lol-rank-quiz.duckdns.org/

## セットアップ（ローカル）

```powershell
cd C:\lol-rank-quiz
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

`.env` に設定（Development APIキーは約24時間で失効。Personal / Production は申請後）。

```
RIOT_API_KEY=RGAPI-xxxxx
SECRET_KEY=なんでも長い文字列
# 本番・他端末共有時は公開URLを指定
# PUBLIC_BASE_URL=https://lol-rank-quiz.duckdns.org
```

## 起動

```powershell
python app.py
```

- PC本体: http://127.0.0.1:5000/
- 同じWi-Fiのスマホ: `http://<PCのLAN IP>:5000/`（例: `http://192.168.1.5:5000/`）

`127.0.0.1` は「その端末自身」なので、スマホのアドレス欄に入れると繋がりません。マルチ招待URLも LAN IP 付きで出ます。

スキーマを大きく変えたあとは一度 DB を消して作り直す:

```powershell
Remove-Item .\instance\quiz.db -ErrorAction SilentlyContinue
python app.py
```

## 遊び方

1. トップでモード選択（ソロ / 協力 / 対戦）
2. 出題対象の Riot ID を入力（マルチはニックネームも）
3. ヒントだけ見て WIN / LOSE
4. マルチは招待URLを共有。全員投票で自動締切。画面は約1.5秒ごとに同期

隠し統計: `/stats`（ナビには出ない）

## テスト

```powershell
pytest -q
```

## 本番（AWS Lightsail）

一番安い Lightsail（Ubuntu）＋ Gunicorn ＋ Nginx ＋ SQLite。  
HTTPS は DuckDNS などのホスト名＋ Let's Encrypt（certbot）想定。  
手順は [deploy/LIGHTSAIL.md](deploy/LIGHTSAIL.md)。

## 構成

| ファイル | 役割 |
|---|---|
| `app.py` | ルーティング |
| `wsgi.py` | 本番 Gunicorn 入口 |
| `models.py` | players / matches / quiz_logs / rooms / room_players |
| `riot_api.py` | Riot API・差分更新・DTO |
| `quiz_service.py` | 抽選・統計・ソロ補助 |
| `room_service.py` | マルチルーム |
| `templates/` | UI |
| `deploy/` | Lightsail / systemd / Nginx |
| `SPEC.md` | 仕様 |
| `PRODUCT.md` | Riot Product 申請文 |
