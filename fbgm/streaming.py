"""Streaming-aware week projection.

The base projection (League.week_projection / simulate_week) plays today's roster as it stands and assumes nobody
streams. Real teams don't: the owner and The Godfather both rotate free agents through their streaming spots every
day. This module measures how each team has been streaming lately and projects the rest of the matchup at that rate.

Per team: core = the top (active roster - streaming spots) players by rest-of-season rate; every other starter is a
streamer. From the last `stream_window_days` finished game days we learn
  fill  - share of the streaming spots that actually started a streamer (recent days weigh more), and
  fpg   - what those streamer starts scored.
Each remaining day is then core lineup (best lineup of the core players who play) + up to `spots` streamer starts,
each started with probability `fill`, limited by the starting slots the core leaves open, worth `fpg` shrunk toward
what the free-agent pool offers that night.
"""
import datetime as dt
import random
from dataclasses import dataclass, field

from . import espn
from .config import BENCH, CONFIG, IR, POLICY


@dataclass
class Profile:
    team: int
    spots: int                  # streaming spots (active roster - core)
    spots_source: str           # "config" or "observed"
    core: set = field(default_factory=set)   # player ids
    days: list = field(default_factory=list)  # [(date, streamer starts, streamer FP, room)] oldest first
    fill: float = 0.0           # weighted share of the open streaming spots that started a streamer (0-1)
    fpg: float = 0.0            # weighted FP per streamer start (0 when none seen)
    starts: int = 0             # streamer starts seen in the window

    @property
    def per_day(self):
        return self.fill * self.spots


def starter_logs(lg, days):
    """{date: {team id: [(player id, FP)]}} for starters who played, on each finished game day of the last `days`
    days. Same roster requests as League.starts_used, so past days come from the cache."""
    out = {}
    for i in range(days, 0, -1):
        day = lg.today - dt.timedelta(days=i)
        sp = lg.date_sp.get(day)
        if sp is None:
            continue
        data = espn.league("mRoster", scoring_period=sp, ttl=None)
        teams = {}
        for t in data.get("teams", []):
            rows = []
            for e in t.get("roster", {}).get("entries", []):
                if e.get("lineupSlotId") in (BENCH, IR):
                    continue
                player = e.get("playerPoolEntry", {}).get("player", {})
                line = next((x for x in player.get("stats", []) if x.get("scoringPeriodId") == sp
                             and x.get("statSourceId") == 0 and x.get("statSplitTypeId") == 5), None)
                if line and (line.get("stats") or {}).get("40"):
                    rows.append((e["playerId"], float(line.get("appliedTotal") or 0.0)))
            teams[t["id"]] = rows
        out[day] = teams
    return out


def split_core(roster, spots, active):
    """Core ids = top (active - spots) of the active roster by rest-of-season rate."""
    ranked = sorted((p for p in roster if p.lineup_slot != IR), key=lambda p: -p.rate)
    return {p.id for p in ranked[:max(active - spots, 0)]}


def build_profile(team, logs, core_ids, spots, source, halflife, starting=10):
    """Fold per-day logs into a Profile. A streamer is any starter outside the core."""
    days = []
    for day in sorted(logs):
        rows = logs[day].get(team)
        if rows is None or not any(logs[day].values()):
            continue
        s = [fp for pid, fp in rows if pid not in core_ids]
        # What he could have streamed: the spots, or fewer when the core already filled the starting slots.
        room = min(spots, max(starting - (len(rows) - len(s)), 0))
        days.append((day, len(s), sum(s), room))
    prof = Profile(team=team, spots=spots, spots_source=source, core=set(core_ids), days=days)
    if not days or not spots:
        return prof
    w = [0.5 ** ((len(days) - 1 - i) / halflife) for i in range(len(days))]
    room = sum(wi * r for wi, (_, _, _, r) in zip(w, days))
    prof.fill = min(sum(wi * min(n, r) for wi, (_, n, _, r) in zip(w, days)) / room, 1.0) if room else 0.0
    wn = sum(wi * n for wi, (_, n, _, _) in zip(w, days))
    prof.fpg = sum(wi * fp for wi, (_, _, fp, _) in zip(w, days)) / wn if wn else 0.0
    prof.starts = sum(n for _, n, _, _ in days)
    return prof


def team_spots(lg, team, logs):
    """Streaming spots: the configured count for this team, else the default (The Godfather's 3)."""
    conf = POLICY["stream_spots"]
    if team in conf:
        return conf[team], "config"
    return POLICY["stream_spots_default"], "default"


def profile(lg, team, logs=None):
    logs = logs if logs is not None else starter_logs(lg, POLICY["stream_window_days"])
    spots, source = team_spots(lg, team, logs)
    active = len(lg.slots) + 2
    core = split_core(lg.roster(team), spots, active)
    return build_profile(team, logs, core, spots, source, POLICY["stream_halflife_days"], len(lg.slots))


def pool_form(lg, day, n):
    """Mean current form of the best n free agents with a game on `day` (what a streamer can be had for)."""
    fas = sorted((p for p in lg.free_agents if p.status == "FREEAGENT" and p.gp > 0 and lg.plays(p, day)
                  and p.availability >= POLICY["add_min_availability"]), key=lambda p: -p.form)[:max(n, 1)]
    return sum(p.form for p in fas) / len(fas) if fas else 0.0


def stream_value(prof, prior):
    """FP per streamer start: the team's own recent result shrunk toward the pool's level."""
    k = POLICY["stream_prior_starts"]
    return (prof.starts * prof.fpg + k * prior) / (prof.starts + k) if prof.starts + k else prior


