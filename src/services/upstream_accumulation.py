"""Compact, database-independent upstream channel-length accumulation."""

import numpy as np
from numpy.typing import NDArray
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components


def accumulate_upstream(
    start_nodes: NDArray[np.int64],
    end_nodes: NDArray[np.int64],
    length_m: NDArray[np.floating],
) -> NDArray[np.float64]:
    """Return inclusive upstream km in input segment order, rounded to 0.001 km.

    Inputs are equally sized 1-D arrays: int64 endpoint IDs and finite,
    nonnegative floating-point lengths in metres. Inputs are never modified.
    Memory is O(segments + distinct nodes), using numeric arrays and sparse CSR
    matrices, with no Python graph or per-segment Python objects.

    Match ``stretch_clustering._accumulate_upstream_km``: condense cycles,
    sum all lengths inside each component, and split its accumulated total
    evenly among distinct downstream *components* (not parallel segments).
    Each component edge carries the sum of its segment lengths downstream.
    A segment's result is its start component's share plus its own length;
    this also preserves the legacy treatment of segments inside cycles.
    """
    arrays = (start_nodes, end_nodes, length_m)
    if any(not isinstance(a, np.ndarray) or a.ndim != 1 for a in arrays):
        raise ValueError("inputs must be one-dimensional numpy arrays")
    if start_nodes.dtype != np.int64 or end_nodes.dtype != np.int64:
        raise ValueError("node arrays must have int64 dtype")
    if not np.issubdtype(length_m.dtype, np.floating):
        raise ValueError("length_m must have floating-point dtype")
    if not (start_nodes.size == end_nodes.size == length_m.size):
        raise ValueError("inputs must have equal lengths")
    if not np.all(np.isfinite(length_m)) or np.any(length_m < 0):
        raise ValueError("length_m must be finite and nonnegative")
    n_segments = length_m.size
    if not n_segments:
        return np.empty(0, dtype=np.float64)

    nodes, endpoints = np.unique(np.concatenate((start_nodes, end_nodes)), return_inverse=True)
    n_nodes = nodes.size
    del nodes
    starts, ends = endpoints[:n_segments], endpoints[n_segments:]
    graph = csr_matrix((np.ones(n_segments, dtype=bool), (starts, ends)), shape=(n_nodes, n_nodes))
    n_components, labels = connected_components(graph, directed=True, connection="strong")
    del graph
    sources, targets = labels[starts], labels[ends]
    del endpoints, starts, ends, labels
    external = sources != targets
    total = np.bincount(sources[~external], weights=length_m[~external], minlength=n_components)
    # CSR coalesces parallel component edges, preserving their summed lengths
    # while giving one successor/indegree entry per distinct component pair.
    dag = csr_matrix(
        (length_m[external], (sources[external], targets[external])),
        shape=(n_components, n_components),
        dtype=np.float64,
    )
    del targets, external
    outdegree = np.diff(dag.indptr)
    indegree = np.bincount(dag.indices, minlength=n_components)
    queue = np.empty(n_components, dtype=np.int64)
    roots = np.flatnonzero(indegree == 0)
    tail = roots.size
    queue[:tail] = roots
    del roots
    head = 0
    while head < tail:
        component = queue[head]
        head += 1
        total[component] /= max(outdegree[component], 1)
        for edge in range(dag.indptr[component], dag.indptr[component + 1]):
            successor = dag.indices[edge]
            total[successor] += total[component] + dag.data[edge]
            indegree[successor] -= 1
            if indegree[successor] == 0:
                queue[tail] = successor
                tail += 1

    return np.round((total[sources] + length_m) / 1000.0, 3)
