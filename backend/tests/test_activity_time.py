"""Run with unittest or pytest; only standard-library time-zone support is needed."""
import os
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from app.audit_time import aware, day_range, display_zone


class ActivityTimeTests(unittest.TestCase):
    def test_one_instant_keeps_its_history_and_changes_local_date(self):
        stored = datetime(2026, 12, 2, 13, 31, 7, 285938)
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            stamp = aware(stored)
        self.assertEqual(stamp.isoformat(), "2026-12-02T13:31:07-05:00")
        self.assertEqual(stored.microsecond, 285938)
        expected = {"Asia/Kolkata": (3, 0, 1), "America/New_York": (2, 13, 31),
                    "America/Los_Angeles": (2, 10, 31), "Europe/London": (2, 18, 31)}
        for name, parts in expected.items():
            with self.subTest(zone=name):
                local = stamp.astimezone(display_zone(name)[0])
                self.assertEqual((local.day, local.hour, local.minute), parts)

    def test_local_day_boundaries_follow_daylight_saving(self):
        cases = [("America/New_York", date(2026, 3, 8), 23),
                 ("America/New_York", date(2026, 11, 1), 25),
                 ("Europe/London", date(2026, 3, 29), 23),
                 ("Europe/London", date(2026, 10, 25), 25),
                 ("Asia/Kolkata", date(2026, 3, 8), 24)]
        with patch.dict(os.environ, {"TZ": "UTC"}):
            for name, day, hours in cases:
                with self.subTest(zone=name, day=day):
                    zone, _ = display_zone(name)
                    start, end = day_range(day, day, zone)
                    self.assertEqual(end - start, timedelta(hours=hours))
                    self.assertEqual(start.replace(tzinfo=display_zone("UTC")[0]).astimezone(zone).date(), day)
                    self.assertEqual(end.replace(tzinfo=display_zone("UTC")[0]).astimezone(zone).date(), day + timedelta(days=1))

    def test_india_date_bounds_are_compared_in_the_server_zone(self):
        with patch.dict(os.environ, {"TZ": "America/New_York"}):
            start, end = day_range(date(2026, 12, 3), date(2026, 12, 3), display_zone("Asia/Kolkata")[0])
        self.assertEqual(start, datetime(2026, 12, 2, 13, 30))
        self.assertEqual(end, datetime(2026, 12, 3, 13, 30))

    def test_legacy_names_browsers_report_are_accepted(self):
        # Chrome's ICU names India Asia/Calcutta, Nepal Asia/Katmandu, Ukraine Europe/Kiev; some systems send US/Eastern
        winter, summer = datetime(2026, 1, 15, 12), datetime(2026, 7, 15, 12)
        for legacy, current in (("Asia/Calcutta", "Asia/Kolkata"), ("Asia/Katmandu", "Asia/Kathmandu"),
                                ("Europe/Kiev", "Europe/Kyiv"), ("US/Eastern", "America/New_York")):
            with self.subTest(zone=legacy):
                for moment in (winter, summer):
                    self.assertEqual(moment.replace(tzinfo=display_zone(legacy)[0]).utcoffset(),
                                     moment.replace(tzinfo=display_zone(current)[0]).utcoffset())

    def test_empty_dates_and_invalid_zone(self):
        self.assertEqual(day_range(None, None, display_zone()[0]), (None, None))
        self.assertIsNone(aware(None))
        for name in ("Not/A_Zone", "America", "Europe", "", "../../etc/passwd", "zone.tab", "Etc/Unknown"):
            with self.subTest(zone=name), self.assertRaises(ValueError):
                display_zone(name)


if __name__ == "__main__":
    unittest.main()
