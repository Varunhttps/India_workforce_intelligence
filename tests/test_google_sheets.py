import unittest
from workforce_intelligence.google_sheets import build_sheet_payloads, SHEET_HEADERS, _clean_source_title, _format_ddmmyyyy, merge_legacy_source_register_metadata


class GoogleSheetsPayloadTests(unittest.TestCase):
    def test_source_titles_are_decoded_and_opaque_ids_replaced(self):
        self.assertEqual(_clean_source_title("%20SECP%20Report%20Indonesia%20Final", "https://example.com/report"), "SECP Report Indonesia Final")
        self.assertEqual(_clean_source_title("Df4bPrCh3p", "https://example.com/abc123"), "Article from example.com")
        self.assertEqual(_clean_source_title("Article from facebook.com", "https://facebook.com/posts/12345"), "Facebook post")
        self.assertEqual(_clean_source_title("Construction Labor Market Report: Q3 2026 | Amundson Group", "https://example.com/report"), "Construction Labor Market Report: Q3 2026 | Amundson Group")

    def test_compact_and_slash_dates_normalize_to_dd_mm_yyyy(self):
        self.assertEqual(_format_ddmmyyyy("24112026"), "24-11-2026")
        self.assertEqual(_format_ddmmyyyy("20261124"), "24-11-2026")
        self.assertEqual(_format_ddmmyyyy("24/11/2026"), "24-11-2026")
        self.assertEqual(_format_ddmmyyyy("2026-11-24"), "24-11-2026")

    def test_five_manager_tabs_and_linked_source_register(self):
        url = "https://www.linkedin.com/posts/example-company_workforce-activity-123"
        findings = [{
            "problem_type": "Skilled worker shortage",
            "description": "Difficulty hiring production workers.",
            "industry": "Automotive manufacturing",
            "source_name": "Company post",
            "source_url": url,
            "source_platform": "LinkedIn",
            "country": "India", "sub_industry": "EV manufacturing",
        }]
        sources = [{
            "Source title": "Company post", "Source URL": url,
            "Source platform": "LinkedIn", "Industry searched": "Automotive manufacturing",
            "Collection status": "Collected", "Relevance status": "Findings extracted",
            "Candidate source class (domain heuristic)": "Intergovernmental / multilateral (heuristic)",
        }]
        payloads = build_sheet_payloads(findings, sources)
        self.assertEqual(set(payloads), set(SHEET_HEADERS))
        self.assertIn("Weekly Trends", payloads)
        self.assertNotIn("Opportunity Changes", payloads)
        self.assertNotIn("Opportunity Changes", SHEET_HEADERS)
        self.assertEqual(len(payloads), 5)
        trend_headers = payloads["Weekly Trends"][0]
        self.assertEqual(trend_headers, ["Trend ID", "Industry", "Workforce Problem", "Supporting Sources", "Weeks Seen", "Latest Evidence Date"])
        trend = dict(zip(trend_headers, payloads["Weekly Trends"][1]))
        self.assertEqual(trend["Weeks Seen"], 1)
        self.assertIsInstance(trend["Weeks Seen"], int)
        self.assertNotIn("First Seen", trend)
        self.assertNotIn("Latest Week", trend)
        headers = payloads["Source Register"][0]
        row = dict(zip(headers, payloads["Source Register"][1]))
        self.assertEqual(row["Source URL"], url)
        self.assertEqual(row["Source Type"], "LinkedIn")
        self.assertEqual(row["Sub-industry"], "EV manufacturing")
        self.assertNotIn("Source Credibility Assessment", row)
        self.assertNotIn("Relevance Status", row)
        self.assertTrue(row["Source ID"].startswith("SRC-"))
        self.assertTrue(row["Related Research IDs"])
        self.assertTrue(row["Related Research IDs"].startswith("RES-"))
        research = payloads["Market Research"]
        self.assertEqual(research[1][1], row["Source ID"])
        research_row = dict(zip(research[0], research[1]))
        self.assertEqual(research_row["Source URL"], url)
        self.assertNotIn("Weekly Status", research_row)
        self.assertTrue(research_row["First Seen"])
        self.assertNotIn("Business Impact", research_row)
        self.assertIn("Publication Date", research_row)
        self.assertIn("First Seen", research_row)
        self.assertIn("Latest Week", research_row)
        self.assertNotIn("Last Seen", research_row)
        self.assertNotIn("Weeks Seen", research_row)
        self.assertIn("Observation Weeks", research_row)
        self.assertNotIn("Evidence / Supporting Information", research_row)
        self.assertNotIn("Research Status", research_row)
        self.assertNotIn("Verification Status", row)
        self.assertNotIn("Review Notes", row)
        self.assertTrue(payloads["Product Feature Opportunities"][1][0].startswith("OPP-"))
        self.assertTrue(any(r[1] == "Industry Summary"
                            for r in payloads["Market Insights & Trends"][1:]))
        self.assertNotIn("Interpretation Status", payloads["Market Insights & Trends"][0])
        self.assertNotIn("Review Status", payloads["Product Feature Opportunities"][0])
        self.assertIn("Last Updated", payloads["Product Feature Opportunities"][0])
        self.assertIn("Latest Evidence Date", payloads["Market Insights & Trends"][0])
        self.assertIn("Latest Evidence Date", payloads["Weekly Trends"][0])

    def test_source_register_subindustry_and_dates_are_formatted(self):
        url = "https://example.com/published"
        findings = [{
            "problem_type": "Skills gap", "description": "Example evidence",
            "industry": "Manufacturing", "sub_industry": "Electronics",
            "source_url": url, "country": "India",
        }]
        sources = [{
            "Source title": "Original article title", "Source URL": url,
            "Source platform": "Web", "Industry searched": "Manufacturing",
            "Publication date": "2026-11-20", "Access Date": "2026-11-28",
        }]
        payloads = build_sheet_payloads(findings, sources, research_date="2026-11-28")
        source_row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(source_row["Sub-industry"], "Electronics")
        self.assertEqual(source_row["Related Research IDs"].startswith("RES-"), True)
        self.assertEqual(source_row["Publication Date"], "20-11-2026")
        self.assertEqual(source_row["Access Date"], "28-11-2026")
        research_row = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
        self.assertEqual(research_row["Research Date"], "28-11-2026")
        self.assertEqual(research_row["Publication Date"], "20-11-2026")
        self.assertEqual(research_row["First Seen"], "28-11-2026")
        self.assertEqual(research_row["Latest Week"], "23-11-2026")

    def test_publication_date_falls_back_to_source_history_for_current_and_historical_rows(self):
        url = "https://example.com/workforce-report"
        finding = {
            "problem_type": "Skills gap", "description": "Historical workforce evidence",
            "industry": "Manufacturing", "source_name": "Workforce report",
            "source_url": url, "source_platform": "Web",
        }
        source_history = [{
            "source_url": url, "source_title": "Workforce report",
            "source_platform": "Web", "industry": "Manufacturing",
            "publication_date": "2026-11-20", "first_found_date": "2026-11-24",
        }]
        current_source_without_date = [{
            "Source title": "Workforce report", "Source URL": url,
            "Source platform": "Web", "Industry searched": "Manufacturing",
        }]

        for sources in ([], current_source_without_date):
            with self.subTest(has_current_source=bool(sources)):
                payloads = build_sheet_payloads(
                    [], sources, research_date="2026-12-02",
                    history_records=[finding], source_history_records=source_history,
                )
                source_row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
                research_row = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
                self.assertEqual(source_row["Publication Date"], "20-11-2026")
                self.assertEqual(research_row["Publication Date"], "20-11-2026")

    def test_current_finding_uses_historical_publication_date_when_current_value_is_missing(self):
        url = "https://example.com/date-recovery"
        finding = {
            "problem_type": "Skills gap", "description": "Manufacturers report a skills gap",
            "industry": "Manufacturing", "source_name": "Workforce report", "source_url": url,
        }
        historical = {**finding, "publication_date": "2026-11-20"}
        payloads = build_sheet_payloads(
            [finding], [], research_date="2026-12-02", history_records=[historical],
        )
        research_row = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
        self.assertEqual(research_row["Publication Date"], "20-11-2026")

    def test_compact_historical_dates_and_observation_weeks_are_dd_mm_yyyy(self):
        payloads = build_sheet_payloads(
            [], [], research_date="24112026",
            history_records=[{
                "problem_type": "Skills gap", "description": "Example", "industry": "Manufacturing",
                "source_url": "https://example.com/example", "first_seen": "20261120",
                "last_seen": "24112026", "first_seen_week": "20261116", "last_seen_week": "20261123",
                "weeks_seen": ["20261116", "20261123"], "occurrences": 2,
            }]
        )
        research = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
        self.assertEqual(research["Research Date"], "24-11-2026")
        self.assertEqual(research["First Seen"], "20-11-2026")
        self.assertEqual(research["Latest Week"], "23-11-2026")
        self.assertEqual(research["Observation Weeks"], "16-11-2026, 23-11-2026")

    def test_market_research_exports_exact_observation_weeks_for_dashboard(self):
        history = [{
            "problem_type": "Skilled worker shortage",
            "description": "Difficulty hiring production workers.",
            "industry": "Automotive manufacturing",
            "source_name": "Historical report",
            "source_url": "https://example.com/historical",
            "source_platform": "Web",
            "country": "India",
            "first_seen": "2026-11-02", "last_seen": "2026-11-23",
            "first_seen_week": "2026-11-02", "last_seen_week": "2026-11-23",
            "weeks_seen": ["2026-11-02", "2026-11-09", "2026-11-23"],
            "occurrences": 3,
        }]
        payloads = build_sheet_payloads([], [], research_date="2026-11-23", history_records=history)
        headers, values = payloads["Market Research"][0], payloads["Market Research"][1]
        row = dict(zip(headers, values))
        self.assertEqual(row["Observation Weeks"], "02-11-2026, 09-11-2026, 23-11-2026")


    def test_empty_run_returns_five_headers_including_weekly_trends(self):
        payloads = build_sheet_payloads([], [])
        self.assertEqual(set(payloads), set(SHEET_HEADERS))
        self.assertIn("Weekly Trends", payloads)
        self.assertEqual(len(payloads), 5)
        self.assertEqual(payloads["Weekly Trends"], [["Trend ID", "Industry", "Workforce Problem", "Supporting Sources", "Weeks Seen", "Latest Evidence Date"]])
        self.assertTrue(all(len(rows) == 1 for rows in payloads.values()))

    def test_industry_summary_aggregates_distinct_problems_and_sources(self):
        findings = [
            {"problem_type": "Skilled worker shortage", "description": "Shortage at plant A",
             "industry": "Automotive", "source_url": "https://example.com/a", "country": "Germany"},
            {"problem_type": "skilled   worker shortage", "description": "Shortage at plant B",
             "industry": "Automotive", "source_url": "https://example.com/b", "country": "Germany"},
            {"problem_type": "Employee attrition", "description": "High turnover at plant C",
             "industry": "Automotive", "source_url": "https://example.com/c", "country": "India"},
        ]
        payloads = build_sheet_payloads(findings, [])
        rows = payloads["Market Insights & Trends"]
        self.assertEqual(len(rows), 2)
        summary = dict(zip(rows[0], rows[1]))
        self.assertEqual(summary["Distinct Problem Count"], 2)
        self.assertEqual(summary["Supporting Source Count"], 3)
        self.assertEqual(summary["Countries"], "Germany, India")
        self.assertNotIn("Interpretation Status", rows[0])

    def test_opportunity_mapping_varies_and_priority_uses_evidence_breadth(self):
        findings = [
            {"problem_type": "Employee attrition", "description": "High turnover",
             "industry": "Automotive", "source_url": "https://example.com/a"},
            {"problem_type": "Skills gap", "description": "Missing technical skills",
             "industry": "Automotive", "source_url": "https://example.com/b"},
            {"problem_type": "Payroll cost pressure", "description": "Rising payroll costs",
             "industry": "Automotive", "source_url": "https://example.com/c"},
        ]
        payloads = build_sheet_payloads(findings, [])
        rows = payloads["Product Feature Opportunities"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r[4] for r in rows[1:]}), 3)
        self.assertEqual(len({r[5] for r in rows[1:]}), 3)
        self.assertIn("High", {r[7] for r in rows[1:]})
        self.assertIn("Low", {r[7] for r in rows[1:]})
        self.assertNotIn("Review Status", rows[0])

    def test_sheets_are_sorted_by_industry_and_insights_keep_history_dates_counts(self):
        current = [
            {"problem_type":"Worker shortage","description":"New current evidence","industry":"Zeta Manufacturing",
             "source_name":"Current","source_url":"https://example.com/z","country":"India"},
            {"problem_type":"Worker shortage","description":"Another current evidence","industry":"Alpha Logistics",
             "source_name":"Current","source_url":"https://example.com/a","country":"Germany"},
        ]
        history = [
            {"problem_type":"Worker shortage","description":"Historical finding","industry":"Alpha Logistics",
             "source_name":"Old","source_url":"https://example.com/old","country":"Germany",
             "first_seen":"2026-11-02","last_seen":"2026-11-16","first_seen_week":"2026-11-02",
             "last_seen_week":"2026-11-16","weeks_seen":["2026-11-02","2026-11-09","2026-11-16"],"occurrences":3},
        ]
        payloads = build_sheet_payloads(current, [], research_date="2026-11-23", history_records=history)
        for tab, industry_col in (("Market Research", 2), ("Product Feature Opportunities", 1),
                                  ("Market Insights & Trends", 2), ("Weekly Trends", 1)):
            industries = [row[industry_col] for row in payloads[tab][1:]]
            self.assertEqual(industries, sorted(industries, key=str.casefold))
        insights = payloads["Market Insights & Trends"]
        alpha = next(dict(zip(insights[0], row)) for row in insights[1:] if row[2] == "Alpha Logistics")
        self.assertGreaterEqual(alpha["Distinct Problem Count"], 1)
        self.assertEqual(alpha["Latest Evidence Date"], "23-11-2026")

    def test_historical_findings_are_retained_in_cumulative_payload(self):
        history = [{
            "problem_type": "Payroll forecasting gap",
            "description": "Old historical finding",
            "industry": "Industrial manufacturing",
            "source_name": "Prior report",
            "source_url": "https://example.com/old",
            "source_platform": "Web",
            "country": "Germany",
            "first_seen": "2026-11-02", "last_seen": "2026-11-09",
            "first_seen_week": "2026-11-02", "last_seen_week": "2026-11-09",
            "weeks_seen": ["2026-11-02", "2026-11-09"], "occurrences": 2,
        }]
        payloads = build_sheet_payloads([], [], history_records=history)
        self.assertEqual(len(payloads["Market Research"]), 2)
        history_row = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
        self.assertEqual(history_row["Source URL"], "https://example.com/old")
        self.assertNotIn("Weekly Status", history_row)
        self.assertNotIn("Occurrences", history_row)
        self.assertEqual(len(payloads["Source Register"]), 2)

    def test_findings_missing_source_metadata_get_register_rows_and_ids(self):
        findings = [{
            "problem_type": "Skills gap", "description": "Missing skills",
            "industry": "Manufacturing", "source_name": "Fallback article",
            "source_url": "https://example.com/fallback", "source_platform": "Web",
        }]
        payloads = build_sheet_payloads(findings, [])
        source_rows = payloads["Source Register"]
        self.assertEqual(len(source_rows), 2)
        source_row = dict(zip(source_rows[0], source_rows[1]))
        self.assertEqual(source_row["Source URL"], "https://example.com/fallback")
        self.assertTrue(source_row["Related Research IDs"])
        research_row = dict(zip(payloads["Market Research"][0], payloads["Market Research"][1]))
        self.assertTrue(research_row["Source ID"])
        self.assertEqual(research_row["Source ID"], source_row["Source ID"])

    def test_historical_source_title_uses_domain_not_generic_placeholder(self):
        history = [{
            "problem_type": "Worker shortage", "description": "Historical finding",
            "industry": "Manufacturing", "source_name": "",
            "source_url": "https://www.example.org/reports/workforce", "source_platform": "Web",
        }]
        payloads = build_sheet_payloads([], [], history_records=history)
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Source Title"], "Workforce")
        self.assertNotIn("Previously collected", row["Source Title"])

    def test_source_history_title_uses_domain_not_generic_placeholder(self):
        source_history = [{
            "source_url": "https://www.linkedin.com/posts/example-company-123",
            "source_title": "", "source_platform": "LinkedIn",
            "industry": "Manufacturing", "first_found_date": "2026-11-24",
        }]
        payloads = build_sheet_payloads([], [], source_history_records=source_history)
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Source Title"], "Example company")
        self.assertNotIn("Previously collected", row["Source Title"])

    def test_legacy_generic_source_title_is_cleaned_using_domain(self):
        self.assertEqual(
            _clean_source_title("Previously collected source", "https://www.example.com/a"),
            "A",
        )

    def test_source_register_populates_publisher_author_from_history(self):
        sources = [{
            "Source title": "Known article", "Source URL": "https://example.com/article",
            "Source platform": "Web", "Industry searched": "Manufacturing",
            "Publisher / Author": "",
        }]
        history = [{
            "source_url": "https://example.com/article", "source_title": "Known article",
            "source_platform": "Web", "industry": "Manufacturing",
            "publisher_author": "Example Publisher", "first_found_date": "2026-11-30",
        }]
        payloads = build_sheet_payloads([], sources, research_date="2026-11-30",
                                        source_history_records=history)
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Publisher / Author"], "Example Publisher")

    def test_source_history_backfills_industry_into_sheet_payload(self):
        url = "https://example.com/industry-backfill"
        history = [{
            "source_url": url, "source_title": "Workforce report",
            "industry": "Healthcare", "publication_date": "2026-11-20",
            "first_found_date": "2026-11-24",
        }]
        payloads = build_sheet_payloads([], [], source_history_records=history)
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Industry"], "Healthcare")
        self.assertEqual(row["Publication Date"], "20-11-2026")

    def test_legacy_register_metadata_is_preserved_and_history_fills_blanks(self):
        old_register = [
            ["Source ID", "Source Title", "Source URL", "Source Type",
             "Publisher / Author", "Industry", "Sub-industry", "Publication Date",
             "Access Date", "Related Research IDs"],
            ["SRC-1", "Existing source", "https://example.com/old", "Web",
             "Old Publisher", "Construction", "", "", "21-11-2026", ""],
            ["SRC-2", "Blank industry", "https://example.com/new", "Web",
             "", "", "", "", "22-11-2026", ""],
        ]
        history = [
            {"source_url": "https://example.com/old", "industry": "Manufacturing",
             "publication_date": "2026-11-19", "first_found_date": "2026-11-20"},
            {"source_url": "https://example.com/new", "industry": "Healthcare",
             "publication_date": "2026-11-18"},
        ]
        merged = merge_legacy_source_register_metadata(history, old_register)
        by_url = {row["source_url"]: row for row in merged}
        # Existing nonblank sheet industry wins; history fills its missing date.
        self.assertEqual(by_url["https://example.com/old"]["industry"], "Construction")
        self.assertEqual(by_url["https://example.com/old"]["publication_date"], "2026-11-19")
        # Blank legacy metadata is filled from the source history.
        self.assertEqual(by_url["https://example.com/new"]["industry"], "Healthcare")
        self.assertEqual(by_url["https://example.com/new"]["publication_date"], "2026-11-18")
        self.assertEqual(by_url["https://example.com/new"]["first_found_date"], "22-11-2026")

    def test_verified_source_history_title_and_publication_date_override_stale_current_row(self):
        url = "https://example.com/source-title-refresh"
        current_sources = [{
            "Source title": "Old discovery headline", "Source URL": url,
            "Source platform": "Web", "Industry searched": "Manufacturing",
        }]
        source_history = [{
            "source_url": url, "source_title": "Publisher's actual article title",
            "source_platform": "Web", "industry": "Manufacturing",
            "publication_date": "2026-11-20", "first_found_date": "2026-11-24",
        }]
        payloads = build_sheet_payloads(
            [], current_sources, research_date="2026-12-11",
            source_history_records=source_history,
        )
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Source Title"], "Publisher's actual article title")
        self.assertEqual(row["Publication Date"], "20-11-2026")

    def test_source_register_backfills_blank_industry_from_matching_source_history(self):
        url = "https://example.com/logistics-workforce-report"
        payloads = build_sheet_payloads(
            [], [{
                "Source title": "Logistics workforce report",
                "Source URL": url,
                "Source platform": "Web",
                "Industry searched": "",
            }],
            research_date="2026-12-11",
            source_history_records=[{
                "source_url": url,
                "source_title": "Logistics workforce report",
                "industry": "Logistics",
                "publication_date": "2026-11-20",
            }],
        )
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Industry"], "Logistics")
        self.assertEqual(row["Publication Date"], "20-11-2026")

    def test_source_register_backfills_blank_industry_from_unique_matching_findings(self):
        url = "https://example.com/aerospace-workforce-report"
        payloads = build_sheet_payloads(
            [{
                "source_name": "Aerospace workforce report",
                "source_url": url,
                "industry": "Aerospace manufacturing",
                "problem_type": "Skills shortage",
            }],
            [{
                "Source title": "Aerospace workforce report",
                "Source URL": url,
                "Source platform": "Web",
                "Industry searched": "",
            }],
        )
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Industry"], "Aerospace manufacturing")

    def test_source_register_flags_industry_when_no_evidence_supports_a_classification(self):
        url = "https://example.com/ambiguous-update"
        payloads = build_sheet_payloads(
            [], [{
                "Source title": "Company update",
                "Source URL": url,
                "Source platform": "Web",
                "Industry searched": "",
            }],
        )
        row = dict(zip(payloads["Source Register"][0], payloads["Source Register"][1]))
        self.assertEqual(row["Industry"], "Needs source review")

if __name__ == "__main__":
    unittest.main()
