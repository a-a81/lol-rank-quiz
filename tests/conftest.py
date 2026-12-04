import json
from datetime import datetime, timedelta, timezone

import pytest

from app import create_app
from models import Match, Player, db
from riot_api import init_ddragon_version, resolve_patch_notes_url


SAMPLE_PUUID = "test-puuid-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SAMPLE_MATCH_ID = "JP1_100000001"


@pytest.fixture(autouse=True)
def _mock_patch_notes_probe(monkeypatch):
    """Avoid live HTTP when resolving patch-note article URLs."""

    def fake_reachable(url: str) -> bool:
        return "league-of-legends-patch-" in url

    monkeypatch.setattr("riot_api._patch_url_reachable", fake_reachable)
    resolve_patch_notes_url.cache_clear()
    yield
    resolve_patch_notes_url.cache_clear()



def _participant(puuid, team_id, win, *, champion="Ahri", role="MIDDLE", kda=(5, 2, 7), self=False):
    return {
        "puuid": puuid,
        "teamId": team_id,
        "win": win,
        "championId": 103,
        "championName": champion,
        "teamPosition": role,
        "champLevel": 16,
        "kills": kda[0],
        "deaths": kda[1],
        "assists": kda[2],
        "totalMinionsKilled": 180,
        "neutralMinionsKilled": 20,
        "totalDamageDealtToChampions": 18000 if self else 12000,
        "item0": 3089,
        "item1": 3020,
        "item2": 0,
        "item3": 0,
        "item4": 0,
        "item5": 0,
        "item6": 3340,
        "summoner1Id": 4,
        "summoner2Id": 14,
        "perks": {"styles": [{"selections": [{"perk": 8112}]}]},
        "gameEndedInEarlySurrender": False,
    }


def make_match_detail(puuid=SAMPLE_PUUID, match_id=SAMPLE_MATCH_ID, *, win=True, duration=1800):
    allies_roles = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
    enemy_roles = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]
    champs_a = ["Garen", "LeeSin", "Ahri", "Jinx", "Thresh"]
    champs_e = ["Darius", "Elise", "Syndra", "Ashe", "Nautilus"]

    participants = []
    for i, role in enumerate(allies_roles):
        pid = puuid if role == "MIDDLE" else f"ally-{i}"
        participants.append(
            _participant(
                pid,
                100,
                win,
                champion=champs_a[i],
                role=role,
                kda=(8, 1, 9) if pid == puuid else (3, 4, 5),
                self=(pid == puuid),
            )
        )
    for i, role in enumerate(enemy_roles):
        participants.append(
            _participant(
                f"enemy-{i}",
                200,
                not win,
                champion=champs_e[i],
                role=role,
                kda=(2, 6, 3),
            )
        )

    return {
        "metadata": {"matchId": match_id},
        "info": {
            "gameCreation": 1_700_000_000_000,
            "gameDuration": duration,
            "gameVersion": "14.23.1.1234",
            "queueId": 420,
            "participants": participants,
        },
    }


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("RIOT_API_KEY", "test-key")
    init_ddragon_version(lambda: ["14.23.1"])
    application = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-secret",
            "RIOT_API_KEY": "test-key",
            "REFRESH_COOLDOWN_SECONDS": 180,
        }
    )
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def seeded_player(app):
    with app.app_context():
        player = Player(
            puuid=SAMPLE_PUUID,
            game_name="Tester",
            tag_line="JP1",
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        )
        detail = make_match_detail(win=True)
        match = Match(
            puuid=SAMPLE_PUUID,
            match_id=SAMPLE_MATCH_ID,
            detail_json=json.dumps(detail),
            win=True,
        )
        db.session.add(player)
        db.session.add(match)
        # second match for again / recent tests
        detail2 = make_match_detail(match_id="JP1_100000002", win=False)
        db.session.add(
            Match(
                puuid=SAMPLE_PUUID,
                match_id="JP1_100000002",
                detail_json=json.dumps(detail2),
                win=False,
            )
        )
        db.session.commit()
    return SAMPLE_PUUID
