"""Versioned starter profiles for public listing sources.

Selectors are deliberately shipped with ``terms_checked=false``. They reduce
manual setup, while the operator still has to verify the current terms and
robots.txt before the API allows a crawl to run.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .config import settings


CURRENT_PROFILE_VERSION = 2

RETIRED_PROFILE_IDS = {
    # Legacy retired school/old social profiles
    "duytan-housing",
    "ktx-danang",
    "ktx-dut",
    "ktx-ued",
    "ktx-due",
    "ktx-vku",
    "ktx-fpt",
    "housing-ute",
    "housing-donga",
    "facebook-groups",
    "fb-group-phongtro-danang-247",
    "fb-group-nhatro-sv-danang",
    "fb-group-canho-studio-danang",
    "fb-group-nha-nguyen-can-danang",
    "fb-group-phongtro-haichau-sontra",
    # Phuong an A: retired dead / 404 / WAF-403 / timeout websites
    "batdongsan",
    "meeyland",
    "homedy",
    "fidovn",
    "kenhbds",
    "nhadat-net",
    "nhatro247",
    "chothuenhatro",
    "thuenha-net",
    "sosanhnha",
    "dothi-net",
    "bannhadanang",
    "ibatdongsan",
    "nhadatdanang-info",
    "danangland",
    "batdongsan321",
    "landviet",
    "phongtot",
    "nhadatvietnam",
}


class SourceProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["scrapy", "playwright", "manual"]
    connector_type: Literal[
        "first_party",
        "partner_feed",
        "rest_api",
        "chotot_gateway",
        "trpc_json",
        "nextjs_data",
        "html_static",
        "html_playwright",
        "official_notice",
        "community_api",
    ]
    integration_status: Literal["ready", "legal_review", "partner_required"]
    start_url: str = ""


PROFILES = TypeAdapter(list[SourceProfile])

# Exact verified CSS selectors mapped by live probe (scratch/inspect_exact_card_selectors.json & task-2371)
PROFILE_CONFIG_OVERRIDES: dict[str, dict] = {
    "phongtro123": {
        "item_selector": "li.d-flex.bg-white, h3.fs-6.fw-medium",
        "link_selector": "h3 a::attr(href), a::attr(href)",
        "text_selector": "article ::text, div.bg-white.shadow-sm ::text, h1 ::text",
        "image_selector": "div.carousel-inner img, main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "bds123": {
        "item_selector": "article.post-listing, div.post-content",
        "link_selector": "h3.post-title a::attr(href), a::attr(href)",
        "text_selector": "article ::text, main ::text",
        "image_selector": "article img, main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "bds123-can-ho": {
        "item_selector": "article.post-listing, div.post-content",
        "link_selector": "h3.post-title a::attr(href), a::attr(href)",
        "text_selector": "article ::text, main ::text",
        "image_selector": "article img, main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "bds123-nha": {
        "item_selector": "article.post-listing, div.post-content",
        "link_selector": "h3.post-title a::attr(href), a::attr(href)",
        "text_selector": "article ::text, main ::text",
        "image_selector": "article img, main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "tromoi": {
        "item_selector": "div.hostel-item, div.hostel-item__body",
        "link_selector": "div.hostel-item__title a::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "tromoi-nha": {
        "item_selector": "div.hostel-item, div.hostel-item__body",
        "link_selector": "div.hostel-item__title a::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "mairent": {
        "item_selector": "article.listing-card",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "thuephongtro-com": {
        "item_selector": "article.post-item",
        "link_selector": "a::attr(href)",
        "text_selector": "div.property-layout ::text, main ::text",
        "image_selector": "div.property-layout img, main img",
        "next_selector": "ul.pagination a::attr(href), a.page-link::attr(href)",
    },
    "alonhadat": {
        "item_selector": "article.property-item",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, div.content ::text",
        "image_selector": "main img, article img",
        "next_selector": "a[rel='next']::attr(href), .page a::attr(href)",
    },
    "cafeland": {
        "item_selector": "div.row-item, div.info-real",
        "link_selector": "div.reales-title a::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": "ul.pagination a::attr(href), nav a[href*='page']::attr(href)",
    },
    "staybook": {
        "item_selector": "div.rounded-2xl, div.grid > div",
        "link_selector": "a[href*='/phong/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "guland": {
        "item_selector": "div.c-sdb-card__wrap, div.c-sdb-card__cnt",
        "link_selector": "h3.c-sdb-card__tle a::attr(href), a[href*='/post/']::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "chothuenha": {
        "item_selector": "div.dv-box-right, div.dv-main-right h3",
        "link_selector": "a::attr(href)",
        "text_selector": "div.dv-box-dt ::text, main ::text",
        "image_selector": "div.dv-box-dt img, main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "batdongsanonline": {
        "item_selector": "li.chinh.loaitin_1, div.info_td_bds",
        "link_selector": "div.titleTindang a::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), ul.pagination a::attr(href)",
    },
    "thuenhatro": {
        "item_selector": "div.relative.flex, div.group.relative",
        "link_selector": "a[href*='/cho-thue-']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "soinha": {
        "item_selector": "section.panel li, div.mini-cards li",
        "link_selector": "a[href*='/nha-dat/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "dithuenha": {
        "item_selector": "div.mpop-card, section.panel, article, .property-item",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "nhadatcanban": {
        "item_selector": "div.list li, ul.links li",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "phongtro-vn": {
        "item_selector": "li.min-w-0, div.border-b.grid",
        "link_selector": "a[href*='/cho-thue-']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "bds-com-vn": {
        "item_selector": "div.item-nhadat, div.right-item-nhadat",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "dananglandlord": {
        "item_selector": "article.property-item, div.span6",
        "link_selector": "h4 a::attr(href), a[href*='/property/']::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": ".pagination a::attr(href), a[rel='next']::attr(href)",
    },
    "myviethouse": {
        "item_selector": "div.rounded-lg.border, div.flex.items-start",
        "link_selector": "a[href*='/vi/cho-thue/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), nav a[href*='page']::attr(href)",
    },
    "apartment-vn": {
        "item_selector": "article.avn-card, div.avn-card__body",
        "link_selector": "h3.avn-card__title a::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img, article img",
        "next_selector": "a.next::attr(href), nav a[href*='page']::attr(href)",
    },
    "nestvn": {
        "item_selector": "div.p-4, div.flex.items-start",
        "link_selector": "a[href*='/apartments/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "livingdanang": {
        "item_selector": "div.apartment-card, div.district-row__item",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "mvpvietnam": {
        "item_selector": "div.pcard, div.pc-body",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "danaproperty": {
        "item_selector": "div.listing-unit-img-wrapper, div.property_unit_type6_title_wrapper",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "batdongsandanang": {
        "item_selector": "div.bds-item-map, div.attr-bds-map",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "bdsnhapho": {
        "item_selector": "div.flex-1.px-3, div.flex.flex-1",
        "link_selector": "a[href*='/p/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "nav a[href*='page']::attr(href), a[rel='next']::attr(href)",
    },
    "danangflats": {
        "item_selector": "section.mx-auto a[href], article, .card",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "nestliving": {
        "item_selector": "section.ch-sec a[href*='/property/'], div.nest-container article",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "danangmls": {
        "item_selector": "div.bg-white.rounded-2xl, div.p-4.flex",
        "link_selector": "a[href*='/listing/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "properly": {
        "item_selector": "div.reveal, div.pf__list a, article",
        "link_selector": "a[href*='/rent/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "revoland": {
        "item_selector": "div.space-y-3, div.flex.flex-wrap",
        "link_selector": "a[href*='/thue-']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[href*='page=']::attr(href), a[rel='next']::attr(href)",
    },
    "nhadat24h": {
        "item_selector": "div.dv-item, div.dv-txt",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "mogi": {
        "item_selector": "ul.props li, div.prop-info",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
    },
    "dananghomii": {
        "item_selector": "div.home-card-copy, div.home-card-title",
        "link_selector": "a[href*='/apartments/']::attr(href), a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "room4rentdanang": {
        "item_selector": "div.item, article",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "serviced-apartment-danang": {
        "item_selector": "div.property-details, h5.property-title",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, article ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
    "green-residence": {
        "item_selector": "div.monthly-rate, section.extended-stay-contact",
        "link_selector": "a::attr(href)",
        "text_selector": "main ::text, section ::text",
        "image_selector": "main img",
        "next_selector": "a[rel='next']::attr(href)",
    },
}


def _starter_config(profile: SourceProfile) -> dict:
    if profile.connector_type == "first_party":
        return {"item_selector": "__first_party__", "terms_checked": True, "profile_version": CURRENT_PROFILE_VERSION}
    if profile.connector_type in {"partner_feed", "rest_api", "chotot_gateway", "trpc_json", "nextjs_data", "community_api"}:
        return {"item_selector": "__official_api_only__", "terms_checked": False, "profile_version": CURRENT_PROFILE_VERSION}
    config = {
        "item_selector": "article, .property-item, .post-item, .room-item",
        "link_selector": "a::attr(href)",
        "text_selector": "article ::text, main ::text",
        "image_selector": "article img, main img",
        "next_selector": "a[rel='next']::attr(href), .pagination a::attr(href)",
        "terms_checked": False,
        "profile_version": CURRENT_PROFILE_VERSION,
    }
    config.update(PROFILE_CONFIG_OVERRIDES.get(profile.id, {}))
    return config


@lru_cache(maxsize=1)
def profiles() -> list[dict]:
    path = Path(settings.crawler_dir) / "source_profiles.json"
    if not path.is_file():
        return []
    parsed = PROFILES.validate_python(json.loads(path.read_text(encoding="utf-8")))
    ids = [profile.id for profile in parsed]
    if len(ids) != len(set(ids)):
        raise ValueError("Source profile ids must be unique")
    return [{**profile.model_dump(), "config": _starter_config(profile)} for profile in parsed]
