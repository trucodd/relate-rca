"""The villain: keyword RAG has no graph, so it lands on victims."""


def test_baseline_predicts_a_service(db):
    from rca_agent.baseline.naive_rag import NaiveRAG

    pred = NaiveRAG(db).predict("INC-0001")
    assert pred.predicted_service in {s["name"] for s in db.all_services()}
    assert pred.retrieved  # it did retrieve evidence
    assert "no graph access" in pred.rationale
