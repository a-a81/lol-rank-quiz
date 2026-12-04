"""Shared quiz selection, player ensure, stats helpers."""

from __future__ import annotations

import json
import os
import random
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, session
from sqlalchemy import case, func

from models import Match, Player, QuizLog, db, utcnow
from riot_api import (
    REFRESH_COOLDOWN_SECONDS,
    RiotAPIError,
    RiotClient,
    build_quiz_view,
    build_result_view,
    is_remake,
    load_or_fetch_detail,
    sync_match_ids_full,
    sync_match_ids_incremental,
    user_facing_error,
)

BASE_DIR = Path(__file__).resolve().parent
RECENT_LIMIT = 15


class QuizError(Exception):
    pass


def get_riot_api_key() -> str:
    if current_app.config.get("TESTING"):
        return (current_app.config.get("RIOT_API_KEY") or "").strip()
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=True)
    key = (os.environ.get("RIOT_API_KEY") or "").strip()
    current_app.config["RIOT_API_KEY"] = key
    return key


def get_riot_client() -> RiotClient:
    return RiotClient(get_riot_api_key())


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def cooldown_remaining(player: Player) -> int:
    cooldown = int(current_app.config.get("REFRESH_COOLDOWN_SECONDS", REFRESH_COOLDOWN_SECONDS))
    updated = _aware(player.updated_at)
    if updated is None:
        return 0
    elapsed = (datetime.now(timezone.utc) - updated).total_seconds()
    return max(0, int(cooldown - elapsed))


def high_score() -> int:
    value = db.session.query(func.max(QuizLog.streak)).scalar()
    return int(value or 0)


def player_accuracy_rows() -> list[dict]:
    rows = (
        db.session.query(
            QuizLog.target_puuid,
            func.count(QuizLog.id).label("played"),
            func.sum(case((QuizLog.is_correct.is_(True), 1), else_=0)).label("correct"),
        )
        .group_by(QuizLog.target_puuid)
        .all()
    )
    puuids = [r.target_puuid for r in rows]
    players = (
        {p.puuid: p for p in Player.query.filter(Player.puuid.in_(puuids)).all()}
        if puuids
        else {}
    )
    result = []
    for row in rows:
        played = int(row.played or 0)
        correct = int(row.correct or 0)
        player = players.get(row.target_puuid)
        result.append(
            {
                "game_name": player.game_name if player else "?",
                "tag_line": player.tag_line if player else "?",
                "played": played,
                "correct": correct,
                "accuracy": round(100.0 * correct / played, 1) if played else 0.0,
            }
        )
    result.sort(key=lambda r: (-r["played"], r["accuracy"]))
    return result


def player_accuracy(puuid: str) -> dict:
    played = QuizLog.query.filter_by(target_puuid=puuid).count()
    correct = QuizLog.query.filter_by(target_puuid=puuid, is_correct=True).count()
    return {
        "played": played,
        "correct": correct,
        "accuracy": round(100.0 * correct / played, 1) if played else 0.0,
    }


def ensure_player(game_name: str, tag_line: str) -> Player:
    game_name = game_name.strip()
    tag_line = tag_line.strip()
    if not game_name or not tag_line:
        raise QuizError("ゲーム名とタグラインを入力してください。")

    client = get_riot_client()
    try:
        account = client.resolve_account(game_name, tag_line)
    except RiotAPIError as exc:
        raise QuizError(user_facing_error(exc)) from exc

    player = db.session.get(Player, account["puuid"])
    if player is None:
        player = Player(
            puuid=account["puuid"],
            game_name=account["game_name"],
            tag_line=account["tag_line"],
            updated_at=utcnow(),
        )
        db.session.add(player)
        db.session.flush()
        try:
            sync_match_ids_full(player, client, Match, db)
        except RiotAPIError as exc:
            raise QuizError(user_facing_error(exc)) from exc
    else:
        player.game_name = account["game_name"]
        player.tag_line = account["tag_line"]
        if Match.query.filter_by(puuid=player.puuid).count() == 0:
            try:
                sync_match_ids_full(player, client, Match, db)
            except RiotAPIError as exc:
                raise QuizError(user_facing_error(exc)) from exc

    db.session.commit()
    return player


def refresh_player_matches(puuid: str) -> tuple[Player, int]:
    player = db.session.get(Player, puuid)
    if player is None:
        raise QuizError("プレイヤーが見つかりません。")
    remaining = cooldown_remaining(player)
    if remaining > 0:
        raise QuizError(f"更新クールダウン中です（残り {remaining} 秒）。")

    client = get_riot_client()
    try:
        account = client.resolve_account_by_puuid(player.puuid)
        if account["game_name"]:
            player.game_name = account["game_name"]
            player.tag_line = account["tag_line"]
        added = sync_match_ids_incremental(player, client, Match, db)
        db.session.commit()
    except RiotAPIError as exc:
        raise QuizError(user_facing_error(exc)) from exc
    return player, added


