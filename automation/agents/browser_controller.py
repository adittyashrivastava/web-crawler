from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple
import re
from urllib.parse import urljoin

from anthropic import Anthropic
from automation.agents.browser_agent import OSBrowser
from automation.utils.anthropic_client import get_anthropic_client
from automation.utils.anthropic_client import ask_claude_json
from automation.utils.logger import trace


def _tools_schema() -> List[Dict[str, Any]]:
	return [
		{
			"name": "browser_action",
			"description": "Perform an action in the controlled browser.",
			"input_schema": {
				"type": "object",
				"properties": {
					"action": {
						"type": "string",
						"enum": [
							"goto",
							"find_links",
						],
					},
					"url": {"type": "string"},
					"selector": {"type": "string"},
					"text": {"type": "string"},
					"count": {"type": "integer"},
					"timeout_ms": {"type": "integer"},
				},
				"required": ["action"],
			},
		},
		{
			"name": "mark_relevant",
			"description": "Mark the current page as relevant and capture its text for aggregation.",
			"input_schema": {
				"type": "object",
				"properties": {
					"reason": {"type": "string"},
					"selector": {"type": "string", "description": "Optional CSS selector to scope extraction (default body)"},
				},
			},
		},
		{
			"name": "finish_exploration",
			"description": "Signal that the relevant page is reached or exploration should stop.",
			"input_schema": {
				"type": "object",
				"properties": {
					"reason": {"type": "string"},
					"ready_for_extraction": {"type": "boolean"},
				},
				"required": ["reason"],
			},
		},
	]


def _system_prompt(location: str, steps_limit: int) -> str:
	return f"""
You are an autonomous browsing controller. Goal: find the clinic page specific to the target location and prepare for structured extraction.

Target location: "{location}"

Operating rules:
- Choose one tool call per step to move closer to a location-specific page.
- Handle cookie banners if present.
- Only two actions are allowed: find_links("<city>") and goto(url).
- When navigating to a location page, call find_links("<city>") and then goto(chosen href) immediately.
- Avoid loops: do not revisit the same URL with the same content.
- Stop by calling finish_exploration when you reach the best location-specific page or exploration is exhausted.
- Keep steps within {steps_limit}.

When the location page appears, call finish_exploration with ready_for_extraction=true.
"""


def _json_action_prompt(observation: Dict[str, Any], location: str, steps_used: int, steps_limit: int) -> str:
	"""
	Fallback controller prompt that does NOT use tool-calling. The model must output a JSON object
	describing the next action.
	"""
	return f"""
You are a browsing planner. Goal: find location-specific details for the target location.

Target location: "{location}"
Steps: {steps_used}/{steps_limit}

Return STRICT JSON ONLY with this schema (no extra text):
{{
  "action": "find_links" | "goto" | "click_selector" | "type" | "scroll" | "wait_for" | "extract_text" | "accept_cookies" | "finish",
  "url": string | null,
  "selector": string | null,
  "text": string | null,
  "count": number | null,
  "timeout_ms": number | null,
  "mark_relevant": boolean,     // set true to capture this page for aggregation
			"reason": string               // brief reason for this action or finish
}}

Observation (concise):
{observation}

Choose the best next action. Prefer: find_links("<city>") -> choose href -> goto(url). Use clicks only for cookie banners or menu toggles. Use "finish" when you reach the location page or exploration is exhausted.
"""


