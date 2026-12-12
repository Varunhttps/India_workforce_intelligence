# Global Workforce Intelligence Agent

A global public-source research agent that identifies and classifies reported workforce problems. Manufacturing is the primary research focus; users can also explore other industries or run an all-industry scan. The agent identifies problems and does not generate solutions.

## Research modes
- **Manufacturing Research** (default): automotive, electronics, semiconductors, machinery, chemicals, pharmaceuticals, food and beverage, textiles, metals and aerospace manufacturing.
- **Explore Other Industries**: construction, healthcare, IT, logistics, retail, hospitality, education, energy, agriculture and financial services.
- **All Industries**: both groups.

## Pipeline
1. Discover candidate public sources using GDELT and Google News RSS, with optional Tavily search as a third provider. Provider results are URL-deduplicated; all candidates still require publisher-page collection and evidence checks.
2. Collect accessible HTML and PDF documents with public-network URL checks, redirect limits and download-size caps.
3. Extract reported workforce problems using Gemini.
4. Require a verbatim source excerpt for every accepted finding; the excerpt is checked against collected text and is not exported as an Evidence column.
5. Classify source domains using transparent heuristics; these labels are prioritization hints, not endorsements.
6. Update a persistent JSONL history so findings can be compared across weekly runs and generate the Excel workbook.
7. Publish the manager-facing report to one persistent Google spreadsheet when requested.

Search-result dates are stored separately from publication dates stated in source material. Search country is not treated as proof of actual finding geography. Findings still need human review before external circulation.

## Google Sheets setup

The weekly workflow writes into the same Google spreadsheet on every run; it clears and refreshes the report tabs rather than creating a new spreadsheet each week.

1. Create a Google Cloud project and enable the **Google Sheets API**.
2. Create a service account and generate a JSON key.
3. Create one Google spreadsheet and copy its spreadsheet ID from its URL (the text between `/d/` and `/edit`).
4. Share that spreadsheet with the service account's email address and grant **Editor** access.
5. Add these GitHub repository Actions secrets under **Settings → Secrets and variables → Actions**:
   - `GOOGLE_SHEET_ID`: spreadsheet ID from the Google Sheets URL.
   - `GOOGLE_SERVICE_ACCOUNT_JSON`: complete JSON key contents (keep it secret; never commit it).
   - `GEMINI_API_KEY` remains required.
   - `TAVILY_API_KEY` is optional. When configured, Tavily contributes up to two reserved candidate slots per industry/country query alongside GDELT and Google News RSS. If it is absent or unavailable, the keyless providers continue normally. Never commit the key.

The persistent Google spreadsheet refreshes these five tabs:
- **Source Register**
- **Market Research**
- **Market Insights & Trends**
- **Product Feature Opportunities**
- **Weekly Trends**

The Google Sheet's **Source Register** tracks source ID, title, direct URL, source type, publisher/author, industry, publication date, access date and related research IDs. The Excel export's Source Register also includes source assessment fields. Publisher / Author is left blank unless source metadata explicitly identifies it.

The Excel workbook contains seven tabs: Run Overview, Workforce Findings, New Findings, Recurring Findings, Weekly Trends, Source Register and Research Summary.

## Weekly comparison signals

**Weekly Trends** aggregates findings by industry and workforce-problem category. **Weeks Seen** is a numeric count of distinct ISO weeks observed in the cumulative research history, and the tab also shows supporting source counts and latest evidence date. The connected dashboard loads Weekly Trends for internal manager-action logic but no longer displays a separate Weekly Trends table.

Source/country growth is only a signal of research coverage expansion, not proof that a workforce problem worsened. A finding not observed in the latest scan is not marked resolved. Opportunity mappings are suggestions for review, not approved product commitments.

## Weekly automation

GitHub Actions runs every Monday at 06:00 UTC (11:30 India Standard Time). Manual runs support all three research modes. The workflow runs the regression suite before research; research is skipped if tests fail. Research generates the workbook and cumulative JSONL history without spreadsheet credentials. The generated history is validated and the regression suite is rerun; only then does a separate publishing step receive Google Sheets credentials and refresh the spreadsheet. The publisher rejects malformed/non-object JSONL, empty histories, or source records without URLs to avoid accidentally clearing a populated spreadsheet. The research/extraction step never receives Google Sheets credentials. If publishing credentials or spreadsheet access are missing, the run fails visibly rather than silently reporting success.

## Local setup and tests

Python 3.11+ recommended. Streamlit 1.42+ is required for the authentication APIs used by the dashboard.

```bash
pip install -r requirements.txt
export GEMINI_API_KEY="your-key"
export GOOGLE_SHEET_ID="your-spreadsheet-id"
export GOOGLE_SERVICE_ACCOUNT_JSON='{"type":"service_account", ...}'
PYTHONPATH=src python -m unittest discover -s tests -v
PYTHONPATH=src python main.py --mode manufacturing --max-sources-per-industry 3 --publish-google-sheets
```

