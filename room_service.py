"""Multiplayer room lifecycle: create, join, vote, auto-close, next."""

from __future__ import annotations

import json
import secrets
import string

from models import Room, RoomPlayer, db, utcnow
from quiz_service import (
    QuizError,
    ensure_player,
    log_answer,
    match_win,
    pick_quiz_match,
    push_recent,
    quiz_view_for_match,
    result_view_for_match,
)


def _room_code(length: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _token() -> str:
    return secrets.token_hex(24)


def _recent_list(room: Room) -> list[str]:
    try:
        data = json.loads(room.recent_matches or "[]")
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def _save_recent(room: Room, recent: list[str]) -> None:
    room.recent_matches = json.dumps(recent)


def create_room(*, mode: str, target_puuid: str, host_nickname: str) -> tuple[Room, RoomPlayer]:
    if mode not in {"coop", "vs"}:
        raise QuizError("不正なモードです。")
    nickname = host_nickname.strip()
    if not nickname:
        raise QuizError("ニックネームを入力してください。")

    for _ in range(8):
        room_id = _room_code()
        if db.session.get(Room, room_id) is None:
            break
    else:
        raise QuizError("ルームの作成に失敗しました。")

    room = Room(
        id=room_id,
        mode=mode,
        target_puuid=target_puuid,
        phase="lobby",
        recent_matches="[]",
        updated_at=utcnow(),
    )
    db.session.add(room)
    db.session.flush()

    host = RoomPlayer(
        room_id=room.id,
        nickname=nickname,
        is_host=True,
        session_token=_token(),
    )
    db.session.add(host)
    db.session.flush()
    room.host_player_id = host.id
    db.session.commit()
    return room, host


def join_room(room_id: str, nickname: str) -> RoomPlayer:
    room = db.session.get(Room, room_id)
    if room is None:
        raise QuizError("ルームが見つかりません。")
    if room.phase == "ended":
        raise QuizError("このルームは終了しています。")

    nickname = nickname.strip()
    if not nickname:
        raise QuizError("ニックネームを入力してください。")

    existing = RoomPlayer.query.filter_by(room_id=room_id, nickname=nickname).first()
    if existing:
        # Rejoin same nickname → refresh token
        existing.session_token = _token()
        db.session.commit()
        return existing

    player = RoomPlayer(
        room_id=room_id,
        nickname=nickname,
        is_host=False,
        session_token=_token(),
    )
    db.session.add(player)
    room.updated_at = utcnow()
    db.session.commit()
    return player


def get_player_by_token(room_id: str, token: str | None) -> RoomPlayer | None:
    if not token:
        return None
    return RoomPlayer.query.filter_by(room_id=room_id, session_token=token).first()


def change_target(room: Room, actor: RoomPlayer, game_name: str, tag_line: str) -> Room:
    """Host-only: swap quiz target. Keep roster; reset streak/accuracy for new target."""
    if not actor.is_host:
        raise QuizError("ホストだけが出題プレイヤーを変更できます。")
    if room.phase == "voting":
        raise QuizError("投票中は出題プレイヤーを変更できません。結果か待機中に変更してください。")
    if room.phase == "ended":
        raise QuizError("このルームは終了しています。")

    player = ensure_player(game_name, tag_line)
    if player.puuid == room.target_puuid:
        raise QuizError("すでにそのプレイヤーが出題対象です。")

    room.target_puuid = player.puuid
    _save_recent(room, [])
    room.current_match_id = None
    room.last_team_correct = None
    room.last_final_guess = None
    room.show_podium = False
    room.team_streak = 0
    room.questions_answered = 0
    room.session_played = 0
    room.session_correct = 0
    room.phase = "lobby"
    for p in room.players:
        p.vote = None
        p.has_voted = False
        p.last_correct = None
        p.correct_count = 0
        p.answered_count = 0
        p.streak = 0
    room.updated_at = utcnow()
    db.session.commit()
    return room


def _vs_rank_labels(members: list[RoomPlayer]) -> dict[int, str]:
    """Rank by correct_count desc. Lowest score(s) → ビリ (unless everyone tied)."""
    if not members:
        return {}
    ordered = sorted(members, key=lambda m: (-int(m.correct_count or 0), m.id))
    scores = [int(m.correct_count or 0) for m in members]
    min_score = min(scores)
    unique = set(scores)
    labels: dict[int, str] = {}
    i = 0
    while i < len(ordered):
        score = int(ordered[i].correct_count or 0)
        j = i + 1
        while j < len(ordered) and int(ordered[j].correct_count or 0) == score:
            j += 1
        if len(unique) > 1 and score == min_score:
            label = "ビリ"
        else:
            label = f"{i + 1}位"
        for m in ordered[i:j]:
            labels[m.id] = label
        i = j
    return labels


def start_round(room: Room) -> Room:
    if room.phase not in {"lobby", "result"}:
        raise QuizError("今は次の問題を開始できません。")

    recent = _recent_list(room)
    match = pick_quiz_match(room.target_puuid, recent)
    recent = push_recent(recent, match.match_id)
    _save_recent(room, recent)

    room.current_match_id = match.match_id
    room.phase = "voting"
    room.show_podium = False
    room.last_team_correct = None
    room.last_final_guess = None
    for p in room.players:
        p.vote = None
        p.has_voted = False
        p.last_correct = None
    room.updated_at = utcnow()
    db.session.commit()
    return room


def cast_vote(room: Room, player: RoomPlayer, guess_win: bool) -> Room:
    if room.phase != "voting":
        raise QuizError("投票受付中ではありません。")
    if player.has_voted:
        raise QuizError("すでに投票済みです。")

    player.vote = guess_win
    player.has_voted = True
    room.updated_at = utcnow()
    db.session.flush()

    members = list(room.players)
    if members and all(m.has_voted for m in members):
        _close_voting(room, members)
    else:
        db.session.commit()
    return room


def _close_voting(room: Room, members: list[RoomPlayer]) -> None:
    actual = match_win(room.target_puuid, room.current_match_id)
    room.questions_answered = int(room.questions_answered or 0) + 1

    if room.mode == "coop":
        wins = sum(1 for m in members if m.vote is True)
        loses = sum(1 for m in members if m.vote is False)
        if wins > loses:
            final = True
        elif loses > wins:
            final = False
        else:
            host = next((m for m in members if m.is_host), None) or next(
                (m for m in members if m.id == room.host_player_id), members[0]
            )
            final = bool(host.vote)

        team_correct = final == actual
        room.team_streak = (room.team_streak + 1) if team_correct else 0
        room.last_final_guess = final
        room.last_team_correct = team_correct
        room.session_played = int(room.session_played or 0) + 1
        room.session_correct = int(room.session_correct or 0) + (1 if team_correct else 0)
        for m in members:
            personal_correct = m.vote == actual
            m.last_correct = personal_correct
            log_answer(
                target_puuid=room.target_puuid,
                match_id=room.current_match_id,
                user_guess=bool(m.vote),
                is_correct=personal_correct,
                streak=room.team_streak if team_correct else 0,
                mode="coop",
                room_id=room.id,
                nickname=m.nickname,
                commit=False,
            )
    else:
        for m in members:
            personal_correct = m.vote == actual
            m.last_correct = personal_correct
            m.answered_count = int(m.answered_count or 0) + 1
            if personal_correct:
                m.correct_count = int(m.correct_count or 0) + 1
                m.streak = int(m.streak or 0) + 1
            else:
                m.streak = 0
            log_answer(
                target_puuid=room.target_puuid,
                match_id=room.current_match_id,
                user_guess=bool(m.vote),
                is_correct=personal_correct,
                streak=int(m.streak or 0),
                mode="vs",
                room_id=room.id,
                nickname=m.nickname,
                commit=False,
            )
        room.last_final_guess = None
        room.last_team_correct = None
        if room.questions_answered > 0 and room.questions_answered % 10 == 0:
            room.show_podium = True

    room.phase = "result"
    room.updated_at = utcnow()
    db.session.commit()


def end_room(room: Room) -> None:
    room.phase = "ended"
    room.updated_at = utcnow()
    db.session.commit()


def leave_room(room: Room, player: RoomPlayer) -> None:
    """Leave mid-game. Host leaving dissolves the room."""
    if player.is_host:
        end_room(room)
        return
    room_id = room.id
    phase = room.phase
    db.session.delete(player)
    room.updated_at = utcnow()
    db.session.flush()
    # If the leaver was the last non-voter, close voting for everyone else
    if phase == "voting":
        members = RoomPlayer.query.filter_by(room_id=room_id).all()
        if members and all(m.has_voted for m in members):
            _close_voting(room, members)
            return
    db.session.commit()


def room_state(room: Room, viewer: RoomPlayer | None) -> dict:
    from models import Player

    target = db.session.get(Player, room.target_puuid)
    members = sorted(room.players, key=lambda p: (not p.is_host, p.id))
    vs_ranks = _vs_rank_labels(list(room.players)) if room.mode == "vs" else {}

    players_payload = []
    for m in members:
        entry = {
            "id": m.id,
            "nickname": m.nickname,
            "is_host": m.is_host,
            "has_voted": m.has_voted,
            "correct_count": m.correct_count,
            "answered_count": int(m.answered_count or 0),
            "streak": int(m.streak or 0),
        }
        if room.mode == "vs":
            answered = int(m.answered_count or 0)
            correct = int(m.correct_count or 0)
            entry["rank_label"] = vs_ranks.get(m.id, "—")
            entry["accuracy"] = (
                round(100.0 * correct / answered, 1) if answered else 0.0
            )
        if room.phase == "voting":
            if room.mode == "coop" and m.has_voted:
                entry["vote"] = "WIN" if m.vote else "LOSE"
            # vs: only has_voted
        elif room.phase == "result":
            # Mid-result joiners have not voted — don't treat None as LOSE / ×
            if m.has_voted:
                entry["vote"] = "WIN" if m.vote else "LOSE"
                entry["last_correct"] = m.last_correct
            else:
                entry["late_join"] = True
        players_payload.append(entry)

    if room.mode == "vs":
        # Best first, ビリ last
        players_payload.sort(
            key=lambda p: (
                1 if p.get("rank_label") == "ビリ" else 0,
                -int(p.get("correct_count") or 0),
                p.get("id") or 0,
            )
        )

    played = int(room.session_played or 0)
    correct = int(room.session_correct or 0)
    payload: dict = {
        "room_id": room.id,
        "mode": room.mode,
        "phase": room.phase,
        "team_streak": room.team_streak,
        "questions_answered": room.questions_answered,
        "session_played": played,
        "session_correct": correct,
        "accuracy": round(100.0 * correct / played, 1) if played else 0.0,
        "show_podium": bool(room.show_podium),
        "current_match_id": room.current_match_id,
        "target": {
            "game_name": target.game_name if target else "?",
            "tag_line": target.tag_line if target else "?",
            "puuid": room.target_puuid,
        },
        "players": players_payload,
        "viewer_id": viewer.id if viewer else None,
        "viewer_is_host": bool(viewer.is_host) if viewer else False,
        "viewer_has_voted": bool(viewer.has_voted) if viewer else False,
    }

    if room.phase in {"voting", "result"} and room.current_match_id:
        try:
            payload["quiz"] = quiz_view_for_match(room.target_puuid, room.current_match_id)
        except QuizError:
            payload["quiz"] = None

    if room.phase == "result" and room.current_match_id:
        try:
            board = result_view_for_match(room.target_puuid, room.current_match_id)
            payload["board"] = board
            payload["actual_win"] = board["win"]
            payload["last_team_correct"] = room.last_team_correct
            payload["last_final_guess"] = room.last_final_guess
        except QuizError:
            payload["board"] = None

        if room.show_podium and room.mode == "vs":
            ranks = _vs_rank_labels(members)
            ranked = sorted(
                members,
                key=lambda m: (
                    1 if ranks.get(m.id) == "ビリ" else 0,
                    -int(m.correct_count or 0),
                    m.id,
                ),
            )
            payload["podium"] = [
                {
                    "nickname": m.nickname,
                    "correct_count": int(m.correct_count or 0),
                    "answered_count": int(m.answered_count or 0),
                    "accuracy": (
                        round(
                            100.0
                            * int(m.correct_count or 0)
                            / int(m.answered_count or 0),
                            1,
                        )
                        if int(m.answered_count or 0)
                        else 0.0
                    ),
                    "rank_label": ranks.get(m.id, "—"),
                }
                for m in ranked
            ]

    return payload
