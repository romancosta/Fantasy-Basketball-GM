"""League state, player valuation, schedule, and lineup optimization."""
import bisect
import contextlib
import datetime as dt
import random
import re
from collections import defaultdict
from zoneinfo import ZoneInfo

from . import espn, health
from .config import AVAILABILITY, BENCH, CONFIG, IR, POLICY, SCORING_CONFIRMED, STAT_GP

ET = ZoneInfo("America/New_York")
POS_GROUP = {1: "G", 2: "G", 3: "F", 4: "F", 5: "C"}  # ESPN defaultPositionId


def fantasy_points(avg_stats, scoring):
    return sum(avg_stats.get(str(sid), 0.0) * pts for sid, pts in scoring.items())


class Player:
    def __init__(self, entry, scoring, season):
        p = entry["player"]
        self.id = p["id"]
        self.name = p["fullName"]
        self.pro_team = p["proTeamId"]
        self.pos_group = POS_GROUP.get(p.get("defaultPositionId"), "F")
        self.slots = set(p["eligibleSlots"]) - {BENCH, IR}
        self.ir_eligible = IR in p["eligibleSlots"]
        self.injury = p.get("injuryStatus") or "ACTIVE"
        self.espn_injury = self.injury                 # ESPN's own flag; .injury may be softened by the injury outlook
        self.out_until = None                          # first date he can play when the outlook gives a short/dated absence
        self.outlook = None                            # League.injury_outlook result, for reports
        self.ir_back_from = None                       # opponent IR player expected to be activated from this date
        self.bumped_from = None                        # opponent active player who loses his spot to that activation
        self.status = entry.get("status")              # ONTEAM / FREEAGENT / WAIVERS
        self.team_id = entry.get("onTeamId", 0)
        self.owned = p.get("ownership", {}).get("percentOwned", 0.0)
        self.lineup_slot = None
        self._rates(p.get("stats", []), scoring, season)

    def _rates(self, stats, scoring, season):
        by_id = {s["id"]: s for s in stats}

        def actual(split, yr):
            s = by_id.get(f"0{split}{yr}")
            if not s or not s.get("averageStats"):
                return None, 0
            avg = s["averageStats"]
            return fantasy_points(avg, scoring), int(avg.get(STAT_GP, 0))

        self.season_fpg, self.gp = actual(0, season)
        self.last15_fpg, self.gp15 = actual(2, season)
        self.last_year_fpg, gp_ly = actual(0, season - 1)
        proj = by_id.get(f"10{season}")
        self.proj_fpg = proj.get("appliedAverage") if proj else None

        priors = [x for x in (self.proj_fpg, self.last_year_fpg if gp_ly >= 20 else None) if x]
        self.prior = sum(priors) / len(priors) if priors else (self.season_fpg or 0.0)
        k, n = POLICY["prior_games"], self.gp
        cur = self.season_fpg or 0.0
        self.rate = (n * cur + k * self.prior) / (n + k) if (n + k) else 0.0
        # Current form: last-15 average shrunk toward the rate. Used to judge short-term flex moves.
        kf, n15 = POLICY["form_prior_games"], self.gp15
        self.form = (n15 * self.last15_fpg + kf * self.rate) / (n15 + kf) if self.last15_fpg is not None and n15 else self.rate
        self.basis = None   # when set, expected uses it instead of rate (see League.form_basis)

    @property
    def availability(self):
        return AVAILABILITY.get(self.injury, 0.6)

    @property
    def expected(self):
        return (self.rate if self.basis is None else self.basis) * self.availability

    @property
    def underperforming(self):
        if self.gp < POLICY["under_min_games"] or not self.prior:
            return False
        recent = self.last15_fpg if self.last15_fpg is not None else self.season_fpg
        return (self.season_fpg < POLICY["under_season_ratio"] * self.prior
                and recent < POLICY["under_recent_ratio"] * self.prior)


# A news headline about availability (injury in parentheses, or out/ruled/surgery/... wording), and one that names the game
# he will miss ("ruled out for Thursday's game", "is listed as out for Wednesday's game", "inactive list for Friday's").
INJURY_NEWS = re.compile(r"\([\w\s,/-]+\)|injur|\bout\b|ruled|surgery|sidelined|\bmiss|questionable|doubtful|inactive|"
                         r"timetable|re-evaluat|torn|sprain|strain|fracture", re.I)
GAME_OUT = re.compile(r"(?:ruled out|held out|will not play|won't play|sit out|is out|not play|night off|listed as out|"
                      r"remains? out|out for|inactive list for|will miss|won't suit up|not suit up|unavailable for)"
                      r"[^.]*?\b(mon|tues|wednes|thurs|fri|satur|sun)day", re.I)


def tracking_estimate(item):
    """Return-date estimate (date or None) from one news item, via the IR-watch parser."""
    from .tracking import _estimate
    return _estimate(item)["est"]


def tracking_season(item):
    from .tracking import SEASON_ENDING
    return bool(SEASON_ENDING.search(f"{item.get('headline', '')} {item.get('story', '')}"))


def _et_date(iso):
    """ESPN UTC timestamp ('2026-05-12T02:30Z' or with seconds/offset) -> ET calendar date."""
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ET).date()


