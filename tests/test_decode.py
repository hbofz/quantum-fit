import pytest
from conftest import path_instance

from qfit.quantum.decode import best_sample, decode_bits, random_control


def test_bit_order_is_insertion_order():
    assert decode_bits("100", ["z", "a", "m"]) == ["z"]


def test_wrong_length_names_both_lengths():
    with pytest.raises(ValueError, match="2.*3"):
        decode_bits("10", ["a", "b", "c"])


def test_picks_heaviest_feasible():
    inst = path_instance([2, 3, 2])           # ids 0-1-2 in a path
    s = best_sample(inst, ["0", "1", "2"], {"010": 300, "101": 200})
    assert s.nodes == frozenset({"0", "2"}) and not s.repaired and s.feasible_shots == 500


def test_all_infeasible_is_repaired():
    inst = path_instance([2, 3, 2])
    s = best_sample(inst, ["0", "1", "2"], {"111": 500})
    assert inst.graph.subgraph(s.nodes).number_of_edges() == 0 and s.repaired and s.feasible_shots == 0


def test_repair_drops_lowest_weight_then_larger_id():
    inst = path_instance([2, 2, 5])
    # conflicts 0-1 and 1-2: drop "1" (weight 2, tie with "0" broken by larger id)
    s = best_sample(inst, ["0", "1", "2"], {"111": 10})
    assert s.nodes == frozenset({"0", "2"}) and s.weight == 7.0 and s.count == 10 and s.total_shots == 10


def test_count_merges_shots_that_decode_to_the_same_set():
    inst = path_instance([2, 3, 2])
    s = best_sample(inst, ["0", "1"], {"01": 4, "11": 6})
    # "11" repairs to {"1"}, so the winner {"1"} collects all 10 shots
    assert s.nodes == frozenset({"1"}) and s.count == 10 and not s.repaired
    assert s.feasible_shots == 4 and s.total_shots == 10


def test_tie_on_weight_prefers_higher_count_then_sorted_ids():
    inst = path_instance([1, 1, 1, 1])
    s = best_sample(inst, ["0", "1", "2", "3"], {"1010": 3, "0101": 7})
    assert s.nodes == frozenset({"1", "3"}) and s.count == 7
    s = best_sample(inst, ["0", "1", "2", "3"], {"1010": 5, "0101": 5})
    assert s.nodes == frozenset({"0", "2"})


def test_section_subset_ignores_outside_conflicts():
    inst = path_instance([1, 1, 1, 1])
    # "0" and "2" both conflict with "1", which is outside this section
    s = best_sample(inst, ["0", "2"], {"11": 5})
    assert s.nodes == frozenset({"0", "2"}) and not s.repaired and s.feasible_shots == 5


def test_empty_counts_raise():
    with pytest.raises(ValueError):
        best_sample(path_instance([1]), ["0"], {})


def test_non_binary_bitstring_rejected():
    with pytest.raises(ValueError, match="other than 0 and 1"):
        decode_bits("1x0", ["a", "b", "c"])


def test_random_control_matches_density_and_is_seeded():
    inst = path_instance([2, 3, 2, 1])
    ids = ["0", "1", "2", "3"]
    ctl = random_control(inst, ids, {"1010": 250, "0000": 250})
    assert ctl["density"] == 0.25 and ctl == random_control(inst, ids, {"1010": 250, "0000": 250})
    assert 0 < ctl["mean"] <= ctl["max"] <= 5 and ctl["shots"] == 500 and ctl["seed"] == 0