async def _execute_action_no_tools(b: OSBrowser, action: Dict[str, Any]) -> str:
	act = (action.get("action") or "").strip()
	if act == "goto":
		return await b.goto(action.get("url") or "")
	if act == "find_links":
		# Discover candidates by text and immediately navigate to the best href
		query_text = (action.get("text") or "").strip()
		cands = await b.find_links(query_text or "")
		for c in cands:
			href = c.get("href")
			if href:
				return await b.goto(urljoin(b.page.url, href))
		return "notfound: find_links_no_candidates"
	if act == "click_text":
		# Map clicks to link discovery + goto for stability
		target_text = action.get("text") or ""
		cands = await b.find_links(target_text)
		for c in cands:
			href = c.get("href")
			if href:
				from urllib.parse import urljoin as _uj
				return await b.goto(_uj(b.page.url, href))
		# fall back to a best-effort click if no candidates found
		return await b.click_text(target_text)
	if act == "click_selector":
		sel = (action.get("selector") or "").strip()
		# Normalize :contains("...") -> find_links + goto
		m = re.search(r":contains\\((['\\\"])(.*?)\\1\\)", sel)
		if m:
			query_text = m.group(2)
			cands = await b.find_links(query_text)
			for c in cands:
				href = c.get("href")
				if href:
					return await b.goto(urljoin(b.page.url, href))
		# If selector targets anchors with href contains, try resolve via DOM and goto
		try:
			if "a[" in sel and "href" in sel:
				href = await b.page.eval_on_selector(sel, "(el) => el && el.getAttribute('href')")
				if href:
					return await b.goto(urljoin(b.page.url, href))
		except Exception:
			pass
		# Fallback to raw click
		return await b.click_selector(sel or "")
	if act == "type":
		return await b.type(action.get("selector") or "", action.get("text") or "")
	if act == "scroll":
		return await b.scroll(int(action.get("count") or 1))
	if act == "wait_for":
		return await b.wait_for(action.get("selector"), int(action.get("timeout_ms") or 800))
	if act == "extract_text":
		_body = await b.extract_text(action.get("selector") or "body")
		return f"extracted_text_len={len(_body)}"
	if act == "accept_cookies":
		return await b.accept_cookies()
	if act == "finish":
		return "finish"
	return f"unknown_action {act}"


async def run_osagent_no_tools(
	start_url: str,
	location: str,
	steps_limit: int,
	headless: bool,
	delay_ms: int,
	collect_subpages: bool,
	max_relevant_pages: int,
	model: str,
) -> Dict[str, Any]:
	"""
	Fallback OSAgent that does not rely on Anthropic tool-calling.
	It asks the model to output a JSON action, parses it, and executes via Playwright.
	"""
	last_result = ""
	has_cookie_banner = False
	visited: List[str] = []
	collected_pages: List[Dict[str, str]] = []
	page_text_snapshot = ""

	async with OSBrowser(headless=headless, default_timeout_ms=8000, delay_ms=delay_ms) as b:
		last_result = await b.goto(start_url)
		obs = await b.observe(location, last_result, has_cookie_banner)
		visited.append(obs["url"])

		for step in range(steps_limit):
			prompt = _json_action_prompt(obs, location, step + 1, steps_limit)
			resp = ask_claude_json(prompt, model=model)

			# If model outputs invalid JSON, resp may be {"_raw": "..."}; try again with a minimal wait
			action = resp if isinstance(resp, dict) else {}
			if "action" not in action:
				action = {"action": "finish", "reason": "Invalid JSON response; stopping."}

			# Optional mark relevant
			try:
				if action.get("mark_relevant") and collect_subpages and len(collected_pages) < max_relevant_pages:
					body = await b.extract_text(action.get("selector") or "body")
					if body and obs["url"] not in [p["url"] for p in collected_pages]:
						collected_pages.append({"url": obs["url"], "content": body})
			except Exception:
				pass

			result = await _execute_action_no_tools(b, action)
			if result == "finish":
				break

			# New observation
			obs = await b.observe(location, result, has_cookie_banner)
			if obs["url"] not in visited:
				visited.append(obs["url"])

			# Auto-capture heuristic
			try:
				if collect_subpages and len(collected_pages) < max_relevant_pages:
					total_hits = int(obs.get("location_cues", {}).get("total_hits", 0))
					if total_hits > 0 and obs["url"] not in [p["url"] for p in collected_pages]:
						body_auto = await b.extract_text("body")
						if body_auto and len(body_auto) > 200:
							collected_pages.append({"url": obs["url"], "content": body_auto})
			except Exception:
				pass

		# Final capture
		if not page_text_snapshot:
			try:
				page_text_snapshot = await b.extract_text("body")
			except Exception:
				page_text_snapshot = ""
		final_url = b.page.url
		if collect_subpages:
			if final_url not in [p["url"] for p in collected_pages] and page_text_snapshot:
				collected_pages.append({"url": final_url, "content": page_text_snapshot})

		return {
			"final_url": final_url,
			"final_title": (await b.page.title()),
			"page_text": page_text_snapshot,
			"visited": visited,
			"pages": collected_pages,
		}


