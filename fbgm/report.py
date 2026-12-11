"""Recap and morning-report (markdown) commands."""
import contextlib
import datetime as dt
import io
import re

from . import espn, health, lookahead, season, signals, tracking
from .config import BENCH, CONFIG, DECIDED_LABEL, IR, OUTLOOK, POLICY, SLOT_NAMES
from .fmt import espn_status, inj, short_name, table
from .gm import (bench_calls, bench_str, days_str, gain_str, move_tag, next_day_str, plan_moves, pos, timing_str,
                 zone_tag)
from .model import hungarian_max


def recap_data(lg, day):
    """One day's fantasy points for my matchup that day: {day, sp, period, final, sides: [me, opp]}, each side
    {tid, day_pts, total, players: [(slot, name, pts, stats, eligible slots)]}. None if no matchup that day."""
    sp = lg.date_sp.get(day)
    if sp is None:
        return None
    period = lg.week_of(day)
    box = espn.league("mBoxscore", "mMatchupScore", scoring_period=sp)
    me = CONFIG["my_team_id"]
    row = next((m for m in box["schedule"] if m["matchupPeriodId"] == period
                and me in (m["home"]["teamId"], m.get("away", {}).get("teamId"))), None)
    if not row:
        return None
    sides = []
    for side in sorted(("home", "away"), key=lambda s: row[s]["teamId"] != me):
        t = row[side]
        played = []
        for e in (t.get("rosterForCurrentScoringPeriod") or {}).get("entries", []):
            pe = e["playerPoolEntry"]
            st = next((s for s in pe["player"].get("stats", []) if s.get("scoringPeriodId") == sp
                       and s.get("statSourceId") == 0 and s.get("stats")), None)
            if st:
                played.append((e["lineupSlotId"], pe["player"]["fullName"], pe.get("appliedStatTotal", 0.0),
                               st["stats"], set(pe["player"].get("eligibleSlots", []))))
        played.sort(key=lambda x: (x[0] == BENCH, -x[2]))
        sides.append({"tid": t["teamId"], "day_pts": (t.get("pointsByScoringPeriod") or {}).get(str(sp), 0.0),
                      "total": t.get("totalPoints", 0.0), "players": played})
    return {"day": day, "sp": sp, "period": period, "final": period != lg.matchup_period, "sides": sides}


def bench_missed(lg, side):
    """(FP the best possible lineup would have added, bench scorers, empty starting slots) for one recap side."""
    starters = [p for p in side["players"] if p[0] not in (BENCH, IR)]
    bench = [p for p in side["players"] if p[0] == BENCH and p[2] > 0]
    empty = len(lg.slots) - len(starters)
    if not bench or empty <= 0:
        return 0.0, bench, empty
    pool = starters + bench
    assign = hungarian_max([[max(p[2], 0.0) if s in p[4] else 0.0 for s in lg.slots] for p in pool])
    best = sum(pool[r][2] for r in assign)
    return max(best - sum(p[2] for p in starters), 0.0), bench, empty


def cmd_recap(lg, a):
    """Previous night's fantasy points for my matchup, per player."""
    day = dt.date.fromisoformat(a.date) if getattr(a, "date", None) else lg.today - dt.timedelta(days=1)
    rec = recap_data(lg, day)
    if rec is None:
        print(f"\nNo matchup scoring on {day}.")
        return
    print(f"\nRecap {day:%a %m/%d} (week {rec['period']}):")
    for side in rec["sides"]:
        print(f"  {lg.team_names[side['tid']]}: {side['day_pts']:.0f} FP")
        for slot, name, pts, s, _ in side["players"]:
            line = "/".join(f"{s.get(k, 0):.0f}" for k in ("0", "6", "3", "2", "1", "11"))
            tag = " (bench, not counted)" if slot == BENCH else ""
            print(f"    {name:24} {pts:5.0f}  PTS/REB/AST/STL/BLK/TO {line}{tag}")
    if rec["final"]:
        a_, b_ = rec["sides"]
        res = "WON" if a_["total"] > b_["total"] else "LOST" if a_["total"] < b_["total"] else "TIED"
        print(f"  Week {rec['period']} final: {a_['total']:.0f}-{b_['total']:.0f} ({res})")


# ---- morning report (markdown) -------------------------------------------
def outlook(p):
    return next(label for floor, label in OUTLOOK if p >= floor)


