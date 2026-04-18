"""
Resolves a host_selector dict to a queryset of Host objects.

Supported formats:
  {"host_ids": ["uuid1", "uuid2"]}
  {"tags": {"role": "db", "dc": "ams"}}
  {"host_ids": [...], "tags": {...}}  — union of both
"""
from apps.hosts.models import Host


def resolve_hosts(host_selector: dict):
    """Return a queryset of active Hosts matching the selector."""
    qs = Host.objects.filter(is_active=True)

    if "host_ids" in host_selector and "tags" in host_selector:
        # Union: hosts by ID OR matching tags
        from django.db.models import Q
        tag_q = _build_tag_query(host_selector["tags"])
        qs = qs.filter(Q(id__in=host_selector["host_ids"]) | tag_q)

    elif "host_ids" in host_selector:
        qs = qs.filter(id__in=host_selector["host_ids"])

    elif "tags" in host_selector:
        qs = qs.filter(_build_tag_query(host_selector["tags"]))

    return qs


def _build_tag_query(tags: dict):
    """
    Build a Q object for JSON metadata tag matching.
    Each tag key/value must exist in host.metadata.
    MySQL JSON_CONTAINS or path lookup via __contains.
    """
    from django.db.models import Q
    q = Q()
    for key, value in tags.items():
        # Django ORM: metadata__<key>=value uses JSON path lookup
        q &= Q(**{f"metadata__{key}": value})
    return q
