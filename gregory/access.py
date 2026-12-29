"""The access report of Gregory: which chat client may use which tool, and which credentials stand behind them.

With an [access] section in config.toml the service writes the report as JSON into a directory at
every start, where an overview page of another service reads it. `python3 -m gregory access` prints it.
The report itself (format, classes, what it may never contain) is agent_tool_base.access; this module
says what Gregory holds and what it adds about a client.
"""
from __future__ import annotations

from typing import Callable

from agent_tool_base.access import CLASSES, SCHEMA, Credential, report, write

__all__ = ["CLASSES", "SCHEMA", "Credential", "client_extra", "credentials", "report", "write"]


def credentials(paths, backends=(), skills: bool = False) -> list[Credential]:
    """What this service holds: the token of every backend, and the key for the skills repository when it is used.
    `backends` is the names, or {name: backend}: then each backend says what kind of token it has."""
    kinds = {name: getattr(backends[name], "credential", "oauth") for name in backends} if isinstance(backends, dict) else {}
    out = [Credential(name, kinds.get(name, "oauth"), (paths.conf / name / "token",)) for name in sorted(backends)]
    if skills:
        out.append(Credential("skills", "deploy-key", (paths.skills_key,)))
    return out


def client_extra(asker) -> Callable[[str], dict]:
    """Numbers about a client that are no tools: how many skills it may name, its requests per day. Counts only."""
    def of(client: str) -> dict:
        found = {}
        if asker.skills is not None:
            found["skills"] = len(asker.skill_list(client))
        found["asks_per_day"] = asker.usage.limit
        return found

    return of