async def run_osagent(
	start_url: str,
	location: str,
	steps_limit: int = 25,
	headless: bool = True,
	delay_ms: int = 200,
	collect_subpages: bool = True,
	max_relevant_pages: int = 5,
	model: str = "claude-4.5-haiku-latest",
) -> Dict[str, Any]:
	"""
	Run an autonomous browser loop controlled by Claude tool-calling.
	Returns summary including final_url and a list of captured pages for aggregation.
	"""
	client: Anthropic = get_anthropic_client()
	messages: List[Dict[str, Any]] = [
		{"role": "user", "content": [{"type": "text", "text": "Start browsing."}]}
	]

	system = _system_prompt(location, steps_limit)
	tools = _tools_schema()

	async with OSBrowser(headless=headless, default_timeout_ms=8000, delay_ms=delay_ms) as b:
		last_result = ""
		has_cookie_banner = False
		visited: List[str] = []
		page_text_snapshot = ""
		collected_pages: List[Dict[str, str]] = []

		# Initial goto
		last_result = await b.goto(start_url)
		obs = await b.observe(location, last_result, has_cookie_banner)
		visited.append(obs["url"])
		trace("osagent.step0.observe", {"obs": obs})
		messages.append({"role": "user", "content": [{"type": "text", "text": json.dumps(obs)[:12000]}]})

		for step in range(steps_limit):
			# SDK compatibility: prefer max_output_tokens; fallback to max_tokens; fallback to no system field (same model only)
			resp = None
			def _create_msg(kwargs):
				try:
					return client.messages.create(**kwargs)
				except TypeError:
					kwargs["max_tokens"] = kwargs.pop("max_output_tokens", kwargs.get("max_tokens", 1024))
					return client.messages.create(**kwargs)

			try:
				resp = _create_msg(
					dict(
						model=model,
						max_output_tokens=1024,
						temperature=0,
						system=system,
						tools=tools,
						messages=messages[-12:],
					)
				)
			except Exception:
				# Do not fallback; hard error for visibility
				raise

			tool_called = False
			finished = False
			assistant_text = ""

			# Persist assistant tool_use blocks to conversation for correct tool_result linkage
			try:
				if resp and getattr(resp, "content", None):
					messages.append({"role": "assistant", "content": resp.content})
			except Exception:
				pass

			for block in resp.content:
				if block.type == "tool_use":
					tool_called = True
					tool_name = block.name
					tool_input = block.input or {}
					trace("osagent.tool_use", {"name": tool_name, "input": tool_input})
					tool_result_text = ""
					try:
						if tool_name == "browser_action":
							act = tool_input.get("action")
							if act == "goto":
								tool_result_text = await b.goto(tool_input.get("url", ""))
							elif act == "find_links":
								query_text = tool_input.get("text", "") or ""
								cands = await b.find_links(query_text)
								tool_result_text = f"candidates={len(cands)}"
								# Auto-pick best candidate and navigate immediately if available
								if cands:
                                    # choose first candidate; could be improved with city-specific scoring
									href = cands[0].get("href")
									if href:
										target = urljoin(b.page.url, href)
										nav_res = await b.goto(target)
										tool_result_text = f"auto_goto:{target} ({nav_res}); candidates={len(cands)}"
							elif act == "type":
								tool_result_text = await b.type(tool_input.get("selector", ""), tool_input.get("text", ""))
							elif act == "scroll":
								tool_result_text = await b.scroll(int(tool_input.get("count", 1)))
							elif act == "wait_for":
								tool_result_text = await b.wait_for(tool_input.get("selector"), tool_input.get("timeout_ms"))
							elif act == "extract_text":
								body = await b.extract_text(tool_input.get("selector", "body"))
								page_text_snapshot = body or page_text_snapshot
								tool_result_text = f"extracted_text_len={len(body)}"
							elif act == "accept_cookies":
								res = await b.accept_cookies()
								has_cookie_banner = res == "accepted"
								tool_result_text = res
							else:
								tool_result_text = f"unknown_action {act}"
						elif tool_name == "mark_relevant":
							# Capture this page content for aggregation
							sel = tool_input.get("selector") or "body"
							body = await b.extract_text(sel)
							cur_url = b.page.url
							if body and (collect_subpages is True):
								if cur_url not in [p["url"] for p in collected_pages] and len(collected_pages) < max_relevant_pages:
									collected_pages.append({"url": cur_url, "content": body})
							tool_result_text = f"captured_len={len(body)}"
						elif tool_name == "finish_exploration":
							assistant_text = f"finish: {tool_input.get('reason', '')}"
							finished = True
							tool_result_text = "ack"
						else:
							tool_result_text = "unsupported_tool"
					except Exception as e:
						tool_result_text = f"error: {e}"

					# New observation after tool execution
					obs = await b.observe(location, tool_result_text, has_cookie_banner)
					if tool_name == "browser_action" and tool_input.get("action") == "find_links":
						try:
							# Attach candidates to observation for the LLM to choose
							obs["link_candidates"] = cands  # type: ignore[name-defined]
						except Exception:
							pass
					trace("osagent.post_tool_observe", {"result": tool_result_text, "obs": obs})
					# If URL changed, record; also capture body text opportunistically
					if obs["url"] not in visited:
						visited.append(obs["url"])
					if not page_text_snapshot:
						try:
							page_text_snapshot = await b.extract_text("body")
						except Exception:
							pass

					# Auto-capture heuristic: if location cues present and we haven't recorded this URL yet
					try:
						if collect_subpages and len(collected_pages) < max_relevant_pages:
							total_hits = int(obs.get("location_cues", {}).get("total_hits", 0))
							if total_hits > 0 and obs["url"] not in [p["url"] for p in collected_pages]:
								body_auto = await b.extract_text("body")
								if body_auto and len(body_auto) > 200:
									collected_pages.append({"url": obs["url"], "content": body_auto})
					except Exception:
						pass

					# Append tool_result and observation to conversation
					messages.append(
						{
							"role": "user",
							"content": [
								{
									"type": "tool_result",
									"tool_use_id": block.id,
									"content": json.dumps({"obs": obs})[:12000],
								}
							],
						}
					)

				elif block.type == "text":
					assistant_text += block.text or ""
					trace("osagent.assistant_text", {"text": (block.text or "")[:600]})

			# If assistant didn't call a tool, error fast (tools are required)
			if finished:
				break
			if not tool_called:
				raise RuntimeError("Model did not call a tool. Tools-only mode is enforced.")

		# Final snapshot
		if not page_text_snapshot:
			try:
				page_text_snapshot = await b.extract_text("body")
			except Exception:
				page_text_snapshot = ""

		# Ensure at least the final page is captured in pages list
		final_url = b.page.url
		if collect_subpages:
			if final_url not in [p["url"] for p in collected_pages] and page_text_snapshot:
				collected_pages.append({"url": final_url, "content": page_text_snapshot})

		return {
			"final_url": b.page.url,
			"final_title": (await b.page.title()),
			"page_text": page_text_snapshot,
			"visited": visited,
			"pages": collected_pages,
		}


