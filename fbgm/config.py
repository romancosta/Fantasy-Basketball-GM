"""League constants and GM policy knobs."""

CONFIG = {
    "league_id": 153490,
    "season": 2027,          # ESPN labels the 2026-27 season as 2027
    "my_team_id": 31,        # Hollywood Beach Ballers
    "rival_name": "The Godfather",   # past champion, tracked in the season picture
}

# Confirmed against the league's manual scoring export (statId -> points).
SCORING_CONFIRMED = {
    0: 1,     # PTS
    13: 1,    # FGM
    15: 1,    # FTM
    4: 2,     # OREB
    5: 1,     # DREB
    6: 1,     # REB
    3: 2,     # AST
    2: 2,     # STL
    1: 2,     # BLK
    11: -2,   # TO
    7: -5,    # EJ
    8: -2,    # FF
    10: -1,   # TF
    37: 5,    # DD
    38: 10,   # TD
    39: 100,  # QD
}
STAT_GP = "42"

POLICY = {
    # Core = the top core_size players on the active roster by rest-of-season rate (The Godfather's split: 9 locked, 3
    # streaming). Everyone else holds a streaming spot and is rotated daily. Aggressive mode keeps one fewer core player.
    "mode": "conservative",
    "core_size": {"conservative": 9, "aggressive": 8},
    # Streaming moves are judged on current form (last-15 blended with the rate) over the next stream_horizon_days NBA
    # game days the move is in effect (1 = just the next game day: today's games in the morning, tomorrow's after tonight's
    # tips). A 21-day simulation (weeks 3-5, 2026-27) scored 1 day > 2 > 3 > rest of week. A move must add at least
    # stream_min_gain FP over that horizon, from starts the add really gets in an eligible slot.
    "stream_horizon_days": 1,
    "stream_min_gain": 10.0,
    # Impact zones: a move for this week's games is worth what it changes our win chance (the share of the week
    # simulation's outcomes it turns from a loss into a win). >= impact_recommend: recommended; >= impact_skip: optional
    # (low impact), and hidden if it costs us on the next game day; below: skipped. Week 2 check: an 80% favourite
    # midweek gained 3-6 pts per +30 FP move, an 88% Monday favourite 2.3, last Sunday at 99.6% only 0.35. Moves judged
    # on next week's games are always recommended (a new week is wide open). When a typical move (impact_typical_gain
    # FP) can't move this week, only clear upgrades are suggested (proven_upgrade: 8+ GP, rate +3, form at least as good).
    "impact_recommend": 0.015,
    "impact_skip": 0.005,
    "impact_typical_gain": 30.0,
    "form_prior_games": 5,
    # Core players are only drop candidates when their outlook is badly hurt (availability at or
    # below this, e.g. OUT/DOUBTFUL) and they can't just go to an open IR slot.
    "core_drop_max_availability": 0.25,
    # Adds must be at least this likely to play (skips OUT/DOUBTFUL/DTD adds).
    "add_min_availability": 0.6,
    # Shrinkage: current-season games needed to weigh equal to the prior.
    "prior_games": 8,
    # Underperformer: >= min games and current + last-15 rates below these shares of the prior.
    "under_min_games": 8,
    "under_season_ratio": 0.80,
    "under_recent_ratio": 0.85,
    # Suggest switching to aggressive when this many rostered players are underperforming.
    "aggressive_trigger": 3,
    # Opponent strength: look-back window (days), shrinkage (player-games), min rate to sample.
    "def_window": 30,
    "def_prior_all": 40,
    "def_prior_pos": 20,
    "def_min_rate": 15.0,
    # Moves within this many week FP of the best are "neck and neck"; break the tie on matchup strength.
    "tie_week": 3.0,
    # A healthy core player is only dropped for a proven upgrade: the add has this many games, a
    # rest-of-season rate at least this much higher, and current form at least as good.
    "core_upgrade_min_gp": 8,
    "core_upgrade_rate_gain": 3.0,
    # Win chance: simulate the rest of the week this many times, drawing each start's FP from real game-to-game
    # swings (last def_window days), times a projection-error factor (sd as a share of remaining FP).
    # Healthy starters miss this share of games (rest, late scratches).
    "sims": 4000,
    "model_sd_ratio": 0.06,
    "dnp_rate": 0.05,
    # Power rankings (FP/week units): results get weight days / (days + trust_days) against roster
    # strength; recent_share of the results part is the last 7 days; each game over .500 adds record_fp.
    "power_trust_days": 21,
    "power_recent_share": 0.4,
    "power_record_fp": 25.0,
    # The week counts as decided (lead with it, skip this week's moves) only under a stress test: the other
    # side gets its upside (everyone not OUT plays at his better of rate/form, and it streams up to
    # upside_streamers free agents a day into idle players' spots) and we still win decided_win of the
    # simulations. A loss is decided when we get that upside (i.e. even our best moves) and still win
    # no more than decided_loss.
    "upside_streamers": 2,
    # Streaming-aware projection (fbgm stream): look back this many game days (recent days weigh double every
    # halflife days) to see how often each team fills its streaming spots and what the streamers score. Spots per
    # team id (ours 4, i.e. 8 core; everyone else 3 like The Godfather). A team's own FP/start counts against
    # stream_prior_starts "starts" of what the free-agent pool offers that night.
    "stream_window_days": 10,
    "stream_halflife_days": 3,
    "stream_spots": {31: 4},
    "stream_spots_default": 3,
    "stream_prior_starts": 6,
    # Back-to-back rest: from this season and last, each player's healthy back-to-backs (he played the games
    # either side) and which leg he sat. Chance to sit a leg = (sat + prior_games * base) / (b2bs + prior_games).
    "rest_seasons": 2,
    "rest_prior_games": 5,
    "rest_base": 0.05,
    # Report flags a coming leg at or above this chance to sit, and news from the last news_hours.
    "rest_flag": 0.15,
    "news_hours": 30,
    # News and rest watch only covers players at least this good (FP/G): bench status news is not worth a line.
    "news_min_rate": 30.0,
    # IR players are mentioned in the report only once a return is within this many days (or a timeline first appears).
    "ir_window_days": 14,
    # ...and whenever a known return estimate moves by this many days or more (either direction), however far out.
    "ir_shift_days": 3,
    # Pre-tip check: news about a starter counts if it is at most this many hours old.
    "pretip_news_hours": 8,
    # ...and a lineup change or pickup is only worth an alert when it adds at least this many FP tonight.
    "pretip_min_gain": 10.0,
    # Season picture: weekly score spread as a share of a team's strength (until it has its own history), and the
    # playoff-odds swing between winning and losing this week that gets a must-win flag.
    "season_sd_ratio": 0.10,
    "season_sims": 4000,
    # How unsure we are of a team's true strength (share of it), fading as weeks are played: x sqrt(k / (k + weeks)).
    "season_strength_sd_ratio": 0.10,
    "season_strength_weeks": 6,
    # Early-season ratings are pulled toward the league mean by this share, fading the same way.
    "season_regress": 0.5,
    "season_must_win_swing": 0.15,
    # Look-ahead: weeks to show after this one, and how far from the league-average games a week must be to get a mark.
    # The look-ahead section and the per-move games line are off by default: the nightly is meant to be a quick read.
    "report_lookahead": False,
    "lookahead_weeks": 3,
    "lookahead_flag": 0.6,
    # Opportunity signals (tools/backtest_signals.py, 2025-26): after a +5 mpg minutes surge players keep ~66% of the
    # jump; bench players (12-24 mpg) score ~1.27x and rotation players (24-32 mpg) ~1.12x without a star teammate. Shrunk a
    # little below the measured values.
    "signal_surge_min_gain": 5.0,
    "signal_surge_keep": 0.60,
    "signal_surge_scale": 0.5,    # form (last-15) already contains the 5-game surge, so only about half the jump is new
    "signal_out_bench": 1.20,
    "signal_out_rotation": 1.10,
    "signal_star_rate": 40.0,
    "signal_min_uplift": 3.0,
    "signal_pool": 40,
    "signal_show": 3,
    # Accuracy review: scored days (snapshot + actual results for the same date) needed before it reports anything.
    "accuracy_min_days": 14,
    "decided_win": 0.99,
    "decided_loss": 0.01,
}

# Outlook labels by minimum win chance, best first.
# 🔒 Guaranteed W and 💀 Loss incoming are reserved for weeks that pass the decided stress test.
OUTLOOK = [(0.80, "🟢 Strong"), (0.60, "🟢 Lean W"), (0.40, "🟡 Toss-up"), (0.20, "🟠 Lean L"), (0.0, "🔴 Weak")]
DECIDED_LABEL = {"W": "🔒 Guaranteed W", "L": "💀 Loss incoming"}

# Chance a player plays, by ESPN injury status.
AVAILABILITY = {
    "ACTIVE": 1.0, "NORMAL": 1.0, "DAY_TO_DAY": 0.6, "QUESTIONABLE": 0.6,
    "DOUBTFUL": 0.25, "OUT": 0.0, "INJURY_RESERVE": 0.0, "SUSPENSION": 0.0,
}

SLOT_NAMES = {0: "PG", 1: "SG", 2: "SF", 3: "PF", 4: "C", 5: "G", 6: "F", 7: "SG/SF",
              8: "G/F", 9: "PF/C", 10: "F/C", 11: "UTIL", 12: "BE", 13: "IR"}
BENCH, IR = 12, 13
