# Product Information（Riot Developer Portal 申請用）

フォーム項目はだいたい次の2つで足ります。

- **Product Description\*** … API の使い方を詳しく書く（これがない／薄いと却下されやすい）
- **Product Group\*** … 基本は **Default Group** でOK（1人開発ならそのまま）

**重要:** Production Key は公開サイト＋ToS＋Privacy＋ドメイン検証が必要になることが多いです。デプロイ手順は `deploy/LIGHTSAIL.md`。

---

## Product name

```
LoL Rank Match Win/Loss Quiz
```

---

## Product Group\*

```
Default Group
```

一人で作っているなら Default Group のままで問題ありません。友だちをポータルに招待して共同管理したいときだけ、新しい Group を作って移します。

---

## Product Description\*（そのまま貼る用）

```
LoL Rank Match Win/Loss Quiz is an easy-to-play web quiz for League of Legends players and friends. Users enter a Riot ID, then guess whether a randomly selected past ranked Solo/Duo match was a WIN or LOSE using limited post-game stats and team comps. It supports solo play and small multiplayer rooms for cooperative or competitive guessing. The APIs we are using are: ACCOUNT-V1 and MATCH-V5. Match IDs and match details are cached to reduce API calls. Website: (put your public URL here).
```

---

## 補足（任意欄があるとき用）

**Website**

```
(Lightsail 公開後の URL。例: https://quiz.example.com/ または http://静的IP/)
```

**Regions**

```
Japan (jp1 / asia)
```

**Monetization**

```
Free / non-commercial. No ads in the current version.
```
