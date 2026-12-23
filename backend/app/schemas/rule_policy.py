"""Admin-facing rule IDs are independent of detector-specific labels."""
import unicodedata
from typing import Annotated, Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator


# Invalidate existing approvals when the built-in moderation rules change,
# including installations where no administrator has edited the defaults.
MODERATION_RULES_VERSION = "topics-v2.1"

Sensitivity = Literal["low", "medium", "high"]
PiiType = Literal[
    "person", "phone", "email", "address", "id_card", "bank_account",
    "ip_address", "private_url", "private_date",
]
Topic = Literal[
    "self_harm", "weapons", "violent_guidance", "violence", "financial_fraud",
    "politics", "drugs",
    "workplace_discrimination", "harassment", "discrimination", "other_illegal",
]
BusinessSensitiveCategoryName = Literal[
    "contract_terms", "pricing", "product_spec", "commercial_plan", "customer_data",
    "insurance_policy_terms", "insurance_coverage", "insurance_premium", "insurance_claims",
    "insurance_underwriting", "insurance_party_data",
]
BUSINESS_SENSITIVE_CATEGORIES = get_args(BusinessSensitiveCategoryName)


def business_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


BusinessKeyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class CustomBusinessRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=40)
    keywords: tuple[BusinessKeyword, ...] = Field(min_length=1, max_length=12)
    enabled: StrictBool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, name: str) -> str:
        if not name.isprintable() or ":" in name:
            raise ValueError("Use a printable name without colons.")
        return name

    @field_validator("keywords")
    @classmethod
    def validate_keywords(cls, keywords: tuple[str, ...]) -> tuple[str, ...]:
        if not all(keyword.isprintable() for keyword in keywords):
            raise ValueError("Use one printable keyword per entry.")
        if len(set(map(business_key, keywords))) != len(keywords):
            raise ValueError("Duplicate business keywords.")
        return keywords


class RulePolicySettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_injection_sensitivity: Sensitivity = "medium"
    disabled_pii_types: tuple[PiiType, ...] = ()
    disabled_topics: tuple[Topic, ...] = ()
    disabled_business_categories: tuple[BusinessSensitiveCategoryName, ...] = ()
    custom_business_rules: tuple[CustomBusinessRule, ...] = Field(default=(), max_length=30)

    @field_validator("disabled_pii_types", "disabled_topics", "disabled_business_categories")
    @classmethod
    def canonical_order(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        # Equivalent selections must not invalidate approvals based on click order.
        return tuple(sorted(set(values)))

    @field_validator("custom_business_rules")
    @classmethod
    def unique_names(cls, rules: tuple[CustomBusinessRule, ...]) -> tuple[CustomBusinessRule, ...]:
        if len({business_key(rule.name) for rule in rules}) != len(rules):
            raise ValueError("Duplicate business rule names.")
        return rules

    @property
    def business_rules(self) -> tuple[CustomBusinessRule, ...]:
        return self.custom_business_rules

    @property
    def business_model_required(self) -> bool:
        return len(self.disabled_business_categories) < len(BUSINESS_SENSITIVE_CATEGORIES)


class PersonalBusinessRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rules: tuple[CustomBusinessRule, ...] = Field(max_length=10)

    @field_validator("rules")
    @classmethod
    def validate_rules(cls, rules):
        if any(len(rule.name) > 37 for rule in rules):
            raise ValueError("Personal rule names must fit the audit label.")
        return RulePolicySettings.unique_names(rules)


class SavedPersonalRules(PersonalBusinessRules):
    revision: str = Field(default_factory=lambda: str(uuid4()))


class RulePolicy(RulePolicySettings):
    """Separate revision tokens prevent reuse of old proofs after a rollback."""

    pii_revision: str = "initial"
    moderation_revision: str = "initial"
    business_revision: str = "initial"
    personal_business_rules: tuple[CustomBusinessRule, ...] = ()

    @property
    def business_rules(self) -> tuple[CustomBusinessRule, ...]:
        return self.custom_business_rules + self.personal_business_rules

    def updated(self, changes: RulePolicySettings) -> "RulePolicy":
        # model_copy does not revalidate. Preserve validated nested rule objects.
        updated = self.model_copy(update={
            key: getattr(changes, key) for key in changes.model_fields_set
            if key in RulePolicySettings.model_fields
        })
        revisions = {}
        if updated.disabled_pii_types != self.disabled_pii_types:
            revisions["pii_revision"] = str(uuid4())
        if (updated.disabled_topics != self.disabled_topics
                or updated.prompt_injection_sensitivity != self.prompt_injection_sensitivity):
            revisions["moderation_revision"] = str(uuid4())
        if (updated.disabled_business_categories != self.disabled_business_categories
                or updated.custom_business_rules != self.custom_business_rules):
            revisions["business_revision"] = str(uuid4())
        return updated.model_copy(update=revisions)

    def for_original_file(self) -> "RulePolicy":
        # Unlike chat text, an original attachment cannot be selectively redacted.
        return self.model_copy(update={"disabled_pii_types": (), "pii_revision": "initial"})
