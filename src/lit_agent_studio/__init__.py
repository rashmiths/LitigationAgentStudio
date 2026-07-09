"""Litigation Agent Studio — backend core.

A workflow studio for litigators built from small, composable *agent blocks*.
Each agent is a single-purpose worker that calls tools, runs a loop until its
task is done, cannot spawn sub-agents, and passes typed data artifacts to the
next agent.

This package provides the shared foundation (config, db, object storage, the
typed-artifact framework, and the agent/tool base classes) plus the first
precursor agent: the Normalizer.
"""

__version__ = "0.1.0"
