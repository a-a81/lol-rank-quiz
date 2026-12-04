from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import UniqueConstraint

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc)


class Player(db.Model):
    __tablename__ = "players"

    puuid = db.Column(db.String(78), primary_key=True)
    game_name = db.Column(db.String(50), nullable=False)
    tag_line = db.Column(db.String(10), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    matches = db.relationship("Match", back_populates="player", cascade="all, delete-orphan")


class Match(db.Model):
    __tablename__ = "matches"
    __table_args__ = (UniqueConstraint("puuid", "match_id", name="uq_puuid_match_id"),)

    id = db.Column(db.Integer, primary_key=True)
    puuid = db.Column(db.String(78), db.ForeignKey("players.puuid"), nullable=False, index=True)
    match_id = db.Column(db.String(30), nullable=False)
    detail_json = db.Column(db.Text, nullable=True)
    win = db.Column(db.Boolean, nullable=True)

    player = db.relationship("Player", back_populates="matches")


class QuizLog(db.Model):
    __tablename__ = "quiz_logs"

    id = db.Column(db.Integer, primary_key=True)
    target_puuid = db.Column(
        db.String(78), db.ForeignKey("players.puuid"), nullable=False, index=True
    )
    match_id = db.Column(db.String(30), nullable=False)
    user_guess = db.Column(db.Boolean, nullable=False)
    is_correct = db.Column(db.Boolean, nullable=False)
    streak = db.Column(db.Integer, nullable=False, default=0)
    mode = db.Column(db.String(10), nullable=False, default="solo")  # solo / coop / vs
    room_id = db.Column(db.String(16), nullable=True, index=True)
    nickname = db.Column(db.String(40), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)


class Room(db.Model):
    __tablename__ = "rooms"

    id = db.Column(db.String(16), primary_key=True)
    mode = db.Column(db.String(10), nullable=False)  # coop / vs
    host_player_id = db.Column(db.Integer, nullable=True)
    target_puuid = db.Column(db.String(78), db.ForeignKey("players.puuid"), nullable=False)
    phase = db.Column(db.String(20), nullable=False, default="lobby")  # lobby/voting/result
    current_match_id = db.Column(db.String(30), nullable=True)
    team_streak = db.Column(db.Integer, nullable=False, default=0)
    questions_answered = db.Column(db.Integer, nullable=False, default=0)
    session_played = db.Column(db.Integer, nullable=False, default=0)
    session_correct = db.Column(db.Integer, nullable=False, default=0)
    recent_matches = db.Column(db.Text, nullable=False, default="[]")
    last_team_correct = db.Column(db.Boolean, nullable=True)
    last_final_guess = db.Column(db.Boolean, nullable=True)
    show_podium = db.Column(db.Boolean, nullable=False, default=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    players = db.relationship(
        "RoomPlayer", back_populates="room", cascade="all, delete-orphan"
    )


class RoomPlayer(db.Model):
    __tablename__ = "room_players"
    __table_args__ = (UniqueConstraint("room_id", "nickname", name="uq_room_nickname"),)

    id = db.Column(db.Integer, primary_key=True)
    room_id = db.Column(db.String(16), db.ForeignKey("rooms.id"), nullable=False, index=True)
    nickname = db.Column(db.String(40), nullable=False)
    is_host = db.Column(db.Boolean, nullable=False, default=False)
    vote = db.Column(db.Boolean, nullable=True)  # True=WIN, False=LOSE
    has_voted = db.Column(db.Boolean, nullable=False, default=False)
    last_correct = db.Column(db.Boolean, nullable=True)
    correct_count = db.Column(db.Integer, nullable=False, default=0)
    answered_count = db.Column(db.Integer, nullable=False, default=0)
    streak = db.Column(db.Integer, nullable=False, default=0)
    session_token = db.Column(db.String(64), nullable=False, unique=True)

    room = db.relationship("Room", back_populates="players")
