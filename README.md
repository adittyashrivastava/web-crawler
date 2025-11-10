## Web Crawler with LangChain + Playwright + Anthropic (Claude)

This project crawls a dental clinic website and extracts location-specific details using:
- LangChain browser tools (Playwright loader) for dynamic page rendering
- Anthropic Claude (JSON-mode) for robust information extraction and light verification

### What you need to provide
- Python 3.10+ on macOS (Intel or Apple Silicon)
- `.env` in the repo root with:

```
ANTHROPIC_API_KEY=your_key_here
```

### One-time setup

```bash
cd /Users/profacct/Documents/web-crawler
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium
```

Notes:
- If corporate proxy is required, export proxy env vars before installs.
- If a site uses aggressive bot protection, you may need residential proxies or to run non-headless locally.

### Run

```bash
source .venv/bin/activate
# Deterministic loader mode (LangChain Playwright loader + heuristic discovery)
python -m automation.orchestrator --url "https://example-dental.com" --location "Austin, TX" --mode loader

# Autonomous OSAgent mode (Claude tool-calling + Playwright actions) with aggregation
python -m automation.orchestrator --url "https://example-dental.com" --location "Austin, TX" \
  --mode osagent --steps 25 --headless true --collect_subpages true --max_relevant_pages 5
```

Outputs:
- Writes a JSON file to `outputs/<domain>-<location_slug>.json` with extracted fields and sources.

### Project layout

```
automation/
  orchestrator.py          # CLI entry
  agents/
    crawler.py             # Playwright-powered loader + URL discovery
    browser_agent.py       # Playwright action executor (goto/click/type/scroll/extract)
    browser_controller.py  # Claude tool-calling controller loop (with page aggregation)
    extractor.py           # Anthropic JSON-mode extraction + aggregation
  models/
    clinic_info.py         # Data model
  utils/
    anthropic_client.py    # Thin Anthropic wrapper
    html_cleaner.py        # Normalize/clean text
```

### Customization
- Add/adjust candidate URL patterns in `automation/agents/crawler.py` (e.g., `/our-team`, `/insurance`).
- Tune the extraction schema/prompt in `automation/agents/extractor.py` (add fields, constraints).
- If you need active browsing (clicks, forms), we can extend this to LangChain Playwright action tools.

### Troubleshooting
- If pages return empty: confirm `playwright install chromium` ran successfully; try non-headless mode.
- Slow/blocked: add delays, rotate user agents, or configure proxies.
- Rate limits: adjust `max_output_tokens`, chunk size, and concurrency in `extractor.py`.


