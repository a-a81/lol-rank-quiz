"""LoL ランクマッチ勝敗予想クイズ — ソロ / 協力 / 対戦."""

from __future__ import annotations

import os
import socket
from pathlib import Path

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import text

from models import Match, Player, Room, db
from quiz_service import (
    QuizError,
    cooldown_remaining,
    ensure_player,
    get_riot_client,
    log_answer,
    match_win,
    pick_quiz_match,
    push_recent,
    quiz_view_for_match,
    refresh_player_matches,
    result_view_for_match,
    stats_payload,
)
from riot_api import (
    PATCH_NOTES_LIST,
    REFRESH_COOLDOWN_SECONDS,
    init_ddragon_version,
    load_or_fetch_detail,
    resolve_patch_notes_url,
)
from room_service import (
    cast_vote,
    change_target,
    create_room,
    end_room,
    get_player_by_token,
    join_room,
    leave_room,
    room_state,
    start_round,
)

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MODES = {"solo": "ソロ", "coop": "マルチ（協力）", "vs": "マルチ（対戦）"}


def _lan_ip() -> str | None:
    """Best-effort LAN IPv4 for phone access on the same Wi-Fi."""
    env_ip = (os.environ.get("LAN_IP") or "").strip()
    if env_ip:
        return env_ip
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return None


def absolute_url(endpoint: str, **values) -> str:
    """Build an absolute URL usable from other devices when possible."""
    path = url_for(endpoint, **values)
    configured = (os.environ.get("PUBLIC_BASE_URL") or "").rstrip("/")
    if configured:
        return configured + path

    host = (request.host or "").split(":")[0]
    port = request.environ.get("SERVER_PORT") or (request.host.split(":")[1] if ":" in (request.host or "") else "5000")
    if host in {"127.0.0.1", "localhost"}:
        lan = _lan_ip()
        if lan:
            return f"http://{lan}:{port}{path}"
    return url_for(endpoint, _external=True, **values)


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-secret-change-me"),
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "DATABASE_URL", f"sqlite:///{BASE_DIR / 'instance' / 'quiz.db'}"
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        RIOT_API_KEY=(os.environ.get("RIOT_API_KEY") or "").strip(),
        REFRESH_COOLDOWN_SECONDS=REFRESH_COOLDOWN_SECONDS,
    )
    if test_config:
        app.config.update(test_config)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    db.init_app(app)

    with app.app_context():
        db.create_all()
        _ensure_room_session_columns()
        if not app.config.get("TESTING"):
            try:
                init_ddragon_version()
            except Exception:
                pass

    register_routes(app)
    return app


