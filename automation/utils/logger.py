from typing import Optional, List, Dict, Any, Union
import json

_TRACE_ENABLED = False


def set_trace_enabled(enabled: bool) -> None:
	global _TRACE_ENABLED
	_TRACE_ENABLED = bool(enabled)


def _shorten(value: str, max_chars: int = 2000) -> str:
	if value is None:
		return ""
	if not isinstance(value, str):
		try:
			value = str(value)
		except Exception:
			return ""
	if len(value) <= max_chars:
		return value
	return value[: max_chars - 3] + "..."


def _sanitize(obj: Any, max_chars: int = 2000) -> Any:
	"""
	Recursively limit individual field string lengths without blanket-cutting full objects.
	"""
	if obj is None:
		return None
	if isinstance(obj, str):
		return _shorten(obj, max_chars=max_chars)
	if isinstance(obj, (int, float, bool)):
		return obj
	if isinstance(obj, list):
		return [_sanitize(item, max_chars=max_chars) for item in obj]
	if isinstance(obj, dict):
		safe: Dict[str, Any] = {}
		for k, v in obj.items():
			safe[k] = _sanitize(v, max_chars=max_chars)
		return safe
	# Fallback for unknown types
	try:
		return _shorten(str(obj), max_chars=max_chars)
	except Exception:
		return "<unserializable>"


def trace(message: str, data: Optional[Dict[str, Any]] = None, truncate_fields: Optional[List[str]] = None) -> None:
	if not _TRACE_ENABLED:
		return
	# Per-field truncation (no blanket cuts). truncate_fields kept for backwards-compat if passed.
	max_chars = 2000
	print(f"[trace] {message}")
	if data is None:
		return
	# Pretty-print dictionaries (and JSON-like strings) on new lines
	if isinstance(data, dict):
		safe = _sanitize(data, max_chars=max_chars)
		try:
			print(json.dumps(safe, indent=2, ensure_ascii=False))
		except Exception:
			print(str(safe))
	elif isinstance(data, str):
		# Try to pretty print if it's JSON; otherwise print truncated string
		txt = _shorten(data, max_chars=max_chars)
		try:
			obj = json.loads(data)
			safe = _sanitize(obj, max_chars=max_chars)
			print(json.dumps(safe, indent=2, ensure_ascii=False))
		except Exception:
			print(txt)
	else:
		# Fallback to string with truncation
		print(_shorten(str(data), max_chars=max_chars))


