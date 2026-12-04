"""Idempotent installation of versioned collection-source profiles."""

from sqlalchemy.orm import Session

from .models import CrawlRun, CrawlSource
from .source_profiles import CURRENT_PROFILE_VERSION, RETIRED_PROFILE_IDS, profiles


PROFILE_ALIASES = {
    "thuephongtro": "mairent",
    "dothi": "dananghomii",
    "bannha": "danangflats",
    "batdongsanpro": "properly",
    "datvietvang": "livingdanang",
    "viraland": "nestvn",
    "reddit-danang": "green-residence",
}


def _apply_profile(source: CrawlSource, profile: dict, *, preserve_approval: bool = False) -> None:
    was_approved = preserve_approval and bool(source.approved_at or (source.config or {}).get("terms_checked") or source.enabled)
    source.profile_id = profile["id"]
    source.profile_version = CURRENT_PROFILE_VERSION
    source.name = profile["name"]
    source.kind = profile["kind"]
    source.spider = None if profile["kind"] == "manual" else "generic"
    source.start_url = profile["start_url"]
    cfg = dict(profile["config"])
    if was_approved:
        cfg["terms_checked"] = True
    cfg["profile_version"] = CURRENT_PROFILE_VERSION
    source.config = cfg
    source.connector_type = profile["connector_type"]
    source.integration_status = profile["integration_status"]


def sync_source_registry(db: Session) -> dict[str, int]:
    """Add missing profiles and upgrade outdated profile_version without resetting operator approvals."""
    registry = {profile["id"]: profile for profile in profiles()}
    retired_sources = db.query(CrawlSource).filter(CrawlSource.profile_id.in_(RETIRED_PROFILE_IDS)).all()
    retired_ids = [source.id for source in retired_sources]
    if retired_ids:
        db.query(CrawlRun).filter(CrawlRun.source_id.in_(retired_ids)).delete(synchronize_session=False)
        db.query(CrawlSource).filter(CrawlSource.id.in_(retired_ids)).delete(synchronize_session=False)
        db.flush()

    sources: dict[str, CrawlSource] = {}
    for source in db.query(CrawlSource).all():
        if source.profile_id:
            sources[source.profile_id] = source
    for source in db.query(CrawlSource).filter(CrawlSource.profile_id.is_(None)).all():
        pid = (source.config or {}).get("profile_id")
        if pid and pid in registry and pid not in sources:
            source.profile_id = pid
            sources[pid] = source

    migrated = 0
    for old_id, new_id in PROFILE_ALIASES.items():
        legacy = sources.get(old_id)
        if not legacy or new_id not in registry:
            continue
        if new_id in sources or legacy.approved_at or legacy.enabled:
            # Keep a potentially customized legacy source but detach it from the
            # versioned registry so future syncs remain idempotent.
            legacy.profile_id = None
            legacy.enabled = False
            legacy.status = "paused"
        else:
            _apply_profile(legacy, registry[new_id])
            sources[new_id] = legacy
        sources.pop(old_id, None)
        migrated += 1

    updated = 0
    for pid, profile in registry.items():
        existing_src = sources.get(pid)
        if not existing_src:
            continue
        cur_ver = int(existing_src.profile_version or (existing_src.config or {}).get("profile_version") or 1)
        if cur_ver < CURRENT_PROFILE_VERSION:
            _apply_profile(existing_src, profile, preserve_approval=True)
            updated += 1

    existing = set(sources)
    created = 0
    for profile in registry.values():
        if profile["id"] in existing:
            continue
        db.add(CrawlSource(
            name=profile["name"],
            kind=profile["kind"],
            spider=None if profile["kind"] == "manual" else "generic",
            start_url=profile["start_url"],
            frequency_minutes=60,
            enabled=False,
            status="paused",
            config=dict(profile["config"]),
            profile_id=profile["id"],
            profile_version=CURRENT_PROFILE_VERSION,
            connector_type=profile["connector_type"],
            integration_status=profile["integration_status"],
        ))
        created += 1
    db.commit()
    total = db.query(CrawlSource).filter(CrawlSource.profile_id.is_not(None)).count()
    return {"created": created, "migrated": migrated, "updated": updated, "retired": len(retired_ids), "total": total}
