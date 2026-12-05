"""User location, and hotels / food near a point (OpenStreetMap)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from app.db.models import User
from app.services import location, nearby, osm
from app.services.catalog import Catalog

from .deps import catalog, current_user

router = APIRouter(tags=["places"])
OFFLINE = "Hotel and food lists are not available right now. Try again in a few minutes."


class LocationIn(BaseModel):
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    text: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def need_one(self):
        has_point = self.lat is not None and self.lon is not None
        if not has_point and not (self.text or "").strip():
            raise ValueError("Send lat and lon, or a place name")
        return self


def _city(cat: Catalog, city_id: str) -> dict:
    if city_id not in cat.cities:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown city")
    return cat.cities[city_id]


@router.post("/location/resolve")
def resolve(body: LocationIn, cat: Catalog = Depends(catalog), _: User = Depends(current_user)) -> dict:
    if body.lat is not None and body.lon is not None:
        return location.describe(cat, body.lat, body.lon)
    try:
        found = location.resolve_text(cat, body.text or "")
    except osm.OsmUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Address search is not available right now") from None
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Place not found")
    return found


@router.get("/nearby/hotels")
def hotels(
    city: str,
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    tier: Literal["budget", "mid", "luxury"] | None = None,
    cat: Catalog = Depends(catalog),
    _: User = Depends(current_user),
) -> list[dict]:
    try:
        return nearby.hotels(_city(cat, city), lat, lon, tier)
    except osm.OsmUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, OFFLINE) from None


@router.get("/nearby/food")
def food(
    city: str,
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    pref: str | None = Query(default=None, max_length=30),
    cat: Catalog = Depends(catalog),
    _: User = Depends(current_user),
) -> list[dict]:
    try:
        return nearby.food(_city(cat, city), lat, lon, (pref or "").lower() or None)
    except osm.OsmUnavailable:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, OFFLINE) from None
