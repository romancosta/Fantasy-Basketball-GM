import datetime as dt
import unittest

from fbgm.streaming import build_profile, stream_value, Profile

D = dt.date(2026, 12, 1)


def logs(per_day, team=1, core=(1, 2)):
    """per_day: streamer FP lists per day; core players 1, 2 start every day."""
    out = {}
    for i, fps in enumerate(per_day):
        rows = [(1, 50.0), (2, 45.0)] + [(100 + j, fp) for j, fp in enumerate(fps)]
        out[D + dt.timedelta(days=i)] = {team: rows, 2: []}
    return out


class ProfileTests(unittest.TestCase):
    def test_full_streaming(self):
        p = build_profile(1, logs([[40, 40, 40]] * 4), {1, 2}, 3, "config", 5)
        self.assertAlmostEqual(p.fill, 1.0)
        self.assertAlmostEqual(p.fpg, 40.0)
        self.assertEqual(p.starts, 12)
        self.assertAlmostEqual(p.per_day, 3.0)

    def test_recent_days_weigh_more(self):
        lg = logs([[], [], [], [40, 40, 40], [40, 40, 40]])
        slow = build_profile(1, lg, {1, 2}, 3, "config", 100)    # flat weights: 2 of 5 days full
        fast = build_profile(1, lg, {1, 2}, 3, "config", 1)
        self.assertAlmostEqual(slow.fill, 0.4, places=1)
        self.assertGreater(fast.fill, 0.7)

    def test_over_spots_is_capped(self):
        p = build_profile(1, logs([[40] * 6]), {1, 2}, 3, "config", 5)
        self.assertAlmostEqual(p.fill, 1.0)

    def test_core_filling_the_slots_is_not_a_missed_stream(self):
        # 10 starting slots, 8 core starters play: only 2 streamers possible, and 2 streamed = full.
        rows = {D: {1: [(i, 50.0) for i in range(8)] + [(100, 40.0), (101, 40.0)], 2: []}}
        p = build_profile(1, rows, set(range(8)), 4, "config", 5, starting=10)
        self.assertAlmostEqual(p.fill, 1.0)

    def test_no_history(self):
        p = build_profile(1, {}, {1}, 3, "config", 5)
        self.assertEqual((p.fill, p.fpg, p.starts), (0.0, 0.0, 0))

    def test_stream_value_shrinks_to_pool(self):
        p = Profile(team=1, spots=3, spots_source="config", fpg=50.0, starts=6)
        self.assertAlmostEqual(stream_value(p, 30.0), 40.0)   # 6 starts vs prior weight 6
        self.assertAlmostEqual(stream_value(Profile(1, 3, "config"), 33.0), 33.0)


if __name__ == "__main__":
    unittest.main()
