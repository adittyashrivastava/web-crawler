from __future__ import annotations

import json
from typing import Dict, List, Tuple

from automation.models.clinic_info import ClinicInfo
from automation.utils.anthropic_client import ask_claude_json
from automation.utils.logger import trace


EXTRACTION_INSTRUCTIONS = """
You are a precise information extraction agent. Your job is to extract ONLY location-specific clinic details for the target location.

Rules:
- Use information ONLY if it clearly corresponds to the target location (exact match or unmistakable reference).
- If a field is not present for the target location, set it to null.
- Prefer structured text (tables, labeled sections) over marketing prose. Ignore generic brand marketing that is not tied to the specific location.
- Return clean, normalized values. Phone numbers as digits with punctuation preserved (e.g., (555) 123-4567).
- Include a "confidence" value from 0.0 to 1.0 reflecting how certain you are that the data matches the target location.

Output strict JSON with this schema:
{{
  "practice_name": string | null,
  "city": string | null,
  "state": string | null,   // Prefer 2-letter US state code if available
  "full_address": string | null,
  "phone_number": string | null,
  "emergency_phone_number": string | null,
  "confidence": number
}}
"""


def _build_prompt(page_text: str, location: str, page_url: str) -> str:
	return f"""{EXTRACTION_INSTRUCTIONS}

Target location: "{location}"
Source URL: {page_url}

Page excerpt (may be partial):
\"\"\"
{page_text}
\"\"\"

Return ONLY the JSON object.
"""


def _merge_lists(a: List[str], b: List[str]) -> List[str]:
	seen = set()
	out: List[str] = []
	for val in (a or []) + (b or []):
		nv = (val or "").strip()
		if not nv:
			continue
		if nv.lower() not in seen:
			seen.add(nv.lower())
			out.append(nv)
	return out


def _merge_dicts_preferring_longer(a: Dict[str, str], b: Dict[str, str]) -> Dict[str, str]:
	out: Dict[str, str] = {}
	keys = set(a.keys()) | set(b.keys())
	for k in keys:
		av = (a.get(k) or "").strip()
		bv = (b.get(k) or "").strip()
		# Prefer the longer non-empty string (heuristic for completeness)
		if len(bv) > len(av):
			out[k] = bv
		else:
			out[k] = av if av else bv
	return {k: v for k, v in out.items() if v}


def _merge_source_map(dst: Dict[str, List[str]], field: str, url: str) -> None:
	if not url:
		return
	if field not in dst:
		dst[field] = []
	if url not in dst[field]:
		dst[field].append(url)


def extract_from_pages(pages: List[Dict[str, str]], location: str, enable_trace: bool = False) -> ClinicInfo:
	"""
	Run page-level extraction and aggregate into a single ClinicInfo.
	"""
	aggregate = ClinicInfo(location=location, confidence=0.0)
	conf_scores: List[float] = []

	for page in pages:
		page_url = page["url"]
		page_text = page["content"]
		if enable_trace:
			trace("extract.page", {"url": page_url, "content": page_text[:600]})

		# Keep chunk size moderate for Claude (token-safe)
		chunks = [page_text] if len(page_text) < 8000 else [page_text[:8000]]
		best_chunk_result: Dict = {}
		best_conf = -1.0
		for ch in chunks:
			resp = ask_claude_json(_build_prompt(ch, location, page_url))
			conf = float(resp.get("confidence", 0.0))
			if conf > best_conf:
				best_conf = conf
				best_chunk_result = resp
		if enable_trace:
			trace("extract.result", {"url": page_url, "confidence": best_conf, "keys": list(best_chunk_result.keys())})

		if best_chunk_result:
			# Merge into aggregate (new schema)
			# practice_name: prefer longer non-empty
			practice_name = (best_chunk_result.get("practice_name") or "").strip()
			if practice_name and (not aggregate.practice_name or len(practice_name) > len(aggregate.practice_name)):
				aggregate.practice_name = practice_name
				_merge_source_map(aggregate.source_map, "practice_name", page_url)
				if enable_trace:
					trace("extract.merge", {"field": "practice_name", "value": practice_name, "url": page_url})

			# city: set if not set
			city = (best_chunk_result.get("city") or "").strip()
			if city and not aggregate.city:
				aggregate.city = city
				_merge_source_map(aggregate.source_map, "city", page_url)
				if enable_trace:
					trace("extract.merge", {"field": "city", "value": city, "url": page_url})

			# state: prefer 2-letter uppercase if provided
			state = (best_chunk_result.get("state") or "").strip()
			if state:
				candidate_state = state.upper() if len(state.strip()) == 2 else state
				if not aggregate.state or (len(candidate_state) == 2 and len(aggregate.state or "") != 2):
					aggregate.state = candidate_state
					_merge_source_map(aggregate.source_map, "state", page_url)
					if enable_trace:
						trace("extract.merge", {"field": "state", "value": candidate_state, "url": page_url})

			# full_address: prefer longer
			full_address = (best_chunk_result.get("full_address") or "").strip()
			if full_address and (not aggregate.full_address or len(full_address) > len(aggregate.full_address)):
				aggregate.full_address = full_address
				_merge_source_map(aggregate.source_map, "full_address", page_url)
				if enable_trace:
					trace("extract.merge", {"field": "full_address", "value": full_address[:120], "url": page_url})

			# phone_number: first strong candidate wins (do not overwrite unless empty)
			phone_number = (best_chunk_result.get("phone_number") or "").strip()
			if phone_number and not aggregate.phone_number:
				aggregate.phone_number = phone_number
				_merge_source_map(aggregate.source_map, "phone_number", page_url)
				if enable_trace:
					trace("extract.merge", {"field": "phone_number", "value": phone_number, "url": page_url})

			# emergency_phone_number: keep if present and not already set
			em_phone = (best_chunk_result.get("emergency_phone_number") or "").strip()
			if em_phone and not aggregate.emergency_phone_number:
				aggregate.emergency_phone_number = em_phone
				_merge_source_map(aggregate.source_map, "emergency_phone_number", page_url)
				if enable_trace:
					trace("extract.merge", {"field": "emergency_phone_number", "value": em_phone, "url": page_url})

			conf_scores.append(float(best_chunk_result.get("confidence", 0.0)))

	# Aggregate confidence: mean of non-zero scores (bounded)
	if conf_scores:
		aggregate.confidence = max(0.0, min(1.0, sum(conf_scores) / max(1, len(conf_scores))))
		if enable_trace:
			trace("extract.aggregate_confidence", {"confidence": aggregate.confidence})

	return aggregate


