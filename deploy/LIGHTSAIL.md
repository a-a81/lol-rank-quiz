# AWS Lightsail デプロイ手順（最安プラン）

このアプリは単一サーバー＋SQLiteで動く想定です。

## 1. Lightsail インスタンス作成

1. AWS コンソール → Lightsail
2. **Create instance**
   - Platform: **Linux/Unix**
   - Blueprint: **Ubuntu 22.04** または **24.04**
   - Plan: **一番安い**（$3.50〜$5 / 月あたり）
   - リージョン: **東京 (ap-northeast-1)** 推奨
3. 作成後、Networking で次を開放
   - SSH (22)
   - HTTP (80)
   - HTTPS (443) ※後で証明書を付けるとき

静的IPを付ける（推奨）:
- Networking → Create static IP → インスタンスにアタッチ

## 2. SSH で入ってセットアップ

Lightsail のブラウザ SSH、またはダウンロードした鍵で接続。

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip nginx git
```

アプリ配置（Git がある場合）:

```bash
cd ~
git clone <あなたのリポジトリURL> lol-rank-quiz
cd lol-rank-quiz
```

Git がまだなら、PCからファイルを `scp` / SFTP で `/home/ubuntu/lol-rank-quiz` にアップロード。

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
mkdir -p instance
cp .env.example .env
nano .env
```

`.env` 例:

```env
RIOT_API_KEY=RGAPI-xxxxx
SECRET_KEY=十分に長いランダム文字列
PUBLIC_BASE_URL=http://あなたの静的IP
```

独自ドメイン＋HTTPS 後は:

```env
PUBLIC_BASE_URL=https://quiz.example.com
```

## 3. systemd で常時起動

```bash
sudo cp deploy/lol-rank-quiz.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lol-rank-quiz
sudo systemctl status lol-rank-quiz
```

## 4. Nginx リバースプロキシ

```bash
sudo cp deploy/nginx-lol-rank-quiz.conf /etc/nginx/sites-available/lol-rank-quiz
sudo ln -sf /etc/nginx/sites-available/lol-rank-quiz /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

ブラウザで `http://静的IP/` を開いて確認。

## 5. HTTPS（独自ドメインがある場合）

1. ドメインの A レコードを Lightsail 静的IPへ向ける
2. Nginx の `server_name` をドメインに変更
3. 証明書:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d quiz.example.com
```

4. `.env` の `PUBLIC_BASE_URL` を `https://...` に更新して再起動:

```bash
sudo systemctl restart lol-rank-quiz
```

## 6. 更新の出し方

```bash
cd ~/lol-rank-quiz
git pull   # またはファイル再アップロード
source venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart lol-rank-quiz
```

## 7. バックアップ（SQLite）

重要なデータはここ:

```text
/home/ubuntu/lol-rank-quiz/instance/quiz.db
```

定期コピー例:

```bash
cp ~/lol-rank-quiz/instance/quiz.db ~/backup-quiz-$(date +%F).db
```

## トラブルシュート

| 症状 | 確認 |
|---|---|
| 繋がらない | Lightsail で 80/443 が開いているか、静的IPか |
| 502 Bad Gateway | `sudo systemctl status lol-rank-quiz` / `journalctl -u lol-rank-quiz -n 50` |
| 招待URLが 127.0.0.1 | `.env` の `PUBLIC_BASE_URL` を公開URLに設定 |
| Riot 401 | APIキー期限切れ。再発行して `.env` 更新→再起動 |

## 費用目安

- Lightsail 最安: 月数百円程度
- ドメイン: 別途（任意だが Production Key / HTTPS に便利）
- 予算アラートを AWS で必ず設定する
