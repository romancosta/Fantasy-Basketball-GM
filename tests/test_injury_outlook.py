"""ESPN's OUT flag covers one-game rulings too: the injury outlook reads each player's news for the real timeline."""
import datetime as dt
import unittest
from collections import defaultdict

from fbgm.config import AVAILABILITY, IR
from fbgm.model import ET, League

WED, THU, SAT, SUN = (dt.date(2026, 12, d) for d in (9, 10, 12, 13))


class P:
    _ids = 0

    def __init__(self, injury="OUT", status="ONTEAM", rate=45.0):
        P._ids += 1
        self.id, self.name, self.pro_team, self.status, self.rate = P._ids, f"P{P._ids}", 1, status, rate
        self.injury = self.espn_injury = injury
        self.out_until = self.outlook = None

    @property
    def availability(self):
        return AVAILABILITY[self.injury]


def item(day, headline, story=""):
    return {"published": f"{day.isoformat()}T18:00:00Z", "headline": headline, "story": story, "type": "Rotowire"}


def make_lg(pl, news, today=WED):
    lg = League.__new__(League)
    lg.now = dt.datetime.combine(today, dt.time(12, 0), ET)
    lg.today = today
    lg.games = defaultdict(dict, {1: {THU: dt.datetime.combine(THU, dt.time(19), ET), SAT: dt.datetime.combine(SAT, dt.time(19), ET)}})
    lg.players = {pl.id: pl}
    lg._news = {pl.id: news}
    lg._rest_watch = set()
    lg.teams = {}
    return lg


class InjuryOutlook(unittest.TestCase):
    def outlook(self, news, **kw):
        pl = P(**kw)
        lg = make_lg(pl, news)
        lg.apply_injury_outlooks()
        return lg, pl

    def test_one_game_ruling_sits_that_game_only(self):
        lg, pl = self.outlook([item(WED, "Doncic (calf) has been ruled out for Thursday's game against the Jazz."),
                               item(WED - dt.timedelta(days=1), "Doncic (calf) did not practice Tuesday.")])
        self.assertEqual(pl.outlook["kind"], "game")
        self.assertEqual((pl.injury, pl.espn_injury, pl.out_until), ("DAY_TO_DAY", "OUT", dt.date(2026, 12, 11)))
        self.assertEqual((lg.rest_chance(pl, THU), lg.rest_chance(pl, SAT)), (1.0, 0.0))

    def test_listed_as_out_wording_counts_as_a_ruling(self):
        _, pl = self.outlook([item(WED, "Johnson (ankle) is listed as out for Thursday's game in Washington.")])
        self.assertEqual(pl.outlook["kind"], "game")

    def test_return_estimate_sits_until_then(self):
        lg, pl = self.outlook([item(WED, "Cunningham (knee) will miss at least two more weeks, per Shams Charania.")])
        self.assertEqual(pl.outlook["kind"], "until")
        self.assertEqual(pl.out_until, WED + dt.timedelta(days=14))
        self.assertEqual(lg.rest_chance(pl, SAT), 1.0)
        self.assertEqual(lg.rest_chance(pl, WED + dt.timedelta(days=15)), 0.0)

    def test_long_running_absence_stays_out(self):
        _, pl = self.outlook([item(WED, "Banchero (ankle) remains out for Thursday's game."),
                              item(WED - dt.timedelta(days=12), "Banchero (ankle) sprained his ankle Monday.")])
        self.assertEqual((pl.outlook["kind"], pl.injury, pl.out_until), ("long", "OUT", None))

    def test_season_ending(self):
        _, pl = self.outlook([item(WED, "Williams (knee) suffered a torn ACL and will miss the rest of the season.")])
        self.assertEqual((pl.outlook["kind"], pl.injury), ("season", "OUT"))

    def test_out_without_timeline_is_short_term(self):
        lg, pl = self.outlook([item(WED, "Brown (hamstring) did not practice Wednesday.")])
        self.assertEqual(pl.outlook["kind"], "short")
        self.assertEqual((lg.rest_chance(pl, THU), lg.rest_chance(pl, SAT)), (1.0, 0.0))

    def test_day_to_day_without_a_ruling_keeps_espn_odds(self):
        _, pl = self.outlook([item(WED, "Wembanyama is questionable for Friday's game due to a left knee contusion.")],
                             injury="DAY_TO_DAY")
        self.assertIsNone(pl.outlook)
        self.assertEqual((pl.injury, pl.out_until), ("DAY_TO_DAY", None))

    def test_rest_night_is_active_after(self):
        _, pl = self.outlook([item(WED, "James will sit out Thursday's game for rest on the second night of a back-to-back.")])
        self.assertEqual((pl.outlook["kind"], pl.injury), ("game", "ACTIVE"))

    def test_injury_in_parentheses_is_not_a_rest_night(self):
        _, pl = self.outlook([item(WED, "Anunoby (hamstring) is out for Thursday's game against Charlotte.",
                                   "He'll rest the injury and should be considered day-to-day.")])
        self.assertEqual(pl.injury, "DAY_TO_DAY")

    def test_low_rated_free_agents_keep_espn_flag(self):
        _, pl = self.outlook([item(WED, "Scrub (ankle) is out for Thursday's game.")], status="FREEAGENT", rate=20.0)
        self.assertEqual((pl.outlook, pl.injury), (None, "OUT"))


