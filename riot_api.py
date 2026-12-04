"""Riot API / Data Dragon client, match sync, and quiz payload shaping."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Callable
from urllib.parse import quote

import requests

ACCOUNT_REGION = "asia"
MATCH_REGION = "asia"
RANKED_SOLO_QUEUE = 420
MATCH_PAGE_SIZE = 100
MATCH_MAX = 1000
MIN_GAME_DURATION = 300
REFRESH_COOLDOWN_SECONDS = 180
JST = timezone(timedelta(hours=9))

DDRAGON_BASE = "https://ddragon.leagueoflegends.com"
CDRAGON_PERK = (
    "https://raw.communitydragon.org/latest/plugins/"
    "rcp-be-lol-game-data/global/default/v1"
)
PATCH_NOTES_LIST = "https://www.leagueoflegends.com/ja-jp/news/tags/patch-notes/"
PATCH_NOTES_BASE = "https://www.leagueoflegends.com/ja-jp/news/game-updates"
PATCH_NOTES_ORIGIN = "https://www.leagueoflegends.com"
_PATCH_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en;q=0.8",
}

ROLE_ORDER = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
ROLE_LABEL = {
    "TOP": "TOP",
    "JUNGLE": "JG",
    "MIDDLE": "MID",
    "BOTTOM": "BOT",
    "UTILITY": "SUP",
}

SPELL_NAMES = {
    1: "SummonerBoost",
    3: "SummonerExhaust",
    4: "SummonerFlash",
    6: "SummonerHaste",
    7: "SummonerHeal",
    11: "SummonerSmite",
    12: "SummonerTeleport",
    13: "SummonerMana",
    14: "SummonerDot",
    21: "SummonerBarrier",
    30: "SummonerPoroRecall",
    31: "SummonerPoroThrow",
    32: "SummonerSnowball",
    39: "SummonerSnowURFSnowball_Mark",
    54: "Summoner_UltBookPlaceholder",
    55: "Summoner_UltBookSmitePlaceholder",
    2201: "SummonerCherryHold",
    2202: "SummonerCherryFlash",
}


class RiotAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def user_facing_error(exc: Exception) -> str:
    if isinstance(exc, RiotAPIError):
        if exc.status_code == 404:
            return "プレイヤーが見つかりませんでした。ゲーム名とタグラインを確認してください。"
        if exc.status_code in (401, 403):
            return (
                "Riot APIキーが無効、または期限切れです。"
                "Development APIキーは約24時間で失効します。"
                "Developer Portal で再発行し、`.env` の RIOT_API_KEY を更新してください。"
            )
        if exc.status_code == 429:
            return "Riot APIのレート制限に達しました。しばらく待ってから再試行してください。"
        return f"Riot APIでエラーが発生しました（{exc.status_code or '通信'}）。"
    return str(exc)


class RiotClient:
    def __init__(
        self,
        api_key: str,
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        api_key = (api_key or "").strip()
        if not api_key:
            raise RiotAPIError("RIOT_API_KEY が設定されていません", 401)
        self.api_key = api_key
        self.session = session or requests.Session()
        self.sleep = sleep

    def _get(self, url: str, params: dict | None = None) -> Any:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = self.session.get(
                    url,
                    headers={"X-Riot-Token": self.api_key},
                    params=params,
                    timeout=20,
                )
            except requests.RequestException as exc:
                last_error = RiotAPIError(str(exc))
                self.sleep(1.5 * (attempt + 1))
                continue

            if response.status_code == 429:
                retry_after = float(response.headers.get("Retry-After", "2"))
                self.sleep(retry_after)
                last_error = RiotAPIError("レート制限", 429)
                continue

            if response.status_code >= 500:
                last_error = RiotAPIError("サーバーエラー", response.status_code)
                self.sleep(1.5 * (attempt + 1))
                continue

            if response.status_code in (401, 403, 404):
                raise RiotAPIError(response.text[:200] or "error", response.status_code)

            if response.status_code >= 400:
                raise RiotAPIError(response.text[:200], response.status_code)

            return response.json()

        raise last_error or RiotAPIError("リクエストに失敗しました")

    def resolve_account(self, game_name: str, tag_line: str) -> dict[str, str]:
        url = (
            f"https://{ACCOUNT_REGION}.api.riotgames.com"
            f"/riot/account/v1/accounts/by-riot-id/"
            f"{quote(game_name, safe='')}/{quote(tag_line, safe='')}"
        )
        data = self._get(url)
        return {
            "puuid": data["puuid"],
            "game_name": data.get("gameName", game_name),
            "tag_line": data.get("tagLine", tag_line),
        }

    def resolve_account_by_puuid(self, puuid: str) -> dict[str, str]:
        url = (
            f"https://{ACCOUNT_REGION}.api.riotgames.com"
            f"/riot/account/v1/accounts/by-puuid/{puuid}"
        )
        data = self._get(url)
        return {
            "puuid": data["puuid"],
            "game_name": data.get("gameName", ""),
            "tag_line": data.get("tagLine", ""),
        }

    def fetch_match_ids_page(self, puuid: str, start: int = 0, count: int = 100) -> list[str]:
        url = (
            f"https://{MATCH_REGION}.api.riotgames.com"
            f"/lol/match/v5/matches/by-puuid/{puuid}/ids"
        )
        return self._get(
            url,
            params={"queue": RANKED_SOLO_QUEUE, "start": start, "count": count},
        )

    def fetch_ranked_match_ids(self, puuid: str) -> list[str]:
        """Full backfill up to MATCH_MAX (first search)."""
        ids: list[str] = []
        start = 0
        while len(ids) < MATCH_MAX:
            count = min(MATCH_PAGE_SIZE, MATCH_MAX - len(ids))
            page = self.fetch_match_ids_page(puuid, start=start, count=count)
            if not page:
                break
            ids.extend(page)
            if len(page) < count:
                break
            start += count
        return ids[:MATCH_MAX]

    def fetch_match_detail(self, match_id: str) -> dict:
        url = (
            f"https://{MATCH_REGION}.api.riotgames.com"
            f"/lol/match/v5/matches/{match_id}"
        )
        return self._get(url)


# --- Data Dragon -------------------------------------------------------------

_ddragon_version: str | None = None


def init_ddragon_version(fetcher: Callable[[], list[str]] | None = None) -> str:
    global _ddragon_version
    if fetcher is None:

        def fetcher() -> list[str]:
            response = requests.get(f"{DDRAGON_BASE}/api/versions.json", timeout=10)
            response.raise_for_status()
            return response.json()

    try:
        versions = fetcher()
        _ddragon_version = versions[0] if versions else "14.23.1"
    except Exception:
        _ddragon_version = "14.23.1"
    return _ddragon_version


def get_ddragon_version() -> str:
    if _ddragon_version is None:
        return init_ddragon_version()
    return _ddragon_version


def _cdn_champion_id(champion_name: str | None) -> str:
    name = champion_name or "Aatrox"
    if name == "FiddleSticks":
        return "Fiddlesticks"
    return name


def champion_icon_url(champion_name: str | None) -> str:
    version = get_ddragon_version()
    return f"{DDRAGON_BASE}/cdn/{version}/img/champion/{_cdn_champion_id(champion_name)}.png"


@lru_cache(maxsize=4)
def _champion_ja_names(version: str) -> dict[str, str]:
    """Map Data Dragon champion id (e.g. LeeSin) -> Japanese display name."""
    try:
        response = requests.get(
            f"{DDRAGON_BASE}/cdn/{version}/data/ja_JP/champion.json",
            timeout=15,
        )
        response.raise_for_status()
        data = response.json().get("data") or {}
        return {
            key: (entry.get("name") or key)
            for key, entry in data.items()
            if isinstance(entry, dict)
        }
    except Exception:
        return {}


def champion_display_name(champion_name: str | None) -> str:
    """Return Japanese champion name; fall back to API English id."""
    key = _cdn_champion_id(champion_name)
    names = _champion_ja_names(get_ddragon_version())
    if key in names:
        return names[key]
    # Rare casing mismatches
    for cand, ja in names.items():
        if cand.lower() == key.lower():
            return ja
    return champion_name or "?"


def item_icon_url(item_id: int | None) -> str | None:
    if not item_id:
        return None
    version = get_ddragon_version()
    return f"{DDRAGON_BASE}/cdn/{version}/img/item/{item_id}.png"


def spell_icon_url(spell_id: int | None) -> str | None:
    if not spell_id:
        return None
    name = SPELL_NAMES.get(spell_id)
    if not name:
        return None
    version = get_ddragon_version()
    return f"{DDRAGON_BASE}/cdn/{version}/img/spell/{name}.png"


@lru_cache(maxsize=1)
def _perk_icon_map() -> dict[int, str]:
    try:
        response = requests.get(f"{CDRAGON_PERK}/perks.json", timeout=15)
        response.raise_for_status()
        mapping: dict[int, str] = {}
        for perk in response.json():
            perk_id = perk.get("id")
            icon_path = perk.get("iconPath") or ""
            if perk_id is None or "assets/" not in icon_path:
                continue
            relative = icon_path.split("assets/", 1)[1].lstrip("/").lower()
            mapping[int(perk_id)] = (
                "https://raw.communitydragon.org/latest/plugins/"
                f"rcp-be-lol-game-data/global/default/{relative}"
            )
        return mapping
    except Exception:
        return {}


def rune_icon_url(perk_id: int | None) -> str | None:
    if not perk_id:
        return None
    return _perk_icon_map().get(int(perk_id))


# --- Match helpers -----------------------------------------------------------

def role_sort_key(team_position: str) -> int:
    try:
        return ROLE_ORDER.index(team_position)
    except ValueError:
        return len(ROLE_ORDER)


def format_duration(seconds: int) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    return f"{minutes}分{secs:02d}秒"


def format_jst(ms: int | None) -> str:
    if not ms:
        return "-"
    dt = datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).astimezone(JST)
    return dt.strftime("%Y/%m/%d %H:%M")


def _patch_version_aliases(major: str, minor: str) -> list[tuple[str, str]]:
    """Map client gameVersion majors to marketing patch numbers on the site.

    Match payloads often use season majors (15.x / 16.x) while leagueoflegends.com
    uses calendar majors (25.x / 26.x) for the same patch cycle.
    """
    try:
        maj = int(major)
    except ValueError:
        return [(major, minor)]
    aliases = [(str(maj), minor)]
    if 10 <= maj <= 19:
        aliases.append((str(maj + 10), minor))
    elif 20 <= maj <= 29:
        aliases.append((str(maj - 10), minor))
    # keep order, drop dupes
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for pair in aliases:
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def _patch_article_candidates(major: str, minor: str) -> list[str]:
    """Known JA article slug patterns across version aliases."""
    urls: list[str] = []
    for maj, minr in _patch_version_aliases(major, minor):
        urls.extend(
            [
                f"{PATCH_NOTES_BASE}/league-of-legends-patch-{maj}-{minr}-notes/",
                f"{PATCH_NOTES_BASE}/patch-{maj}-{minr}-notes/",
            ]
        )
    # preserve order, unique
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _patch_url_reachable(url: str) -> bool:
    try:
        # Prefer GET: Riot CDN often mishandles HEAD for these articles.
        response = requests.get(
            url,
            timeout=6,
            allow_redirects=True,
            headers=_PATCH_HTTP_HEADERS,
            stream=True,
        )
        ok = response.status_code == 200
        response.close()
        return ok
    except requests.RequestException:
        return False


def _find_patch_url_in_index(major: str, minor: str) -> str | None:
    """Scan the JA patch-notes tag page for a matching article href."""
    needles: list[str] = []
    for maj, minr in _patch_version_aliases(major, minor):
        needles.extend(
            [
                f"league-of-legends-patch-{maj}-{minr}-notes",
                f"patch-{maj}-{minr}-notes",
            ]
        )
    try:
        response = requests.get(
            PATCH_NOTES_LIST,
            timeout=8,
            headers=_PATCH_HTTP_HEADERS,
        )
        response.raise_for_status()
        html = response.text
    except requests.RequestException:
        return None

    hrefs = re.findall(r'href="(/ja-jp/news/game-updates/[^"]+notes/?)"', html)
    for href in hrefs:
        slug = href.rstrip("/").rsplit("/", 1)[-1]
        if any(slug == needle or slug.startswith(needle) for needle in needles):
            return f"{PATCH_NOTES_ORIGIN}{href if href.endswith('/') else href + '/'}"
    return None


@lru_cache(maxsize=128)
def resolve_patch_notes_url(major: str, minor: str) -> tuple[str, str | None]:
    """Return (url, error_or_none). Prefer individual article; fall back to list."""
    for url in _patch_article_candidates(major, minor):
        if _patch_url_reachable(url):
            return url, None
    found = _find_patch_url_in_index(major, minor)
    if found and _patch_url_reachable(found):
        return found, None
    label = f"{major}.{minor}"
    return (
        PATCH_NOTES_LIST,
        f"パッチ {label} の個別記事が見つかりませんでした。パッチノート一覧を開きます。",
    )


def patch_label_and_url(game_version: str | None) -> tuple[str, str]:
    """Return ('パッチ 14.23', app path that resolves the article on click).

    Reachability is checked only when the user opens the link, so quiz pages
    stay fast and the fallback message appears at click time.
    """
    if not game_version:
        return "パッチ ?", "/patch-notes/"
    parts = game_version.split(".")
    if len(parts) >= 2:
        major, minor = parts[0], parts[1]
        return f"パッチ {major}.{minor}", f"/patch-notes/{major}/{minor}"
    return f"パッチ {game_version}", "/patch-notes/"


def participant_for_puuid(detail: dict, puuid: str) -> dict | None:
    for participant in detail.get("info", {}).get("participants", []):
        if participant.get("puuid") == puuid:
            return participant
    return None


def is_remake(detail: dict, min_duration: int = MIN_GAME_DURATION) -> bool:
    info = detail.get("info", {})
    duration = int(info.get("gameDuration") or 0)
    if duration < min_duration:
        return True
    for participant in info.get("participants", []):
        if participant.get("gameEndedInEarlySurrender"):
            return True
    return False


def _comp_entry(p: dict, puuid: str) -> dict:
    api_name = p.get("championName")
    return {
        "champion_name": champion_display_name(api_name),
        "champion_icon": champion_icon_url(api_name),
        "role": ROLE_LABEL.get(p.get("teamPosition") or "", p.get("teamPosition") or "?"),
        "team_position": p.get("teamPosition") or "",
        "is_self": p.get("puuid") == puuid,
    }


def build_quiz_view(detail: dict, puuid: str) -> dict:
    """Hint-only payload. Must NOT include win or others' combat stats."""
    info = detail["info"]
    me = participant_for_puuid(detail, puuid)
    if me is None:
        raise ValueError("対象プレイヤーが試合データにいません")

    duration = int(info.get("gameDuration") or 0)
    minutes = max(duration / 60.0, 1 / 60.0)
    cs = int(me.get("totalMinionsKilled") or 0) + int(me.get("neutralMinionsKilled") or 0)
    cspm = round(cs / minutes, 1)
    my_team_id = int(me.get("teamId") or 100)

    blue: list[dict] = []
    red: list[dict] = []
    for p in info.get("participants", []):
        entry = _comp_entry(p, puuid)
        if int(p.get("teamId") or 0) == 100:
            blue.append(entry)
        else:
            red.append(entry)
    blue.sort(key=lambda x: role_sort_key(x["team_position"]))
    red.sort(key=lambda x: role_sort_key(x["team_position"]))

    perks = me.get("perks") or {}
    styles = perks.get("styles") or []
    main_rune = None
    if styles:
        selections = styles[0].get("selections") or []
        if selections:
            main_rune = selections[0].get("perk")

    items = [me.get(f"item{i}") for i in range(7)]
    patch_label, patch_url = patch_label_and_url(info.get("gameVersion"))

    return {
        "match_id": detail.get("metadata", {}).get("matchId"),
        "game_creation": info.get("gameCreation"),
        "game_creation_jst": format_jst(info.get("gameCreation")),
        "game_version": info.get("gameVersion"),
        "patch_label": patch_label,
        "patch_url": patch_url,
        "duration_seconds": duration,
        "duration_label": format_duration(duration),
        "self_team_id": my_team_id,
        "blue_is_ally": my_team_id == 100,
        "red_is_ally": my_team_id == 200,
        "self": {
            "champion_name": champion_display_name(me.get("championName")),
            "champion_icon": champion_icon_url(me.get("championName")),
            "role": ROLE_LABEL.get(me.get("teamPosition") or "", me.get("teamPosition") or "?"),
            "level": me.get("champLevel"),
            "kills": me.get("kills"),
            "deaths": me.get("deaths"),
            "assists": me.get("assists"),
            "cs": cs,
            "cspm": cspm,
            "items": items,
            "item_icons": [item_icon_url(i) for i in items],
            "summoner1_id": me.get("summoner1Id"),
            "summoner2_id": me.get("summoner2Id"),
            "summoner1_icon": spell_icon_url(me.get("summoner1Id")),
            "summoner2_icon": spell_icon_url(me.get("summoner2Id")),
            "main_rune": main_rune,
            "main_rune_icon": rune_icon_url(main_rune),
        },
        "blue": blue,
        "red": red,
    }


