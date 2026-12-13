import re
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "weekly-research.yml"


def _job_block(workflow, job_name):
    header = re.search(rf"(?m)^  {re.escape(job_name)}:\s*$", workflow)
    if header is None:
        return ""
    start = header.end()
    next_job = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", workflow[start:])
    end = start + next_job.start() if next_job else len(workflow)
    return workflow[start:end]


class WeeklyWorkflowSafetyTests(unittest.TestCase):
    def test_workflow_actions_are_pinned_to_full_commit_shas(self):
        for workflow_path in (
            ROOT / ".github" / "workflows" / "tests.yml",
            WORKFLOW_PATH,
        ):
            workflow = workflow_path.read_text(encoding="utf-8")
            for action in ("actions/checkout", "actions/setup-python"):
                refs = re.findall(rf"uses: {re.escape(action)}@([^\s#]+)", workflow)
                self.assertTrue(refs, f"{action} must be used in {workflow_path.name}")
                for ref in refs:
                    self.assertRegex(
                        ref,
                        r"^[0-9a-f]{40}$",
                        f"{action} must be pinned to a full commit SHA, got {ref!r}",
                    )

    def test_tests_job_is_read_only_and_does_not_persist_checkout_credentials(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        tests_job = _job_block(workflow, "tests")
        self.assertTrue(tests_job, "weekly-research workflow must include a tests job")
        self.assertIn("    if: github.ref == 'refs/heads/main'", tests_job,
                      "preflight job must not run from non-main manual dispatches")
        self.assertIn("    permissions:", tests_job)
        self.assertIn("      contents: read", tests_job)
        self.assertIn("          persist-credentials: false", tests_job)
        checkout_block = tests_job.split("      - uses: actions/checkout@", 1)[1].split(
            "      - uses: actions/setup-python@", 1
        )[0]
        self.assertIn("          ref: main", checkout_block,
                      "preflight job must test the same main branch the research job checks out")

    def test_research_job_is_gated_by_tests_and_write_permission_is_scoped(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        self.assertTrue(research_job, "weekly-research job is missing")
        self.assertIn("    if: github.ref == 'refs/heads/main'", research_job,
                      "research job must be limited to main")
        self.assertIn("    needs: tests", research_job)
        self.assertIn("    permissions:", research_job)
        self.assertIn("      contents: write", research_job)
        self.assertIn("      pull-requests: write", research_job)
        self.assertEqual(workflow.count("      contents: write"), 1,
                         "contents: write must be granted only to the publishing research job")

    def test_research_and_sheet_publish_steps_do_not_expose_github_write_token(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        checkout_block = research_job.split("      - uses: actions/checkout@", 1)[1].split(
            "      - uses: actions/setup-python@", 1
        )[0]
        self.assertIn("ref: main", checkout_block)
        self.assertIn("persist-credentials: false", checkout_block,
                      "research checkout must not persist write credentials")

        research_step = research_job.split(
            "      - name: Run research and generate history", 1
        )[1].split("      - name: Validate generated history files", 1)[0]
        self.assertNotIn("GH_TOKEN", research_step, "write token must not be available during research")
        self.assertNotIn("GOOGLE_SHEET_ID", research_step,
                         "sheet credentials must not be exposed during discovery/extraction")
        self.assertNotIn("GOOGLE_SERVICE_ACCOUNT_JSON", research_step)
        self.assertNotIn("--publish-google-sheets", research_step,
                         "research generation must not publish before generated-history checks")

        sheet_step = research_job.split(
            "      - name: Publish validated research to Google Sheets", 1
        )[1].split("      - name: Publish updated research history to a reviewable branch", 1)[0]
        self.assertIn("GOOGLE_SHEET_ID: " + "$" + "{{ secrets.GOOGLE_SHEET_ID }}", sheet_step)
        self.assertIn("GOOGLE_SERVICE_ACCOUNT_JSON: " + "$" + "{{ secrets.GOOGLE_SERVICE_ACCOUNT_JSON }}", sheet_step)
        self.assertNotIn("GH_TOKEN", sheet_step)
        self.assertIn("python -m workforce_intelligence.sheet_publisher", sheet_step)

        push_step = research_job.split(
            "      - name: Publish updated research history to a reviewable branch", 1
        )[1]
        self.assertIn("GH_TOKEN: " + "$" + "{{ secrets.GITHUB_TOKEN }}", push_step)
        self.assertIn("EXPECTED_AUTOMATION_SHA", push_step)
        self.assertIn('remote_sha="$EXPECTED_AUTOMATION_SHA"', push_step)
        self.assertIn("git -c credential.helper=", push_step)
        self.assertIn("--force-with-lease", push_step)
        self.assertIn("refs/heads/", push_step)
        self.assertIn("gh pr create --draft", push_step)
        self.assertNotIn("HEAD:main", push_step)
        self.assertIn("credential_helper", push_step)
        self.assertIn("rm -f", push_step)
        self.assertEqual(push_step.count("\n          EOF\n"), 2,
                       "bash heredoc delimiters must be unindented")

    def test_generated_history_is_validated_and_tested_before_sheet_and_history_publish(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        validate_step = "      - name: Validate generated history files"
        test_step = "      - name: Run regression tests against generated history"
        sheet_step = "      - name: Publish validated research to Google Sheets"
        history_step = "      - name: Publish updated research history to a reviewable branch"
        for marker in (validate_step, test_step, sheet_step, history_step):
            self.assertIn(marker, research_job)
        validation_index = research_job.index(validate_step)
        tests_index = research_job.index(test_step)
        sheet_index = research_job.index(sheet_step)
        history_index = research_job.index(history_step)
        self.assertLess(validation_index, tests_index)
        self.assertLess(tests_index, sheet_index,
                       "Google Sheets publishing must wait until generated-history regression tests pass")
        self.assertLess(sheet_index, history_index)

        self.assertIn("json.loads(line)", research_job)
        self.assertIn("record must be a JSON object", research_job)

    def test_cumulative_history_is_restored_before_research_and_only_new_changes_publish(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        restore_step = research_job.split(
            "      - name: Restore cumulative research history from automation branch", 1
        )[1].split("      - name: Run research and generate history", 1)[0]
        self.assertIn("git ls-remote origin", restore_step)
        self.assertIn("git fetch --no-tags origin", restore_step)
        self.assertIn("git rev-parse FETCH_HEAD", restore_step)
        self.assertIn("git show", restore_step)
        self.assertIn("data/findings_history.jsonl", restore_step)
        self.assertIn("data/source_history.jsonl", restore_step)
        self.assertIn("automation_sha=", restore_step)
        self.assertIn("findings_sha", restore_step)
        self.assertIn("sources_sha", restore_step)
        publish_step = research_job.split(
            "      - name: Publish updated research history to a reviewable branch", 1
        )[1]
        self.assertIn("BASE_FINDINGS_SHA", publish_step)
        self.assertIn("BASE_SOURCES_SHA", publish_step)
        self.assertIn("No new history changes compared with the existing automation branch", publish_step)

    def test_ci_workflow_is_read_only_and_does_not_persist_checkout_credentials(self):
        workflow_path = ROOT / ".github" / "workflows" / "tests.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        header = workflow.split("jobs:", 1)[0]
        self.assertIn("permissions:", header)
        self.assertIn("contents: read", header)
        self.assertNotIn("contents: write", workflow)
        tests_job = _job_block(workflow, "tests")
        self.assertTrue(tests_job, "CI workflow must include a tests job")
        checkout_block = tests_job.split("      - uses: actions/checkout@", 1)[1].split(
            "      - uses: actions/setup-python@", 1
        )[0]
        self.assertIn("persist-credentials: false", checkout_block)

    def test_workflow_has_no_top_level_write_permission(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        header = workflow.split("jobs:", 1)[0]
        self.assertNotIn("permissions:", header)


    def test_publisher_metadata_refresh_runs_before_validation_and_sheet_publish(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        refresh_step = "      - name: Refresh source titles and publication dates from publisher pages"
        validate_step = "      - name: Validate generated history files"
        sheet_step = "      - name: Publish validated research to Google Sheets"
        self.assertIn(refresh_step, research_job)
        self.assertIn("python -m workforce_intelligence.source_metadata_backfill", research_job)
        self.assertIn("--max-attempts 151", research_job)
        self.assertLess(research_job.index(refresh_step), research_job.index(validate_step))
        self.assertLess(research_job.index(refresh_step), research_job.index(sheet_step))
        self.assertIn("    timeout-minutes: 120", research_job)

    def test_research_workflow_passes_optional_tavily_secret_without_requiring_it(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        research_job = _job_block(workflow, "weekly-research")
        research_step = research_job.split(
            "      - name: Run research and generate history", 1
        )[1].split("      - name: Refresh source titles and publication dates from publisher pages", 1)[0]
        self.assertIn("TAVILY_API_KEY: " + "$" + "{{ secrets.TAVILY_API_KEY }}", research_step)
        required_secret_check = research_step.split("for SECRET_NAME in ", 1)[1].split(";", 1)[0]
        self.assertEqual(required_secret_check.strip(), "GEMINI_API_KEY",
                         "Tavily must remain optional; only Gemini is required for research")
        self.assertIn("python -m workforce_intelligence.source_metadata_backfill", workflow)

    def test_source_register_backfill_is_manual_and_runs_once_when_enabled_on_main(self):
        workflow_path = ROOT / ".github" / "workflows" / "source-register-backfill.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        header = workflow.split("jobs:", 1)[0]
        self.assertIn("  workflow_dispatch:", header)
        self.assertIn("  push:", header)
        self.assertIn("      - main", header)
        self.assertIn('      - ".github/workflows/source-register-backfill.yml"', header)
        self.assertIn("GOOGLE_SHEET_ID: " + "$" + "{{ secrets.GOOGLE_SHEET_ID }}", workflow)
        self.assertIn("GOOGLE_SERVICE_ACCOUNT_JSON: " + "$" + "{{ secrets.GOOGLE_SERVICE_ACCOUNT_JSON }}", workflow)

    def test_source_register_backfill_persists_refreshed_metadata_to_weekly_history(self):
        workflow_path = ROOT / ".github" / "workflows" / "source-register-backfill.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        publish_job = _job_block(workflow, "publish")
        validate_job = _job_block(workflow, "validate")
        self.assertNotIn("contents: write", validate_job)
        self.assertIn("persist-credentials: false", validate_job)
        self.assertIn("contents: write", publish_job)
        self.assertIn("persist-credentials: true", publish_job)
        self.assertIn("Restore cumulative research history", publish_job)
        self.assertIn("Reconcile and persist refreshed metadata safely", publish_job)
        self.assertIn("git fetch --no-tags origin", publish_job)
        self.assertIn("git reset --hard FETCH_HEAD", publish_job)
        self.assertIn("for attempt in 1 2 3 4 5", publish_job)
        self.assertIn("git push origin", publish_job)
        self.assertNotIn("--force", publish_job)
        self.assertIn("weekly-workforce-research", workflow)
        self.assertLess(
            publish_job.index("Refresh source metadata from publisher pages"),
            publish_job.index("Reconcile and persist refreshed metadata safely"),
        )

if __name__ == "__main__":
    unittest.main()
