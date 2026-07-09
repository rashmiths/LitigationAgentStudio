"""Case intake — the up-front "tell us about the case" form.

Captures the basics a lawyer fills before analysis (title, which side they act
for, client + opposing party, matter type, forum) and derives the initial
``AlignmentSeed`` (who-vs-whom) that Graph Builder consumes. This is the source of
party alignment — NOT Counsel-Query (which was moved to the end of the pipeline).
"""

from .schemas import (
    ActingFor,
    AlignmentSeed,
    MatterType,
    Party,
    Relationship,
)

__all__ = [
    "ActingFor",
    "AlignmentSeed",
    "MatterType",
    "Party",
    "Relationship",
]