Available modes: `manufacturing`, `other_industries`, `all_industries`.

## Current limitations

- GDELT, Google News RSS and optional Tavily results are candidates, not endorsements or independently verified sources. Tavily snippets are discovery metadata only and are never treated as evidence; publisher pages must still be collected and checked. Results are deduplicated by URL across providers, and keyless providers continue when Tavily is not configured or unavailable.
- Verbatim quote matching confirms that a supporting excerpt exists in the collected text; it does not prove that the model's full interpretation is correct.
- Geography validation is conservative but still needs human review for ambiguous references and regional attribution.
- History identifies recurring records using text, industry, country and source URL; it does not establish that a workforce problem has been resolved when it disappears from later searches.
- Research coverage depends on GDELT indexing, Google News RSS availability, source accessibility and the selected candidate-source cap.
- Human review remains required before presenting findings as confirmed facts to management.

## LinkedIn source handling

LinkedIn is a discovery channel inside the existing pipeline, not a separate agent. The agent uses search-engine indexing to discover public LinkedIn post/article URLs and only attempts ordinary public-page collection; it does not scrape logged-in content, profiles, contact details or private data. Access restrictions or login walls are recorded as collection failures. Every accepted LinkedIn finding carries `source_platform=LinkedIn` and the original direct LinkedIn `source_url`; the pipeline attaches attribution from source metadata rather than asking the language model to reproduce it. Findings remain candidates requiring human review.

## Private dashboard access

The connected dashboard always requires Streamlit Google OIDC sign-in and an explicit email allowlist; there is no environment-variable authentication bypass. For local presentations without OAuth or Google Sheets credentials, use the separate read-only offline demo: `streamlit run frontend/demo.py`. For hosted deployment, configure the `.streamlit/secrets.toml` values from `.streamlit/secrets.toml.example` and replace the empty/placeholder allowlist with invited users. Never commit real secrets.

The dashboard is private to approved email addresses. Authentication verifies identity; the `ALLOWED_EMAILS` list authorizes access. Remove an email from the allowlist to revoke dashboard access.

## Streamlit frontend

Run the frontend locally from the repository root:

```bash
pip install -r requirements.txt
streamlit run frontend/app.py
```

Configure Streamlit secrets (or environment variables) for `GOOGLE_SHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON` to read all five workbook tabs. Four tabs are displayed in the dashboard; Weekly Trends is loaded internally. To enable the **Start Research** control, also configure `GITHUB_TOKEN` with permission to dispatch repository Actions workflows. Do not commit these credentials. The control currently supports the existing research scopes (Manufacturing, Other Industries, All Industries), optional comma-separated country filters (blank means global) and the source cap per industry. Multiple countries trigger separate targeted discovery searches; extracted country attribution is still accepted only when explicitly supported by the source text. Discovery uses GDELT and Google News RSS; configure the optional `TAVILY_API_KEY` repository secret to add Tavily as a third deduplicated provider.

The dashboard supports a global industry filter across tables and summary metrics, displays distinct problem counts by industry when unfiltered, and links to the full spreadsheet. Research findings and generated opportunity mappings are candidates for human review, not verified market conclusions or approved Nexplan product commitments.

## Manager Action Intelligence

The connected dashboard and offline demo surface ranked investigation suggestions from workforce research, including recommended next steps, supporting evidence links and rationale. These are decision-support candidates, not approved actions or verified shortage assessments. Product-feature opportunity mappings remain in the workbook; the separate Opportunity Priorities dashboard section has been removed.

## Weekly research changes

The connected dashboard shows new, recurring and not-observed-this-week findings in separate weekly-change views. Its manager-action layer also consumes the internal Weekly Trends data. These are research coverage signals—not proof of workforce problem severity. See [`docs/signal_momentum.md`](docs/signal_momentum.md) for methodology and caveats.

## Evidence integrity & traceability

The connected dashboard cross-checks Research IDs, Source IDs, research/source URLs, Source Register links and opportunity references across the workbook. It flags missing or invalid URLs, duplicate IDs, unregistered sources, mismatched links and unknown research references. Source Register entries with no related research IDs are informational. URL matching normalizes scheme/host, trailing slashes, fragments and common tracking parameters; displayed source links are not rewritten. The audit checks record consistency only—it does not validate source accuracy, article interpretation or the severity of workforce claims. Details are capped at 50 rows.

## Deployment readiness

Use the [deployment readiness checklist](docs/deployment_checklist.md) and [demo walkthrough](docs/demo_walkthrough.md) before hosting or inviting users.
