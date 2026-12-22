"""Every node on a ``HashRing`` has at least one virtual point (Effect-TS/effect#11900): a
weight times ``base_weight`` that rounded to zero left the node on the ring with none, so
nothing was ever placed on it. Ports of the tests added there to Effect's HashRing.test.ts."""

from dataclasses import dataclass
from typing import Literal

import pytest

from pyfect.hash_ring import HashRing


@dataclass(frozen=True)
class Node:
    key: str

    def primary_key(self) -> str:
        return self.key


@pytest.mark.parametrize("method", ["add", "add_many"])
def test_a_low_weight_node_is_reachable_until_removed(method: Literal["add", "add_many"]):
    """add/addMany keeps a low-weight node reachable until removal"""
    node = Node("node")
    ring = HashRing[Node](base_weight=1)
    if method == "add":
        ring.add(node, weight=0.1)
    else:
        ring.add_many([node], weight=0.1)
    assert ring.has(node)
    assert ring.get("request") is node
    ring.remove(node)
    assert not ring.has(node)
    assert ring.get("request") is None


def test_get_shards_gives_a_low_weight_node_shards_beside_heavier_ones():
    """getShards assigns shards to a low-weight node alongside heavier nodes"""
    low = Node("node-low")
    ring = HashRing[Node](base_weight=1)
    ring.add(low, weight=0.1)
    ring.add_many([Node("node-a"), Node("node-b")], weight=1.25)
    assert low in (ring.get_shards(3) or [])
