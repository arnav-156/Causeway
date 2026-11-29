"""TASK-204: causal graph and forward taint closure (COMP-causal-graph, REQ-007)."""
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from causeway.causal_graph import CausalGraph  # noqa: E402
from causeway.provenance_log import ProvenanceLog  # noqa: E402


def test_precise_closure_follows_everything_that_read_the_bad_write(incident):
    c = CausalGraph(incident).closure([2])
    assert c.events == (2, 3, 4)
    assert c.versions == (("payment/1", 1), ("report/day", 1), ("vendor/42/bank", 2))
    assert c.agents == ("intake", "payments", "reporting")


def test_work_off_the_path_is_left_alone(incident):
    c = CausalGraph(incident).closure([2])
    assert not {1, 5, 7, 8} & set(c.events)  # earlier, unrelated, honest fix, and reads of the fix


def test_session_mode_over_approximates_and_is_a_superset(incident):
    both = CausalGraph(incident).both([2])
    precise, session = set(both["precise"].events), set(both["session"].events)
    assert precise < session
    assert session - precise == {6, 8}  # intake's later note; reporting after it saw tainted data
    assert ("vendor/99/note", 1) in both["session"].versions


def test_parent_links_propagate_taint(incident):
    log = ProvenanceLog()
    for e in incident:
        log.append(e.agent, e.kind, read_set=e.read_set, write_set=e.write_set, parents=e.parents)
    log.append("payments", "msg", parents=[2])  # e.g. acted on a message sent by the bad event
    assert 9 in CausalGraph(log.events()).closure([2]).events
    log.close()


def test_ancestors_support_attribution(incident):
    g = CausalGraph(incident)
    assert g.ancestors(4) == {1, 2, 3}  # report <- payment <- bad bank write <- original record
    assert g.ancestors(8) == {7}


def test_result_independent_of_event_order(incident):
    shuffled = list(incident)
    random.Random(7).shuffle(shuffled)
    assert CausalGraph(shuffled).both([2]) == CausalGraph(incident).both([2])


def test_multiple_seeds(incident):
    assert CausalGraph(incident).closure([5, 2]).events == (2, 3, 4, 5)


# ------------------------------------------------------------------ negative cases
def test_bad_inputs_rejected(incident):
    g = CausalGraph(incident)
    with pytest.raises(KeyError):
        g.closure([99])
    with pytest.raises(ValueError):
        g.closure([])
    with pytest.raises(ValueError):
        g.closure([2], mode="everything")
