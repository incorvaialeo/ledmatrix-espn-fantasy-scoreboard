"""Read-only ESPN Fantasy Football matchup display for LEDMatrix."""
from datetime import date
import json
import io
import ipaddress
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
import math
import re
import time
import unicodedata
from dataclasses import dataclass, replace
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, parse_qs, urljoin, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler

from PIL import Image, ImageDraw, ImageOps

from src.adaptive_layout import LADDER_ARCADE, LADDER_GRID
from src.plugin_system.base_plugin import BasePlugin


BASE_URL = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl"
MAX_RESPONSE = 12 * 1024 * 1024
MAX_STALE = 1800
MIN_REFRESH = 120
MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_LOGO_DIMENSION = 2048
LOGO_CACHE_OK = 6 * 3600
LOGO_CACHE_BAD = 900
LOGO_FETCH_LIMIT = 12



# Compact 3x5 pixel alphabet, shared by all preview-style labels. Drawing
# directly into a Pillow canvas avoids device-dependent font substitutions.
PIXEL_GLYPHS = {'A': '010/101/111/101/101', 'B': '110/101/110/101/110', 'C': '011/100/100/100/011', 'D': '110/101/101/101/110', 'E': '111/100/110/100/111', 'F': '111/100/110/100/100', 'G': '011/100/101/101/011', 'H': '101/101/111/101/101', 'I': '111/010/010/010/111', 'J': '001/001/001/101/010', 'K': '101/101/110/101/101', 'L': '100/100/100/100/111', 'M': '101/111/111/101/101', 'N': '101/111/111/111/101', 'O': '010/101/101/101/010', 'P': '110/101/110/100/100', 'Q': '010/101/101/110/011', 'R': '110/101/110/101/101', 'S': '011/100/010/001/110', 'T': '111/010/010/010/010', 'U': '101/101/101/101/111', 'V': '101/101/101/101/010', 'W': '101/101/111/111/101', 'X': '101/101/010/101/101', 'Y': '101/101/010/010/010', 'Z': '111/001/010/100/111', '0': '111/101/101/101/111', '1': '010/110/010/010/111', '2': '110/001/010/100/111', '3': '110/001/011/001/110', '4': '101/101/111/001/001', '5': '111/100/110/001/110', '6': '011/100/111/101/111', '7': '111/001/010/010/010', '8': '111/101/111/101/111', '9': '111/101/111/001/110', '-': '000/000/111/000/000', '.': '0/0/0/0/1', '/': '001/001/010/100/100', ':': '0/1/0/1/0', ' ': '00/00/00/00/00', '+': '000/010/111/010/000', '?': '110/001/010/000/010', "'": '1/1/0/0/0', '!': '1/1/1/0/1', '&': '010/101/010/101/011', '_': '000/000/000/000/111', '(': '01/10/10/10/01', ')': '10/01/01/01/10', '*': '000/101/010/101/000', ',': '0/0/0/1/1', '#': '101/111/101/111/101', '@': '111/101/111/100/111'}

def pixel_name(value):
    # Keep complete words; strip combining accents for the tiny bitmap font.
    text=unicodedata.normalize("NFKD", str(value or "")).upper()
    text="".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.split())


def pixel_width(text, scale=1):
    if not text:
        return 0
    return (sum(len(PIXEL_GLYPHS.get(c, PIXEL_GLYPHS["?"]).split("/")[0])+1
                for c in pixel_name(text))-1)*scale