def _recent_block_sizes(recent_count: int) -> list[int]:
    """15 → 13 → 11 → ... → 1 → 0 (step 2), then allow everything."""
    if recent_count <= 0:
        return [0]
    sizes = list(range(recent_count, 0, -2))
    if sizes[-1] != 1 and recent_count >= 1:
        # Ensure we eventually try blocking only the newest one before opening all
        if 1 not in sizes:
            sizes.append(1)
    sizes.append(0)
    return sizes


def _filter_candidates(matches: list[Match], recent: list[str]) -> list[Match]:
    """Prefer matches not seen recently. If the pool is tiny, relax by 2."""
    recent = [r for r in recent[-RECENT_LIMIT:] if r]
    for n_block in _recent_block_sizes(len(recent)):
        blocked = set(recent[-n_block:]) if n_block else set()
        filtered = [m for m in matches if m.match_id not in blocked]
        if filtered:
            return filtered
    return matches[:]


def push_recent(recent: list[str], match_id: str) -> list[str]:
    recent = [m for m in recent if m != match_id]
    recent.append(match_id)
    return recent[-RECENT_LIMIT:]


def pick_quiz_match(puuid: str, recent: list[str], *, client: RiotClient | None = None) -> Match:
    matches = Match.query.filter_by(puuid=puuid).all()
    if not matches:
        raise QuizError("ソロ/デュオランクの試合が見つかりませんでした。")

    client = client or get_riot_client()
    recent = [r for r in (recent or [])[-RECENT_LIMIT:] if r]
    last_api_error: RiotAPIError | None = None

    # Try strongest recent exclusion first, then relax 15→13→11... if needed.
    for n_block in _recent_block_sizes(len(recent)):
        blocked = set(recent[-n_block:]) if n_block else set()
        candidates = [m for m in matches if m.match_id not in blocked]
        if not candidates:
            continue
        random.shuffle(candidates)
        for match in candidates:
            try:
                detail = load_or_fetch_detail(match, client, db)
            except RiotAPIError as exc:
                if exc.status_code in (401, 403):
                    raise QuizError(user_facing_error(exc)) from exc
                last_api_error = exc
                continue
            if is_remake(detail):
                continue
            return match

    if last_api_error:
        raise QuizError(user_facing_error(last_api_error))
    raise QuizError("出題できる試合がありません（リメイク除外後）。")


def _attach_target_label(view: dict, puuid: str) -> dict:
    """Label the quiz-target summoner for UI (not the room viewer)."""
    player = db.session.get(Player, puuid)
    if player and player.game_name:
        tag = (player.tag_line or "").strip()
        view["target_label"] = f"{player.game_name}#{tag}" if tag else player.game_name
    return view


def quiz_view_for_match(puuid: str, match_id: str) -> dict:
    match = Match.query.filter_by(puuid=puuid, match_id=match_id).first()
    if match is None or not match.detail_json:
        raise QuizError("試合データがありません。")
    detail = json.loads(match.detail_json)
    view = build_quiz_view(detail, puuid)
    if "win" in view or "win" in view.get("self", {}):
        raise QuizError("出題データの生成に失敗しました。")
    return _attach_target_label(view, puuid)


def result_view_for_match(puuid: str, match_id: str) -> dict:
    match = Match.query.filter_by(puuid=puuid, match_id=match_id).first()
    if match is None or not match.detail_json:
        raise QuizError("試合データがありません。")
    detail = json.loads(match.detail_json)
    return _attach_target_label(build_result_view(detail, puuid), puuid)


def match_win(puuid: str, match_id: str) -> bool:
    match = Match.query.filter_by(puuid=puuid, match_id=match_id).first()
    if match is None or match.win is None:
        raise QuizError("試合データがありません。")
    return bool(match.win)


def log_answer(
    *,
    target_puuid: str,
    match_id: str,
    user_guess: bool,
    is_correct: bool,
    streak: int,
    mode: str = "solo",
    room_id: str | None = None,
    nickname: str | None = None,
    commit: bool = True,
) -> None:
    db.session.add(
        QuizLog(
            target_puuid=target_puuid,
            match_id=match_id,
            user_guess=user_guess,
            is_correct=is_correct,
            streak=streak,
            mode=mode,
            room_id=room_id,
            nickname=nickname,
        )
    )
    if commit:
        db.session.commit()


def stats_payload() -> dict:
    total = QuizLog.query.count()
    correct = QuizLog.query.filter_by(is_correct=True).count()
    recent = (
        QuizLog.query.order_by(QuizLog.created_at.desc()).limit(20).all()
    )
    players = {p.puuid: p for p in Player.query.all()}
    recent_rows = []
    for log in recent:
        p = players.get(log.target_puuid)
        recent_rows.append(
            {
                "created_at": log.created_at,
                "mode": log.mode,
                "nickname": log.nickname,
                "game_name": p.game_name if p else "?",
                "tag_line": p.tag_line if p else "?",
                "match_id": log.match_id,
                "guess": "WIN" if log.user_guess else "LOSE",
                "is_correct": log.is_correct,
                "streak": log.streak,
            }
        )
    return {
        "total": total,
        "correct": correct,
        "accuracy": round(100.0 * correct / total, 1) if total else 0.0,
        "player_rows": player_accuracy_rows(),
        "recent": recent_rows,
        "high_score": high_score(),
    }
