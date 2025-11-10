import os
from typing import Any, Dict, Optional

from anthropic import Anthropic, NotFoundError
from automation.utils.logger import trace


def get_anthropic_client() -> Anthropic:
	"""
	Create an Anthropic client from the ANTHROPIC_API_KEY environment variable.
	"""
	api_key = os.getenv("ANTHROPIC_API_KEY")
	if not api_key:
		raise RuntimeError("Missing ANTHROPIC_API_KEY. Add it to your .env or environment.")
	return Anthropic(api_key=api_key)


def ask_claude(
	prompt: str,
	model: str = None,
	max_output_tokens: int = 1024,
	temperature: float = 0.2,
) -> str:
	"""
	Simple single-turn helper for free-form text responses.
	"""
	client = get_anthropic_client()
	model = model or os.getenv("ANTHROPIC_MODEL") or "claude-sonnet-4-20250514"

	def _create(kwargs):
		try:
			trace("llm.request", {"model": kwargs.get("model"), "prompt": prompt})
			return client.messages.create(**kwargs)
		except TypeError:
			kwargs["max_tokens"] = kwargs.pop("max_output_tokens", kwargs.get("max_tokens", max_output_tokens))
			trace("llm.request", {"model": kwargs.get("model"), "prompt": prompt})
			return client.messages.create(**kwargs)

	response = _create(
		dict(
			model=model,
			max_output_tokens=max_output_tokens,
			temperature=temperature,
			messages=[{"role": "user", "content": prompt}],
		)
	)
	text = response.content[0].text if response.content else ""
	trace("llm.response", {"model": model, "response_text": text})
	return text


def ask_claude_json(
	prompt: str,
	model: str = None,
	max_output_tokens: int = 1024,
	temperature: float = 0.1,
) -> Dict[str, Any]:
	"""
	Request strictly JSON output using response_format JSON object mode.
	"""
	client = get_anthropic_client()
	model = model or os.getenv("ANTHROPIC_MODEL") or "claude-sonnet-4-20250514"

	def _create(kwargs):
		try:
			trace("llm.request", {"model": kwargs.get("model"), "prompt": prompt})
			return client.messages.create(**kwargs)
		except TypeError:
			# Older SDKs: swap to max_tokens; response_format may be unsupported
			kwargs["max_tokens"] = kwargs.pop("max_output_tokens", kwargs.get("max_tokens", max_output_tokens))
			trace("llm.request", {"model": kwargs.get("model"), "prompt": prompt})
			return client.messages.create(**kwargs)

	last_text = "{}"
	try:
		# Try with response_format JSON mode
		response = _create(
			dict(
				model=model,
				max_output_tokens=max_output_tokens,
				temperature=temperature,
				response_format={"type": "json_object"},
				messages=[{"role": "user", "content": prompt}],
			)
		)
		last_text = response.content[0].text if response.content else "{}"
	except TypeError:
		# Final fallback: no response_format, append instruction (same model)
		response = _create(
			dict(
				model=model,
				max_output_tokens=max_output_tokens,
				temperature=temperature,
				messages=[{"role": "user", "content": prompt + "\n\nReturn only valid JSON."}],
			)
		)
		last_text = response.content[0].text if response.content else "{}"

	text = last_text
	trace("llm.response", {"model": model, "response_text": text})

	def _strip_md_fences(s: str) -> str:
		if not isinstance(s, str):
			return s
		s = s.strip()
		# Remove ```json ... ``` or ``` ... ``` fences if present
		if s.startswith("```"):
			# drop first line fence
			lines = s.splitlines()
			if lines:
				# remove starting fence line
				lines = lines[1:]
			# remove trailing fence line if present
			if lines and lines[-1].strip().startswith("```"):
				lines = lines[:-1]
			s = "\n".join(lines).strip()
		return s

	def _coerce_json(s: str):
		import json, re
		# Attempt direct parse
		try:
			return json.loads(s)
		except Exception:
			pass
		# Strip common markdown fences then parse
		try:
			sf = _strip_md_fences(s)
			return json.loads(sf)
		except Exception:
			pass
		# Heuristic: extract first {...} block
		try:
			start = s.find("{")
			end = s.rfind("}")
			if start != -1 and end != -1 and end > start:
				return json.loads(s[start : end + 1])
		except Exception:
			pass
		# Give up: return raw
		return {"_raw": s}

	return _coerce_json(text)