def week_decided(lg, me, opp, proj):
    """('W' | 'L', banner) when the week passes the stress test, else None. Win: the opponent gets its upside
    (everyone plays, streams free agents daily) and we still win decided_win of the simulations. Loss: we get
    that upside - every move we could make - and still win no more than decided_loss."""
    lead = proj[me][1] - proj[opp][1]
    days = len(lg.remaining_days())
    left = f"{days} day{'s' * (days != 1)} left"
    name = lg.team_names[opp]
    n = POLICY["sims"]
    if lead > 0:
        p = lg.simulate_week(upside=opp, team_id=me, opp_id=opp)[0]
        if p >= POLICY["decided_win"]:
            return "W", (f"🔒 **WEEK {lg.matchup_period} DECIDED: WIN** · up {lead:,.0f} with {left}. Even if {name} "
                         f"plays everyone and streams free agents every day, we win {p:.1%} of {n:,} simulations. "
                         f"No roster moves needed this week.")
    elif lead < 0:
        p = lg.simulate_week(upside=me, team_id=me, opp_id=opp)[0]
        if p <= POLICY["decided_loss"]:
            return "L", (f"💀 **WEEK {lg.matchup_period} DECIDED: LOSS** · down {-lead:,.0f} with {left}. Even with "
                         f"all our players playing and us streaming free agents every day, we win {p:.1%} of "
                         f"{n:,} simulations. No moves will flip it this week.")
    return None


def scored(totals):
    """Per-team cells '1,992 (+285) 🟢' marking the leader and trailer, for two totals."""
    a, b = totals
    marks = ("🟢", "🔴") if a > b else ("🔴", "🟢") if a < b else ("⚪", "⚪")
    return [f"{x:,.0f} ({x - y:+,.0f}) {m}" for x, y, m in ((a, b, marks[0]), (b, a, marks[1]))]


def top_line(lg, rec):
    parts = []
    for side in rec["sides"]:
        top = [p for p in side["players"] if p[0] not in (BENCH, IR)][:3]
        parts.append(f"{lg.team_names[side['tid']]}: " + (", ".join(f"{short_name(p[1])} {p[2]:.0f}" for p in top) or "-"))
    return "**Top scorers** · " + " · ".join(parts)


def bench_alert(lg, rec):
    missed, bench, empty = bench_missed(lg, rec["sides"][0])
    if missed <= 0:
        return None
    who = ", ".join(f"{short_name(p[1])} {p[2]:.0f}" for p in bench)
    return (f"🔴 **BENCH POINTS LEFT BEHIND: {missed:.0f} FP** ({rec['day']:%a}) · bench scored: {who} · "
            f"{empty} of {len(lg.slots)} starting slots sat empty")


NEWSY = re.compile(r"injur|questionable|doubtful|probable|\bout\b|ruled|rest|back-to-back|return|available|status|"
                   r"listed|restriction|start|bench|suspend|trade|sign|waive|day-to-day|game-time|sidelined|miss|"
                   r"absence|illness|sore|strain|sprain|surgery|mri|g league", re.I)
# A back-to-back only makes the report when the player's own news raises rest (not on the odds alone).
REST_TALK = re.compile(r"\brest(?:ing|ed)?\b|load management|maintenance|back-to-back|night off|could sit|may sit|"
                       r"might sit|sit out", re.I)


def news_section(lg, me, opp):
    """Significant news only: one-game rulings, rest talk in a player's own news (with his back-to-back odds), and fresh
    status news for rotation players. Plain back-to-back odds are already in the projections and are not shown."""
    days = lg.remaining_days() + [lg.week_days[-1] + dt.timedelta(days=1)]
    cutoff = lg.now - dt.timedelta(hours=POLICY["news_hours"])
    lines = []
    for tid, tag in ((me, "us"), (opp, "opp")):
        for p in sorted(lg.roster(tid), key=lambda p: -p.rate):
            if p.lineup_slot == IR or p.rate < POLICY["news_min_rate"]:
                continue
            o = getattr(p, "outlook", None)
            if o and espn_status(p) in ("OUT", "INJURY_RESERVE", "DOUBTFUL"):
                after = {"game": "active after" if o.get("rest") else "day-to-day after", "short": "day-to-day after",
                         "until": "day-to-day after", "long": "treated as out", "season": "out"}[o["kind"]]
                lines.append(f"- 🩹 **{p.name}** ({tag}): ESPN {espn_status(p).replace('_', '-').title()} · {o['note']}; {after}")
                continue
            ruling = lg.game_ruling(p)
            if ruling:
                after = "active" if ruling[1] == "rest" else "day-to-day"
                lines.append(f"- 🛌 **{p.name}** ({tag}) ruled out {ruling[0]:%a} ({ruling[1]}); {after} after")
                continue
            latest = lg.news(p)[:1]
            item = next((n for n in lg.news(p) if NEWSY.search(n.get("headline", ""))), None)
            fresh = item and dt.datetime.fromisoformat(item["published"].replace("Z", "+00:00")) >= cutoff
            if latest and REST_TALK.search(f"{latest[0].get('headline', '')} {latest[0].get('story', '')}") and fresh:
                legs = " · ".join(f"{d:%a} {c:.0%}" for d in days if (c := lg.rest_chance(p, d)) >= POLICY["rest_flag"])
                lines.append(f"- 💤 **{p.name}** ({tag}): rest in the news{f' · back-to-back sit odds {legs}' if legs else ''}")
            elif fresh:
                head = item["headline"]
                lines.append(f"- 📰 **{p.name}** ({tag}): {head if len(head) <= 140 else head[:137] + '...'}")
    for p in sorted(lg.roster(opp), key=lambda p: -p.rate):
        if p.lineup_slot == IR and getattr(p, "ir_back_from", None):
            bumped = getattr(p, "bumped_for", None)
            lines.append(f"- 🔁 **{p.name}** (opp, on IR, ESPN {espn_status(p).replace('_', '-').title()}): counted as active from "
                         f"{p.ir_back_from:%a}" + (f", in place of {bumped.name}" if bumped else ""))
    if lines:
        print("\n## News")
        for line in lines:
            print(line)