def pixel_text(draw,x,y,w,h,text,color,scale=1,align="left"):
    if w<=0 or h<5*scale:
        return
    text=pixel_name(text)
    # Long names are wrapped by the caller; keep every other label bounded.
    if pixel_width(text,scale)>w:
        return
    length=pixel_width(text,scale)
    x+=max(0,(w-length)//2 if align=="center" else w-length if align=="right" else 0)
    y+=(h-5*scale)//2
    for char in text:
        pattern=PIXEL_GLYPHS.get(char,PIXEL_GLYPHS["?"]).split("/")
        for i,line in enumerate(pattern):
            for j,bit in enumerate(line):
                if bit=="1":
                    draw.rectangle((x+j*scale,y+i*scale,x+(j+1)*scale-1,y+(i+1)*scale-1),fill=color)
        x+=(len(pattern[0])+1)*scale


def wrap_pixel_name(name,width):
    """Word-wrap without discarding letters; break exceptionally long words."""
    text=pixel_name(name) or "--"
    lines=[]
    line=""
    for word in text.split():
        if line and pixel_width(line+" "+word)<=width:
            line+=" "+word
            continue
        if line:
            lines.append(line)
            line=""
        while pixel_width(word)>width:
            n=1
            while n<len(word) and pixel_width(word[:n+1])<=width:
                n+=1
            lines.append(word[:n])
            word=word[n:]
        line=word
    if line:
        lines.append(line)
    return lines or ["--"]


def pixel_score(draw,x,y,w,h,score,decimals,color,large=False,align="center"):
    # Prefer requested precision; reduce type size/precision only if necessary.
    for n in range(decimals,-1,-1):
        label="--" if score is None else f"{score:.{n}f}"
        for scale in ((2,1) if large else (1,)):
            if pixel_width(label,scale)<=w and 5*scale<=h:
                pixel_text(draw,x,y,w,h,label,color,scale,align)
                return
    pixel_text(draw,x,y,w,h,"--",color,align=align)


class FetchProblem(ValueError):
    """Safe to log: only fixed diagnostics, never the ESPN response or cookies."""
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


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
    # Reject an all-asterisk password placeholder or a pasted Cookie header.
    # Do not URL-decode, alter, log, or otherwise expose session values.
    if (value and set(value) == {"*"}) or any(
            ord(char) < 33 or ord(char) > 126 or char in ';",' for char in value):
        raise FetchProblem("COOKIE FORMAT", "ESPN cookie field has invalid characters or a masked placeholder")
    return value


def safe_logo_url(value):
    """Accept only an HTTPS image address without embedded credentials."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if len(value) > 2000 or any(ord(c) < 32 for c in value):
        return ""
    if value.startswith("//"):
        value = "https:" + value
    # Some ESPN team presets use HTTP. Upgrade to HTTPS, never fetch plaintext.
    if value.startswith("http://"):
        value = "https://" + value[7:]
    try:
        parsed = urlparse(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)):
            return ""
        return value
    except ValueError:
        return ""


def public_addresses(host):
    """Reject private, loopback, link-local, reserved and mixed DNS results."""
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = []
    for answer in answers:
        addr = ipaddress.ip_address(answer[4][0])
        if not addr.is_global or addr.is_multicast or addr.is_reserved:
            raise ValueError("Non-public logo address")
        if str(addr) not in addresses:
            addresses.append(str(addr))
    if not addresses:
        raise ValueError("No logo addresses")
    return sorted(addresses, key=lambda a: 0 if ":" not in a else 1)


class PublicLogoConnection(HTTPSConnection):
    """Connect to a validated IP while verifying TLS against the original host."""
    def __init__(self, host, address):
        super().__init__(host, 443, timeout=3, context=ssl.create_default_context())
        self._address = address

    def connect(self):
        raw = socket.create_connection((self._address, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def decode_logo(raw):
    if len(raw) > MAX_LOGO_BYTES:
        return None
    with Image.open(io.BytesIO(raw)) as source:
        if (source.format not in ("PNG", "JPEG", "WEBP", "GIF")
                or source.width > MAX_LOGO_DIMENSION or source.height > MAX_LOGO_DIMENSION):
            return None
        # Retain a small, decoded, first-frame image only.
        image = source.convert("RGBA")
        return ImageOps.contain(image, (64, 64), Image.Resampling.LANCZOS)


def download_logo(url):
    """Read a public HTTPS image without cookies, authorization or proxy forwarding."""
    for _ in range(3):
        url = safe_logo_url(url)
        if not url:
            return None
        parsed = urlparse(url)
        host = parsed.hostname.encode("idna").decode("ascii")
        try:
            addresses = public_addresses(host)
            path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parsed.query:
                path += "?" + quote(parsed.query, safe="=&?/%:@!$'()*+,;~-._")
            connection = PublicLogoConnection(host, addresses[0])
            try:
                connection.request("GET", path, headers={"Accept": "image/png,image/jpeg,image/webp,image/gif", "User-Agent": "LEDMatrix-Fantasy-Logo/1.1"})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    return None
                raw = response.read(MAX_LOGO_BYTES + 1)
                return decode_logo(raw)
            finally:
                connection.close()
        except Exception:
            # Logo downloads are optional; never expose URLs or exceptions.
            return None
    return None


def team_name(team, ident):
    return clean(team.get("name") or (
        str(team.get("location") or "") + " " + str(team.get("nickname") or "")
    ).strip(), 128) or f"Team {ident}"


def team_abbr(team, name, ident):
    return clean(team.get("abbrev"), 10) or "".join(
        x[0] for x in name.split() if x
    )[:5].upper() or f"T{ident}"


def optional_count(value):
    return as_int(value, -1) if as_int(value, -1) >= 0 else None


@dataclass(frozen=True)
class Standing:
    team_id: int
    abbr: str
    name: str
    rank: int
    wins: object
    losses: object
    ties: object
    points_for: object
    logo_url: str = ""

    @property
    def record(self):
        if self.wins is None or self.losses is None:
            return "--"
        return f"{self.wins}-{self.losses}" + (f"-{self.ties}" if self.ties else "")


def parse_standings(teams):
    rows = []
    for ident, team in teams.items():
        record = obj(obj(team.get("record")).get("overall"))
        w, l, ties = (optional_count(record.get(k)) for k in ("wins", "losses", "ties"))
        seed = as_int(team.get("playoffSeed"))
        pf = number(record.get("pointsFor"))
        if seed <= 0 and (w is None or l is None):
            continue
        name = team_name(team, ident)
        rows.append(Standing(ident, team_abbr(team, name, ident), name, seed,
                             w, l, ties, pf, safe_logo_url(team.get("logo"))))
    # The official ESPN standings (current playoff seeds) take precedence.
    ranks = [r.rank for r in rows]
    if rows and len(rows) == len(teams) and all(r > 0 for r in ranks) and len(set(ranks)) == len(ranks):
        return tuple(sorted(rows, key=lambda row: row.rank)), False
    # If official ranks are absent/ambiguous, rank only clubs with known records.
    # Label the fallback as RECORD RANK; it does not claim ESPN tiebreaker order.
    rows = [r for r in rows if r.wins is not None and r.losses is not None]
    def order(row):
        games = row.wins + row.losses + (row.ties or 0)
        pct = (row.wins + (row.ties or 0)/2) / games if games else 0
        return (-pct, -(row.points_for if row.points_for is not None else -1e12), row.team_id)
    return tuple(replace(row, rank=i+1) for i,row in enumerate(sorted(rows,key=order))), bool(rows)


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
    show_matchups: bool = True
    show_logos: bool = True
    show_projections: bool = True
    show_standings: bool = True
    matchup_team: str = ""
    matchup_opponent: str = ""
    pinned_only: bool = True

    @property
    def pinned(self):
        return bool(self.matchup_team or self.matchup_opponent or self.team)

    def identity(self):
        return (self.league, self.season, self.period, self.team, self.demo,
                self.swid, self.espn_s2, self.matchup_team, self.matchup_opponent)


@dataclass(frozen=True)
class Side:
    team_id: int
    abbr: str
    name: str
    score: object
    projected: object = None
    logo_url: str = ""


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
    standings: tuple = ()
    estimated_ranks: bool = False
    selection_error: str = ""
    selected_team_id: int = 0



def selector_key(value):
    return unicodedata.normalize("NFKC", " ".join(str(value or "").split())).casefold()


def select_matchups(data, settings):
    """Resolve exact team names/abbreviations or IDs without guessing.

    A blank name retains the legacy Team ID setting. A populated name overrides
    it. Optional opponent restricts the matchup to an exact pair.
    """
    if not settings.pinned:
        return data
    teams = {row.team_id: row for row in data.standings}
    for match in data.matches:
        for side in (match.away, match.home):
            if side.team_id:
                teams[side.team_id] = side

    def resolve(value):
        key = selector_key(value)
        if not key:
            return 0, ""
        named = {ident for ident, row in teams.items()
                 if key in (selector_key(row.name), selector_key(row.abbr))}
        if key.isdecimal() and as_int(key) in teams:
            named.add(as_int(key))
        if len(named) > 1:
            return 0, "AMBIGUOUS TEAM"
        if not named:
            return 0, "TEAM NOT FOUND"
        return next(iter(named)), ""

    if settings.matchup_team:
        primary, error = resolve(settings.matchup_team)
    else:
        primary, error = settings.team, ""
    opponent, opponent_error = resolve(settings.matchup_opponent)
    error = error or opponent_error
    if not primary and settings.matchup_opponent:
        error = "SET FIRST TEAM"
    if primary and primary == opponent:
        error = "CHOOSE TWO TEAMS"
    if error:
        return replace(data, matches=(), selection_error=error)
    chosen = []
    for match in data.matches:
        ids = (match.away.team_id, match.home.team_id)
        if primary not in ids or (opponent and opponent not in ids):
            continue
        if match.home.team_id == primary:
            match = Match(match.home, match.away,
                          {"AWAY": "HOME", "HOME": "AWAY"}.get(match.winner, match.winner))
        chosen.append(match)
    if not chosen:
        return replace(data, matches=(), selection_error="NO MATCHUP", selected_team_id=primary)
    # Some unusual schedules include multiple games for one team in one period.
    # Require an opponent rather than silently selecting the first game.
    if len(chosen) > 1:
        return replace(data, matches=(), selection_error="SET OPPONENT", selected_team_id=primary)
    return replace(data, matches=tuple(chosen), selected_team_id=primary)

def make_side(data, teams, period, current, scoring_period, matchup_weeks, winner):
    if not isinstance(data, dict) or as_int(data.get("teamId")) <= 0:
        return Side(0, "BYE", "BYE", None)

    ident = as_int(data.get("teamId"))
    team = teams.get(ident, {})
    name = team_name(team, ident)
    abbr = team_abbr(team, name, ident)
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
    projected = None
    if period == current and winner not in ("HOME", "AWAY", "TIE", "BYE"):
        # ESPN live projections are scoring-period totals. Only show a full
        # multi-week matchup projection when all earlier weeks are known and
        # this is the final NFL week in that matchup.
        live_projection = number(data.get("totalProjectedPointsLive"))
        if live_projection is not None and live_projection < 0:
            live_projection = None
        if len(matchup_weeks) <= 1:
            projected = live_projection
            if projected is None:
                projected = number(data.get("totalProjectedPoints"))
        elif scoring_period == max(matchup_weeks) and live_projection is not None:
            earlier = [number(obj(data.get("pointsByScoringPeriod")).get(str(w)))
                       for w in matchup_weeks if w < scoring_period]
            if all(v is not None for v in earlier):
                projected = sum(earlier) + live_projection
    # ESPN uses -1 as an unavailable-projection sentinel in some formats.
    if projected is not None and projected < 0:
        projected = None
    return Side(ident, abbr, name, total, projected, safe_logo_url(team.get("logo")))


def parse_league(payload, requested_period=0, selected_team=0):
    """Build one whole immutable display snapshot from an ESPN response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("schedule"), list):
        raise FetchProblem("NO SCHEDULE", "ESPN did not return a schedule; check league access and season")
    status = obj(payload.get("status"))
    schedule = [item for item in payload["schedule"] if isinstance(item, dict)]
    periods = sorted({as_int(m.get("matchupPeriodId")) for m in schedule
                      if as_int(m.get("matchupPeriodId")) > 0})
    current = (as_int(status.get("currentMatchupPeriod")) or
               as_int(payload.get("currentMatchupPeriod")))
    scoring = as_int(payload.get("scoringPeriodId")) or as_int(status.get("latestScoringPeriod"))
    if not periods:
        raise FetchProblem("NO SCHEDULE", "ESPN returned an empty schedule for this league and season")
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
        raise FetchProblem("SET PERIOD", "ESPN did not provide a current matchup period; set Matchup Period manually")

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
    standings, estimated = parse_standings(teams)
    return Snapshot(period, tuple(matches), time.monotonic(), standings=standings, estimated_ranks=estimated)


