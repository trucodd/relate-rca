"""Naive keyword-RAG baseline - the deliberate "villain" of the demo.

It does what most people would ship first: vector-ish keyword retrieval over
log lines, then majority-vote the service from the retrieved lines.

It has NO access to the dependency graph, so when symptoms propagate upstream
the best it can do is point at the loudest victim. That failure is exactly the
point: it demonstrates that the answer lives in the relationships, not in any
single document.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from rca_agent.schema import Prediction
from rca_agent.store.graph import RelateGraph

_STOPWORDS = {
    "the", "a", "an", "on", "for", "after", "in", "is", "of", "to", "and",
    "at", "by", "from", "with", "was", "were", "this", "that", "it", "be",
    "over", "above", "during",
}
_TOKEN = re.compile(r"[a-z0-9_\-]+")


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]


class NaiveRAG:
    LEVEL_WEIGHT = {"ERROR": 2.0, "WARN": 1.5, "INFO": 0.5}

    def __init__(self, db: RelateGraph):
        self.db = db

    def predict(self, incident_id: str) -> Prediction:
        alerts = self.db.get_alerts(incident_id)
        docs = self.db.search_logs(incident_id, limit=100000)
        if not docs:
            # No logs at all: fall back to majority alert service.
            sev = Counter({a["service"]: 0 for a in alerts})
            for a in alerts:
                sev[a["service"]] += {"critical": 3, "high": 2, "medium": 1, "low": 0.5}.get(a["severity"], 1)
            svc = sev.most_common(1)[0][0] if sev else "unknown"
            return Prediction(incident_id=incident_id, predicted_service=svc,
                              rationale="no log lines found; majority alert service")

        # Tiny TF-IDF over log lines; query = concatenated alert messages.
        doc_tokens = [_tokens(d["message"]) for d in docs]
        n_docs = len(doc_tokens)
        df: Counter = Counter()
        for toks in doc_tokens:
            df.update(set(toks))
        idf = {t: math.log(n_docs / c) + 0.01 for t, c in df.items()}

        def vec(toks: list[str]) -> dict[str, float]:
            tf = Counter(toks)
            return {t: c * idf.get(t, 0.0) for t, c in tf.items()}

        doc_vecs = [vec(toks) for toks in doc_tokens]
        query = vec(_tokens(" ".join(a["message"] for a in alerts)))
        scores = []
        for i, dv in enumerate(doc_vecs):
            s = sum(w * dv.get(t, 0.0) for t, w in query.items())
            scores.append((s, i))
        scores.sort(reverse=True)
        top = scores[:15]

        weighted: Counter = Counter()
        for _s, i in top:
            weighted[docs[i]["service"]] += self.LEVEL_WEIGHT.get(docs[i]["level"], 0.5)
        predicted = weighted.most_common(1)[0][0]
        retrieved = [
            f"{docs[i]['ts']} {docs[i]['service']:20s} {docs[i]['level']:5s} {docs[i]['message'][:90]}"
            for _s, i in top[:5]
        ]
        return Prediction(
            incident_id=incident_id,
            predicted_service=predicted,
            rationale=(
                f"keyword retrieval over {n_docs} log lines; weighted majority of the "
                f"15 nearest lines lands on '{predicted}' (no graph access)"
            ),
            retrieved=retrieved,
        )