class Q:
    """A rostered player for the IR-return tests."""
    _ids = 1000

    def __init__(self, rate, slot=0, injury="ACTIVE", slots=(0, 1)):
        Q._ids += 1
        self.id, self.name, self.rate, self.lineup_slot, self.slots = Q._ids, f"Q{Q._ids}", rate, slot, set(slots)
        self.injury = self.espn_injury = injury
        self.pro_team, self.status, self.basis = 1, "ONTEAM", None
        self.out_until = self.outlook = self.ir_back_from = self.bumped_from = None

    @property
    def availability(self):
        return AVAILABILITY[self.injury]

    @property
    def expected(self):
        return self.rate * self.availability


class OpponentIrReturns(unittest.TestCase):
    """An opponent's IR player whose injury is short-term counts as likely to be activated."""

    def lg(self, opp, mine=()):
        lg = make_lg(Q(1), [])
        lg.players = {p.id: p for p in list(opp) + list(mine)}
        lg._news = {p.id: [] for p in lg.players.values()}
        lg.teams = {31: {}, 27: {}}
        lg.rosters = {31: list(mine), 27: list(opp)}
        lg.roster = lambda tid=None: lg.rosters[tid or 31]
        lg.slots, lg.active_max = [0, 1], 3
        return lg

    def test_day_to_day_star_on_ir_replaces_the_weakest_active_player(self):
        star = Q(80, slot=IR, injury="DAY_TO_DAY")
        a, b, weak = Q(50), Q(45), Q(30)
        lg = self.lg([a, b, weak, star])
        lg.apply_injury_outlooks()
        self.assertEqual((star.ir_back_from, weak.bumped_from), (WED, WED))
        total, lineup = lg.day_projection(lg.roster(27), THU)
        self.assertEqual(set(lineup), {star, a})            # 80 x 0.6 = 48 beats 45; the bumped player is gone
        self.assertAlmostEqual(total, 98.0)

    def test_long_absence_on_ir_stays_out(self):
        star = Q(80, slot=IR, injury="OUT")
        lg = self.lg([Q(50), Q(45), star])
        lg._news[star.id] = [item(WED, "Star (knee) will miss the rest of the season.")]
        lg.apply_injury_outlooks()
        self.assertIsNone(star.ir_back_from)

    def test_dated_return_counts_from_that_date_and_uses_an_open_spot(self):
        star = Q(80, slot=IR, injury="OUT")
        a = Q(50)
        lg = self.lg([a, star])                             # one open active spot: nobody is bumped
        lg._news[star.id] = [item(WED, "Star (ankle) is expected to miss about two weeks.")]
        lg.apply_injury_outlooks()
        self.assertEqual(star.ir_back_from, WED + dt.timedelta(days=14))
        self.assertIsNone(a.bumped_from)
        self.assertNotIn(star, lg.day_projection(lg.roster(27), THU)[1])

    def test_our_own_ir_is_left_alone(self):
        mine = Q(80, slot=IR, injury="DAY_TO_DAY")
        lg = self.lg([Q(50)], mine=[Q(40), mine])
        lg.apply_injury_outlooks()
        self.assertIsNone(mine.ir_back_from)


if __name__ == "__main__":
    unittest.main()