def delta(x):
    return f"{x:+,.0f}"


def night_compare(lg, rec, snap):
    """Last night's projection vs the actual, per team: ({tid: {proj, actual, players}}, rebuilt). The projection comes
    from the morning snapshot for that day; with none it is rebuilt from today's rosters (rebuilt=True)."""
    day = rec["day"]
    out = {}
    for side in rec["sides"]:
        tid = side["tid"]
        if snap is None:
            total, lineup = lg.day_projection(lg.roster(tid), day)
            players = {pl.name: {"proj": round(pl.expected * lg.rest_factor(pl, day), 1), "lineup": True}
                       for pl in lineup}
        else:
            total, players = snap["teams"][str(tid)]["day"], snap["teams"][str(tid)]["players"]
        out[tid] = {"proj": total, "actual": side["day_pts"], "players": players}
    return out, snap is None


def night_cell(c, rebuilt):
    return f"{'~' if rebuilt else ''}{c['proj']:,.0f} → {c['actual']:,.0f} ({delta(c['actual'] - c['proj'])})"


def miss_line(rec, compare, me):
    """Our biggest lineup misses against the projection (a no-show counts as 0), or ''."""
    ours = {p[1]: p[2] for p in rec["sides"][0]["players"] if p[0] not in (BENCH, IR)}
    diffs = sorted((ours.get(n, 0.0) - v["proj"], n, v["proj"], ours.get(n, 0.0))
                   for n, v in compare[me]["players"].items() if v["lineup"])

    def fmt(d):
        return f"{short_name(d[1])} {d[3]:.0f} vs {d[2]:.0f}{' (DNP)' if d[1] not in ours else ''}"
    under = [d for d in diffs if d[0] <= -8][:3]
    over = [d for d in reversed(diffs) if d[0] >= 8][:3]
    parts = ([f"under: {', '.join(fmt(d) for d in under)}"] if under else []) + \
            ([f"over: {', '.join(fmt(d) for d in over)}"] if over else [])
    return "**Vs projection** · " + " · ".join(parts) if parts else ""


def vs_yesterday(snap, rec, tid, now, compare):
    """Change in the week total against what yesterday morning's snapshot projected, split into last night's miss and
    the re-projection of what's left: '+350 (+28 night, +322 rest)'. '-' when there is no comparable snapshot."""
    if snap is None or snap["period"] != rec["period"]:
        return "-"
    change = now - snap["teams"][str(tid)]["week"]
    if rec["final"]:
        return delta(change)
    miss = compare[tid]["actual"] - compare[tid]["proj"]
    return f"{delta(change)} ({delta(miss)} night, {delta(change - miss)} rest)"


def last_night_lines(lg, rec, compare, me):
    print("\n" + top_line(lg, rec))
    misses = miss_line(rec, compare, me)
    if misses:
        print("\n" + misses)
    alert = bench_alert(lg, rec)
    if alert:
        print("\n" + alert)


def matchup_section(lg, rec, snap, proj, today, me, opp):
    """One grid for the week: last night's projection vs actual, today's projection, the week so far, the week
    projection with margin, and how that moved since yesterday."""
    names = [lg.team_names[me], lg.team_names[opp]]
    print(f"\n## Matchup · Week {lg.matchup_period} vs {names[1]}")
    margins = scored([proj[me][0], proj[opp][0]])
    head = ["Team"] + ([f"{rec['day']:%a} proj → actual"] if rec else []) + [f"{lg.today:%a} proj", "Week so far",
                                                                           "Week proj (margin)"]
    if rec:
        head.append("Vs yesterday's proj")
        compare, rebuilt = night_compare(lg, rec, snap)
    rows = []
    for i, tid in enumerate((me, opp)):
        row = [names[i]]
        if rec:
            row.append(night_cell(compare[tid], rebuilt))
        row += [f"{today[tid]:,.0f}", f"{proj[tid][1]:,.0f}", margins[i]]
        if rec:
            row.append(vs_yesterday(snap, rec, tid, proj[tid][0], compare))
        rows.append(row)
    table(head, rows)
    if rec:
        last_night_lines(lg, rec, compare, me)


