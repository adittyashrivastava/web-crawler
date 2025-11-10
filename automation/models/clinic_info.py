from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional


@dataclass
class ClinicInfo:
	location: str
	practice_name: Optional[str] = None
	city: Optional[str] = None
	state: Optional[str] = None
	full_address: Optional[str] = None
	phone_number: Optional[str] = None
	emergency_phone_number: Optional[str] = None
	source_map: Dict[str, List[str]] = field(default_factory=dict)  # field -> list of URLs
	confidence: float = 0.0

	def to_dict(self) -> Dict:
		return asdict(self)


