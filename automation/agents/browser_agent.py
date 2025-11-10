from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from playwright.async_api import async_playwright, Browser, Page


def _detect_location_cues(text: str, location: str) -> Dict[str, Any]:
	"""
	Very lightweight heuristic: counts of location tokens within text.
	"""
	loc = location.lower()
	tokens = [tok.strip() for tok in re.split(r"[,\s]+", loc) if tok.strip()]
	counts: Dict[str, int] = {}
	lower_text = text.lower()
	for t in tokens:
		if not t or len(t) < 2:
			continue
		counts[t] = lower_text.count(t)
	return {
		"tokens": tokens,
		"counts": counts,
		"total_hits": sum(counts.values()),
	}


async def _gather_observation(page: Page, location: str, last_action_result: str = "", has_cookie_banner: bool = False) -> Dict[str, Any]:
	url = page.url
	title = await page.title()

	# Headings (H1/H2/H3)
	h_texts = []
	for sel in ["h1", "h2", "h3"]:
		locs = page.locator(sel)
		n = await locs.count()
		for i in range(min(n, 8)):
			try:
				h_texts.append((await locs.nth(i).inner_text(timeout=500)).strip())
			except Exception:
				continue

	# Sample nav links
	nav_texts = []
	try:
		nav_links = page.locator("nav a")
		n = await nav_links.count()
		for i in range(min(n, 12)):
			try:
				nav_texts.append((await nav_links.nth(i).inner_text(timeout=500)).strip())
			except Exception:
				continue
	except Exception:
		pass

	# Body text preview for cues
	body_text = ""
	try:
		body_el = page.locator("body")
		body_text = (await body_el.inner_text(timeout=1000))[:4000]
	except Exception:
		body_text = ""

	cues = _detect_location_cues(body_text, location)

	# Build a short preview with nearby context for a frequent token if any
	snippet_preview = ""
	if cues["total_hits"] > 0 and body_text:
		sample_tok = max(cues["counts"], key=lambda k: cues["counts"][k])
		idx = body_text.lower().find(sample_tok.lower())
		if idx >= 0:
			start = max(0, idx - 120)
			end = min(len(body_text), idx + 120)
			snippet_preview = body_text[start:end].strip()

	return {
		"url": url,
		"title": title,
		"top_headings": [t for t in h_texts if t],
		"nav_links_sample": [t for t in nav_texts if t],
		"location_cues": cues,
		"has_cookie_banner": has_cookie_banner,
		"snippet_preview": snippet_preview,
		"last_action_result": last_action_result,
	}