def week_final_section(lg, rec, snap, proj, today, me, opp):
    """Monday: last week's result (with how it compared to Sunday's projection), then the new week's preview."""
    a_, b_ = rec["sides"]
    won = a_["total"] > b_["total"]
    lost = a_["total"] < b_["total"]
    print(f"\n## Week {rec['period']} final {'🏆 WON' if won else '❌ LOST' if lost else '🤝 TIED'}")
    compare, rebuilt = night_compare(lg, rec, snap)
    cells = scored([a_["total"], b_["total"]])
    icons = ("🏆", "❌") if won else ("❌", "🏆") if lost else ("🤝", "🤝")
    rows = [[f"{icons[i]} {lg.team_names[s['tid']]}", night_cell(compare[s["tid"]], rebuilt), cells[i],
             vs_yesterday(snap, rec, s["tid"], s["total"], compare)] for i, s in enumerate(rec["sides"])]
    table(["Team", f"{rec['day']:%a} proj → actual", "Final (margin)", "Vs Sunday's week proj"], rows)
    last_night_lines(lg, rec, compare, me)
    print(f"\n## Week {lg.matchup_period} preview · vs {lg.team_names[opp]}")
    margins = scored([proj[me][0], proj[opp][0]])
    table(["Team", f"{lg.today:%a} proj", "Week proj (margin)"],
          [[lg.team_names[tid], f"{today[tid]:,.0f}", margins[i]] for i, tid in enumerate((me, opp))])


def ir_section(lg):
    """Our IR players, only when a return is near or a timeline first shows up."""
    items = tracking.ir_status(lg)
    if not items:
        return
    flex = lg.flex_pool()
    print("\n## IR watch")
    for it in items:
        pl = it["player"]
        if it["lost"]:
            what = ("season-ending news" if it["lost"]["season"] else "no return timeline anymore")
            print(f"- 🚨 **{pl.name}**: previously expected back ~{it['prev']:%b %-d}, now {what}.\n"
                  f"  - Latest: {it['headline'][:200]} ({it['published']:%b %-d})")
            continue
        first = f"{it['first']:%a %b %-d}" if it["first"] else "no scheduled game left"
        if it["upgraded"]:
            when = f"ESPN status is now {espn_status(pl)}: activate-ready"
        elif it["near"]:
            when = f"target return {it['kind']} {it['est']:%b %-d} ({it['days']}d)" if it["days"] > 0 else "return is here"
        else:
            when = f"timeline set: {it['kind']} {it['est']:%b %-d} ({it['days']}d out), nothing to do yet"
        line = f"- 🩹 **{pl.name}** (rate {pl.rate:.1f}): {when} · first game **{first}**"
        if it["shift"]:
            s_ = it["shift"]
            line = (f"- ⚠️ **{pl.name}** (rate {pl.rate:.1f}): return {'PUSHED BACK' if s_ > 0 else 'MOVED UP'} "
                    f"{abs(s_)}d, from {it['prev']:%b %-d} to {it['est']:%b %-d} ({it['days']}d out) · first game **{first}**")
        if it["near"]:
            line += f" · needs a roster spot{f' (clear {short_name(flex[0].name)})' if flex else ''}"
        if it["shift"]:
            line += f"\n  - Latest: {it['headline'][:160]} ({it['published']:%b %-d})"
        print(line)


def after_moves(lg, plan, day):
    """Our roster on `day` once the planned moves that are in effect by then are made."""
    roster = list(lg.roster())
    for _, _, add, drop, sw in plan:
        if sw.effective <= day:
            roster = [p for p in roster if p is not drop] + [add]
    return roster


def move_lines(lg, plan, alts, flex):
    """Markdown bullets for planned streaming moves (shared by the nightly and the evening check)."""
    out = []
    for r in plan:
        _, starts, add, drop, sw = r
        when = timing_str(lg, sw, add, drop)
        slot = f" · starts {', '.join(f'{d:%a} {SLOT_NAMES[s]}' for d, s in starts)}" if starts else ""
        nd = next_day_str(lg, sw, add, drop)
        zone = getattr(sw, "zone", None)
        tail = f"form {add.form:.1f} vs {drop.form:.1f}{slot}{' · waivers' if add.status == 'WAIVERS' else ''}{inj(add)}"
        if zone == "upgrade":
            line = (f"- ⬆️ **Upgrade: +{add.name} / −{drop.name}**{move_tag(lg, r, flex)}: rate **{add.rate:.1f} vs "
                    f"{drop.rate:.1f}** (+{add.rate - drop.rate:.1f} FP/G rest of season) · {tail}")
        else:
            label = "_Optional, low impact:_ " if zone == "optional" else ""
            line = (f"- {label}**+{add.name} / −{drop.name}**{move_tag(lg, r, flex)}: **{gain_str(sw)}**{zone_tag(sw)}"
                    f"{f' · {nd}' if nd else ''} · {tail}")
        if sw.wait:
            line += (f"\n  - ⏳ **Not now: {when}** (moving now: {days_str(sw.now_days)} = {sw.now_gain:+.0f})")
        elif when:
            line += f" · {when}"
        if len(sw.days) > 1:
            line += f"\n  - By day: {days_str(sw.days)}"
        if POLICY["report_lookahead"]:
            ahead = range(1, POLICY["lookahead_weeks"] + 1)
            line += (f"\n  - Games in the next {len(ahead)} weeks: +{short_name(add.name)} "
                     + "/".join(str(lookahead.player_games(lg, add, o)) for o in ahead)
                     + f" vs −{short_name(drop.name)} " + "/".join(str(lookahead.player_games(lg, drop, o)) for o in ahead))
        out.append(line)
    if alts:
        out.append("  - Backups: " + ", ".join(f"+{r[2].name} ({r[0]:+.0f}{', after tonight' if r[4].wait else ''})"
                                             for r in alts))
    return out


