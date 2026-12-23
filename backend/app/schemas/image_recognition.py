from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from ..core.config import get_settings

ImageCategory = Literal["BUSINESS", "HATE", "INSULTS", "SEXUAL", "VIOLENCE", "MISCONDUCT", "PROMPT_ATTACK"]
ImageConfidence = Literal["NONE", "LOW", "MEDIUM", "HIGH"]
ImageThreshold = Literal["none", "low", "medium", "high"]
ImageRecognitionMode = Literal["ocr", "multimodal", "both"]
ImageProvider = Literal["ollama", "openai", "qwen", "openrouter"]
IMAGE_CATEGORIES = get_args(ImageCategory)
IMAGE_PROVIDERS = get_args(ImageProvider)
# Bailian model specifications. Leave unlisted deployments unclassified.
IMAGE_INPUT_SUPPORT: dict[ImageProvider, dict[str, bool]] = {
    "qwen": {"qwen3.8-flash": True, "deepseek-v4-flash": False, "deepseek-v4-pro": False},
}
ImageThresholds = Annotated[dict[ImageCategory, ImageThreshold], Field(min_length=len(IMAGE_CATEGORIES))]
ImageConfidences = Annotated[dict[ImageCategory, ImageConfidence], Field(min_length=len(IMAGE_CATEGORIES))]
ImageModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]

_CONFIDENCES = TypeAdapter(ImageConfidences)
_BLOCKED_CONFIDENCES = {
    "none": frozenset(),
    "low": {"HIGH"},
    "medium": {"MEDIUM", "HIGH"},
    "high": {"LOW", "MEDIUM", "HIGH"},
}


class ImageRecognitionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: ImageRecognitionMode = "ocr"
    provider: ImageProvider = "ollama"
    model: ImageModelName = Field(default_factory=lambda: get_settings().file_review_vision_model.strip() or "qwen3.5:4b")
    thresholds: ImageThresholds = Field(default_factory=lambda: dict.fromkeys(IMAGE_CATEGORIES, "none"))


class ImageRecognitionConfigUpdate(ImageRecognitionConfig):
    # A PUT replaces the complete setting, including every per-category threshold.
    mode: ImageRecognitionMode
    provider: ImageProvider
    model: ImageModelName
    thresholds: ImageThresholds


class ImageProviderOption(BaseModel):
    provider: ImageProvider
    models: list[str]


class ImageRecognitionPlatformConfig(BaseModel):
    """Demo users choose the platform. Persisted settings still require a non-empty model."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: ImageRecognitionMode
    provider: ImageProvider
    model: Literal[""] = ""
    thresholds: ImageThresholds


class ImageRecognitionConfigResponse(BaseModel):
    configured: bool
    config: ImageRecognitionConfig | ImageRecognitionPlatformConfig
    providers: list[ImageProviderOption]
    image_input_support: dict[ImageProvider, dict[str, bool]] = Field(default_factory=dict)


class ImageFinding(BaseModel):
    type: ImageCategory
    confidence: ImageConfidence
    blocked: bool


class ImageRecognitionResult(BaseModel):
    mode: ImageRecognitionMode
    provider: ImageProvider
    model: str
    findings: list[ImageFinding]


def apply_thresholds(confidences: dict, config: ImageRecognitionConfig) -> list[ImageFinding]:
    levels = _CONFIDENCES.validate_python(confidences)
    return [
        ImageFinding(type=category, confidence=levels[category],
                     blocked=levels[category] in _BLOCKED_CONFIDENCES[config.thresholds[category]])
        for category in IMAGE_CATEGORIES
    ]
