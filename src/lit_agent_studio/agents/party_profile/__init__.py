"""Party Profile — precursor #5.

For each CANONICAL party in the merged DisputeGraph, build a profile: legal capacity
(entity type), registration/official status, signatory authority, special statutory
status, and flagged evidence gaps. Reads the party's graph neighbourhood + document
excerpts. Domain- and jurisdiction-neutral (spec rule #5). Output: PartyProfiles.

CounselFacts (from the deferred Counsel-Query) is not yet available — v1 flags the
authority/status gaps it would fill; profiles update when new info arrives.
"""

from .agent import PartyProfileAgent, build_party_profile
from .schemas import FProfile, PartyProfile, PartyProfiles

__all__ = [
    "FProfile",
    "PartyProfile",
    "PartyProfileAgent",
    "PartyProfiles",
    "build_party_profile",
]
