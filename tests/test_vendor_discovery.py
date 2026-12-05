import httpx
import pytest

from eventos.agents.vendor_discovery import VendorDiscoveryAgent
from eventos.integrations.places_provider import (
    DemoVendorProvider,
    GooglePlacesProvider,
    ProviderError,
)
from eventos.models.event import EventBrief
from eventos.models.vendor import Availability, DataSource, PriceBasis, Verification

BRIEF = EventBrief(location="San Jose, California", guest_count=150, budget=35000, theme="romantic garden")


async def test_demo_discovery_labels_and_filters():
    res = await VendorDiscoveryAgent(DemoVendorProvider(), None, "demo").discover(BRIEF)
    assert set(res.vendors) == {"venue", "catering", "photography", "decor"}
    for vs in res.vendors.values():
        for v in vs:
            assert v.source == DataSource.DEMO
            assert v.verification == Verification.DEMO_FICTIONAL
            assert "(DEMO)" in v.name
            assert v.price_basis in (PriceBasis.SIMULATED, PriceBasis.UNKNOWN)
    catering = {v.name: v for v in res.vendors["catering"]}
    valley = catering["Valley Feast Co. (DEMO)"]
    assert not valley.shortlisted and "120" in valley.excluded_reason
    # excluded vendors rank last
    assert res.vendors["catering"][-1].name == valley.name


async def test_ranking_prefers_theme_match():
    res = await VendorDiscoveryAgent(DemoVendorProvider(), None, "demo").discover(BRIEF)
    top_venue = res.vendors["venue"][0]
    assert "garden" in top_venue.tags
    assert any("matches" in r for r in top_venue.ranking_reasons)


def _places_transport(status=200, payload=None):
    def handler(request: httpx.Request):
        assert request.headers["X-Goog-Api-Key"] == "k"
        assert "places.displayName" in request.headers["X-Goog-FieldMask"]
        return httpx.Response(status, json=payload if payload is not None else {})
    return httpx.MockTransport(handler)


async def test_google_places_results_are_live_and_estimated():
    payload = {"places": [{
        "id": "abc", "displayName": {"text": "Real Garden Venue"}, "formattedAddress": "1 Main St",
        "rating": 4.5, "userRatingCount": 80, "priceLevel": "PRICE_LEVEL_EXPENSIVE",
        "businessStatus": "OPERATIONAL", "googleMapsUri": "https://maps.google.com/?cid=1"}]}
    places = GooglePlacesProvider("k", transport=_places_transport(payload=payload))
    res = await VendorDiscoveryAgent(DemoVendorProvider(), places, "google").discover(BRIEF, categories=("venue",))
    v = res.vendors["venue"][0]
    assert v.source == DataSource.GOOGLE_PLACES
    assert v.price_basis == PriceBasis.ESTIMATED and "not a vendor price" in v.price_note
    assert v.availability == Availability.UNVERIFIED
    assert res.degraded_reason is None


async def test_google_failure_falls_back_to_demo_and_reports_it():
    places = GooglePlacesProvider("k", transport=_places_transport(status=403, payload={"error": "denied"}))
    res = await VendorDiscoveryAgent(DemoVendorProvider(), places, "google").discover(BRIEF, categories=("venue",))
    assert res.source_used["venue"] == "demo"
    assert res.degraded_reason and "403" in res.degraded_reason
    assert all(v.source == DataSource.DEMO for v in res.vendors["venue"])


async def test_provider_error_type():
    places = GooglePlacesProvider("k", transport=_places_transport(status=500))
    with pytest.raises(ProviderError):
        await places.search("venue", "San Jose", [])


async def test_discovery_requires_location():
    with pytest.raises(ValueError):
        await VendorDiscoveryAgent(DemoVendorProvider()).discover(EventBrief(guest_count=10))


async def test_google_photos_resolved_without_exposing_key():
    def handler(request: httpx.Request):
        if request.url.path.endswith(":searchText"):
            assert "places.photos" in request.headers["X-Goog-FieldMask"]
            return httpx.Response(200, json={"places": [{
                "id": "p1", "displayName": {"text": "Real Venue"}, "businessStatus": "OPERATIONAL",
                "photos": [{"name": "places/p1/photos/ref1",
                            "authorAttributions": [{"displayName": "Jane Doe"}]}]}]})
        assert request.url.path == "/v1/places/p1/photos/ref1/media"
        assert request.url.params["skipHttpRedirect"] == "true"
        assert "key" not in request.url.params  # key travels in a header, never the URL
        return httpx.Response(200, json={"photoUri": "https://lh3.googleusercontent.com/abc"})

    places = GooglePlacesProvider("k", transport=httpx.MockTransport(handler))
    res = await VendorDiscoveryAgent(DemoVendorProvider(), places, "google").discover(BRIEF, categories=("venue",))
    v = res.vendors["venue"][0]
    assert v.image_url == "https://lh3.googleusercontent.com/abc"
    assert v.image_attribution == "Jane Doe"


async def test_photo_failure_does_not_fail_search():
    def handler(request: httpx.Request):
        if request.url.path.endswith(":searchText"):
            return httpx.Response(200, json={"places": [{
                "id": "p1", "displayName": {"text": "Real Venue"}, "photos": [{"name": "places/p1/photos/x"}]}]})
        return httpx.Response(403, json={"error": "photos not allowed"})

    places = GooglePlacesProvider("k", transport=httpx.MockTransport(handler))
    res = await VendorDiscoveryAgent(DemoVendorProvider(), places, "google").discover(BRIEF, categories=("venue",))
    assert res.vendors["venue"][0].image_url is None and res.degraded_reason is None


async def test_demo_vendors_never_get_images():
    res = await VendorDiscoveryAgent(DemoVendorProvider(), None, "demo").discover(BRIEF)
    assert all(v.image_url is None for vs in res.vendors.values() for v in vs)
