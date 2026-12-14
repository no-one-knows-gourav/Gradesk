"""Graph structure: every graph compiles and has the nodes the docs describe."""

from bluescholar.ai.graphs.grading.graph import graph as grading
from bluescholar.ai.graphs.mapping_suggest.graph import graph as mapping
from bluescholar.ai.graphs.page_classify.graph import graph as page
from bluescholar.ai.graphs.paper_extract.graph import graph as paper
from bluescholar.ai.graphs.rubric_draft.graph import graph as rubric


def _nodes(g):
    return set(g.get_graph().nodes)


def test_grading_graph_fans_out_two_passes():
    assert {"build_context", "blank_answer", "grading_pass_1", "grading_pass_2", "combine"} <= _nodes(grading)


def test_rubric_graph_has_retry_loop():
    g = rubric.get_graph()
    assert {"draft", "check_sum"} <= set(g.nodes)
    assert any(e.source == "check_sum" and e.target == "draft" for e in g.edges)


def test_other_graphs_compile():
    for g in (mapping, page, paper):
        assert len(_nodes(g)) >= 3
