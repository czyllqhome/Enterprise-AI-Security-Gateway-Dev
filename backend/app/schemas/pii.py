from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


PII_RULES_VERSION = "pii-v4"


class PiiConfigUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    engine: Literal["presidio", "privacy_filter"] = "presidio"
    threshold: float = Field(default=0.5, ge=0, le=1)


class PiiConfig(PiiConfigUpdate):
    revision: str = "initial"


class PiiFinding(BaseModel):
    type: str
    masked: str
    location: str
    start: int
    end: int
    source: str


class FilePiiResult(BaseModel):
    status: Literal["passed", "blocked", "incomplete"] = "incomplete"
    engine: str = ""
    models: dict[str, str] = Field(default_factory=dict)
    config_fingerprint: str = ""
    hit_count: int = 0
    findings: list[PiiFinding] = Field(default_factory=list)
    failed_locations: list[str] = Field(default_factory=list)
