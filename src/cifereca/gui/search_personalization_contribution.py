"""CoreUI-owned presentation state for the pending #2311 contribution.

This is not a plugin ABI and has no access to personal preferences or rows.
Activation/controls will be mounted through the public extension separately.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class SearchPersonalizationContribution:
    strict: bool = False
