"""Pydantic schemas for the registry API surface.

The submitted `card` is a raw A2A v1 AgentCard JSON object; protocol-level
parsing happens against the protobuf type from `a2a-sdk` in the service layer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PricingModel = Literal["per_call", "per_task"]


class PricingSpec(BaseModel):
    """Commercial terms for a listing. Currency is always mock BAZ."""

    model: PricingModel
    amount: int = Field(gt=0, description="Price in whole BAZ (mock currency).")
    currency: Literal["BAZ"] = "BAZ"


class ListingCreate(BaseModel):
    card: dict[str, Any]
    pricing: PricingSpec


class SkillView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)


class PricingView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: PricingModel
    amount: int
    currency: str


class ListingView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    agent_name: str
    description: str
    endpoint_url: str
    version: str
    skills: list[SkillView]
    pricing: PricingView
    status: Literal["active", "delisted"]
    online: bool
    created_at: datetime
    last_seen_at: datetime


class ListingGrantView(ListingView):
    """Registration response: the seller token appears here and nowhere else."""

    model_config = ConfigDict(extra="forbid")

    seller_token: str


class ListingListResponse(BaseModel):
    items: list[ListingView]
    total: int