def day_plan(lg, prof, day, pool_n):
    """(core FP, [(FP per start, chance he starts)]) for one remaining day."""
    core = [p for p in lg.roster(prof.team) if p.id in prof.core]
    core_fp, lineup = lg.day_projection(core, day)
    open_slots = len(lg.slots) - len(lineup)
    if day == lg.today:  # tipped games already hold their slots (their points are in the score)
        open_slots -= sum(1 for p in lg.roster(prof.team) if p.id not in prof.core and lg.locked(p, day)
                          and p.lineup_slot not in (BENCH, IR, None))
        open_slots -= sum(1 for p in core if lg.locked(p, day) and p.lineup_slot not in (BENCH, IR, None))
    n = max(min(prof.spots, open_slots), 0)
    val = stream_value(prof, pool_form(lg, day, pool_n))
    return core_fp, [(val, prof.fill)] * n


def project(lg, prof, pool_n):
    """Streaming-aware week projection for one team: (total, so far, future, per-day [(date, core, stream)])."""
    _, done, _ = lg.week_projection([], prof.team)
    rows, future = [], 0.0
    for d in lg.remaining_days():
        core_fp, starts = day_plan(lg, prof, d, pool_n)
        stream = sum(v * c for v, c in starts)
        rows.append((d, core_fp, stream))
        future += core_fp + stream
    return done + future, done, future, rows


def simulate(lg, mine, theirs, sims=None):
    """Monte Carlo of the rest of the week, like League.simulate_week but with both teams streaming at their own
    measured rate. Returns (win chance, sorted margins)."""
    ratios = lg.game_ratios() if len(lg.game_ratios()) >= 200 else None
    rng = random.Random(f"{lg.today}-stream")
    pool_n = mine.spots + theirs.spots
    sides = []
    for prof in (mine, theirs):
        _, done, _ = lg.week_projection([], prof.team)
        starts = []
        for d in lg.remaining_days():
            core = [p for p in lg.roster(prof.team) if p.id in prof.core]
            core_fp, lineup = lg.day_projection(core, d)
            starts += [(p.expected * lg.rest_factor(p, d), p.availability * (1 - POLICY["dnp_rate"])) for p in lineup]
            starts += day_plan(lg, prof, d, pool_n)[1]
        sides.append((done, starts))
    sd = POLICY["model_sd_ratio"]
    margins = []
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


def report(lg, fill_us=None, fill_them=None):
    """Markdown comparison of the base and streaming-aware projections for our matchup."""
    me, opp = CONFIG["my_team_id"], lg.opponent_id()
    logs = starter_logs(lg, POLICY["stream_window_days"])
    pm, po = profile(lg, me, logs), profile(lg, opp, logs)
    for prof, forced in ((pm, fill_us), (po, fill_them)):
        if forced is not None:   # owner's what-if: "I'll fill every spot" (1.0) or "he stops streaming" (0)
            prof.fill = forced
    name = lg.team_names.get
    out = [f"# Streaming-aware projection · Week {lg.matchup_period} · {lg.today:%a %b %d}", ""]
    out += ["## How each team has been streaming",
            f"Last {POLICY['stream_window_days']} game days; recent days weigh more (half-life {POLICY['stream_halflife_days']}d).", "",
            "| Team | Spots | Fill | Streamers/day | FP/start | Streamers/room by day |",
            "|:--|--:|--:|--:|--:|:--|"]
    for p in (pm, po):
        by_day = " ".join(f"{n}/{r}" for _, n, _, r in p.days) or "-"
        out.append(f"| {name(p.team)} | {p.spots} ({p.spots_source}) | {p.fill:.0%} | {p.per_day:.1f} | "
                   f"{p.fpg:.1f} | {by_day} |")
    base_me, base_opp = lg.week_projection(lg.roster(me), me)[0], lg.week_projection(lg.roster(opp), opp)[0]
    base_p = lg.win_probability()
    pool_n = pm.spots + po.spots
    tm, tpo = project(lg, pm, pool_n), project(lg, po, pool_n)
    win, margins = simulate(lg, pm, po)
    out += ["", "## Week projection", "",
            "| | Base (no streaming) | Streaming-aware |", "|:--|--:|--:|",
            f"| {name(me)} | {base_me:,.0f} | {tm[0]:,.0f} |",
            f"| {name(opp)} | {base_opp:,.0f} | {tpo[0]:,.0f} |",
            f"| Margin | {base_me - base_opp:+,.0f} | {tm[0] - tpo[0]:+,.0f} |",
            f"| Win chance | {base_p:.0%} | {win:.0%} |", "",
            "## Remaining days (core + streamers)", "",
            "| Day | Us core | Us stream | Them core | Them stream |", "|:--|--:|--:|--:|--:|"]
    for (d, c1, s1), (_, c2, s2) in zip(tm[3], tpo[3]):
        out.append(f"| {d:%a %m/%d} | {c1:.0f} | {s1:.0f} | {c2:.0f} | {s2:.0f} |")
    out += ["", f"_Streamer value = team's recent FP/start shrunk toward the free-agent pool "
                f"(weight {POLICY['stream_prior_starts']} starts). Read-only: no roster changes are made._"]
    return "\n".join(out)


def cmd_stream(lg, a):
    from .gm import header
    header(lg)
    print()
    print(report(lg, getattr(a, "fill_us", None), getattr(a, "fill_them", None)))
