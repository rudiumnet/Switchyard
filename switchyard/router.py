"""Compatibility graph and route planner.

Nodes are format ids, edges are Capabilities contributed by engines that are actually usable on this machine.
The planner prefers direct routes, allows at most one intermediate format, and never routes THROUGH a lossy hop:
an indirect route is only offered when every intermediate step keeps the content intact (lossless/structural).
"""
from __future__ import annotations

from collections import defaultdict

from .model import Capability, LOSSY, Route

MAX_HOPS = 2


class Router:
    def __init__(self, caps: list[Capability]):
        self.caps = caps
        self._out: dict[str, list[Capability]] = defaultdict(list)
        for c in caps:
            self._out[c.src].append(c)

    def direct(self, src: str, dst: str) -> list[Capability]:
        return sorted((c for c in self._out.get(src, []) if c.dst == dst), key=lambda c: c.cost)

    def routes_from(self, src: str) -> dict[str, Route]:
        """Best route to every reachable format (lowest cost, fewest hops, direct preferred)."""
        best: dict[str, Route] = {}

        def offer(route: Route):
            cur = best.get(route.dst)
            if cur is None or (len(route.steps), route.cost) < (len(cur.steps), cur.cost):
                best[route.dst] = route

        for c1 in self._out.get(src, []):
            offer(Route([c1]))
        if MAX_HOPS >= 2:
            for c1 in self._out.get(src, []):
                if c1.loss == LOSSY:
                    continue
                for c2 in self._out.get(c1.dst, []):
                    if c2.dst == src or c2.dst == c1.dst:
                        continue
                    if c2.dst in best and len(best[c2.dst].steps) == 1:
                        continue
                    offer(Route([c1, c2]))
        return best

    def best(self, src: str, dst: str) -> Route | None:
        return self.routes_from(src).get(dst)

    def sources(self) -> set[str]:
        return set(self._out)

    def destinations(self) -> set[str]:
        return {c.dst for c in self.caps}
