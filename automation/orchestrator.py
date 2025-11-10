import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import List, Dict

from dotenv import load_dotenv

from automation.agents.extractor import extract_from_pages
from automation.utils.logger import set_trace_enabled, trace


def ensure_outputs_dir() -> Path:
	root = Path(__file__).resolve().parents[1]
	out_dir = root / "outputs"
	out_dir.mkdir(parents=True, exist_ok=True)
	return out_dir


def slugify(text: str) -> str:
	import re
	return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def main() -> None:
	load_dotenv()  # load .env for ANTHROPIC_API_KEY

	parser = argparse.ArgumentParser(description="Clinic site crawler + extractor (LangChain + Playwright + Claude).")
	parser.add_argument("--url", required=True, help="Clinic website URL (homepage).")
	parser.add_argument("--location", required=True, help="Target location (e.g., 'Austin, TX').")
	parser.add_argument("--mode", choices=["loader", "osagent"], default="loader", help="Crawl mode.")
	parser.add_argument("--max_urls", type=int, default=10, help="Max candidate URLs to consider (loader mode).")
	parser.add_argument("--steps", type=int, default=10, help="Step budget for OSAgent mode.")
	parser.add_argument("--headless", type=str, default="true", help="Headless browser (true/false) in OSAgent mode.")
	parser.add_argument("--delay_ms", type=int, default=200, help="Delay between actions in OSAgent mode.")
	parser.add_argument("--collect_subpages", type=str, default="true", help="Collect relevant subpages in OSAgent mode.")
	parser.add_argument("--max_relevant_pages", type=int, default=5, help="Max relevant pages to aggregate in OSAgent mode.")
	parser.add_argument("--model", type=str, default="claude-sonnet-4-20250514", help="Anthropic model to use in OSAgent mode.")
	parser.add_argument("--trace", type=str, default="true", help="Enable verbose trace logging (true/false).")
	args = parser.parse_args()

	url = args.url.strip()
	location = args.location.strip()
	mode = args.mode
	trace_enabled = str(args.trace).lower() != "false"
	set_trace_enabled(trace_enabled)

	if mode == "loader":
		# Lazy-import loader dependencies to avoid ImportError in OSAgent-only runs
		from automation.agents.crawler import discover_candidate_urls, load_pages_with_playwright

		max_urls = args.max_urls
		print(f"[info] [loader] Discovering candidate URLs for {url!r} and location {location!r} ...")
		candidate_urls: List[str] = asyncio.run(discover_candidate_urls(url, location, max_urls=max_urls))
		if not candidate_urls:
			raise SystemExit("No reachable candidate URLs were found.")
		print(f"[info] Candidate URLs ({len(candidate_urls)}):")
		for u in candidate_urls:
			print(f"  - {u}")

		print("[info] Loading pages with Playwright (dynamic rendering via LangChain loader)...")
		pages: List[Dict[str, str]] = load_pages_with_playwright(candidate_urls)
		if not pages:
			raise SystemExit("No page content could be loaded.")
		print(f"[info] Loaded {len(pages)} page(s)")
		if trace_enabled:
			trace("loader.pages", {"count": len(pages)})
	else:
		from automation.agents.browser_controller import run_osagent
		headless = str(args.headless).lower() != "false"
		collect_subpages = str(args.collect_subpages).lower() != "false"
		max_relevant = int(args.max_relevant_pages)
		print(f"[info] [osagent] Starting autonomous browsing (steps={args.steps}, headless={headless}, collect_subpages={collect_subpages}, max_pages={max_relevant}, model={args.model})...")
		final = asyncio.run(
			run_osagent(
				url,
				location,
				steps_limit=args.steps,
				headless=headless,
				delay_ms=args.delay_ms,
				collect_subpages=collect_subpages,
				max_relevant_pages=max_relevant,
				model=args.model,
			)
		)
		# Use collected pages if present; else fall back to final page
		if trace_enabled:
			trace("osagent.visited", {"count": len(final.get("visited") or []), "visited": final.get("visited")})
			trace("osagent.collected_pages", {"count": len(final.get("pages") or [])})
		collected = final.get("pages") or []
		if collected:
			pages = collected
		else:
			pages = [{
				"url": final.get("final_url", url),
				"content": final.get("page_text", ""),
			}]
			if not pages[0]["content"]:
				raise SystemExit("OSAgent did not obtain page content.")

	print("[info] Extracting structured clinic info with Claude (JSON-mode)...")
	clinic = extract_from_pages(pages, location=location, enable_trace=trace_enabled)

	out_dir = ensure_outputs_dir()
	domain = url.split("//")[-1].split("/")[0]
	out_name = f"{slugify(domain)}-{slugify(location)}.json"
	out_path = out_dir / out_name
	with out_path.open("w", encoding="utf-8") as f:
		json.dump(clinic.to_dict(), f, indent=2, ensure_ascii=False)

	print(f"[done] Wrote {out_path}")


if __name__ == "__main__":
	main()


