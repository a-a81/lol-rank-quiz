"""SPEC 必須・マルチモードテスト."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from models import Match, Player, Room, RoomPlayer, db
from quiz_service import _filter_candidates, _recent_block_sizes, match_win, push_recent
from riot_api import (
    PATCH_NOTES_LIST,
    RiotAPIError,
    RiotClient,
    build_quiz_view,
    is_remake,
    patch_label_and_url,
    resolve_patch_notes_url,
    sync_match_ids_incremental,
    user_facing_error,
)
from room_service import (
    cast_vote,
    change_target,
    create_room,
    join_room,
    leave_room,
    room_state,
    start_round,
)
from tests.conftest import SAMPLE_MATCH_ID, SAMPLE_PUUID, make_match_detail


def _mock_riot(monkeypatch, puuid=SAMPLE_PUUID):
    def resolve(self, name, tag):
        return {"puuid": puuid, "game_name": name.strip(), "tag_line": tag.strip()}

    def resolve_puuid(self, p):
        return {"puuid": p, "game_name": "Tester", "tag_line": "JP1"}

    def fetch_ids(self, p):
        return [SAMPLE_MATCH_ID, "JP1_100000002"]

    def fetch_page(self, p, start=0, count=100):
        ids = [SAMPLE_MATCH_ID, "JP1_100000002", "JP1_NEW_001"]
        return ids[start : start + count]

    def fetch_detail(self, match_id):
        win = match_id != "JP1_100000002"
        return make_match_detail(puuid=puuid, match_id=match_id, win=win)

    monkeypatch.setattr(RiotClient, "resolve_account", resolve)
    monkeypatch.setattr(RiotClient, "resolve_account_by_puuid", resolve_puuid)
    monkeypatch.setattr(RiotClient, "fetch_ranked_match_ids", fetch_ids)
    monkeypatch.setattr(RiotClient, "fetch_match_ids_page", fetch_page)
    monkeypatch.setattr(RiotClient, "fetch_match_detail", fetch_detail)


def test_quiz_payload_has_no_spoilers(seeded_player):
    detail = make_match_detail(win=True)
    view = build_quiz_view(detail, SAMPLE_PUUID)
    dumped = json.dumps(view)
    assert '"win"' not in dumped
    assert "totalDamageDealtToChampions" not in dumped
    assert "blue" in view and "red" in view
    assert view["self"]["level"] == 16
    assert view["patch_url"] == "/patch-notes/14/23"
    assert "patch_error" not in view
    for entry in view["blue"] + view["red"]:
        assert "kills" not in entry
        assert "items" not in entry
        assert "damage" not in entry


def test_patch_notes_redirects_to_article(client):
    res = client.get("/patch-notes/14/23", follow_redirects=False)
    assert res.status_code in (301, 302)
    assert "patch-14-23-notes" in res.headers["Location"]


def test_patch_notes_maps_season_major_to_calendar(client, monkeypatch):
    # Client gameVersion 15.24 should open marketing URL 25.24
    seen: list[str] = []

    def fake_reachable(url: str) -> bool:
        seen.append(url)
        return "patch-25-24-notes" in url

    monkeypatch.setattr("riot_api._patch_url_reachable", fake_reachable)
    monkeypatch.setattr("riot_api._find_patch_url_in_index", lambda major, minor: None)
    resolve_patch_notes_url.cache_clear()
    res = client.get("/patch-notes/15/24", follow_redirects=False)
    assert res.status_code in (301, 302)
    assert "patch-25-24-notes" in res.headers["Location"]
    assert any("patch-25-24-notes" in u for u in seen)


def test_patch_notes_falls_back_to_list(client, monkeypatch):
    monkeypatch.setattr("riot_api._patch_url_reachable", lambda url: False)
    resolve_patch_notes_url.cache_clear()
    label, url = patch_label_and_url("14.23.1")
    assert label == "パッチ 14.23"
    assert url == "/patch-notes/14/23"
    res = client.get("/patch-notes/14/23")
    assert res.status_code == 200
    body = res.get_data(as_text=True)
    assert "個別記事が見つかりません" in body
    assert PATCH_NOTES_LIST in body


def test_remake_is_skipped():
    assert is_remake(make_match_detail(duration=120)) is True
    assert is_remake(make_match_detail(duration=1800)) is False


def test_solo_streak_and_double_submit(client, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    res = client.post(
        "/setup/solo",
        data={"game_name": "Tester", "tag_line": "JP1"},
        follow_redirects=False,
    )
    assert res.status_code in (302, 303)
    assert "/solo/play/" in res.headers["Location"]

    with client.session_transaction() as sess:
        mid = sess["solo_match_id"]
        assert sess.get("streak", 0) == 0

    # Correct answer depends on match
    with client.application.app_context():
        m = Match.query.filter_by(match_id=mid).first()
        guess = "WIN" if m.win else "LOSE"

    res = client.post("/solo/answer", data={"guess": guess}, follow_redirects=False)
    assert res.headers["Location"].endswith("/solo/result")
    with client.session_transaction() as sess:
        assert sess["streak"] == 1
        assert "solo_match_id" not in sess

    res = client.post("/solo/answer", data={"guess": "WIN"}, follow_redirects=True)
    assert "出題中のクイズがありません" in res.get_data(as_text=True)


def test_hint_route_removed(client):
    assert client.post("/hint").status_code == 404


def test_recent_filter_fallback():
    class M:
        def __init__(self, mid):
            self.match_id = mid

    assert _recent_block_sizes(15) == [15, 13, 11, 9, 7, 5, 3, 1, 0]
    assert _recent_block_sizes(3) == [3, 1, 0]

    matches = [M("a"), M("b"), M("c")]
    recent = ["a", "b", "c"]
    # All recent, block 3 → empty, then block 1 (newest "c") → a,b
    filtered = _filter_candidates(matches, recent)
    assert {m.match_id for m in filtered} == {"a", "b"}

    # Plenty of pool → exclude full recent window
    big = [M(x) for x in list("abcdef")]
    filtered = _filter_candidates(big, ["a", "b", "c"])
    assert {m.match_id for m in filtered} == {"d", "e", "f"}

    assert push_recent(["x"] * 20, "z")[-1] == "z"
    assert len(push_recent(["x"] * 20, "z")) == 15


def test_incremental_sync_stops_on_known(app, monkeypatch, seeded_player):
    calls = {"n": 0}

    def fetch_page(self, puuid, start=0, count=100):
        calls["n"] += 1
        if start == 0:
            return ["JP1_BRAND_NEW", SAMPLE_MATCH_ID, "JP1_OLDER"]
        return []

    monkeypatch.setattr(RiotClient, "fetch_match_ids_page", fetch_page)
    with app.app_context():
        player = db.session.get(Player, SAMPLE_PUUID)
        client = RiotClient("test-key")
        added = sync_match_ids_incremental(player, client, Match, db)
        db.session.commit()
        assert added == 1
        assert Match.query.filter_by(match_id="JP1_BRAND_NEW").first() is not None
        assert Match.query.filter_by(match_id="JP1_OLDER").first() is None
        assert calls["n"] == 1


def test_coop_tie_host_priority_and_autoclose(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    with app.app_context():
        room, host = create_room(mode="coop", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        guest = join_room(room.id, "Guest")
        start_round(room)
        room = db.session.get(Room, room.id)
        # Host votes WIN, guest LOSE → tie → host wins vote
        cast_vote(room, host, True)
        room = db.session.get(Room, room.id)
        assert room.phase == "voting"
        cast_vote(room, guest, False)
        room = db.session.get(Room, room.id)
        assert room.phase == "result"
        assert room.last_final_guess is True  # host priority
        actual = match_win(SAMPLE_PUUID, room.current_match_id)
        assert room.last_team_correct is (True == actual)
        host = db.session.get(RoomPlayer, host.id)
        guest = db.session.get(RoomPlayer, guest.id)
        assert host.last_correct is (True == actual)
        assert guest.last_correct is (False == actual)

        state = room_state(room, host)
        # coop reveals votes during voting; in result everyone visible
        assert state["phase"] == "result"
        assert "quiz" in state or state.get("board")


def test_change_target_resets_streak_accuracy_keeps_roster(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    other_puuid = "other-puuid-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    def resolve(self, name, tag):
        if name.strip() == "Other":
            return {"puuid": other_puuid, "game_name": "Other", "tag_line": tag.strip()}
        return {"puuid": SAMPLE_PUUID, "game_name": name.strip(), "tag_line": tag.strip()}

    monkeypatch.setattr(RiotClient, "resolve_account", resolve)

    with app.app_context():
        from models import Match, Player
        import json
        from tests.conftest import make_match_detail

        db.session.add(
            Player(puuid=other_puuid, game_name="Other", tag_line="JP1")
        )
        detail = make_match_detail(puuid=other_puuid, match_id="JP1_OTHER_001", win=True)
        db.session.add(
            Match(
                puuid=other_puuid,
                match_id="JP1_OTHER_001",
                detail_json=json.dumps(detail),
                win=True,
            )
        )
        db.session.commit()

        room, host = create_room(mode="coop", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        guest = join_room(room.id, "Guest")
        start_round(room)
        room = db.session.get(Room, room.id)
        cast_vote(room, host, True)
        room = db.session.get(Room, room.id)
        cast_vote(room, guest, True)
        room = db.session.get(Room, room.id)
        assert room.phase == "result"
        assert room.session_played >= 1

        change_target(room, host, "Other", "JP1")
        room = db.session.get(Room, room.id)
        assert room.target_puuid == other_puuid
        assert room.team_streak == 0
        assert room.session_played == 0
        assert room.session_correct == 0
        assert room.questions_answered == 0
        assert room.phase == "lobby"
        assert len(room.players) == 2
        assert room.recent_matches == "[]"
        assert all(p.correct_count == 0 and p.answered_count == 0 for p in room.players)


def test_vs_hides_votes_until_result(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    with app.app_context():
        room, host = create_room(mode="vs", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        guest = join_room(room.id, "Guest")
        start_round(room)
        room = db.session.get(Room, room.id)
        cast_vote(room, host, True)
        room = db.session.get(Room, room.id)
        state = room_state(room, guest)
        host_row = next(p for p in state["players"] if p["nickname"] == "Host")
        assert host_row["has_voted"] is True
        assert "vote" not in host_row


def test_vs_personal_streak_and_biri_rank(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    with app.app_context():
        from quiz_service import match_win

        room, host = create_room(mode="vs", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        guest = join_room(room.id, "Guest")
        start_round(room)
        room = db.session.get(Room, room.id)
        actual = match_win(SAMPLE_PUUID, room.current_match_id)
        # Host correct, guest wrong → host 1位, guest ビリ
        cast_vote(room, host, actual)
        room = db.session.get(Room, room.id)
        cast_vote(room, guest, not actual)
        room = db.session.get(Room, room.id)
        assert room.phase == "result"
        host = db.session.get(RoomPlayer, host.id)
        guest = db.session.get(RoomPlayer, guest.id)
        assert host.correct_count == 1
        assert host.answered_count == 1
        assert guest.correct_count == 0
        assert guest.answered_count == 1
        state = room_state(room, host)
        host_row = next(p for p in state["players"] if p["nickname"] == "Host")
        guest_row = next(p for p in state["players"] if p["nickname"] == "Guest")
        assert host_row["rank_label"] == "1位"
        assert host_row["accuracy"] == 100.0
        assert guest_row["rank_label"] == "ビリ"
        assert guest_row["accuracy"] == 0.0


def test_solo_result_shows_share_url_at_bottom(client, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    client.post("/setup/solo", data={"game_name": "Tester", "tag_line": "JP1"})
    with client.session_transaction() as sess:
        mid = sess["solo_match_id"]
    with client.application.app_context():
        m = Match.query.filter_by(match_id=mid).first()
        guess = "WIN" if m.win else "LOSE"
    client.post("/solo/answer", data={"guess": guess})
    res = client.get("/solo/result")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "この問題を共有" in html
    assert 'id="share-url"' in html
    assert mid in html
    assert "/solo/play/" in html
    # Share block should appear after the primary action buttons
    assert html.rfind("次の問題へ") < html.rfind("この問題を共有")


def test_guest_leave_keeps_room_host_leave_ends(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    with app.app_context():
        room, host = create_room(mode="coop", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        guest = join_room(room.id, "Guest")
        room_id = room.id
        leave_room(room, guest)
        room = db.session.get(Room, room_id)
        assert room is not None
        assert room.phase != "ended"
        assert len(room.players) == 1
        assert room.players[0].nickname == "Host"

        leave_room(room, host)
        room = db.session.get(Room, room_id)
        assert room.phase == "ended"


def test_vs_podium_every_10_questions(app, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    with app.app_context():
        room, host = create_room(mode="vs", target_puuid=SAMPLE_PUUID, host_nickname="Host")
        for i in range(10):
            start_round(room)
            room = db.session.get(Room, room.id)
            actual = match_win(SAMPLE_PUUID, room.current_match_id)
            cast_vote(room, host, actual)
            room = db.session.get(Room, room.id)
            assert room.phase == "result"
            assert room.questions_answered == i + 1
            if (i + 1) % 10 == 0:
                assert room.show_podium is True
            else:
                assert room.show_podium is False

        state = room_state(room, host)
        assert state["show_podium"] is True
        assert state.get("podium")
        assert any(p["nickname"] == "Host" for p in state["podium"])


def test_stats_page(client, monkeypatch, seeded_player):
    _mock_riot(monkeypatch)
    client.post("/setup/solo", data={"game_name": "Tester", "tag_line": "JP1"})
    with client.session_transaction() as sess:
        mid = sess["solo_match_id"]
    with client.application.app_context():
        m = Match.query.filter_by(match_id=mid).first()
        guess = "WIN" if m.win else "LOSE"
    client.post("/solo/answer", data={"guess": guess})
    res = client.get("/stats")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "累計プレイ問題数" in html
    assert "管理者用統計" in html


def test_api_error_messages_japanese():
    assert "見つかりません" in user_facing_error(RiotAPIError("x", 404))
    assert "24時間" in user_facing_error(RiotAPIError("x", 401))
    assert "レート制限" in user_facing_error(RiotAPIError("x", 429))


def test_index_has_three_modes(client):
    html = client.get("/").get_data(as_text=True)
    assert "ソロ" in html
    assert "協力" in html
    assert "対戦" in html
    assert "歴代最高連続正答数" not in html
    assert "プレイヤー別・通算正答率" not in html
    assert "ソロで黙々と" not in html