def _ensure_room_session_columns() -> None:
    """SQLite create_all won't add new columns to existing tables."""
    try:
        with db.engine.begin() as conn:
            room_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(rooms)")).fetchall()
            }
            if "session_played" not in room_cols:
                conn.execute(
                    text(
                        "ALTER TABLE rooms ADD COLUMN session_played "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                )
            if "session_correct" not in room_cols:
                conn.execute(
                    text(
                        "ALTER TABLE rooms ADD COLUMN session_correct "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                )
            player_cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(room_players)")).fetchall()
            }
            if "streak" not in player_cols:
                conn.execute(
                    text(
                        "ALTER TABLE room_players ADD COLUMN streak "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                )
            if "answered_count" not in player_cols:
                conn.execute(
                    text(
                        "ALTER TABLE room_players ADD COLUMN answered_count "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                )
    except Exception:
        pass


def _room_cookie(room_id: str) -> str:
    return f"room_token_{room_id}"


def register_routes(app: Flask) -> None:
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/patch-notes/")
    @app.get("/patch-notes/<major>/<minor>")
    def patch_notes(major: str | None = None, minor: str | None = None):
        """Resolve individual patch article on click; fall back to the JA list."""
        if not major or not minor or not major.isdigit() or not minor.isdigit():
            return render_template(
                "patch_fallback.html",
                message="パッチ情報がありません。パッチノート一覧を開きます。",
                list_url=PATCH_NOTES_LIST,
            )
        url, error = resolve_patch_notes_url(major, minor)
        if error:
            return render_template(
                "patch_fallback.html",
                message=error,
                list_url=url,
            )
        return redirect(url)

    @app.get("/setup/<mode>")
    def setup(mode: str):
        if mode not in MODES:
            flash("不明なモードです。", "error")
            return redirect(url_for("index"))
        return render_template("setup.html", mode=mode, mode_label=MODES[mode])

    @app.post("/setup/<mode>")
    def setup_submit(mode: str):
        if mode not in MODES:
            flash("不明なモードです。", "error")
            return redirect(url_for("index"))

        game_name = request.form.get("game_name", "")
        tag_line = request.form.get("tag_line", "")
        nickname = request.form.get("nickname", "")

        try:
            player = ensure_player(game_name, tag_line)
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("setup", mode=mode))

        if mode == "solo":
            try:
                recent = session.get("recent_matches") or []
                match = pick_quiz_match(player.puuid, recent)
                prev_target = session.get("target_puuid")
                session["target_puuid"] = player.puuid
                session["game_name"] = player.game_name
                session["tag_line"] = player.tag_line
                session["solo_match_id"] = match.match_id
                session["recent_matches"] = push_recent(recent, match.match_id)
                if prev_target != player.puuid:
                    session["streak"] = 0
                    session["solo_played"] = 0
                    session["solo_correct"] = 0
                else:
                    session.setdefault("streak", 0)
                    session.setdefault("solo_played", 0)
                    session.setdefault("solo_correct", 0)
                session.pop("solo_result", None)
            except QuizError as exc:
                flash(str(exc), "error")
                return redirect(url_for("setup", mode=mode))
            return redirect(url_for("solo_play", match_id=match.match_id))

        try:
            room, host = create_room(
                mode=mode, target_puuid=player.puuid, host_nickname=nickname
            )
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("setup", mode=mode))

        resp = redirect(url_for("room_page", room_id=room.id))
        resp.set_cookie(_room_cookie(room.id), host.session_token, max_age=60 * 60 * 12)
        return resp

    # ---- Solo ----------------------------------------------------------------

    @app.get("/solo/play/<match_id>")
    def solo_play(match_id: str):
        # Same match_id can exist for multiple players; always prefer session puuid,
        # otherwise a row that already has detail_json.
        puuid = session.get("target_puuid")
        match = None
        if puuid:
            match = Match.query.filter_by(puuid=puuid, match_id=match_id).first()
        if match is None:
            match = (
                Match.query.filter_by(match_id=match_id)
                .filter(Match.detail_json.isnot(None))
                .first()
            ) or Match.query.filter_by(match_id=match_id).first()

        if match is None:
            flash("この問題は見つかりません。", "error")
            return redirect(url_for("index"))

        puuid = match.puuid
        session["target_puuid"] = puuid
        player = db.session.get(Player, puuid)
        if player:
            session["game_name"] = player.game_name
            session["tag_line"] = player.tag_line
        session.setdefault("streak", 0)

        if not match.detail_json:
            try:
                load_or_fetch_detail(match, get_riot_client(), db)
                db.session.refresh(match)
            except Exception:
                flash("試合詳細の取得に失敗しました。もう一度開始してください。", "error")
                return redirect(url_for("index"))

        if not match.detail_json:
            flash("この問題は見つかりません。詳細未取得の試合です。", "error")
            return redirect(url_for("index"))

        session["solo_match_id"] = match_id
        try:
            quiz = quiz_view_for_match(puuid, match_id)
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))

        solo_played = int(session.get("solo_played") or 0)
        solo_correct = int(session.get("solo_correct") or 0)
        return render_template(
            "solo_play.html",
            quiz=quiz,
            streak=int(session.get("streak") or 0),
            accuracy={
                "played": solo_played,
                "correct": solo_correct,
                "accuracy": round(100.0 * solo_correct / solo_played, 1) if solo_played else 0.0,
            },
            game_name=session.get("game_name"),
            tag_line=session.get("tag_line"),
            cooldown_remaining=cooldown_remaining(player) if player else 0,
        )

    @app.post("/solo/answer")
    def solo_answer():
        match_id = session.get("solo_match_id")
        puuid = session.get("target_puuid")
        if not match_id or not puuid:
            flash("出題中のクイズがありません。", "error")
            return redirect(url_for("index"))

        guess_raw = request.form.get("guess", "").strip().upper()
        if guess_raw not in {"WIN", "LOSE"}:
            flash("WIN か LOSE を選んでください。", "error")
            return redirect(url_for("solo_play", match_id=match_id))

        try:
            actual = match_win(puuid, match_id)
        except QuizError as exc:
            flash(str(exc), "error")
            session.pop("solo_match_id", None)
            return redirect(url_for("index"))

        guess_win = guess_raw == "WIN"
        is_correct = guess_win == actual
        streak = int(session.get("streak") or 0)
        streak = streak + 1 if is_correct else 0
        session["streak"] = streak
        played = int(session.get("solo_played") or 0) + 1
        correct = int(session.get("solo_correct") or 0) + (1 if is_correct else 0)
        session["solo_played"] = played
        session["solo_correct"] = correct
        accuracy = {
            "played": played,
            "correct": correct,
            "accuracy": round(100.0 * correct / played, 1) if played else 0.0,
        }

        log_answer(
            target_puuid=puuid,
            match_id=match_id,
            user_guess=guess_win,
            is_correct=is_correct,
            streak=streak,
            mode="solo",
        )
        # Keep answered matches out of the next several draws
        session["recent_matches"] = push_recent(session.get("recent_matches") or [], match_id)
        session["solo_result"] = {
            "is_correct": is_correct,
            "guess_win": guess_win,
            "actual_win": actual,
            "streak": streak,
            "accuracy": accuracy,
            "game_name": session.get("game_name"),
            "tag_line": session.get("tag_line"),
            "target_puuid": puuid,
            "match_id": match_id,
        }
        session.pop("solo_match_id", None)
        return redirect(url_for("solo_result"))

    @app.get("/solo/result")
    def solo_result():
        data = session.get("solo_result")
        if not data:
            flash("結果がありません。", "error")
            return redirect(url_for("index"))
        try:
            board = result_view_for_match(data["target_puuid"], data["match_id"])
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))
        player = db.session.get(Player, data["target_puuid"])
        accuracy = data.get("accuracy") or {
            "played": int(session.get("solo_played") or 0),
            "correct": int(session.get("solo_correct") or 0),
            "accuracy": 0.0,
        }
        if accuracy.get("played"):
            accuracy = {
                **accuracy,
                "accuracy": round(
                    100.0 * int(accuracy.get("correct") or 0) / int(accuracy["played"]),
                    1,
                ),
            }
        view = {
            **data,
            "board": board,
            "accuracy": accuracy,
        }
        return render_template(
            "solo_result.html",
            result=view,
            cooldown_remaining=cooldown_remaining(player) if player else 0,
            share_url=absolute_url("solo_play", match_id=data["match_id"]),
        )

    @app.post("/solo/again")
    def solo_again():
        puuid = session.get("target_puuid")
        if not puuid:
            flash("プレイヤー情報がありません。", "error")
            return redirect(url_for("index"))
        try:
            recent = session.get("recent_matches") or []
            match = pick_quiz_match(puuid, recent)
            session["solo_match_id"] = match.match_id
            session["recent_matches"] = push_recent(recent, match.match_id)
            session.pop("solo_result", None)
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index"))
        return redirect(url_for("solo_play", match_id=match.match_id))

    # ---- Room ----------------------------------------------------------------

    @app.get("/room/<room_id>")
    def room_page(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            flash("ルームが見つかりません。", "error")
            return redirect(url_for("index"))
        if room.phase == "ended":
            flash("このルームは終了しました。", "error")
            return redirect(url_for("index"))

        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        player = db.session.get(Player, room.target_puuid)
        return render_template(
            "room.html",
            room=room,
            me=me,
            target=player,
            cooldown_remaining=cooldown_remaining(player) if player else 0,
            invite_url=absolute_url("room_page", room_id=room_id),
        )

    @app.post("/room/<room_id>/join")
    def room_join(room_id: str):
        nickname = request.form.get("nickname", "")
        try:
            member = join_room(room_id, nickname)
        except QuizError as exc:
            flash(str(exc), "error")
            return redirect(url_for("room_page", room_id=room_id))
        resp = redirect(url_for("room_page", room_id=room_id))
        resp.set_cookie(_room_cookie(room_id), member.session_token, max_age=60 * 60 * 12)
        return resp

    @app.post("/room/<room_id>/start")
    def room_start(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            flash("ルームが見つかりません。", "error")
            return redirect(url_for("index"))
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None or not me.is_host:
            flash("ホストだけが開始できます。", "error")
            return redirect(url_for("room_page", room_id=room_id))
        try:
            start_round(room)
        except QuizError as exc:
            flash(str(exc), "error")
        return redirect(url_for("room_page", room_id=room_id))

    @app.post("/room/<room_id>/target")
    def room_change_target(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            flash("ルームが見つかりません。", "error")
            return redirect(url_for("index"))
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None or not me.is_host:
            flash("ホストだけが出題プレイヤーを変更できます。", "error")
            return redirect(url_for("room_page", room_id=room_id))
        try:
            change_target(
                room,
                me,
                request.form.get("game_name", ""),
                request.form.get("tag_line", ""),
            )
            flash("出題プレイヤーを変更しました。連続正解と正答率はリセットされます。", "ok")
        except QuizError as exc:
            flash(str(exc), "error")
        return redirect(url_for("room_page", room_id=room_id))

    @app.post("/room/<room_id>/vote")
    def room_vote(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            return jsonify({"ok": False, "error": "ルームがありません"}), 404
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None:
            return jsonify({"ok": False, "error": "参加してください"}), 403
        guess_raw = (request.form.get("guess") or "").strip().upper()
        if not guess_raw and request.is_json:
            guess_raw = str((request.get_json(silent=True) or {}).get("guess", "")).strip().upper()
        if guess_raw not in {"WIN", "LOSE"}:
            flash("WIN か LOSE を選んでください。", "error")
            return redirect(url_for("room_page", room_id=room_id))
        try:
            cast_vote(room, me, guess_raw == "WIN")
        except QuizError as exc:
            flash(str(exc), "error")
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": True, "state": room_state(room, me)})
        return redirect(url_for("room_page", room_id=room_id))

    @app.post("/room/<room_id>/next")
    def room_next(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            flash("ルームが見つかりません。", "error")
            return redirect(url_for("index"))
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None:
            flash("参加してください。", "error")
            return redirect(url_for("room_page", room_id=room_id))
        try:
            start_round(room)
        except QuizError as exc:
            flash(str(exc), "error")
        return redirect(url_for("room_page", room_id=room_id))

    @app.post("/room/<room_id>/end")
    def room_end(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            return redirect(url_for("index"))
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None or not me.is_host:
            flash("ホストだけがルームを解散できます。", "error")
            return redirect(url_for("room_page", room_id=room_id))
        end_room(room)
        resp = redirect(url_for("index"))
        resp.delete_cookie(_room_cookie(room_id))
        return resp

    @app.post("/room/<room_id>/leave")
    def room_leave(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            return redirect(url_for("index"))
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        if me is None:
            return redirect(url_for("index"))
        leave_room(room, me)
        resp = redirect(url_for("index"))
        resp.delete_cookie(_room_cookie(room_id))
        return resp

    @app.get("/room/<room_id>/state")
    def room_state_api(room_id: str):
        room = db.session.get(Room, room_id)
        if room is None:
            return jsonify({"ok": False, "error": "not found"}), 404
        token = request.cookies.get(_room_cookie(room_id))
        me = get_player_by_token(room_id, token)
        return jsonify({"ok": True, "state": room_state(room, me)})

    # ---- Shared refresh / stats ---------------------------------------------

    @app.post("/refresh")
    def refresh():
        puuid = request.form.get("puuid") or session.get("target_puuid")
        next_url = request.form.get("next") or url_for("index")
        if not puuid:
            flash("プレイヤー情報がありません。", "error")
            return redirect(url_for("index"))
        try:
            player, added = refresh_player_matches(puuid)
            session["game_name"] = player.game_name
            session["tag_line"] = player.tag_line
            flash(f"最新の戦績を取得しました（新規 {added} 件）。", "ok")
        except QuizError as exc:
            flash(str(exc), "error")
        return redirect(next_url)

    @app.get("/stats")
    def stats():
        return render_template("stats.html", stats=stats_payload())


app = create_app()

if __name__ == "__main__":
    # 0.0.0.0 = PC以外（スマホなど同一Wi-Fi）からもアクセス可能
    app.run(host="0.0.0.0", port=5000, debug=True)
