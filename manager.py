"""Read-only ESPN Fantasy Football matchup display for LEDMatrix."""
from datetime import date
import json
import math
import re
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.request import Request, build_opener, HTTPRedirectHandler

from src.adaptive_layout import LADDER_ARCADE, LADDER_GRID
from src.plugin_system.base_plugin import BasePlugin


BASE_URL = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl"
MAX_RESPONSE = 12 * 1024 * 1024
MAX_STALE = 1800
MIN_REFRESH = 120


class NoRedirect(HTTPRedirectHandler):
    """Never forward ESPN credentials to a redirect target."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def as_int(value, default=0):
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def number(value):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError, OverflowError):
        return None


def obj(value):
    return value if isinstance(value, dict) else {}


def arr(value):
    return value if isinstance(value, list) else []


def clean(value, limit=48):
    return " ".join(str(value or "").split())[:limit]


def league_id(value):
    value = str(value or "").strip()
    if re.fullmatch(r"[0-9]{1,18}", value):
        return value
    try:
        url = urlparse(value)
        if url.scheme in ("http", "https") and url.hostname in (
            "fantasy.espn.com", "www.espn.com", "espn.com"
        ):
            candidate = parse_qs(url.query).get("leagueId", [""])[0]
            if re.fullmatch(r"[0-9]{1,18}", candidate):
                return candidate
    except ValueError:
        pass
    return ""


def football_season():
    today = date.today()
    return today.year - (today.month <= 2)


def clamp_int(value, default, lo, hi):
    return max(lo, min(hi, as_int(value, default)))


def color(value, default):
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        return default
    return tuple(clamp_int(v, 255, 0, 255) for v in value)


def cookie_value(value):
    value = str(value or "").strip()
    # Cookie values must not contain header delimiters or control characters.
    if any(ord(char) < 33 or ord(char) > 126 or char in ';",' for char in value):
        raise ValueError("Invalid ESPN cookie value")
    return value


@dataclass(frozen=True, repr=False)
class Settings:
    league: str
    season: int
    period: int
    team: int
    demo: bool
    swid: str
    espn_s2: str
    refresh: int
    rotate: int
    decimals: int
    leading_color: tuple

    def identity(self):
        return (self.league, self.season, self.period, self.team, self.demo,
                self.swid, self.espn_s2)


@dataclass(frozen=True)
class Side:
    team_id: int
    abbr: str
    name: str
    score: object


@dataclass(frozen=True)
class Match:
    away: Side
    home: Side
    winner: str


@dataclass(frozen=True)
class Snapshot:
    period: int
    matches: tuple
    fetched_at: float
    stale: bool = False


def make_side(data, teams, period, current, scoring_period, matchup_weeks, winner):
    if not isinstance(data, dict) or as_int(data.get("teamId")) <= 0:
        return Side(0, "BYE", "BYE", None)

    ident = as_int(data.get("teamId"))
    team = teams.get(ident, {})
    name = clean(team.get("name") or (
        str(team.get("location") or "") + " " + str(team.get("nickname") or "")
    ).strip()) or f"Team {ident}"
    abbr = clean(team.get("abbrev"), 10) or "".join(
        x[0] for x in name.split() if x
    )[:5].upper() or f"T{ident}"
    total = number(data.get("totalPoints"))
    live = number(data.get("totalPointsLive"))
    # Live totals may be for a single NFL week instead of the entire
    # multi-week playoff matchup. For those use prior scored weeks + live
    # only when ESPN has supplied every needed component.
    if period == current and winner not in ("HOME", "AWAY", "TIE") and live is not None:
        if len(matchup_weeks) <= 1:
            total = live
        elif scoring_period in matchup_weeks:
            previous = [w for w in matchup_weeks if w < scoring_period]
            points = obj(data.get("pointsByScoringPeriod"))
            values = [number(points.get(str(w))) for w in previous]
            if all(v is not None for v in values):
                total = sum(values) + live
    return Side(ident, abbr, name, total)


def parse_league(payload, requested_period=0, selected_team=0):
    """Build one whole immutable display snapshot from an ESPN response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("schedule"), list):
        raise ValueError("Missing ESPN schedule")
    status = obj(payload.get("status"))
    schedule = [item for item in payload["schedule"] if isinstance(item, dict)]
    periods = sorted({as_int(m.get("matchupPeriodId")) for m in schedule
                      if as_int(m.get("matchupPeriodId")) > 0})
    current = as_int(status.get("currentMatchupPeriod"))
    scoring = as_int(payload.get("scoringPeriodId")) or as_int(status.get("latestScoringPeriod"))
    # If ESPN's current period is past the league's final scheduled matchup,
    # keep displaying the league's final scheduled period.
    if requested_period:
        period = requested_period
    elif current > 0 and periods:
        eligible = [p for p in periods if p <= current]
        period = max(eligible) if eligible else min(periods)
    elif scoring in periods:
        period = scoring
        current = scoring
    else:
        raise ValueError("Missing current matchup period; set a matchup period manually")

    teams = {as_int(t.get("id")): t for t in arr(payload.get("teams"))
             if isinstance(t, dict) and as_int(t.get("id")) > 0}
    settings = obj(payload.get("settings"))
    schedule_settings = obj(settings.get("scheduleSettings"))
    weeks = arr(obj(schedule_settings.get("matchupPeriods")).get(str(period)))
    weeks = sorted({as_int(w) for w in weeks if as_int(w) > 0})
    matches = []
    seen = set()
    for item in schedule:
        if as_int(item.get("matchupPeriodId")) != period:
            continue
        winner = item.get("winner") or "UNDECIDED"
        away = make_side(item.get("away"), teams, period, current, scoring, weeks, winner)
        home = make_side(item.get("home"), teams, period, current, scoring, weeks, winner)
        if not away.team_id and not home.team_id:
            continue
        if selected_team and selected_team not in (away.team_id, home.team_id):
            continue
        key = (away.team_id, home.team_id)
        if key in seen:
            continue
        seen.add(key)
        # Put the user's team on the left when a team is selected.
        if selected_team and home.team_id == selected_team:
            away, home = home, away
            winner = {"HOME": "AWAY", "AWAY": "HOME"}.get(winner, winner)
        # Without both sides there is no head-to-head winner.
        if not away.team_id or not home.team_id:
            winner = "BYE"
        matches.append(Match(away, home, winner))
    return Snapshot(period, tuple(matches), time.monotonic())


