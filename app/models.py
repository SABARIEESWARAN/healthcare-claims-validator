from datetime import date
from typing import Literal
from pydantic import BaseModel, Field, model_validator

Setting = Literal["practitioner", "outpatient", "dme"]


class ClaimLineIn(BaseModel):
    claim_id: str = Field(min_length=1)
    line_no: int = Field(ge=1)
    beneficiary_id: str = Field(min_length=1)
    provider_id: str = Field(min_length=1)
    setting: Setting
    code: str = Field(min_length=1)
    date_of_service: date
    units: int = Field(gt=0)
    modifiers: list[str] = Field(default_factory=list)


class EvaluateRequest(BaseModel):
    lines: list[ClaimLineIn] = Field(min_length=1)
    batch_complete: bool | None = None
    release_id: str | None = None
    auto_select_release: bool = False


class CoverageWindow(BaseModel):
    setting: Setting
    start: date
    end: date | None = None

    @model_validator(mode="after")
    def check_dates(self) -> "CoverageWindow":
        if self.end is not None and self.end < self.start:
            raise ValueError("Coverage end date precedes start date")
        return self


class RuleImportRequest(BaseModel):
    release_id: str = Field(min_length=1)
    ptp_rules: list[dict]
    mue_rules: list[dict]
    ptp_coverage: list[CoverageWindow] | None = None
    mue_coverage: list[CoverageWindow] | None = None
    source: str = "STAGED_CUSTOM"


class RuleDraft(BaseModel):
    rule_type: Literal["PTP", "MUE"]
    rule_id: str = Field(min_length=1)
    setting: Setting
    code: str = Field(min_length=1)
    column2: str | None = None
    value: int | None = Field(default=None, ge=0)
    mai: Literal["1", "2", "3"] | None = None
    ccmi: Literal["0", "1", "9"] | None = None
    effective: date | None = None
    deletion: date | None = None
    start: date | None = None
    end: date | None = None
    is_em_column2: bool = False
    source: str = "SYNTHETIC_DEMO"
    status: Literal["draft"] = "draft"

    @model_validator(mode="after")
    def check_fields_for_type(self) -> "RuleDraft":
        if self.rule_type == "PTP":
            if not self.column2 or not self.column2.strip():
                raise ValueError("PTP drafts require column2")
            if self.code.strip().upper() == self.column2.strip().upper():
                raise ValueError("PTP column1 and column2 cannot be identical")
            if self.ccmi is None:
                raise ValueError("PTP drafts require ccmi")
            if self.effective is None:
                raise ValueError("PTP drafts require effective date")
            if self.deletion and self.deletion < self.effective and self.ccmi != "9":
                raise ValueError("PTP deletion date precedes effective date")
        else:
            if self.value is None:
                raise ValueError("MUE drafts require threshold value")
            if self.mai is None:
                raise ValueError("MUE drafts require mai")
            if self.start is None or self.end is None:
                raise ValueError("MUE drafts require start and end dates")
            if self.end < self.start:
                raise ValueError("MUE end date precedes start date")
        return self


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class DraftReviewRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = ""


class SimulateRequest(BaseModel):
    lines: list[ClaimLineIn] = Field(min_length=1)
    batch_complete: bool | None = None
    baseline_release_id: str | None = None


class AssistantDraftRequest(BaseModel):
    prompt: str = Field(min_length=8, max_length=1000)
    rule_id: str | None = None
