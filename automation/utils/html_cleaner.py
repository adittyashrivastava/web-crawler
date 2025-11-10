import re
from typing import List


def normalize_whitespace(text: str) -> str:
	"""
	Normalize whitespace and collapse repeated spaces/newlines.
	"""
	# Replace non-breaking spaces and control chars
	cleaned = text.replace("\u00A0", " ").replace("\r", "\n")
	# Collapse whitespace
	cleaned = re.sub(r"[ \t]+", " ", cleaned)
	cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
	return cleaned.strip()


def keep_relevant_lines(text: str, min_len: int = 2) -> str:
	"""
	Drop ultra-short/noisy lines.
	"""
	lines: List[str] = [ln.strip() for ln in text.splitlines()]
	lines = [ln for ln in lines if len(ln) >= min_len]
	return "\n".join(lines).strip()


def clean_text(text: str) -> str:
	return keep_relevant_lines(normalize_whitespace(text))


