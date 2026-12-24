"""Deterministic, explicit-only registry for approved security checks (Phase 5.4)."""

from typing import Dict, List, Optional
from app.execution.security.base import SecurityCheck
from app.execution.security.contracts import (
    SecurityCheckCategory,
    SecurityCheckSpec,
)
from app.execution.security.exceptions import (
    DuplicateSecurityCheckError,
    UnknownSecurityCheckError,
)


class SecurityCheckRegistry:
    """
    Registry of explicitly registered and approved SecurityCheck implementations.

    Does NOT perform automatic module discovery, dynamic imports, or arbitrary plugin loading.
    """

    def __init__(self) -> None:
        self._checks: Dict[str, SecurityCheck] = {}

    def register(self, check: SecurityCheck) -> None:
        """Explicitly register a check instance; reject duplicate check IDs."""
        check_id = check.spec.check_id
        if check_id in self._checks:
            raise DuplicateSecurityCheckError(
                f"Security check '{check_id}' is already registered.",
                check_id=check_id,
            )
        self._checks[check_id] = check

    def unregister(self, check_id: str) -> bool:
        """Remove a registered check by ID. Returns True if it existed."""
        return self._checks.pop(check_id.strip().lower(), None) is not None

    def has(self, check_id: str) -> bool:
        return check_id.strip().lower() in self._checks

    def get(self, check_id: str) -> SecurityCheck:
        norm = check_id.strip().lower()
        check = self._checks.get(norm)
        if check is None:
            raise UnknownSecurityCheckError(
                f"Security check '{norm}' is not registered.",
                check_id=norm,
            )
        return check

    def list_specs(self) -> List[SecurityCheckSpec]:
        """Return metadata for all registered checks sorted deterministically by check_id."""
        return [self._checks[cid].spec for cid in sorted(self._checks.keys())]

    def list_by_category(self, category: SecurityCheckCategory) -> List[SecurityCheckSpec]:
        """Return registered check specs belonging to category, sorted by check_id."""
        return [
            self._checks[cid].spec
            for cid in sorted(self._checks.keys())
            if self._checks[cid].spec.category == category
        ]

    def resolve(
        self,
        *,
        check_ids: Optional[List[str]] = None,
        categories: Optional[List[SecurityCheckCategory]] = None,
    ) -> List[SecurityCheck]:
        """
        Resolve requested checks deterministically.

        - If check_ids are supplied, every ID must be explicitly registered (unknown IDs fail).
        - If categories are also supplied, results are intersected.
        - If only categories are supplied, all registered checks in those categories are returned.
        - Ordering is always deterministic (sorted by check_id).
        """
        cat_set = set(categories) if categories else None
        if check_ids is not None:
            resolved_ids = sorted({cid.strip().lower() for cid in check_ids})
            checks = [self.get(cid) for cid in resolved_ids]
            if cat_set is not None:
                checks = [c for c in checks if c.spec.category in cat_set]
            return checks

        if cat_set is not None:
            return [
                self._checks[cid]
                for cid in sorted(self._checks.keys())
                if self._checks[cid].spec.category in cat_set
            ]

        return [self._checks[cid] for cid in sorted(self._checks.keys())]
