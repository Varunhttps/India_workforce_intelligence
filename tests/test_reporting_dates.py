import unittest
import pandas as pd
from workforce_intelligence.reporting import _format_date_columns


class ReportingDateFormatTests(unittest.TestCase):
    def test_excel_export_formats_date_fields_and_observation_week_lists(self):
        frame = pd.DataFrame({
            "Publication Date": ["2026-11-24"],
            "First Seen": ["24112026"],
            "Latest Evidence Date": ["24/11/2026"],\n            "Latest Evidence": ["20261124"],
            "Observation Weeks": ["2026-11-16, 2026-11-23"],
            "Weeks Seen": [3],
        })
        result = _format_date_columns(frame)
        self.assertEqual(result.loc[0, "Publication Date"], "24-11-2026")
        self.assertEqual(result.loc[0, "First Seen"], "24-11-2026")
        self.assertEqual(result.loc[0, "Latest Evidence Date"], "24-11-2026")\n        self.assertEqual(result.loc[0, "Latest Evidence"], "24-11-2026")
        self.assertEqual(result.loc[0, "Observation Weeks"], "16-11-2026, 23-11-2026")
        self.assertEqual(result.loc[0, "Weeks Seen"], 3)


if __name__ == "__main__":
    unittest.main()