def build_result_view(detail: dict, puuid: str) -> dict:
    info = detail["info"]
    me = participant_for_puuid(detail, puuid)
    if me is None:
        raise ValueError("対象プレイヤーが試合データにいません")

    duration = int(info.get("gameDuration") or 0)
    minutes = max(duration / 60.0, 1 / 60.0)
    patch_label, patch_url = patch_label_and_url(info.get("gameVersion"))

    def side_players(team_id: int) -> list[dict]:
        rows = []
        for p in info.get("participants", []):
            if int(p.get("teamId") or 0) != team_id:
                continue
            cs = int(p.get("totalMinionsKilled") or 0) + int(p.get("neutralMinionsKilled") or 0)
            items = [p.get(f"item{i}") for i in range(7)]
            api_name = p.get("championName")
            rows.append(
                {
                    "is_self": p.get("puuid") == puuid,
                    "champion_name": champion_display_name(api_name),
                    "champion_icon": champion_icon_url(api_name),
                    "role": ROLE_LABEL.get(p.get("teamPosition") or "", p.get("teamPosition") or "?"),
                    "team_position": p.get("teamPosition") or "",
                    "kills": p.get("kills"),
                    "deaths": p.get("deaths"),
                    "assists": p.get("assists"),
                    "cs": cs,
                    "cspm": round(cs / minutes, 1),
                    "damage": p.get("totalDamageDealtToChampions"),
                    "items": items,
                    "item_icons": [item_icon_url(i) for i in items],
                    "win": bool(p.get("win")),
                }
            )
        rows.sort(key=lambda x: role_sort_key(x["team_position"]))
        return rows

    return {
        "match_id": detail.get("metadata", {}).get("matchId"),
        "win": bool(me.get("win")),
        "duration_label": format_duration(duration),
        "game_creation_jst": format_jst(info.get("gameCreation")),
        "game_version": info.get("gameVersion"),
        "patch_label": patch_label,
        "patch_url": patch_url,
        "self_team_id": int(me.get("teamId") or 100),
        "blue": side_players(100),
        "red": side_players(200),
    }