def bench_line(lg, roster, day, label):
    """'- 🪑 **Bench today:** ...' when more of our players have a game than can start, else ''."""
    calls = bench_calls(lg, roster, day)
    return f"- 🪑 **Bench {label}:** {bench_str(lg, calls)}" if calls else ""


def roster_moves(lg, a, decided):
    print("\n## Roster moves")
    flex, _, plan, alts = plan_moves(lg, a)
    if lg.today.weekday() == 0:
        print("- 📋 New week: set your lineups for the week.")
    print("- Streaming spots: " + (", ".join(f"{q.name} (form {q.form:.1f})" for q in flex) or "none"))
    dead = getattr(lg, "moves_skipped", 0) and lg.week_dead()
    if decided:
        # A decided week only blocks moves judged on this week's games; next week's games and clear upgrades still count.
        kept = [r for r in plan if r[4].effective > lg.week_days[-1] or getattr(r[4], "zone", None) == "upgrade"]
        if len(kept) < len(plan) or dead:
            print(f"- **Skip** · week {lg.matchup_period} is decided; this week's moves can't change the result"
                  + ("." if kept else "; no clear upgrade available."))
        plan, alts = kept, ([r for r in alts if r[4].effective > lg.week_days[-1]] if kept else [])
    elif dead:
        imp = lg.move_impact(POLICY["impact_typical_gain"])
        print(f"- **Skip** · week {lg.matchup_period} can't be moved (a +{POLICY['impact_typical_gain']:.0f} FP move changes "
              f"the win chance by {100 * imp:.1f} pts)" + ("; only clear upgrades below." if plan else "; no clear upgrade available."))
    elif not plan:
        nxt = lg.game_days(lg.today, 1)
        print(f"- **Hold** · no move adds {POLICY['stream_min_gain']:.0f}+ FP"
              + (f" on {nxt[0]:%a %m/%d}." if nxt else "."))
    for line in move_lines(lg, plan, alts, flex):
        print(line)
    bench = bench_line(lg, after_moves(lg, plan, lg.today), lg.today, "today" + (" (after these moves)" if
                       any(r[4].effective <= lg.today for r in plan) else ""))
    if bench:
        print(bench)
    if plan:
        print("- ↻ Hit Auto-set on ESPN after making these moves.")


def season_forecast(lg, p_me):
    """Playoff odds from the schedule's results and a season simulation. Returns a dict for league_section."""
    me = CONFIG["my_team_id"]
    sched = lg.raw["schedule"]
    ss = lg.raw["settings"]["scheduleSettings"]
    n_playoff = ss["playoffTeamCount"]
    ids = list(lg.teams)
    rankings = dict(lg.power_rankings())
    raw = {t: info["power"] - POLICY["power_record_fp"] * (info["w"] - info["l"]) for t, info in rankings.items()}
    past = season.completed_weeks(sched, lg.matchup_period)
    # Early ratings are noisy (a week of results, rosters mid-churn): pull them toward the league mean, less each week.
    weeks_played = len(past) / max(len(ids) / 2, 1)
    k = POLICY["season_strength_weeks"]
    pull = POLICY["season_regress"] * k / (k + weeks_played)
    mean = sum(raw.values()) / len(raw)
    strength = {t: mean + (s - mean) * (1 - pull) for t, s in raw.items()}
    sd = season.week_sds(strength, past, POLICY["season_sd_ratio"])
    share = len(lg.remaining_days()) / max(len(lg.week_days), 1)
    current = {t: (sum(lg.points_so_far(t).values()), share) for t in ids}
    rival = next((t for t in ids if CONFIG["rival_name"].lower() in lg.team_names[t].lower()), None)
    unsure = POLICY["season_strength_sd_ratio"] * (k / (k + weeks_played)) ** 0.5
    rule = ss.get("playoffSeedingRule") or season.DEFAULT_RULE
    sim = season.simulate(sched, lg.matchup_period, ids, strength, sd, current, me, p_me, n_playoff, rival,
                          sims=POLICY["season_sims"], seed=f"season-{lg.today}",
                          strength_sd={t: unsure * strength[t] for t in ids}, rule=rule)
    nxt = sorted((m["matchupPeriodId"], m["home"]["teamId"] if m["away"]["teamId"] == me else m["away"]["teamId"])
                 for m in sched if m["matchupPeriodId"] > lg.matchup_period and "away" in m
                 and me in (m["home"]["teamId"], m["away"]["teamId"]))[:3]
    upcoming = []
    for wk, opp in nxt:
        spread = (sd[me] ** 2 + sd[opp] ** 2 + (unsure * strength[me]) ** 2 + (unsure * strength[opp]) ** 2) ** 0.5
        upcoming.append((opp, season.ND.cdf((strength[me] - strength[opp]) / spread)))
    return {"sim": sim, "rec": season.standings(sched, lg.matchup_period, ids), "rival": rival, "next": upcoming,
            "tiebreak": season.tiebreak(rule)[2]}


