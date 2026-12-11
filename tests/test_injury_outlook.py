"""ESPN's OUT flag covers one-game rulings too: the injury outlook reads each player's news for the real timeline."""
import datetime as dt
import unittest
from collections import defaultdict

from fbgm.config import AVAILABILITY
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


if __name__ == "__main__":
    unittest.main()
