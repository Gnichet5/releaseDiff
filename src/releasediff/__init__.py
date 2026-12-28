"""ReleaseDiff package."""

from .engine import (
    VALID_POLICY_RULES,
    ComparisonResult,
    ComponentResult,
    MigrationFinding,
    MigrationRisk,
    PolicyRule,
    PolicyViolation,
    compare_manifests,
    evaluate_policy_gates,
)
from .manifest import (
    ComponentSpec,
    ManifestError,
    ReleaseManifest,
    dump_manifest,
    load_manifest,
    manifest_to_dict,
    parse_manifest,
)
from .snapshot import SnapshotError, create_snapshot, discover_checkouts

__all__ = [
    "VALID_POLICY_RULES",
    "ComparisonResult",
    "ComponentResult",
    "ComponentSpec",
    "ManifestError",
    "MigrationFinding",
    "MigrationRisk",
    "PolicyRule",
    "PolicyViolation",
    "ReleaseManifest",
    "SnapshotError",
    "compare_manifests",
    "create_snapshot",
    "discover_checkouts",
    "dump_manifest",
    "evaluate_policy_gates",
    "load_manifest",
    "manifest_to_dict",
    "parse_manifest",
]