def demo_data(selected_team):
    # Deliberately artificial values; the header always identifies demo mode.
    fixtures = (
        Match(Side(1, "BLITZ", "Blitz Crew", 124.56),
              Side(2, "WOLVES", "Gridiron Wolves", 108.32), "UNDECIDED"),
        Match(Side(3, "TDS", "Touchdown Squad", 92.81),
              Side(4, "ACES", "End Zone Aces", 131.75), "HOME"),
        Match(Side(5, "BOLT", "Lightning Bolts", 115.20),
              Side(6, "NOVA", "Nova Knights", 115.20), "TIE"),
    )
    if selected_team:
        fixtures = tuple(m for m in fixtures if selected_team in
                         (m.away.team_id, m.home.team_id))
        fixtures = tuple(Match(m.home, m.away, {"AWAY": "HOME", "HOME": "AWAY"}.get(m.winner, m.winner))
                         if m.home.team_id == selected_team else m for m in fixtures)
    return Snapshot(17, fixtures, time.monotonic())


class ESPNFantasyScoreboardPlugin(BasePlugin):
    def __init__(self, plugin_id, config, display_manager, cache_manager, plugin_manager):
        super().__init__(plugin_id, config, display_manager, cache_manager, plugin_manager)
        self._snapshot = None
        self._warning = None
        self._backoff = MIN_REFRESH
        self._index = 0
        self._last_display = None
        self._changed_at = None
        self._opener = build_opener(NoRedirect())
        self._load_config()

    def _load_config(self):
        c = self.config
        self._settings = Settings(
            league=league_id(c.get("league_id")),
            season=clamp_int(c.get("season"), 0, 0, 2100) or football_season(),
            period=clamp_int(c.get("matchup_period"), 0, 0, 30),
            team=clamp_int(c.get("team_id"), 0, 0, 1000),
            demo=bool(c.get("demo_mode", False)),
            swid=str(c.get("swid") or ""),
            espn_s2=str(c.get("espn_s2") or ""),
            refresh=clamp_int(c.get("update_interval"), MIN_REFRESH, MIN_REFRESH, 3600),
            rotate=clamp_int(c.get("matchup_seconds"), 5, 2, 60),
            decimals=clamp_int(c.get("decimal_places"), 1, 0, 2),
            leading_color=color(c.get("leader_color"), (70, 255, 110)),
        )

    def on_config_change(self, new_config):
        super().on_config_change(new_config)
        old = self._settings
        self._load_config()
        if old.identity() != self._settings.identity():
            self._snapshot = None
            self._warning = None
            self._backoff = MIN_REFRESH
            self._index = 0
            self._last_display = None
            self._changed_at = None

    def get_update_interval(self):
        return max(self._settings.refresh, self._backoff)

    def _warn(self, message):
        # Never print a response body, cookie, or exception containing headers.
        if self._warning != message:
            self.logger.warning("ESPN Fantasy: %s", message)
            self._warning = message

    def _fetch(self, s):
        query = urlencode([("view", "mTeam"), ("view", "mSettings"),
                           ("view", "mMatchupScore"), ("view", "mScoreboard")])
        url = f"{BASE_URL}/seasons/{s.season}/segments/0/leagues/{s.league}?{query}"
        headers = {"Accept": "application/json", "User-Agent": "LEDMatrix-ESPN-Fantasy/1.0"}
        if s.swid or s.espn_s2:
            swid = cookie_value(s.swid)
            espn_s2 = cookie_value(s.espn_s2)
            if not swid or not espn_s2:
                raise ValueError("Private leagues require both ESPN session cookies")
            headers["Cookie"] = f"SWID={swid}; espn_s2={espn_s2}"
        request = Request(url, headers=headers)
        with self._opener.open(request, timeout=10) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("ESPN response exceeds size limit")
        return parse_league(json.loads(raw), s.period, s.team)

    def update(self):
        s = self._settings
        if s.demo:
            result = demo_data(s.team)
            if s.identity() == self._settings.identity():
                self._snapshot = result
            return
        if not s.league:
            self._warn("Enter your league ID or ESPN league URL in plugin settings")
            return
        error = None
        clear = False
        try:
            result = self._fetch(s)
        except HTTPError as exc:
            clear = exc.code in (401, 403, 404) or 300 <= exc.code < 400
            if exc.code in (401, 403):
                error = "Access denied; check league ID and private-league cookies"
            elif exc.code == 404:
                error = "League or season not found"
            elif exc.code == 429:
                error = "Rate limited; retrying later"
            elif 300 <= exc.code < 400:
                error = "Unexpected ESPN redirect; not forwarding credentials"
            else:
                error = f"ESPN returned HTTP {exc.code}"
        except (URLError, TimeoutError, OSError):
            error = "ESPN is unreachable; check internet and try again"
        except (ValueError, TypeError):
            error = "ESPN response or settings invalid; check season, matchup period and cookies"
        if s.identity() != self._settings.identity():
            return
        if error:
            self._warn(error)
            self._backoff = min(3600, max(s.refresh, self._backoff * 2, 300))
            old = self._snapshot
            if clear or old is None or time.monotonic() - old.fetched_at > MAX_STALE:
                self._snapshot = None
            else:
                self._snapshot = Snapshot(old.period, old.matches, old.fetched_at, True)
            return
        self._snapshot = result
        self._backoff = MIN_REFRESH
        self._warning = None
        if not result.matches:
            self._warn("No matchups for the specified period/team; try Team ID 0")

    def _score_text(self, score, width, decimals):
        if score is None:
            return "--"
        # Keep the text on very narrow panels; normally retain requested precision.
        if width < 36:
            decimals = min(decimals, 1)
        if width < 24 or (width < 36 and abs(score) >= 1000):
            decimals = 0
        return f"{score:.{decimals}f}"

    def display(self, force_clear=False):
        s = self._settings
        data = self._snapshot
        # Demo preview works even before the core has made its first update.
        if data is None and s.demo:
            data = demo_data(s.team)
        if data is None or not data.matches:
            return False
        now = time.monotonic()
        age = now - data.fetched_at
        if not s.demo and age > MAX_STALE:
            return False
        if self._changed_at is None:
            self._changed_at = now
        elif (now - self._changed_at >= s.rotate or
              (self._last_display is not None and now - self._last_display > 3)):
            self._index = (self._index + 1) % len(data.matches)
            self._changed_at = now
        self._last_display = now
        match = data.matches[self._index % len(data.matches)]
        if force_clear:
            self.display_manager.clear()
        w, h = self.display_manager.width, self.display_manager.height
        draw = self.display_manager.draw
        draw.rectangle((0, 0, w - 1, h - 1), fill=(0, 0, 0))

        area = self.layout.bounds.inset(1)
        header, body = area.split_v(1, 3, gap=1)
        left, right = body.split_h(1, 1, gap=3)
        header_tag = ("DEMO" if s.demo else "STALE" if data.stale or age > max(300, s.refresh * 2)
                      else "FINAL" if match.winner in ("HOME", "AWAY", "TIE")
                      else "BYE" if match.winner == "BYE" else "FFL")
        header_color = ((255, 172, 30) if header_tag in ("DEMO", "STALE")
                        else (110, 180, 255) if header_tag == "FFL"
                        else (160, 160, 160))
        heading = f"{header_tag} W{data.period}"
        if w >= 100 and len(data.matches) > 1:
            heading += f"   {self._index % len(data.matches) + 1}/{len(data.matches)}"
        self.draw_fit(heading, header, color=header_color, ladder=LADDER_GRID)
        # Straight separator without competing with the team labels.
        draw.line((w // 2, body.y, w // 2, body.y + body.h - 1), fill=(45, 53, 64))
        first, second = match.away, match.home
        # ESPN's declared final winner takes precedence over the raw score.
        leader = None
        if match.winner == "AWAY":
            leader = first.team_id
        elif match.winner == "HOME":
            leader = second.team_id
        elif match.winner == "UNDECIDED" and first.score is not None and second.score is not None:
            if first.score != second.score:
                leader = first.team_id if first.score > second.score else second.team_id
        for side, region in ((first, left), (second, right)):
            name_row, score_row = region.split_v(1, 2, gap=1)
            # Abbreviations are easier to read from across a room.
            label = side.name if region.w >= 96 and len(side.name) <= 20 else side.abbr
            self.draw_fit(label.upper(), name_row, color=(202, 212, 226), ladder=LADDER_GRID)
            score_color = s.leading_color if side.team_id and side.team_id == leader else (245, 245, 245)
            self.draw_fit(self._score_text(side.score, score_row.w, s.decimals),
                          score_row, color=score_color, ladder=LADDER_ARCADE)
        self.display_manager.update_display()
        return True