def demo_data(selected_team):
    # Deliberately artificial values; the header always identifies demo mode.
    fixtures = (
        Match(Side(1, "BLITZ", "Blitz Crew", 124.56, 147.82),
              Side(2, "WOLVES", "Gridiron Wolves", 108.32, 139.75), "UNDECIDED"),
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
    standings = (
        Standing(4,"ACES","End Zone Aces",1,11,3,0,1821.25),
        Standing(1,"BLITZ","Blitz Crew",2,10,4,0,1738.71),
        Standing(6,"NOVA","Nova Knights",3,9,4,1,1692.40),
        Standing(2,"WOLVES","Gridiron Wolves",4,8,6,0,1644.15),
        Standing(3,"TDS","Touchdown Squad",5,7,7,0,1513.80),
        Standing(5,"BOLT","Lightning Bolts",6,6,8,0,1481.02),
    )
    return Snapshot(17, fixtures, time.monotonic(), standings=standings)


class ESPNFantasyScoreboardPlugin(BasePlugin):
    def __init__(self, plugin_id, config, display_manager, cache_manager, plugin_manager):
        super().__init__(plugin_id, config, display_manager, cache_manager, plugin_manager)
        self._snapshot = None
        self._warning = None
        self._status = "CONNECTING"
        self._backoff = MIN_REFRESH
        self._index = 0
        self._last_display = None
        self._changed_at = None
        self._opener = build_opener(NoRedirect())
        self._logo_cache = {}
        self._logo_images = {}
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
            show_matchups=bool(c.get("show_matchups", True)),
            show_logos=bool(c.get("show_logos", True)),
            show_projections=bool(c.get("show_projections", True)),
            show_standings=bool(c.get("show_standings", True)),
            matchup_team=clean(c.get("matchup_team"), 128),
            matchup_opponent=clean(c.get("matchup_opponent"), 128),
            pinned_only=bool(c.get("pinned_matchup_only", True)),
        )

    def on_config_change(self, new_config):
        super().on_config_change(new_config)
        old = self._settings
        self._load_config()
        if old.identity() != self._settings.identity():
            self._snapshot = None
            self._warning = None
            self._status = "CONNECTING"
            self._backoff = MIN_REFRESH
            self._index = 0
            self._last_display = None
            self._changed_at = None
            self._logo_cache = {}
            self._logo_images = {}
        elif old != self._settings:
            self._index = 0
            self._changed_at = None

    def get_update_interval(self):
        return max(self._settings.refresh, self._backoff)

    def _warn(self, message):
        # Never print a response body, cookie, or exception containing headers.
        if self._warning != message:
            self.logger.warning("ESPN Fantasy: %s", message)
            self._warning = message

    def _headers(self, s):
        headers = {"Accept": "application/json", "User-Agent": "LEDMatrix-ESPN-Fantasy/1.1.0"}
        if s.swid or s.espn_s2:
            swid = cookie_value(s.swid)
            espn_s2 = cookie_value(s.espn_s2)
            if not swid or not espn_s2:
                raise FetchProblem("COOKIES MISSING", "Only one ESPN session cookie reached the plugin; private leagues require both")
            headers["Cookie"] = f"SWID={swid}; espn_s2={espn_s2}"
        return headers

    def _request_json(self, s, views, headers, params=()):
        query = urlencode([("view", v) for v in views] + list(params))
        url = f"{BASE_URL}/seasons/{s.season}/segments/0/leagues/{s.league}?{query}"
        request = Request(url, headers=headers)
        with self._opener.open(request, timeout=10) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise FetchProblem("LARGE RESPONSE", "ESPN response exceeded the allowed size")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise FetchProblem("NOT JSON", "ESPN returned a non-JSON response, possibly a sign-in page") from None
        if not isinstance(payload, dict):
            raise FetchProblem("BAD RESPONSE", "ESPN returned an unexpected JSON format")
        return payload

    def _fetch(self, s):
        headers = self._headers(s)
        # The four reliable league-wide views supply status, team labels, official
        # matchup scores and settings. Request this lightweight snapshot first.
        self.logger.info("ESPN Fantasy: requesting league scores; season=%s; SWID present=%s; espn_s2 present=%s",
                         s.season, bool(s.swid.strip()), bool(s.espn_s2.strip()))
        payload = self._request_json(s, ("mTeam", "mSettings", "mMatchupScore", "mStatus"), headers)
        result = parse_league(payload, s.period)
        # mTeam normally contains standings. Request mStandings only when
        # records were missing; the working score response remains authoritative.
        league_teams=[team for team in arr(payload.get("teams")) if isinstance(team,dict) and as_int(team.get("id"))>0]
        incomplete=any(optional_count(obj(obj(team.get("record")).get("overall")).get("wins")) is None
                       or optional_count(obj(obj(team.get("record")).get("overall")).get("losses")) is None
                       for team in league_teams)
        if s.show_standings and (not league_teams or incomplete):
            try:
                standings_payload=self._request_json(s,("mStandings",),headers)
                additions={as_int(team.get("id")):team for team in arr(standings_payload.get("teams"))
                           if isinstance(team,dict) and as_int(team.get("id"))>0}
                if not league_teams:
                    payload["teams"]=list(additions.values())
                else:
                    for team in league_teams:
                        supplement=additions.get(as_int(team.get("id")), {})
                        if isinstance(supplement.get("record"),dict):
                            team["record"]=supplement["record"]
                        if as_int(supplement.get("playoffSeed"))>0:
                            team["playoffSeed"]=supplement["playoffSeed"]
                result=parse_league(payload,s.period)
            except (HTTPError, URLError, OSError, ValueError, TypeError, KeyError):
                self.logger.info("ESPN Fantasy: supplemental standings unavailable; keeping matchup scores")
        status = obj(payload.get("status"))
        current = (as_int(status.get("currentMatchupPeriod")) or
                   as_int(payload.get("currentMatchupPeriod")))
        scoring = as_int(payload.get("scoringPeriodId")) or as_int(status.get("latestScoringPeriod"))
        # Only request live detail for the current unfinished matchup, not all
        # weeks/rosters. The first response remains usable if live detail fails.
        unfinished = [m for m in arr(payload.get("schedule"))
                      if isinstance(m, dict) and as_int(m.get("matchupPeriodId")) == result.period
                      and m.get("winner") not in ("HOME", "AWAY", "TIE", "BYE")
                      and as_int(obj(m.get("away")).get("teamId")) > 0
                      and as_int(obj(m.get("home")).get("teamId")) > 0]
        needs_live = any(
            isinstance(m.get(side), dict) and (number(m[side].get("totalPointsLive")) is None
                 or (s.show_projections and number(m[side].get("totalProjectedPointsLive")) is None))
            for m in unfinished for side in ("away", "home"))
        if result.matches and result.period == current and scoring > 0 and needs_live:
            detail_headers = dict(headers)
            detail_headers["x-fantasy-filter"] = json.dumps(
                {"schedule": {"filterMatchupPeriodIds": {"value": [result.period]}}})
            try:
                detail = self._request_json(s, ("mScoreboard",), detail_headers,
                                            (("scoringPeriodId", scoring),))
            except (HTTPError, URLError, OSError, ValueError, TypeError, KeyError):
                # Keep the independently available matchup scores. Do not expose
                # the raw exception, headers, or response in log messages.
                self.logger.info("ESPN Fantasy: live detail unavailable; using matchup scores")
                return result
            by_id = {m.get("id"): m for m in arr(detail.get("schedule"))
                     if isinstance(m, dict) and m.get("id") is not None}
            for item in unfinished:
                other = by_id.get(item.get("id"))
                if other is None:
                    continue
                for side in ("away", "home"):
                    a, b = obj(item.get(side)), obj(other.get(side))
                    if a and as_int(a.get("teamId")) > 0 and as_int(a.get("teamId")) == as_int(b.get("teamId")):
                        live = number(b.get("totalPointsLive"))
                        if live is not None:
                            a["totalPointsLive"] = live
                        projected = number(b.get("totalProjectedPointsLive"))
                        if projected is not None:
                            a["totalProjectedPointsLive"] = projected
                        if number(b.get("totalProjectedPoints")) is not None:
                            a["totalProjectedPoints"] = b["totalProjectedPoints"]
            result = parse_league(payload, s.period)
        return result

    def update(self):
        s = self._settings
        if s.demo:
            result = select_matchups(demo_data(0), s)
            if s.identity() == self._settings.identity():
                self._snapshot = result
                self._status = result.selection_error or "DEMO"
            return
        if not s.league:
            self._status = "SET LEAGUE ID"
            self._warn("Enter your league ID or ESPN league URL in plugin settings")
            return
        error = None
        code = "ERROR"
        clear = False
        try:
            result = select_matchups(self._fetch(s), s)
        except HTTPError as exc:
            clear = exc.code in (401, 403, 404) or 300 <= exc.code < 400
            code = f"HTTP {exc.code}"
            if exc.code in (401, 403):
                if not (s.swid.strip() and s.espn_s2.strip()):
                    code = "COOKIES MISSING"
                    error = f"HTTP {exc.code}: both session cookies did not reach the plugin; check saved secret fields"
                else:
                    error = f"HTTP {exc.code}: ESPN denied access despite both cookie fields being present; verify the session, permissions, and league"
            elif exc.code == 404:
                error = "HTTP 404: league or season not found"
            elif exc.code == 429:
                error = "HTTP 429: rate limited; retrying later"
            elif 300 <= exc.code < 400:
                error = f"HTTP {exc.code}: unexpected redirect; credentials were not forwarded"
            else:
                error = f"ESPN returned HTTP {exc.code}"
        except (URLError, TimeoutError, OSError):
            code = "NETWORK ERROR"
            error = "ESPN is unreachable; check internet, DNS and HTTPS on your LEDMatrix device"
        except FetchProblem as exc:
            code = exc.code
            error = str(exc)
            clear = code in ("COOKIE FORMAT", "COOKIES MISSING", "NOT JSON", "BAD RESPONSE", "NO SCHEDULE")
        except (ValueError, TypeError, KeyError):
            code = "DATA ERROR"
            error = "Unable to interpret ESPN response; check matchup period and season"
        if s.identity() != self._settings.identity():
            return
        if error:
            self._status = code
            self._warn(error)
            self._backoff = min(3600, max(s.refresh, self._backoff * 2, 300))
            old = self._snapshot
            if clear or old is None or time.monotonic() - old.fetched_at > MAX_STALE:
                self._snapshot = None
            else:
                self._snapshot = replace(old, stale=True)
            return
        self._snapshot = result
        self._backoff = MIN_REFRESH
        self._warning = None
        self._status = result.selection_error or ("CONNECTED" if result.matches or result.standings else "NO MATCHUPS")
        if not result.matches and not result.standings:
            self._warn("No matchups for the specified period/team; check the matchup selection")
        else:
            self.logger.info("ESPN Fantasy: connected; matchup period=%s; matchups=%s",
                             result.period, len(result.matches))
        if s.show_logos:
            try:
                self._refresh_logos(s, result)
            except Exception:
                # Optional images must never break an otherwise working scoreboard.
                self.logger.info("ESPN Fantasy: team logos unavailable; using team initials")

    def _refresh_logos(self, settings, data):
        # Publish the score snapshot first; downloads run only in update().
        urls = []
        for match in data.matches:
            for side in (match.away, match.home):
                if side.logo_url and side.logo_url not in urls:
                    urls.append(side.logo_url)
        for row in data.standings:
            if row.logo_url and row.logo_url not in urls:
                urls.append(row.logo_url)
        now = time.monotonic()
        cache = {url: entry for url, entry in self._logo_cache.items() if url in urls}
        missing = [url for url in urls if url not in cache or now-cache[url][0] >=
                   (LOGO_CACHE_OK if cache[url][1] is not None else LOGO_CACHE_BAD)]
        # Bound work on a single polling cycle. Custom images are public HTTPS
        # resources, requested without private league cookies or proxy credentials.
        if missing:
            chunk = missing[:LOGO_FETCH_LIMIT]
            with ThreadPoolExecutor(max_workers=4) as pool:
                for url, image in zip(chunk, pool.map(download_logo, chunk)):
                    cache[url] = (now, image)
        if settings.identity() == self._settings.identity():
            self._logo_cache = cache
            self._logo_images = {url: entry[1] for url, entry in cache.items() if entry[1] is not None}

    def _display_status(self, force_clear, code):
        # Make missing/config/retrieval errors visible instead of a blank panel.
        if force_clear:
            self.display_manager.clear()
        w,h = self.display_manager.width,self.display_manager.height
        self.display_manager.draw.rectangle((0,0,w-1,h-1),fill=(0,0,0))
        header, body = self.layout.bounds.inset(1).split_v(1,2,gap=1)
        self.draw_fit("ESPN FANTASY",header,color=(110,180,255),ladder=LADDER_GRID)
        self.draw_fit(code,body,color=(255,172,30),ladder=LADDER_GRID)
        self.display_manager.update_display()
        return True

    def _logical_size(self):
        w, h = self.display_manager.width, self.display_manager.height
        scale = max(1, min(w//128, h//32))
        return w//scale, h//scale, scale

    def _match_columns(self, s):
        w, h, scale = self._logical_size()
        # 128x32: 19-57 name, 59-98 score, 101-127 projection.
        proj_width = max(17, round(w*0.22)) if s.show_projections else 0
        score_width = max(19, round(w*0.32)) if proj_width else max(23, round(w*0.38))
        proj_x = w-proj_width
        score_x = proj_x-score_width
        badge = bool(s.show_logos and w >= 96 and h >= 24)
        name_x = 19 if badge else 5
        return name_x, score_x, proj_x, badge

    def _standings_columns(self):
        w,h,scale = self._logical_size()
        rank_width = 13
        show_pf = w >= 105
        pf_width = max(20, round(w*0.17)) if show_pf else 0
        record_width = max(21, round(w*0.20))
        pf_x = w-pf_width
        record_x = pf_x-record_width
        return rank_width,record_x,pf_x,show_pf

    def _canvas(self):
        w,h,scale = self._logical_size()
        return Image.new("RGB", (w,h), (8,10,17))

    def _publish_canvas(self, image):
        w,h,scale = self._logical_size()
        if scale > 1:
            image=image.resize((w*scale,h*scale),Image.Resampling.NEAREST)
        self.display_manager.image.paste(image, ((self.display_manager.width-image.width)//2,
                                                (self.display_manager.height-image.height)//2))

    def _badge(self, image, side, x, y, width, height, color):
        if not side.team_id or width < 5 or height < 5:
            return
        draw=ImageDraw.Draw(image)
        logo=self._logo_images.get(side.logo_url)
        if logo is not None:
            icon=ImageOps.contain(logo,(width,height),Image.Resampling.LANCZOS)
            image.paste(icon,(x+(width-icon.width)//2,y+(height-icon.height)//2),icon)
            return
        # Real team initials unless the site's logo is available.
        words=pixel_name(side.name).split()
        initials="".join(word[0] for word in words[:2]) if len(words)>1 else pixel_name(side.abbr)[:2]
        bg=tuple(v//3 for v in color)
        draw.rectangle((x,y,x+width-1,y+height-1),fill=bg)
        pixel_text(draw,x,y,width,height,initials,color,align="center")

    def _standings_rows(self):
        return max(1,min(10,(self._logical_size()[1]-8)//7))

    def _pages(self, s, data):
        matches = [("match", i) for i in range(len(data.matches))] if s.show_matchups else []
        rows = self._standings_rows()
        only = s.pinned and s.pinned_only and s.show_matchups
        standings = [("standings", i) for i in range(0,len(data.standings),rows)] if s.show_standings and not only else []
        pages=[]
        for i in range(max(len(matches),len(standings))):
            if i < len(matches): pages.append(matches[i])
            if i < len(standings): pages.append(standings[i])
        return pages

    def _page_duration(self, s, data, kind, index):
        # Long names are paged instead of silently truncated. Give each page
        # at least 2.5 seconds before the next matchup/standings page advances.
        if kind == "match":
            name_x, score_x, _, _ = self._match_columns(s)
            match=data.matches[index]
            chunks=max(len(wrap_pixel_name(side.name, max(3,score_x-name_x-2)))
                       for side in (match.away,match.home))
            frames=max(1,(chunks+1)//2)
        else:
            rank_x,record_x,_,_=self._standings_columns()
            group=data.standings[index:index+self._standings_rows()]
            frames=max((len(wrap_pixel_name(row.name,max(3,record_x-rank_x-2))) for row in group),default=1)
        return max(s.rotate, frames*2.5)

    def _draw_standings(self, s, data, offset, stale, elapsed=0):
        image=self._canvas()
        d=ImageDraw.Draw(image)
        w,h=image.size
        rows=self._standings_rows()
        group=data.standings[offset:offset+rows]
        pages=(len(data.standings)+rows-1)//rows
        page=offset//rows+1
        rank_x,record_x,pf_x,show_pf=self._standings_columns()
        white=(247,251,255); muted=(148,169,197); blue=(126,169,255); red=(255,128,150)
        d.rectangle((0,0,w-1,6),fill=(27,34,51))
        if s.demo: heading="DEMO STAND"
        elif stale: heading="STALE STAND"
        elif data.estimated_ranks: heading="RECORD RANK"
        else: heading="STANDINGS"
        full=f"{heading} {page}/{pages}"
        if pixel_width(full)>record_x-3:
            short="DEMO" if s.demo else "STALE" if stale else "RANK*" if data.estimated_ranks else "STAND"
            full=f"{short} {page}/{pages}"
        pixel_text(d,2,0,record_x-3,7,full,(255,172,30) if s.demo or stale else white)
        pixel_text(d,record_x,0,pf_x-record_x,7,"W-L-T",muted,align="center")
        if show_pf:
            pixel_text(d,pf_x,0,w-pf_x-2,7,"PF",blue,align="right")
        # Keep the approved 3-row layout at 128x32, even for a partial last page.
        for i,row in enumerate(group):
            y=8+i*(h-8)//rows
            yend=8+(i+1)*(h-8)//rows-2
            height=max(5,yend-y+1)
            accent=blue if i%2==0 else red
            d.rectangle((0,y,w-1,min(h-1,yend)),fill=(16,26,49) if i%2==0 else (18,17,23))
            d.rectangle((0,y,2,min(h-1,yend)),fill=accent)
            rank_color=(255,212,80) if row.rank==1 else accent
            selected=data.selected_team_id and row.team_id==data.selected_team_id
            pixel_text(d,4,y,rank_x-5,height,str(row.rank),s.leading_color if selected else rank_color,align="center")
            chunks=wrap_pixel_name(row.name,max(3,record_x-rank_x-2))
            chunk=chunks[int(max(0,elapsed)//2.5)%len(chunks)]
            pixel_text(d,rank_x,y,record_x-rank_x-2,height,chunk,s.leading_color if selected else white)
            pixel_text(d,record_x,y,pf_x-record_x-1,height,row.record,white,align="center")
            if show_pf:
                pf="--" if row.points_for is None else f"{row.points_for:.0f}"
                pixel_text(d,pf_x,y,w-pf_x-2,height,pf,red,align="right")
        self._publish_canvas(image)

    def _draw_match(self,s,data,match_index,stale,elapsed=0):
        match=data.matches[match_index]
        image=self._canvas()
        d=ImageDraw.Draw(image)
        w,h=image.size
        name_x,score_x,proj_x,badge=self._match_columns(s)
        white=(247,251,255); blue=(95,215,255); red=(255,139,154); muted=(148,169,197)
        d.rectangle((0,0,w-1,5),fill=(38,48,65))
        tag=("DEMO" if s.demo else "STALE" if stale else "FINAL" if match.winner in ("HOME","AWAY","TIE")
             else "BYE" if match.winner=="BYE" else "PIN" if s.pinned else "")
        heading=f"{tag} W{data.period}".strip() if tag else f"WK{data.period}"
        if not tag and len(data.matches)>1:
            heading+=f" {match_index+1}/{len(data.matches)}"
        if pixel_width(heading)>score_x-3:
            # Preserve essential demo/stale/final markers on narrow displays.
            heading=tag or f"W{data.period}"
        pixel_text(d,2,0,score_x-3,6,heading,(255,172,30) if tag in ("DEMO","STALE") else blue)
        score_label="SCORE" if pixel_width("SCORE")<=proj_x-score_x-1 else "PTS"
        pixel_text(d,score_x,0,proj_x-score_x-1,6,score_label,white,align="center")
        if s.show_projections:
            pixel_text(d,proj_x,0,w-proj_x-2,6,"PROJ",muted,align="right")
        first,second=match.away,match.home
        if match.winner=="AWAY": leader=first.team_id
        elif match.winner=="HOME": leader=second.team_id
        elif match.winner=="UNDECIDED" and first.score is not None and second.score is not None and first.score!=second.score:
            leader=first.team_id if first.score>second.score else second.team_id
        else: leader=None

        row_height=(h-8)//2
        for i,side in enumerate((first,second)):
            y=7+i*(row_height+1)
            end=min(h-1,y+row_height-1)
            rh=end-y+1
            accent=blue if i==0 else red
            d.rectangle((0,y,w-1,end),fill=(16,29,53) if i==0 else (39,19,30))
            d.rectangle((0,y,2,end),fill=accent)
            if badge:
                bh=min(10,max(5,rh-2))
                self._badge(image,side,5,y+(rh-bh)//2,12,bh,accent)
            lines=wrap_pixel_name(side.name,max(3,score_x-name_x-2))
            frame=int(max(0,elapsed)//2.5)%max(1,(len(lines)+1)//2)
            visible=lines[frame*2:frame*2+2]
            block_height=len(visible)*5+max(0,len(visible)-1)
            ty=y+max(0,(rh-block_height)//2)
            for j,line in enumerate(visible):
                pixel_text(d,name_x,ty+6*j,score_x-name_x-2,5,line,white)
            score_color=s.leading_color if side.team_id and side.team_id==leader else white
            pixel_score(d,score_x,y,proj_x-score_x-2,rh,side.score,s.decimals,score_color,large=True)
            if s.show_projections:
                d.line((proj_x-1,y+1,proj_x-1,end-1),fill=(64,80,107))
                pixel_score(d,proj_x+1,y,w-proj_x-3,rh,side.projected,s.decimals,accent,large=False,align="right")
        self._publish_canvas(image)

    def display(self, force_clear=False, display_mode=None):
        s=self._settings
        data=self._snapshot
        if data is None and s.demo:
            data=select_matchups(demo_data(0), s)
        if data is None:
            code="DEMO TEAM ID" if s.demo else "SET LEAGUE ID" if not s.league else self._status
            return self._display_status(force_clear,code)
        if not s.show_matchups and not s.show_standings:
            return self._display_status(force_clear,"ENABLE A VIEW")
        if data.selection_error and s.show_matchups:
            return self._display_status(force_clear,data.selection_error)
        pages=self._pages(s,data)
        if not pages:
            return self._display_status(force_clear,"NO MATCHUPS" if s.show_matchups else "STANDINGS N/A")
        now=time.monotonic()
        age=now-data.fetched_at
        if not s.demo and age>MAX_STALE:
            return self._display_status(force_clear,"SCORES EXPIRED")
        stale=data.stale or age>max(300,s.refresh*2)
        if self._changed_at is None:
            self._changed_at=now
        else:
            current_kind,current_index=pages[self._index%len(pages)]
            duration=self._page_duration(s,data,current_kind,current_index)
            if now-self._changed_at>=duration:
                self._index=(self._index+1)%len(pages)
                self._changed_at=now
        self._last_display=now
        if force_clear: self.display_manager.clear()
        w,h=self.display_manager.width,self.display_manager.height
        self.display_manager.draw.rectangle((0,0,w-1,h-1),fill=(0,0,0))
        kind,index=pages[self._index%len(pages)]
        if kind=="standings":
            self._draw_standings(s,data,index,stale,now-self._changed_at)
        else:
            self._draw_match(s,data,index,stale,now-self._changed_at)
        self.display_manager.update_display()
        return True