def league_rows(power, prev_order, rec, sim, names, me, rival, starts=None):
    """Table rows, best power first: rank with its move since yesterday, team, record, power, last-7 trend, starts used
    over the last 7 days, playoff odds."""
    rows = []
    for i, (tid, t) in enumerate(power):
        d = prev_order[tid] - i if prev_order else 0
        move = f"▲{d}" if d > 0 else f"▼{-d}" if d < 0 else "–"
        name = f"**{names[tid]}**" if tid == me else f"{names[tid]} 👑" if tid == rival else names[tid]
        trend = "🔥" if t["l7"] > 1.05 * t["pace"] else "🧊" if t["l7"] < 0.95 * t["pace"] else ""
        rr = rec[tid]
        used = f"{sum(day.get(tid, 0) for day in starts.values())}" if starts else "–"
        rows.append([f"{i + 1} {move}", name, f"{rr['w']}-{rr['l']}" + (f"-{rr['t']}" if rr["t"] else ""),
                     f"{t['power']:,.0f}", f"{t['l7']:,.0f}{trend}", used, f"{sim['playoff'][tid]:.0%}"])
    return rows


def nickname(name):
    """Short team name for tight lines: first word, or the first two when that word is tiny ('Joe Po', 'The Godfather')."""
    words = name.split()
    return " ".join(words[:2]) if len(words[0]) <= 3 and len(words) > 1 else words[0]


def league_summary(sim, me, names, rival, upcoming):
    """The one line under the league table: our odds, what this week swings, the rival, and the next opponents."""
    parts = [f"**Us** · playoffs {sim['playoff'][me]:.0%}"]
    win, loss = sim["me_if_win"], sim["me_if_loss"]
    if win is not None and loss is not None:
        flag = " 🎯 must-win" if win - loss >= POLICY["season_must_win_swing"] else ""
        parts[0] += f" ({win:.0%} with a win, {loss:.0%} with a loss{flag})"
    parts.append(f"#1 seed {sim['seed1'][me]:.0%}")
    if rival is not None and sim["rival_ahead"] is not None:
        parts.append(f"{names[rival]} ahead of us {sim['rival_ahead']:.0%}")
    if upcoming:
        parts.append("next: " + ", ".join(f"{nickname(names[o])} {p:.0%}" for o, p in upcoming))
    return " · ".join(parts)


def rival_line(lg, rival, starts):
    """'👑 The Godfather, last 24h: +Bailey, +Achiuwa · −Nembhard · started 10/10 yesterday', or ''."""
    if rival is None:
        return ""
    moves = [t for t in lg.transactions(1) if t["team"] == rival and t["when"] >= lg.now - dt.timedelta(hours=24)]

    def name(t):
        return short_name(lg.players[t["player"]].name) if t["player"] in lg.players else str(t["player"])
    adds = ", ".join("+" + name(t) for t in moves if t["kind"] == "ADD")
    drops = ", ".join("−" + name(t) for t in moves if t["kind"] == "DROP")
    parts = [" · ".join(x for x in (adds, drops) if x) or "no adds or drops"]
    yday = lg.today - dt.timedelta(days=1)
    if starts and yday in starts:
        parts.append(f"started {starts[yday].get(rival, 0)}/{len(lg.slots)} yesterday "
                     f"(us {starts[yday].get(CONFIG['my_team_id'], 0)})")
    return f"👑 **{lg.team_names[rival]}**, last 24h: " + " · ".join(parts)