# --- DB sync helpers ---------------------------------------------------------

def sync_match_ids_full(player, client: RiotClient, Match, db) -> int:
    """Initial / empty cache: fetch up to 1000 IDs."""
    match_ids = client.fetch_ranked_match_ids(player.puuid)
    existing = {m.match_id for m in Match.query.filter_by(puuid=player.puuid).all()}
    added = 0
    for match_id in match_ids:
        if match_id not in existing:
            db.session.add(Match(puuid=player.puuid, match_id=match_id))
            added += 1
    player.updated_at = datetime.now(timezone.utc)
    db.session.flush()
    return added


def sync_match_ids_incremental(player, client: RiotClient, Match, db) -> int:
    """Refresh: page newest→older, stop when hitting a known match_id."""
    existing = {m.match_id for m in Match.query.filter_by(puuid=player.puuid).all()}
    added = 0
    start = 0
    while start < MATCH_MAX:
        page = client.fetch_match_ids_page(player.puuid, start=start, count=MATCH_PAGE_SIZE)
        if not page:
            break
        hit_known = False
        for match_id in page:
            if match_id in existing:
                hit_known = True
                break
            db.session.add(Match(puuid=player.puuid, match_id=match_id))
            existing.add(match_id)
            added += 1
        if hit_known or len(page) < MATCH_PAGE_SIZE:
            break
        start += MATCH_PAGE_SIZE
    player.updated_at = datetime.now(timezone.utc)
    db.session.flush()
    return added


def load_or_fetch_detail(match, client: RiotClient, db) -> dict:
    if match.detail_json:
        return json.loads(match.detail_json)
    detail = client.fetch_match_detail(match.match_id)
    me = participant_for_puuid(detail, match.puuid)
    match.detail_json = json.dumps(detail)
    match.win = bool(me.get("win")) if me else None
    db.session.commit()
    return detail
