# Shelved for every student: the app's Novel menu item opens it on any track.
OPEN_TO_ALL_SLUGS = frozenset({"literature-in-english"})


def library_shelf(
    subjects: list, counts: dict[str, int], track: str | None
) -> list[dict]:
    """The student's shelf: active CORE, own-track and open-to-all subjects."""
    wanted = {"CORE", track.strip().upper()} if track else None
    return [
        {
            "id": subject.id,
            "name": subject.name,
            "slug": subject.slug,
            "code": subject.code,
            "description": getattr(subject, "description", None),
            "trackCategory": subject.track_category,
            "resourceCount": counts.get(subject.id, 0),
        }
        for subject in subjects
        if subject.is_active
        and (
            wanted is None
            or subject.track_category in wanted
            or subject.slug in OPEN_TO_ALL_SLUGS
        )
    ]
