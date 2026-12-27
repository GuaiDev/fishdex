"""Equivalence and memory bounds for the standalone array accumulator."""

import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest

from src.services.stretch_clustering import _accumulate_upstream_km
from src.services.upstream_accumulation import accumulate_upstream


def _arrays(edges):
    values = np.asarray(edges, dtype=np.float64).reshape(-1, 3)
    return values[:, 0].astype(np.int64), values[:, 1].astype(np.int64), values[:, 2]


def _assert_legacy_equivalence(starts, ends, lengths):
    segments = [
        SimpleNamespace(ogf_id=i, start_node=u, end_node=v, length_m=float(length))
        for i, (u, v, length) in enumerate(zip(starts, ends, lengths))
    ]
    expected = np.array(list(_accumulate_upstream_km(segments).values()))
    originals = [a.copy() for a in (starts, ends, lengths)]
    actual = accumulate_upstream(starts, ends, lengths)
    assert actual.shape == lengths.shape
    assert actual.dtype == np.float64
    assert np.max(np.abs(actual - expected), initial=0) < 0.01
    for original, current in zip(originals, (starts, ends, lengths)):
        np.testing.assert_array_equal(current, original)
    return actual


@pytest.mark.parametrize(
    "edges",
    [
        [],
        [(1, 2, 1500)],
        [(1, 2, 100), (2, 3, 200), (3, 4, 300)],
        # Split, then confluence; the upstream total is shared, not copied.
        [(0, 1, 1000), (1, 2, 200), (1, 3, 300), (2, 4, 400), (3, 4, 500), (4, 5, 600)],
        # Internal cycle lengths, two outlets and incoming tributaries.
        [(0, 1, 100), (1, 2, 200), (2, 1, 300), (2, 3, 400), (1, 4, 500), (5, 2, 600)],
        # Several segment edges can connect the same pair of components.
        [(0, 1, 100), (1, 2, 200), (2, 1, 300), (1, 3, 400), (2, 3, 500), (2, 4, 600)],
        [(1, 1, 100), (1, 2, 200), (2, 2, 300), (10, 11, 0), (11, 12, 100)],
        [(1, 2, 100), (1, 2, 200), (1, 3, 300), (2, 4, 400), (3, 4, 500)],
        # Zero-length edges still count as downstream branches.
        [(0, 1, 1000), (1, 2, 0), (1, 3, 0), (2, 4, 100)],
        [(1, 2, 100), (2, 3, 200), (3, 1, 300)],
        # Many parallel edges must not overflow adjacency storage.
        [(1, 2, 1)] * 256 + [(2, 3, 100)],
    ],
)
def test_equivalent_to_legacy(edges):
    _assert_legacy_equivalence(*_arrays(edges))


def test_split_counts_distinct_successors_and_preserves_segment_order():
    actual = _assert_legacy_equivalence(
        *_arrays([(0, 1, 1000), (1, 2, 200), (1, 2, 300), (1, 3, 400), (2, 4, 500)])
    )
    np.testing.assert_array_equal(actual, [1, 0.7, 0.8, 0.9, 1.5])


@pytest.mark.parametrize("seed", range(10))
def test_random_graphs_with_cycles_and_parallel_edges(seed):
    rng = np.random.default_rng(seed)
    # Large and negative int64 IDs cannot be used directly as sparse indices.
    ids = np.arange(150, dtype=np.int64) * 100000000000 - 2**62
    starts = ids[rng.integers(0, ids.size, 500)]
    ends = ids[rng.integers(0, ids.size, 500)]
    lengths = rng.uniform(0, 10000, starts.size)
    order = rng.permutation(starts.size)
    _assert_legacy_equivalence(starts[order], ends[order], lengths[order])


def test_float32_lengths_and_readonly_strided_inputs():
    starts = np.arange(20, dtype=np.int64)[::2]
    ends = starts + 2
    lengths = np.full(starts.size, 123.5, dtype=np.float32)
    for array in (starts, ends, lengths):
        array.flags.writeable = False
    _assert_legacy_equivalence(starts, ends, lengths)


@pytest.mark.parametrize(
    "starts,ends,lengths",
    [
        ([1], np.array([2]), np.array([1.0])),
        (np.array([[1]]), np.array([2]), np.array([1.0])),
        (np.array([1], dtype=np.int32), np.array([2]), np.array([1.0])),
        (np.array([1]), np.array([2.0]), np.array([1.0])),
        (np.array([1]), np.array([2]), np.array([1])),
        (np.array([1]), np.array([2, 3]), np.array([1.0])),
        (np.array([1]), np.array([2]), np.array([-1.0])),
        (np.array([1]), np.array([2]), np.array([np.nan])),
        (np.array([1]), np.array([2]), np.array([np.inf])),
    ],
)
def test_rejects_invalid_arrays(starts, ends, lengths):
    with pytest.raises(ValueError):
        accumulate_upstream(starts, ends, lengths)


def test_memory_shape_is_compact_and_linear():
    # Warm imports/native setup before measuring algorithm allocations. The
    # 200k chain also proves the traversal is iterative, not recursion-limited.
    accumulate_upstream(*_arrays([(0, 1, 1)]))
    peaks = []
    for size in (50_000, 200_000):
        starts = np.arange(size, dtype=np.int64)
        ends = starts + 1
        lengths = np.full(size, 1000.0)
        tracemalloc.start()
        try:
            result = accumulate_upstream(starts, ends, lengths)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        np.testing.assert_array_equal(result, np.arange(1, size + 1))
        # Includes numpy/SciPy numeric buffers tracked by tracemalloc, excludes
        # caller-owned inputs and process/import RSS. Well below 5.7 KB/segment
        # of the legacy whole-network build; allows array workspace headroom.
        assert peak < size * 256 + 2 * 1024**2
        peaks.append(peak)
    assert peaks[1] < peaks[0] * 4.5
