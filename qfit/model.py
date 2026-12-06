from dataclasses import dataclass

import networkx as nx


@dataclass(frozen=True)
class Site:
    id: str
    name: str
    lat: float
    lon: float


@dataclass
class Instance:
    sites: list[Site]
    weights: dict[str, float]
    graph: nx.Graph
