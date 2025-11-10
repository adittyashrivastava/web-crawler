from __future__ import annotations

import asyncio
import re
from typing import Dict, List, Tuple
from urllib.parse import urljoin, urlparse

import httpx
from langchain_community.document_loaders import PlaywrightWebBaseLoader

from automation.utils.html_cleaner import clean_text


def _slugify_location(location: str) -> str:
	slug = re.sub(r"[^a-z0-9]+", "-", location.lower())
	return slug.strip("-")


def _dedupe_preserve_order(items: List[str]) -> List[str]:
	seen = set()
	out: List[str] = []
	for it in items:
		if it not in seen:
			seen.add(it)
			out.append(it)
	return out


def build_candidate_paths(location: str) -> List[str]:
	"""
	Common clinic path patterns to try opportunistically.
	"""
	loc_slug = _slugify_location(location)
	return [
		"/locations",
		"/location",
		"/offices",
		"/office",
		"/contact",
		"/contact-us",
		"/services",
		"/our-services",
		"/team",
		"/our-team",
		"/doctors",
		"/providers",
		"/insurance",
		"/about",
		# Location-specific guesses
		f"/locations/{loc_slug}",
		f"/office/{loc_slug}",
		f"/contact/{loc_slug}",
		f"/{loc_slug}",
	]


async def _is_url_ok(client: httpx.AsyncClient, url: str) -> bool:
	try:
		resp = await client.head(url, follow_redirects=True, timeout=10.0)
		if resp.status_code == 405:
			# Some sites disallow HEAD; try GET with small timeout
			resp = await client.get(url, follow_redirects=True, timeout=10.0)
		return 200 <= resp.status_code < 400
	except Exception:
		return False


async def discover_candidate_urls(base_url: str, location: str, max_urls: int = 12) -> List[str]:
	"""
	Heuristically build and validate a small set of promising URLs.
	"""
	parsed = urlparse(base_url)
	if not parsed.scheme:
		base_url = "https://" + base_url

	candidates = [base_url]
	for path in build_candidate_paths(location):
		candidates.append(urljoin(base_url, path))

	# Validate existence quickly
	ok_urls: List[str] = []
	async with httpx.AsyncClient() as client:
		results = await asyncio.gather(*[_is_url_ok(client, u) for u in candidates], return_exceptions=True)
	for u, ok in zip(candidates, results):
		if ok is True:
			ok_urls.append(u)

	return _dedupe_preserve_order(ok_urls)[:max_urls]


def load_pages_with_playwright(urls: List[str]) -> List[Dict[str, str]]:
	"""
	Use LangChain's Playwright loader to render and extract text content.
	Returns: list of {url, content} dicts.
	"""
	if not urls:
		return []

	loader = PlaywrightWebBaseLoader(
		urls,
		remove_selectors=[
			"script",
			"style",
			"noscript",
			"footer",
			"nav",
		],
		max_concurrency=3,
	)
	docs = loader.load()

	pages: List[Dict[str, str]] = []
	for d in docs:
		content = clean_text(d.page_content or "")
		if content and len(content) > 200:
			pages.append({"url": d.metadata.get("source", ""), "content": content})
	return pages


def chunk_text(text: str, max_chars: int = 8000, overlap: int = 500) -> List[str]:
	"""
	Character-based chunking with overlap to fit LLM context comfortably.
	"""
	chunks: List[str] = []
	start = 0
	n = len(text)
	while start < n:
		end = min(n, start + max_chars)
		chunks.append(text[start:end])
		if end == n:
			break
		start = end - overlap
		if start < 0:
			start = 0
	return chunks