def hungarian_max(weights):
    """Max-weight assignment of rows to columns; returns {row: col}. weights[r][c] >= 0."""
    n_r, n_c = len(weights), len(weights[0]) if weights else 0
    n = max(n_r, n_c)
    if n == 0:
        return {}
    big = max((w for row in weights for w in row), default=0)
    cost = [[big - (weights[i][j] if i < n_r and j < n_c else 0) for j in range(n)] for i in range(n)]
    INF = float("inf")
    u, v, p, way = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (n + 1), [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    return {p[j] - 1: j - 1 for j in range(1, n + 1)
            if p[j] and p[j] - 1 < n_r and j - 1 < n_c and weights[p[j] - 1][j - 1] > 0}


def best_lineup(players, slots, value=None):
    """players: list of Player (all with a game). slots: list of slot ids. value: Player -> FP (default
    expected). Returns (points, {Player: slot})."""
    if not players or not slots:
        return 0.0, {}
    value = value or (lambda pl: pl.expected)
    w = [[value(pl) if s in pl.slots else 0.0 for s in slots] for pl in players]
    assign = hungarian_max(w)
    lineup = {players[r]: slots[c] for r, c in assign.items()}
    return sum(value(pl) for pl in lineup), lineup


LEAGUE_VIEWS = ("mTeam", "mSettings", "mRoster", "mMatchupScore", "mBoxscore", "mStandings")


class League:
    def __init__(self, today=None):
        now = dt.datetime.now(ET)
        self.now = now if today is None else dt.datetime.combine(today, dt.time(0, 0), ET)
        self.today = self.now.date()
        lg = espn.league(*LEAGUE_VIEWS)
        self.raw = lg
        settings = lg["settings"]
        self.scoring = {i["statId"]: i["points"] for i in settings["scoringSettings"]["scoringItems"]}
        self.scoring_mismatch = {
            sid: (self.scoring.get(sid), SCORING_CONFIRMED.get(sid))
            for sid in set(self.scoring) | set(SCORING_CONFIRMED)
            if self.scoring.get(sid) != SCORING_CONFIRMED.get(sid)}
        counts = settings["rosterSettings"]["lineupSlotCounts"]
        self.slots = [int(s) for s, c in counts.items() for _ in range(c) if int(s) not in (BENCH, IR)]
        self.ir_slots = counts.get(str(IR), 0)
        self.active_max = len(self.slots) + counts.get(str(BENCH), 0)
        self.acq = settings["acquisitionSettings"]
        self._schedule()
        self._sync_scoring_period()
        self._players()
        self.apply_injury_outlooks()

    def _sync_scoring_period(self):
        """ESPN's default view is of ITS current scoring period, which rolls over some hours after midnight ET. Before
        that (the 2am nightly run) the default roster is yesterday's lineup and misses any add or drop made yesterday
        evening. Ask for the roster of the scoring period we are actually reporting on."""
        sp_today = self.date_sp.get(self.today)
        default_sp = self.raw.get("scoringPeriodId")
        # ESPN's own week number is only a sanity check once it has rolled over to the day we report on.
        self.espn_matchup_period = self.raw["status"]["currentMatchupPeriod"] if default_sp == sp_today else None
        if sp_today and default_sp != sp_today:
            self.raw = espn.league(*LEAGUE_VIEWS, scoring_period=sp_today)
        self.teams = {t["id"]: t for t in self.raw["teams"]}
        self.team_names = {t["id"]: t.get("name") or f"{t.get('location', '')} {t.get('nickname', '')}".strip()
                           for t in self.raw["teams"]}

    # ---- schedule -------------------------------------------------------
    def _schedule(self):
        self.games = defaultdict(dict)   # pro_team -> {date: start datetime}
        self.opponent = {}               # (pro_team, date) -> opposing pro_team
        self.sp_date = {}
        self.pro_abbrev = {}
        for t in espn.pro_schedule():
            self.pro_abbrev[t["id"]] = t["abbrev"]
            for sp, gs in (t.get("proGamesByScoringPeriod") or {}).items():
                for g in gs:
                    start = dt.datetime.fromtimestamp(g["date"] / 1000, ET)
                    self.games[t["id"]][start.date()] = start
                    opp = g["awayProTeamId"] if g["homeProTeamId"] == t["id"] else g["homeProTeamId"]
                    self.opponent[(t["id"], start.date())] = opp
                    self.sp_date[int(sp)] = start.date()
        self.date_sp = {d: sp for sp, d in self.sp_date.items()}
        # Matchup weeks run Monday-Sunday; week 1 is the partial opening week.
        first = min(self.sp_date.values())
        self.week_of = lambda d: ((d - (first - dt.timedelta(days=first.weekday()))).days // 7) + 1
        # Our own date mapping, not ESPN's field: ESPN's week number also rolls over hours after midnight.
        local = self.week_of(self.today)
        self.matchup_period = local if local >= 1 else self.raw["status"]["currentMatchupPeriod"]
        week_start = first - dt.timedelta(days=first.weekday()) + dt.timedelta(weeks=self.matchup_period - 1)
        self.week_days = [d for d in (week_start + dt.timedelta(days=i) for i in range(7)) if d >= first]
        self.week_end = lambda period: week_start + dt.timedelta(weeks=period - self.matchup_period, days=6)

    def game_start(self, player, day):
        return self.games[player.pro_team].get(day)

    def plays(self, player, day):
        return day in self.games[player.pro_team]

    def locked(self, player, day):
        start = self.game_start(player, day)
        return start is not None and start <= self.now

    # ---- players --------------------------------------------------------
    def _players(self):
        pool = espn.players()
        self.players = {e["id"]: Player(e, self.scoring, CONFIG["season"]) for e in pool}
        self.rosters = defaultdict(list)
        for t in self.raw["teams"]:
            for e in t["roster"]["entries"]:
                pid = e["playerId"]
                if pid not in self.players:  # rostered but outside top-N by ownership
                    self.players[pid] = Player({**e["playerPoolEntry"], "status": "ONTEAM",
                                                "onTeamId": t["id"]}, self.scoring, CONFIG["season"])
                pl = self.players[pid]
                pl.lineup_slot = e["lineupSlotId"]
                pl.team_id = t["id"]
                self.rosters[t["id"]].append(pl)
        self.free_agents = [p for p in self.players.values() if p.status in ("FREEAGENT", "WAIVERS")]

    def roster(self, team_id=None):
        return self.rosters[team_id or CONFIG["my_team_id"]]

    def opponent_id(self, team_id=None):
        team_id = team_id or CONFIG["my_team_id"]
        for m in self.matchup_rows():
            ids = (m["home"]["teamId"], m.get("away", {}).get("teamId"))
            if team_id in ids:
                return ids[1] if ids[0] == team_id else ids[0]

    def matchup_rows(self):
        return [m for m in self.raw["schedule"] if m["matchupPeriodId"] == self.matchup_period]

    def points_so_far(self, team_id):
        for m in self.matchup_rows():
            for side in ("home", "away"):
                if m.get(side, {}).get("teamId") == team_id:
                    return {int(k): v for k, v in (m[side].get("pointsByScoringPeriod") or {}).items()}
        return {}

    # ---- projection -----------------------------------------------------
    def day_projection(self, roster, day, available_from=None):
        """Expected FP from the best lineup on `day`. available_from: {Player: first date usable}."""
        avail = available_from or {}
        slots = list(self.slots)
        cands = []
        for pl in roster:
            if pl.lineup_slot == IR and not (getattr(pl, "ir_back_from", None) and day >= pl.ir_back_from):
                continue
            if getattr(pl, "bumped_from", None) and day >= pl.bumped_from:
                continue
            if not self.plays(pl, day) or pl.expected <= 0:
                continue
            if avail.get(pl, day) > day:
                continue
            if day == self.today and self.locked(pl, day):
                # Already-started games count as actual points; a locked starter keeps his slot.
                if pl.lineup_slot is not None and pl.lineup_slot not in (BENCH, IR) and pl.lineup_slot in slots:
                    slots.remove(pl.lineup_slot)
                continue
            cands.append(pl)
        return best_lineup(cands, slots, lambda pl: pl.expected * self.rest_factor(pl, day))

    def full_lineup(self, roster, day, value=None):
        """Complete slot assignment for `day`: maximize projection, then keep players where they are.
        Locked players stay put. Returns {Player: slot} with unassigned players -> BENCH. value: Player -> FP for
        the day (default expected)."""
        value = value or (lambda pl: pl.expected)
        slots = list(self.slots)
        fixed, free = {}, []
        for pl in roster:
            if pl.lineup_slot == IR:
                fixed[pl] = IR
            elif day == self.today and self.locked(pl, day):
                fixed[pl] = pl.lineup_slot
                if pl.lineup_slot in slots:
                    slots.remove(pl.lineup_slot)
            else:
                free.append(pl)
        w = [[(1000 * value(pl) if self.plays(pl, day) else 0) + (1 if s == pl.lineup_slot else 0.5)
              if s in pl.slots else 0 for s in slots] for pl in free]
        assign = hungarian_max(w) if free and slots else {}
        out = dict(fixed)
        for r, pl in enumerate(free):
            out[pl] = slots[assign[r]] if r in assign else BENCH
        return out

    def remaining_days(self):
        return [d for d in self.week_days if d >= self.today]

    def week_projection(self, roster, team_id=None, available_from=None):
        actual = self.points_so_far(team_id) if team_id else {}
        done = sum(v for sp, v in actual.items() if self.sp_date.get(sp) and self.sp_date[sp] < self.today)
        today_live = actual.get(self.date_sp.get(self.today), 0.0)
        future = sum(self.day_projection(roster, d, available_from)[0] for d in self.remaining_days())
        return done + today_live + future, done + today_live, future

    def _starts(self, tid, upside):
        """[(FP rate, chance he plays)] for each remaining start in tid's best daily lineups. upside: every
        player who isn't OUT plays, at the better of rate and form, and the team streams free agents."""
        roster = [p for p in self.roster(tid) if p.lineup_slot != IR or p.ir_back_from]
        fas = sorted((p for p in self.free_agents if p.status == "FREEAGENT"
                      and p.availability >= POLICY["add_min_availability"] and p.gp > 0), key=lambda p: -p.form)
        out = []
        for d in self.remaining_days():
            cands = list(roster)
            if upside:
                # Each player without a game that day could be dropped for a streamer who has one.
                idle = sum(1 for p in roster if not self.plays(p, d))
                cands += [p for p in fas if self.plays(p, d)][:min(idle, POLICY["upside_streamers"])]
            for p in self.day_projection(cands, d)[1]:
                if upside:
                    out.append((max(p.rate, p.form), 1.0))
                else:
                    out.append((p.rate, p.availability * self.rest_factor(p, d) * (1 - POLICY["dnp_rate"])))
        return out

    def simulate_week(self, upside=None, team_id=None, opp_id=None, sims=None):
        """Monte Carlo of the rest of the week: each start draws a real game-to-game swing (game_ratios),
        each team gets a projection-error factor. upside: team id that gets its best case (see _starts).
        Returns (win chance, sorted final margins)."""
        team_id = team_id or CONFIG["my_team_id"]
        opp_id = opp_id or self.opponent_id(team_id)
        ratios = self.game_ratios() if len(self.game_ratios()) >= 200 else None
        rng = random.Random(f"{self.today}-{upside}")  # same inputs, same answer
        sides = []
        for tid in (team_id, opp_id):
            sides.append((self.week_projection(self.roster(tid), tid)[1], self._starts(tid, tid == upside)))
        margins = []
        sd = POLICY["model_sd_ratio"]
        for _ in range(sims or POLICY["sims"]):
            totals = []
            for done, starts in sides:
                fut = sum(rate * (rng.choice(ratios) if ratios else rng.lognormvariate(-0.08, 0.4))
                          for rate, play in starts if rng.random() < play)
                totals.append(done + fut * max(rng.gauss(1.0, sd), 0.0))
            margins.append(totals[0] - totals[1])
        margins.sort()
        wins = sum(1 for m in margins if m > 0) + 0.5 * sum(1 for m in margins if m == 0)
        return wins / len(margins), margins

    def win_probability(self, team_id=None, opp_id=None):
        """Chance team_id outscores opp_id this week (simulated, normal assumptions). Seeded, so cached per run."""
        team_id = team_id or CONFIG["my_team_id"]
        opp_id = opp_id or self.opponent_id(team_id)
        cache = self.__dict__.setdefault("_win_p", {})
        if (team_id, opp_id) not in cache:
            cache[(team_id, opp_id)] = self.simulate_week(team_id=team_id, opp_id=opp_id)[0]
        return cache[(team_id, opp_id)]

    def week_margins(self):
        """Sorted simulated final margins (us minus opponent) for this matchup week; cached per run."""
        if not hasattr(self, "_margins"):
            self._margins = self.simulate_week()[1]
        return self._margins

    def move_impact(self, gain):
        """How much `gain` extra FP this week raises our win chance: the share of simulated weeks it turns from a loss
        (or tie) into a win. None without a simulation."""
        m = self.week_margins()
        if not m:
            return None
        return (bisect.bisect_right(m, 0) - bisect.bisect_right(m, -gain)) / len(m)

    def week_dead(self):
        """True when a typical streaming move can't move this week's result (impact below impact_skip)."""
        imp = self.move_impact(POLICY["impact_typical_gain"])
        return imp is not None and imp < POLICY["impact_skip"]

    # ---- back-to-back rest ---------------------------------------------
    def b2b_leg(self, pl, day):
        """1 or 2 if `day` is the first or second night of a back-to-back for pl's team, else None."""
        one = dt.timedelta(days=1)
        if not self.plays(pl, day):
            return None
        if self.plays(pl, day + one):
            return 1
        return 2 if self.plays(pl, day - one) else None

    def rest_watch(self):
        """Players whose back-to-back habits we track: our roster and this week's opponent's."""
        if not hasattr(self, "_rest_watch"):
            self._rest_watch = {p.id for tid in (CONFIG["my_team_id"], self.opponent_id()) for p in self.roster(tid)}
        return self._rest_watch

    def rest_profile(self, pl):
        """{'b2b': healthy back-to-backs seen, 'sat1'/'sat2': legs sat, 'p1'/'p2': chance to sit each leg}.
        Healthy = he played his team's games right before and right after the pair and at least one leg, so a
        missed leg reads as rest, not injury. Uses this season and last (NBA game logs + team schedules)."""
        cache = self.__dict__.setdefault("_rest", {})
        if pl.id in cache:
            return cache[pl.id]
        b2b = sat1 = sat2 = 0
        for season in range(CONFIG["season"] - POLICY["rest_seasons"] + 1, CONFIG["season"] + 1):
            try:
                log = espn.gamelog(pl.id, season)
            except Exception as exc:
                health.failed("NBA game logs", exc)
                continue
            reg = {e for st in log.get("seasonTypes", []) if "Regular" in st.get("displayName", "")
                   for c in st.get("categories", []) for e in (x.get("eventId") for x in c.get("events", [])) if e}
            by_team = defaultdict(set)   # team id -> ET dates he played
            for eid, ev in log.get("events", {}).items():
                if eid in reg and ev.get("team"):
                    by_team[ev["team"]["id"]].add(_et_date(ev["gameDate"]))
            for team, played in by_team.items():
                try:
                    sched = espn.team_schedule(team, season)
                except Exception as exc:
                    health.failed("NBA team schedules", exc)
                    continue
                first, last = min(played), max(played)
                if season == CONFIG["season"] and last >= self.today - dt.timedelta(days=7):
                    last = dt.date.max   # still on this team: his next game may not be played yet
                days = sorted({_et_date(e["date"]) for e in sched
                               if e.get("seasonType", {}).get("type") == 2 and first <= _et_date(e["date"]) <= last})
                for i in range(1, len(days) - 2):
                    a, b, after = days[i], days[i + 1], days[i + 2]
                    if (b - a).days != 1 or b >= self.today or days[i - 1] not in played:
                        continue
                    if after < self.today and after not in played:
                        continue
                    if a not in played and b not in played:  # missed both: a short injury, not rest
                        continue
                    b2b += 1
                    sat1 += a not in played
                    sat2 += b not in played
        k, base = POLICY["rest_prior_games"], POLICY["rest_base"]
        cache[pl.id] = {"b2b": b2b, "sat1": sat1, "sat2": sat2,
                        "p1": (sat1 + k * base) / (b2b + k), "p2": (sat2 + k * base) / (b2b + k)}
        return cache[pl.id]

    def news(self, pl):
        """Recent Rotowire blurbs about a tracked player (newest first); [] if unavailable. The feed also carries
        ESPN columns and video tagged with many players, which say nothing specific about him."""
        cache = self.__dict__.setdefault("_news", {})
        if pl.id not in cache:
            try:
                cache[pl.id] = [n for n in espn.news(pl.id) if n.get("type") == "Rotowire"]
            except Exception as exc:
                health.failed("player news", exc)
                cache[pl.id] = []
        return cache[pl.id]

    @staticmethod
    def item_ruling(item):
        """(date, 'rest' | 'injury') when one news item rules the player out of a named game, else None."""
        head = item.get("headline", "")
        m = GAME_OUT.search(head)
        if not m:
            return None
        text = f"{head} {item.get('story', '')}".lower()
        injured = re.search(r"\([\w\s,/-]+\)", head) and not re.search(r"\((?:rest|maintenance)\)", head, re.I)
        kind = ("rest" if not injured and re.search(r"back-to-back|\brest(?:ing)?\b|maintenance|night off|load management", text)
                else "injury")
        wd = ["mon", "tues", "wednes", "thurs", "fri", "satur", "sun"].index(m.group(1).lower())
        when = _et_date(item["published"])
        return next(when + dt.timedelta(days=i) for i in range(7) if (when + dt.timedelta(days=i)).weekday() == wd), kind

    def game_ruling(self, pl):
        """(date, 'rest' | 'injury') when pl's latest news rules him out of one specific upcoming game, else None.
        ESPN marks him OUT for that, which would otherwise zero his whole week."""
        if not hasattr(pl, "_ruling"):
            pl._ruling = None
            for item in self.news(pl)[:3]:
                r = self.item_ruling(item)
                if not r:
                    continue
                if r[0] >= self.today:
                    pl._ruling = r
                break
        return pl._ruling

    def injury_outlook(self, pl):
        """How long a flagged player is really out, read from his latest news. ESPN shows OUT for a one-game ruling just as
        for a long absence, so the flag alone says little. Returns None (no injury news: keep ESPN's status) or
        {'kind', 'until', 'note'}: 'season' (out for the season), 'long' (no timeline, or an absence running
        injury_long_days+: stays OUT), 'until' (a return estimate: out before `until`), 'game' (ruled out of one named game:
        out that day only) or 'short' (OUT with no timeline and nothing pointing long: out for his next game only)."""
        items = [n for n in self.news(pl)[:6] if INJURY_NEWS.search(n.get("headline", ""))]
        if not items:
            return None
        recent = [n for n in items if (self.today - _et_date(n["published"])).days <= POLICY["injury_season_days"]]
        if any(tracking_season(n) for n in recent):
            return {"kind": "season", "until": None, "note": "out for the season"}
        newest = items[0]
        # Consecutive injury items stretching back injury_long_days or more: a long absence, whatever today's flag says.
        span = (_et_date(newest["published"]) - _et_date(items[-1]["published"])).days
        for item in items:
            est = tracking_estimate(item)
            if est:
                if est > self.today:
                    return {"kind": "until", "until": est, "note": f"back ~{est:%b %-d} ({item['headline'][:90]})"}
                break                                   # a passed estimate: fall through to the latest ruling
            r = self.item_ruling(item)
            if r:
                if span >= POLICY["injury_long_days"]:
                    break
                if r[0] >= self.today:
                    return {"kind": "game", "until": r[0] + dt.timedelta(days=1), "rest": r[1] == "rest",
                            "note": f"out {r[0]:%a} only ({r[1]})"}
                break
        if span >= POLICY["injury_long_days"] or self.long_term(pl):
            return {"kind": "long", "until": None, "note": "no return timeline"}
        if pl.espn_injury not in ("OUT", "INJURY_RESERVE"):
            return None                                 # day-to-day/questionable without a ruling: ESPN's odds stand
        nxt = self.next_game(pl)
        if nxt is None:
            return None
        return {"kind": "short", "until": nxt + dt.timedelta(days=1), "note": f"out {nxt:%a} (no timeline; short-term)"}

    def long_term(self, pl):
        """Recent injury news points to an absence beyond a game or two (stat-line recaps are ignored)."""
        items = [n for n in self.news(pl)[:5]
                 if re.search(r"\([\w\s-]+\)|injur|\bout\b|questionable|doubtful", n.get("headline", ""), re.I)]
        text = " ".join(f"{n.get('headline', '')} {n.get('story', '')}" for n in items).lower()
        return bool(re.search(r"timetable|indefinitely|\bweeks?\b|surgery|\bmri\b|extended|re-evaluat|several games|"
                              r"multiple games|at least (?:a|one|two|three|four|five|\d+) (?:more )?(?:games|weeks)", text))

    def apply_injury_outlooks(self):
        """Replace ESPN's blanket OUT with each flagged player's real outlook (see injury_outlook): a one-game ruling or a
        dated return sits him only until then (rest_chance = 1 on those days) and he is day-to-day after (active after a
        rest night); a long, undated or season-ending absence keeps OUT. Covers every rostered player and the free agents
        good enough to stream (rate injury_fa_min_rate+); everyone else keeps ESPN's flag."""
        for pl in self.players.values():
            if pl.espn_injury in ("ACTIVE", "NORMAL") or pl.injury == "SUSPENSION":
                continue
            if pl.status != "ONTEAM" and pl.rate < POLICY["injury_fa_min_rate"]:
                continue
            o = self.injury_outlook(pl)
            pl.outlook = o
            if not o or o["kind"] in ("season", "long"):
                continue
            pl.out_until = o["until"]
            if pl.espn_injury in ("OUT", "INJURY_RESERVE") or o["kind"] == "game":
                pl.injury = "ACTIVE" if o.get("rest") else "DAY_TO_DAY"
        self.mark_ir_returns()

    def mark_ir_returns(self):
        """An opponent can move an IR player back to his active roster any day (The Godfather parked Giannis and Giddey on
        IR while day-to-day, streamed with the open spots, then activated both). An opponent's IR player counts from his
        return date unless his outlook is long or season-ending (or he is OUT with no news): he takes an open active
        spot, else the spot of that team's lowest-rated active player if he is better. His availability still applies.
        Our own IR is ours to manage (IR watch), so it is left out."""
        for tid in self.teams:
            if tid == CONFIG["my_team_id"]:
                continue
            ros = self.roster(tid)
            active = [p for p in ros if p.lineup_slot != IR]
            open_spots = max(0, self.active_max - len(active))
            for pl in sorted((p for p in ros if p.lineup_slot == IR), key=lambda p: -p.rate):
                o = pl.outlook
                if (o and o["kind"] in ("season", "long")) or (not o and pl.espn_injury in ("OUT", "INJURY_RESERVE")):
                    continue
                back = max(pl.out_until or self.today, self.today)
                if open_spots:
                    open_spots -= 1
                else:
                    cands = [p for p in active if not p.bumped_from]
                    low = min(cands, key=lambda p: p.rate) if cands else None
                    if low is None or low.rate >= pl.rate:
                        continue
                    low.bumped_from = back
                    pl.bumped_for = low
                pl.ir_back_from = back

    def rest_chance(self, pl, day):
        """Chance pl sits `day`: 1 if news has him ruled out of that game, else his back-to-back habit for
        that leg (0 if not a back-to-back or not tracked). Days before an injury outlook's return date count as sat."""
        until = getattr(pl, "out_until", None)
        if until and day < until:
            return 1.0
        if pl.id not in self.rest_watch():
            return 0.0
        ruling = self.game_ruling(pl)
        if ruling and ruling[0] == day:
            return 1.0
        leg = self.b2b_leg(pl, day)
        return 0.0 if leg is None else self.rest_profile(pl)[f"p{leg}"]

    def rest_factor(self, pl, day):
        return 1.0 - self.rest_chance(pl, day)

    # ---- power rankings -------------------------------------------------
    def games_per_week(self):
        """League-average NBA games per team per 7 days."""
        days = (max(self.sp_date.values()) - min(self.sp_date.values())).days + 1
        teams = [g for g in self.games.values() if g]  # games is a defaultdict; skip teamless lookups
        return 7 * sum(len(g) for g in teams) / (len(teams) * days)

    def power_rankings(self, before=None):
        """[(team_id, info)] best first, from results on days before `before` (default today) and current
        rosters. All values are FP per week except pf (season total)."""
        before = before or self.today
        played = sorted(sp for sp, d in self.sp_date.items() if d < before)
        days = len(played)
        recent = {sp for sp in played if self.sp_date[sp] >= before - dt.timedelta(days=7)}
        info = {tid: {"pf": 0.0, "l7": 0.0, "w": 0, "l": 0, "t": 0} for tid in self.teams}
        for m in self.raw["schedule"]:
            sides = [m[s] for s in ("home", "away") if s in m]
            pts = [{int(k): v for k, v in (s.get("pointsByScoringPeriod") or {}).items()} for s in sides]
            for s, p in zip(sides, pts):
                t = info[s["teamId"]]
                t["pf"] += sum(v for sp, v in p.items() if sp in played)
                t["l7"] += sum(v for sp, v in p.items() if sp in recent)
            # A week counts toward the record once its last day (Sunday) is before the cutoff.
            if len(sides) == 2 and self.week_end(m["matchupPeriodId"]) < before:
                a, b = (s.get("totalPoints", 0.0) for s in sides)
                for s, mine, theirs in ((sides[0], a, b), (sides[1], b, a)):
                    info[s["teamId"]]["w" if mine > theirs else "l" if mine < theirs else "t"] += 1
        gpw = self.games_per_week()
        trust = days / (days + POLICY["power_trust_days"]) if days else 0.0
        rs = POLICY["power_recent_share"]
        with self.form_basis():
            for tid, t in info.items():
                t["pace"] = 7 * t["pf"] / days if days else 0.0
                t["l7"] = 7 * t["l7"] / len(recent) if recent else 0.0
                t["roster"] = gpw * sum(p.expected for p in self.roster(tid) if p.lineup_slot != IR)
                perf = (1 - rs) * t["pace"] + rs * t["l7"]
                t["power"] = trust * perf + (1 - trust) * t["roster"] + POLICY["power_record_fp"] * (t["w"] - t["l"])
        return sorted(info.items(), key=lambda kv: -kv[1]["power"])

    def available_date(self, pl):
        """When a newly added player could first be started."""
        if pl.status == "WAIVERS":
            return self.today + dt.timedelta(days=max(1, round(self.acq.get("waiverHours", 24) / 24)))
        return self.today

    def games_left(self, pl):
        return sum(1 for d in self.remaining_days()
                   if self.plays(pl, d) and not (d == self.today and self.locked(pl, d)))

    def transactions(self, days):
        """Executed adds and drops by every team over the last `days` days, oldest first:
        [{"when", "team", "kind" ('ADD'/'DROP'), "player"}]. ESPN returns one scoring period of transactions per request,
        so this asks for each period in the window. A drop and re-add of the same player by the same team within a few
        minutes (how ESPN records some undone moves) cancels out."""
        cache = self.__dict__.setdefault("_txns", {})
        if days in cache:
            return cache[days]
        rows, seen = [], set()
        try:
            cutoff = self.now - dt.timedelta(days=days)
            sp_now = self.date_sp.get(self.today) or max((sp for sp, d in self.sp_date.items() if d < self.today), default=None)
            periods = range(max(1, sp_now - days), sp_now + 1) if sp_now else [None]
            for sp in periods:
                for t in espn.league("mTransactions2", scoring_period=sp).get("transactions", []):
                    if t.get("id") in seen or t.get("status") != "EXECUTED":
                        continue
                    seen.add(t.get("id"))
                    if t.get("type") not in ("FREEAGENT", "WAIVER", "ROSTER"):
                        continue
                    when = dt.datetime.fromtimestamp(t["proposedDate"] / 1000, ET)
                    if when < cutoff:
                        continue
                    for it in t.get("items", []):
                        # ROSTER transactions are lineup moves, except a plain drop.
                        if it["type"] == "DROP" or (it["type"] == "ADD" and t["type"] != "ROSTER"):
                            rows.append({"when": when, "team": t["teamId"], "kind": it["type"], "player": it["playerId"]})
        except Exception as exc:
            health.failed("league transactions", exc)
            rows = []
        rows.sort(key=lambda r: r["when"])
        undone = set()
        for i, r in enumerate(rows):
            for j in range(i + 1, len(rows)):
                q = rows[j]
                if q["when"] - r["when"] > dt.timedelta(minutes=5):
                    break
                if (j not in undone and i not in undone and q["team"] == r["team"] and q["player"] == r["player"]
                        and {q["kind"], r["kind"]} == {"ADD", "DROP"}):
                    undone |= {i, j}
                    break
        cache[days] = [r for i, r in enumerate(rows) if i not in undone]
        return cache[days]

    def flex_pool(self, mode=None):
        """Streaming spots: everyone on the active roster outside the top core_size by rest-of-season rate, lowest rate
        first. The core is only dropped under the core rules (badly hurt, or a proven upgrade)."""
        size = POLICY["core_size"][mode or POLICY["mode"]]
        mine = sorted((p for p in self.roster() if p.lineup_slot != IR), key=lambda p: -p.rate)
        return sorted(mine[size:], key=lambda p: p.rate)

    def starts_used(self, days=7):
        """{date: {team id: starts}} for the last `days` finished days: players in a starting slot who played (minutes > 0).
        One roster request per day; past days are cached for good."""
        out = {}
        for i in range(days, 0, -1):
            day = self.today - dt.timedelta(days=i)
            sp = self.date_sp.get(day)
            if sp is None:
                continue
            data = espn.league("mRoster", scoring_period=sp, ttl=None)
            counts = {}
            for t in data.get("teams", []):
                n = 0
                for e in t.get("roster", {}).get("entries", []):
                    if e.get("lineupSlotId") in (BENCH, IR):
                        continue
                    stats = e.get("playerPoolEntry", {}).get("player", {}).get("stats", [])
                    line = next((x for x in stats if x.get("scoringPeriodId") == sp and x.get("statSourceId") == 0
                                 and x.get("statSplitTypeId") == 5), None)
                    n += bool(line and (line.get("stats") or {}).get("40"))
                counts[t["id"]] = n
            out[day] = counts
        return out

    @contextlib.contextmanager
    def form_basis(self):
        """Within the block, every player's expected FP uses current form instead of the rate."""
        for p in self.players.values():
            p.basis = p.form
        try:
            yield
        finally:
            for p in self.players.values():
                p.basis = None

    # ---- opponent strength ----------------------------------------------
    def defense(self):
        """{(opp_team, pos_group): factor}: how players score vs each NBA team relative to their
        own rate, over the last DEF_WINDOW days. >1 = easier matchup. Shrunk toward 1.0."""
        if hasattr(self, "_defense"):
            return self._defense
        today_sp = self.date_sp.get(self.today) or max(sp for sp, d in self.sp_date.items() if d < self.today)
        sums = defaultdict(lambda: [0.0, 0])
        self._ratios = []
        for sp in range(max(1, today_sp - POLICY["def_window"]), today_sp):
            day = self.sp_date.get(sp)
            for e in espn.game_logs(sp):
                pl = self.players.get(e["id"])
                if pl is None or pl.rate < POLICY["def_min_rate"]:
                    continue
                line = next((s for s in e["player"].get("stats", []) if s.get("scoringPeriodId") == sp
                             and s.get("statSourceId") == 0 and s.get("stats")), None)
                opp = self.opponent.get((e["player"]["proTeamId"], day))
                if not line or opp is None or not line["stats"].get("40"):  # skip DNPs (0 minutes)
                    continue
                raw = fantasy_points(line["stats"], self.scoring) / pl.rate
                self._ratios.append(raw)
                r = min(raw, 3.0)
                for key in ((opp, None), (opp, pl.pos_group)):
                    sums[key][0] += r
                    sums[key][1] += 1
        k_all, k_pos = POLICY["def_prior_all"], POLICY["def_prior_pos"]
        overall = {opp: (s + k_all) / (n + k_all) for (opp, g), (s, n) in sums.items() if g is None}
        self._defense = {(opp, g): (s + k_pos * overall[opp]) / (n + k_pos)
                         for (opp, g), (s, n) in sums.items() if g is not None}
        self._defense.update({(opp, None): f for opp, f in overall.items()})
        return self._defense

    def game_ratios(self):
        """Single-game FP / player rate for every game played over the look-back window: the real spread of
        nights (busts, 2x booms) that the week simulation samples from."""
        self.defense()
        return self._ratios

    def matchup_factor(self, pl, day):
        opp = self.opponent.get((pl.pro_team, day))
        d = self.defense()
        return d.get((opp, pl.pos_group), d.get((opp, None), 1.0))

    def remaining_games(self, pl):
        return [d for d in self.remaining_days()
                if self.plays(pl, d) and not (d == self.today and self.locked(pl, d))]

    def sos(self, pl):
        """Average matchup factor over this week's remaining games (1.0 = neutral)."""
        games = self.remaining_games(pl)
        return sum(self.matchup_factor(pl, d) for d in games) / len(games) if games else None

    def next_game(self, pl):
        """Date of pl's next game that hasn't tipped yet (this week or later), or None."""
        return min((d for d in self.games[pl.pro_team] if d > self.today or (d == self.today and not self.locked(pl, d))),
                   default=None)

    def swap_effective(self, add, drop):
        """Earliest day an add/drop can take effect: today, or the next day when the drop's game today has already
        tipped (his points stay ours, his spot frees from tomorrow). A waiver claim and its drop process together on
        the claim day."""
        day = self.today + dt.timedelta(days=1) if self.locked(drop, self.today) else self.today
        return max(day, self.available_date(add))

    def game_days(self, start, n):
        """The next n dates from `start` with an NBA game still to tip (today counts only while one is left)."""
        if not hasattr(self, "_game_dates"):
            last = defaultdict(lambda: None)
            for g in self.games.values():
                for d, t in g.items():
                    last[d] = t if last[d] is None or t > last[d] else last[d]
            self._game_dates = dict(last)
        out = []
        for d in sorted(d for d in self._game_dates if d >= start):
            if d == self.today and self._game_dates[d] <= self.now:
                continue
            out.append(d)
            if len(out) == n:
                break
        return out

    def plan_days(self):
        """Dates a streaming move made now can be judged on: the next game days from today, plus the horizon after
        today (for moves that wait until after tonight's game)."""
        h = POLICY["stream_horizon_days"]
        return sorted(set(self.game_days(self.today, h)) | set(self.game_days(self.today + dt.timedelta(days=1), h)))

    def swap_days(self, add, drop, roster, dates):
        """[(date, FP gain, add's slot or None)] on current form for each of `dates`. roster: a list, or {date: roster on
        that date} when earlier moves change it."""
        out = []
        with self.form_basis():
            for d in dates:
                cur = roster.get(d, roster[max(roster)]) if isinstance(roster, dict) else roster
                new = [p for p in cur if p is not drop] + [add]
                after, lineup = self.day_projection(new, d)
                out.append((d, after - self.day_projection(cur, d)[0], lineup.get(add)))
        return out

    def swap_value(self, add, drop, roster=None):
        """(FP gain over the streaming horizon on current form, ROS rate gain)."""
        return self.evaluate_swap(add, drop, roster).gain, add.rate - drop.rate

    def evaluate_swap(self, add, drop, roster=None):
        """Add `add` for `drop` on `roster` (default: ours), judged on current form over the next stream_horizon_days
        game days the move is in effect (any week; today is skipped when neither player has a game left today). If the
        drop still has a game to play today, making the move now
        costs that game; when today's gain is negative the move is timed for after his game (`wait`) and judged on the
        game days after today, so the gain never relies on losing his points. Returns a Swap (see the class)."""
        roster = roster or self.roster()
        h = POLICY["stream_horizon_days"]
        first = self.swap_effective(add, drop)
        dates = self.game_days(first, h)
        tomorrow = self.today + dt.timedelta(days=1)
        if dates and dates[0] == self.today and not any(
                self.plays(p, self.today) and not self.locked(p, self.today) for p in (add, drop)):
            dates = self.game_days(tomorrow, h)   # nothing changes today: judge it on the next game day
        now = self.swap_days(add, drop, roster, dates)
        days, wait = now, False
        if now and now[0][0] == self.today and now[0][1] < -1e-6:
            wait = True
            later = self.game_days(tomorrow, h)
            days = self.swap_days(add, drop, roster, later)
            now = now[:1] + self.swap_days(add, drop, roster, later)
        effective = days[0][0] if days else first + dt.timedelta(days=1 if wait else 0)
        add_first = min((d for d in self.games[add.pro_team]
                         if d >= effective and not (d == self.today and self.locked(add, d))), default=None)
        return Swap(sum(g for _, g, _ in days), [(d, s) for d, _, s in days if s is not None],
                    [(d, g) for d, g, _ in days], effective, wait, sum(g for _, g, _ in now),
                    [(d, g) for d, g, _ in now], add_first)


class Swap(tuple):
    """evaluate_swap result. Unpacks as (gain, starts) for older callers.
    gain: FP over the streaming horizon (stream_horizon_days game days) at the chosen timing · starts: [(date, slot)] the add starts · days: [(date, FP gain)] ·
    effective: first day the move counts · wait: True = make it after the drop's game today · now_gain / now_days:
    the same if made immediately · add_first: the add's first game once the move is in effect (None: no game left)."""

    def __new__(cls, gain, starts, days, effective, wait, now_gain, now_days, add_first):
        self = super().__new__(cls, (gain, starts))
        self.gain, self.starts, self.days, self.effective = gain, starts, days, effective
        self.wait, self.now_gain, self.now_days, self.add_first = wait, now_gain, now_days, add_first
        return self