def league_section(lg, p_me):
    """The league at a glance: power ranking with record, trend and playoff odds, plus one summary line."""
    me = CONFIG["my_team_id"]
    n_playoff = lg.raw["settings"]["scheduleSettings"]["playoffTeamCount"]
    f = season_forecast(lg, p_me)
    power = lg.power_rankings()
    prev = {tid: i for i, (tid, _) in enumerate(lg.power_rankings(lg.today - dt.timedelta(days=1)))}
    starts = {}
    try:
        starts = lg.starts_used(7)
    except Exception as exc:   # noqa: BLE001 - the table is still useful without the starts column
        health.failed("starts used (league rosters by day)", exc)
    print(f"\n## League · week {lg.matchup_period} · top {n_playoff} make the playoffs")
    table(["# (vs yday)", "Team", "W-L", "Power", "L7", "Starts L7", "Playoffs"],
          league_rows(power, prev, f["rec"], f["sim"], lg.team_names, me, f["rival"], starts), text_cols=2)
    print("\n" + league_summary(f["sim"], me, lg.team_names, f["rival"], f["next"]))
    rl = rival_line(lg, f["rival"], starts)
    if rl:
        print("\n" + rl)
    print(f"\n_FP/week · Power = results + roster · Starts L7 = players who played in a starting slot, last "
          f"{len(starts) or 7} days (max {len(lg.slots) * (len(starts) or 7)}) · odds simulate the remaining weeks "
          f"(seeding: record, then {f['tiebreak']})._")


def lookahead_section(lg):
    """Our lineup's games and projected FP over the coming weeks against each week's opponent, and each player's games."""
    me = CONFIG["my_team_id"]
    n = POLICY["lookahead_weeks"]
    opps = lookahead.opponents_by_week(lg.raw["schedule"], me, lg.matchup_period, n)
    mine = lookahead.active_roster(lg)
    print(f"\n## Schedule look-ahead · next {n} weeks")
    rows = []
    for off in range(n + 1):
        starts, fp = lookahead.team_week(lg, mine, off)
        opp = opps.get(off)
        o_starts, o_fp = lookahead.team_week(lg, lookahead.active_roster(lg, opp), off) if opp else (0, 0.0)
        label = "This week (left)" if off == 0 else f"Wk {lg.matchup_period + off}"
        gap = fp - o_fp
        rows.append([label, lg.team_names[opp] if opp else "-", f"{starts}", f"{fp:,.0f}", f"{o_starts}", f"{o_fp:,.0f}",
                     f"{gap:+,.0f}", f"{lookahead.league_avg_games(lg, off):.1f}"])
    table(["Week", "Opponent", "Our starts", "Our FP", "Opp starts", "Opp FP", "Edge", "Avg games"], rows, text_cols=2)
    head = ["Player"] + ["Left" if o == 0 else f"Wk {lg.matchup_period + o}" for o in range(n + 1)]
    avgs = [lookahead.league_avg_games(lg, o) for o in range(n + 1)]
    prow = []
    for pl in sorted(mine, key=lambda p: -p.rate)[:12]:
        prow.append([pl.name + inj(pl)] + [lookahead.mark(lookahead.player_games(lg, pl, o), avgs[o])
                                           for o in range(n + 1)])
    print()
    table(head, prow)
    print("\n_Games per player (▲ heavy / ▼ light week vs the league average). FP uses today's injury statuses and the best "
          "daily lineups; a player who is OUT counts as 0 in every week._")


def opportunity_section(lg):
    """Free agents whose role may be growing (minutes surge, or a star teammate is out). Informational: the move
    recommendations above do not use it."""
    found = signals.opportunities(lg, CONFIG["season"])
    if not found:
        return
    print("\n## Opportunity watch")
    for pl, gain, why, trend, stars in found:
        out = ", ".join(f"{short_name(q.name)} ({q.injury.replace('_', '-').title()})" for q in stars)
        bits = [why]
        if stars and "star" not in why:
            bits.append(f"{out} out")
        elif stars:
            bits = [f"{out} out"]
        print(f"- **{pl.name}** ({pos(pl)}, {lg.pro_abbrev[pl.pro_team]}, form {pl.form:.1f}): about **+{gain:.0f} FP/G** "
              f"possible · " + " · ".join(bits) + f" · {pl.owned:.0f}% owned · {next_game_str(lg, pl)}{inj(pl)}")


def next_game_str(lg, pl):
    """'next game Sun 11/01 (1 left this week)': games that have tipped don't count."""
    nxt = lg.next_game(pl)
    left = lg.games_left(pl)
    return (f"next game {nxt:%a %m/%d}" if nxt else "no game scheduled") + f" ({left} left this week)"


