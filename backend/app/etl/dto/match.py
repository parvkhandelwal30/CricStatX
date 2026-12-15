from dataclasses import dataclass

from app.etl.dto.info import Info
from app.etl.dto.innings import Innings
from app.etl.dto.meta import Meta


@dataclass(slots=True, frozen=True)
class Match:
    """
    Root ETL object representing an imported cricket match.
    """
    source_id: str
    meta: Meta
    info: Info
    innings: list[Innings]