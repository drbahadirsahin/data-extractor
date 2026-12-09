"""How typed dates are read in the form (webui/js/dates.js), run with Node when it is there.

Only a whole, real date reaches REDCap ("YYYY-MM-DD"); partial or impossible dates are held
back so the field can say what is wrong.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

DATES_JS = Path(__file__).resolve().parents[1] / "webui" / "js" / "dates.js"

SCRIPT = """
const d = await import(process.argv[1]);
const out = {
  dates: JSON.parse(process.argv[2]).map((t) => d.parseDate(t)),
  times: [["0930", false], ["9:30", false], ["930", false], ["24:00", false], ["09:30:15", true], ["09:30", true], ["", false], ["9", false]]
    .map(([t, s]) => d.parseTime(t, s)),
  separate: [["14", "date"], ["14.03", "date"], ["14..", "date"], ["14.03.2", "date"], ["09", "time"], ["09::", "time"]]
    .map(([t, k]) => d.autoSeparate(t, k)),
  grid: d.monthGrid(2025, 3).map((c) => c.iso),
  shown: [d.showDate("2025-03-14"), d.showDate("not a date")],
};
console.log(JSON.stringify(out));
"""

DATES = {
    "14.03.2025": "2025-03-14",
    "1.3.2025": "2025-03-01",
    "14/03/2025": "2025-03-14",
    "14-3-2025": "2025-03-14",
    "14 03 2025": "2025-03-14",
    "14032025": "2025-03-14",
    "2025-03-14": "2025-03-14",
    "29.02.2024": "2024-02-29",
    "01.01.1950": "1950-01-01",
    "29.02.2025": None,
    "31.04.2025": None,
    "14.13.2025": None,
    "14.03.25": None,
    "14.03.": None,
    "": "",
    "   ": "",
}


@unittest.skipUnless(shutil.which("node"), "needs Node to run the interface's own code")
class TypedDateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        done = subprocess.run(
            ["node", "--input-type=module", "-e", SCRIPT, DATES_JS.as_uri(), json.dumps(list(DATES))],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode != 0:
            raise AssertionError(done.stderr)
        cls.out = json.loads(done.stdout)

    def test_typed_dates(self) -> None:
        self.assertEqual(dict(zip(DATES, self.out["dates"])), DATES)

    def test_typed_times(self) -> None:
        self.assertEqual(self.out["times"], ["09:30", "09:30", "09:30", None, "09:30:15", "09:30:00", "", None])

    def test_separators_go_in_while_typing(self) -> None:
        self.assertEqual(self.out["separate"], ["14.", "14.03.", "14.", "14.03.2", "09:", "09:"])

    def test_the_calendar_starts_on_monday(self) -> None:
        grid = self.out["grid"]
        self.assertEqual((len(grid), grid[0], grid[5], grid[-1]), (42, "2025-02-24", "2025-03-01", "2025-04-06"))

    def test_shown_as_day_month_year(self) -> None:
        self.assertEqual(self.out["shown"], ["14.03.2025", "not a date"])


if __name__ == "__main__":
    unittest.main()