def overview(names, me, opp, rec, compare, proj, week):
    """Two plain sentences for the top of the report, built from the numbers below them so nothing is retyped by hand:
    how last night went and where the week stands (Mondays: last week's result and the new week's opening projection).
    names: {team id: name}. compare: night_compare() result for rec, or None. proj: {team id: (week projection,
    points so far, remaining)}."""
    them = names[opp]
    if rec and rec["final"]:
        a_, b_ = rec["sides"]
        res = "won" if a_["total"] > b_["total"] else "lost" if a_["total"] < b_["total"] else "tied"
        first = f"We {res} week {rec['period']}, {a_['total']:,.0f}-{b_['total']:,.0f}, against {names[b_['tid']]}."
        edge = proj[me][0] - proj[opp][0]
        second = (f"Week {week} opens against {them}, and the model projects us {'ahead' if edge >= 0 else 'behind'} "
                  f"{proj[me][0]:,.0f}-{proj[opp][0]:,.0f}.")
        return f"{first} {second}"
    parts = []
    if rec:
        mine, theirs = rec["sides"][0]["day_pts"], rec["sides"][1]["day_pts"]
        verb = "outscored" if mine > theirs else "were outscored by" if mine < theirs else "tied"
        sentence = f"On {rec['day']:%A} we {verb} {them} {mine:,.0f}-{theirs:,.0f}"
        if compare:
            miss = compare[me]["actual"] - compare[me]["proj"]
            if abs(miss) >= 5:
                sentence += f", {abs(miss):,.0f} {'over' if miss > 0 else 'under'} our projection"
        parts.append(sentence + ".")
    a, b = proj[me][1], proj[opp][1]
    pos = "lead" if a > b else "trail" if a < b else "are level with"
    sentence = f"We {pos} {them} {a:,.0f}-{b:,.0f} for the week"
    ahead = proj[me][0] - proj[opp][0]
    sentence += f", and the model projects us {'ahead' if ahead >= 0 else 'behind'} {proj[me][0]:,.0f}-{proj[opp][0]:,.0f}."
    parts.append(sentence)
    return " ".join(parts)


def nightly_body(lg, a):
    """Morning report in markdown: overview + outlook, matchup grid (Mondays: last week's final and the
    new week's preview), roster moves, power rankings. The overview sentences are generated here from the numbers."""
    me, opp = CONFIG["my_team_id"], lg.opponent_id()
    try:
        rec = recap_data(lg, lg.today - dt.timedelta(days=1))
    except Exception as exc:   # noqa: BLE001 - the report is still useful without last night's recap
        health.warn(f"last night's box scores unavailable ({type(exc).__name__}: {exc})", source="espn")
        rec = None
    if rec:
        with health.section("Actuals save", quiet=True):
            tracking.save_actuals(rec)
    snap = None
    if rec:
        with health.section("Yesterday's snapshot", quiet=True):
            snap = tracking.load_snapshot(rec["day"])
            if snap is None:
                health.warn(f"no projection snapshot saved for {rec['day']}; last night's projections were rebuilt from "
                            f"current rosters and the week comparison is skipped", source="state")
    p = lg.win_probability(me, opp)
    print(f"# {lg.now:%a %b %-d, %Y · %-I:%M %p} ET")
    if lg.scoring_mismatch:
        print(f"\n!! League scoring differs from the confirmed table: {lg.scoring_mismatch}")
    proj = {tid: lg.week_projection(lg.roster(tid), tid) for tid in (me, opp)}
    decided = week_decided(lg, me, opp, proj)
    if decided:
        print(f"\n> {decided[1]}")
    label = DECIDED_LABEL[decided[0]] if decided else outlook(p)
    was = f", {snap['win_prob']:.0%} yesterday" if snap and snap["period"] == lg.matchup_period else ""
    said = ""
    with health.section("Overview", quiet=True):
        compare = night_compare(lg, rec, snap)[0] if rec else None
        said = overview(lg.team_names, me, opp, rec, compare, proj, lg.matchup_period) + " "
    print(f"\n{said}**Outlook: {label}** ({p:.0%} win chance{was})")

    # Today: points already scored in started games + best lineup for the games still to come.
    sp_today = lg.date_sp.get(lg.today)
    today = {tid: lg.points_so_far(tid).get(sp_today, 0.0) + lg.day_projection(lg.roster(tid), lg.today)[0]
             for tid in (me, opp)}
    with health.section("Matchup"):
        if rec and rec["final"]:
            week_final_section(lg, rec, snap, proj, today, me, opp)
        else:
            matchup_section(lg, rec, snap, proj, today, me, opp)

    with health.section("League"):
        league_section(lg, p)
    if POLICY["report_lookahead"]:
        with health.section("Schedule look-ahead"):
            lookahead_section(lg)
    with health.section("IR watch"):
        ir_section(lg)
    with health.section("News & rest watch"):
        news_section(lg, me, opp)
    with health.section("Roster moves"):
        roster_moves(lg, a, decided)
    with health.section("Opportunity watch"):
        opportunity_section(lg)
    with health.section("Snapshot save", quiet=True):
        tracking.save_snapshot(lg, proj, today, p, (me, opp))


def cmd_nightly(lg, a):
    """Morning report. The body is built first so a data-health banner can sit under the outlook line and a Health
    section can close the report; section failures are contained (see health.section)."""
    health.reset()
    health.check_league(lg)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        nightly_body(lg, a)
    text = buf.getvalue()
    banner = health.banner()
    if banner:
        lines = text.split("\n")
        at = next((i for i, ln in enumerate(lines) if "**Outlook:" in ln), 0)
        text = "\n".join(lines[:at + 1] + ["", banner] + lines[at + 1:])
    print(text.rstrip("\n"))
    if health.issues():
        print(health.render())
