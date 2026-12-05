"""Interpretação de robots.txt conforme a RFC 9309.

``urllib.robotparser`` não trata os curingas ``*`` e ``$``, o que liberaria URLs
proibidas; por isso há uma implementação própria.
"""

from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from urllib.parse import quote

_UNRESERVED = set(string.ascii_letters + string.digits + "-._~")


def normalize_path(path: str) -> str:
    """Forma canônica de percent-encoding para comparar regras e caminhos."""
    encoded = quote(path, safe="!#$%&'()*+,/:;=?@[]-._~")

    def canonical(match: re.Match) -> str:
        character = chr(int(match.group(1), 16))
        return character if character in _UNRESERVED else match.group(0).upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", canonical, encoded)


def path_matches(pattern: str, path: str) -> bool:
    """Casamento de prefixo com ``*`` e âncora ``$``, em tempo linear."""
    anchored = pattern.endswith("$")
    parts = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(parts[0]):
        return False
    position = len(parts[0])
    if len(parts) == 1:
        return position == len(path) if anchored else True
    for part in parts[1:-1]:
        found = path.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    last = parts[-1]
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) >= 0


@dataclass
class Group:
    rules: list[tuple[bool, str]] = field(default_factory=list)
    crawl_delay: float | None = None


class Robots:
    def __init__(self, text: str = ""):
        self.groups: dict[str, Group] = {}
        agents: list[str] = []
        reading_agents = False
        for line in text.lstrip("﻿").splitlines():
            key, separator, value = line.split("#", 1)[0].partition(":")
            if not separator:
                continue
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if not reading_agents:
                    agents = []
                agents.append(value.split("/")[0].lower())
                self.groups.setdefault(agents[-1], Group())
                reading_agents = True
                continue
            if key not in ("allow", "disallow", "crawl-delay"):
                continue
            reading_agents = False
            for agent in agents:
                group = self.groups[agent]
                if key == "crawl-delay":
                    try:
                        delay = float(value)
                    except ValueError:
                        continue
                    if 0 <= delay < float("inf"):
                        group.crawl_delay = delay
                elif value:
                    group.rules.append((key == "allow", normalize_path(value)))

    def _group(self, agent: str) -> Group | None:
        token = agent.split("/")[0].lower()
        return self.groups.get(token) or self.groups.get("*")

    @staticmethod
    def _verdict(group: Group, path: str) -> bool:
        target = normalize_path(path)
        matches = [(len(rule), allow) for allow, rule in group.rules if path_matches(rule, target)]
        # Regra mais longa vence; no empate, Allow vence.
        return max(matches)[1] if matches else True

    def allowed(self, agent: str, path: str) -> bool:
        group = self._group(agent)
        return True if group is None else self._verdict(group, path)

    def explicitly_disallows(self, agent: str, path: str) -> bool:
        """Verdadeiro só se houver grupo nomeado para ``agent`` que proíba ``path``."""
        group = self.groups.get(agent.lower())
        return group is not None and not self._verdict(group, path)

    def crawl_delay(self, agent: str) -> float | None:
        group = self._group(agent)
        return None if group is None else group.crawl_delay