class OSBrowser:
	def __init__(self, headless: bool = True, default_timeout_ms: int = 8000, delay_ms: int = 200) -> None:
		self.headless = headless
		self.default_timeout_ms = default_timeout_ms
		self.delay_ms = delay_ms
		self._pw = None
		self._browser: Optional[Browser] = None
		self._page: Optional[Page] = None

	async def __aenter__(self) -> "OSBrowser":
		self._pw = await async_playwright().start()
		self._browser = await self._pw.chromium.launch(headless=self.headless)
		ctx = await self._browser.new_context(viewport={"width": 1360, "height": 900})
		self._page = await ctx.new_page()
		self._page.set_default_timeout(self.default_timeout_ms)
		return self

	async def __aexit__(self, exc_type, exc, tb) -> None:
		try:
			if self._browser:
				await self._browser.close()
		finally:
			if self._pw:
				await self._pw.stop()

	@property
	def page(self) -> Page:
		assert self._page is not None
		return self._page

	async def delay(self) -> None:
		if self.delay_ms > 0:
			await asyncio.sleep(self.delay_ms / 1000.0)

	# Actions
	async def goto(self, url: str) -> str:
		try:
			await self.page.goto(url, wait_until="domcontentloaded")
			await self.delay()
			return "navigated"
		except Exception as e:
			return f"error: {e}"

	# removed goto_href_by_text (use find_links -> goto instead)

	async def find_links(self, text: str, max_results: int = 20) -> List[Dict[str, Any]]:
		"""
		Return candidate links related to the provided text with basic context.
		Each item: {href, text, aria_label, role, title, context}
		"""
		try:
			script = """
			(text) => {
			  function getText(node) {
			    try { return (node.innerText || node.textContent || "").trim(); } catch { return ""; }
			  }
			  function contains(node, txt) {
			    const t = getText(node).toLowerCase();
			    return t.includes((txt || "").toLowerCase());
			  }
			  const out = [];
			  const anchors = Array.from(document.querySelectorAll('a'));
			  for (const a of anchors) {
			    const href = a.getAttribute('href') || "";
			    if (!href) continue;
			    const t = getText(a);
			    const aria = a.getAttribute('aria-label') || "";
			    const role = a.getAttribute('role') || "link";
			    const title = a.getAttribute('title') || "";
			    // 'text' is a soft filter; include candidates that either match or are in nearby context
			    let score = 0;
			    if (t.toLowerCase().includes((text || "").toLowerCase())) score += 2;
			    if (aria.toLowerCase().includes((text || "").toLowerCase())) score += 2;
			    // look at parent text for context
   			    const parentText = getText(a.parentElement || {});
			    if (parentText.toLowerCase().includes((text || "").toLowerCase())) score += 1;
			    // nearby headings
			    let ctx = "";
			    let p = a.parentElement;
			    for (let i=0; i<4 && p; i++) {
			      const hs = p.querySelectorAll ? p.querySelectorAll('h1,h2,h3,h4') : [];
			      if (hs && hs.length) {
			        ctx = getText(hs[0]).slice(0, 160);
			        break;
			      }
			      p = p.parentElement;
			    }
			    out.push({ href, text: t, aria_label: aria, role, title, context: ctx, score });
			  }
			  // sort by score desc then shorter text
			  out.sort((a,b) => (b.score - a.score) || (a.text.length - b.text.length));
			  const limit = 20;
			  const n = Math.min(out.length, limit);
			  return out.slice(0, n);
			}
			"""
			result = await self.page.evaluate(script, text)
			return result or []
		except Exception:
			return []

	async def click_text(self, text: str) -> str:
		try:
			# Prefer accessible role first
			loc = self.page.get_by_role("link", name=text, exact=False)
			if await loc.count() == 0:
				loc = self.page.get_by_role("button", name=text, exact=False)
			if await loc.count() == 0:
				# Fallback: any element containing the text
				loc = self.page.get_by_text(text, exact=False)

			target = loc.first

			# Ensure in view and stable
			try:
				await target.scroll_into_view_if_needed(timeout=self.default_timeout_ms)
			except Exception:
				pass
			try:
				await target.wait_for(state="visible", timeout=self.default_timeout_ms)
			except Exception:
				pass

			# Attempt normal click
			try:
				await target.click()
				await self.delay()
				return "clicked"
			except Exception:
				pass

			# Force click as a second attempt
			try:
				await target.click(force=True)
				await self.delay()
				return "clicked(force)"
			except Exception:
				pass

			# Programmatic click via JS (bypasses pointer interception)
			try:
				handle = await target.element_handle()
				if handle:
					await self.page.evaluate("(el) => el.click()", handle)
					await self.delay()
					return "clicked(js)"
			except Exception:
				pass

			# Fallback: resolve href and navigate directly if possible
			try:
				href = await target.get_attribute("href")
				if not href:
					# Try nearest/descendant anchor
					href = await self.page.evaluate(
						"(el) => { const a = el.closest('a[href]') || (el.querySelector && el.querySelector('a[href]')); return a ? a.getAttribute('href') : null; }",
						await target.element_handle(),
					)
				if href:
					from urllib.parse import urljoin as _uj
					target_url = _uj(self.page.url, href)
					await self.page.goto(target_url, wait_until="domcontentloaded")
					await self.delay()
					return f"navigated:{target_url}"
			except Exception:
				pass

			return "notfound: click_text_all_strategies_failed"
		except Exception as e:
			return f"notfound: {e}"

	async def click_selector(self, selector: str) -> str:
		try:
			await self.page.locator(selector).first.click()
			await self.delay()
			return "clicked"
		except Exception as e:
			return f"notfound: {e}"

	async def type(self, selector: str, text: str) -> str:
		try:
			await self.page.fill(selector, text)
			await self.delay()
			return "typed"
		except Exception as e:
			return f"notfound: {e}"

	async def scroll(self, count: int = 1) -> str:
		try:
			for _ in range(max(1, count)):
				await self.page.mouse.wheel(0, 800)
				await self.delay()
			return "scrolled"
		except Exception as e:
			return f"error: {e}"

	async def wait_for(self, selector: Optional[str] = None, timeout_ms: Optional[int] = None) -> str:
		try:
			if selector:
				await self.page.wait_for_selector(selector, state="visible", timeout=timeout_ms or self.default_timeout_ms)
			else:
				await asyncio.sleep((timeout_ms or 500) / 1000.0)
			return "waited"
		except Exception as e:
			return f"timeout: {e}"

	async def extract_text(self, selector: str = "body") -> str:
		try:
			loc = self.page.locator(selector)
			n = await loc.count()
			if n == 0:
				return ""
			# If multiple, concatenate the first few
			max_nodes = min(3, n)
			texts: List[str] = []
			for i in range(max_nodes):
				try:
					txt = await loc.nth(i).inner_text(timeout=1000)
					if txt:
						texts.append(txt)
				except Exception:
					continue
			return "\n\n".join(texts).strip()
		except Exception as e:
			return f""

	async def accept_cookies(self) -> str:
		candidates = [
			"text=/accept all/i",
			"text=/accept/i",
			"text=/agree/i",
			"text=/allow all/i",
			"text=/got it/i",
			"text=/okay/i",
			"text=/ok/i",
		]
		for sel in candidates:
			try:
				await self.page.locator(sel).first.click(timeout=800)
				await self.delay()
				return "accepted"
			except Exception:
				continue
		return "none"

	async def observe(self, location: str, last_action_result: str = "", has_cookie_banner: bool = False) -> Dict[str, Any]:
		return await _gather_observation(self.page, location, last_action_result, has_cookie_banner)


