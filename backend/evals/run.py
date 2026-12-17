"""Runs every quality evaluation and writes docs/metrics/quality.json.

python -m evals.run            # local, free, deterministic
python -m evals.run --claude   # also scores Claude on 40 incidents (needs an API key)
"""

import argparse
import asyncio
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.analysis import AnalysisFailed, ClaudeAnalyzer, rank_root_services, search_query
from app.ai.correlation import Weights
from app.ai.embeddings import Embedder, make_embedder
from app.ai.retrieval import find_runbooks, search
from app.config import get_settings
from app.db import dispose, session_factory
from app.models import Tenant
from app.seed import create_tenant
from evals.correlation import (
    DEV,
    TEST,
    ablations,
    all_incidents,
    by_fingerprint,
    by_service,
    cluster,
    evidence,
    main_incidents,
    prepare,
    root_cause,
    score,
)
from evals.queries import KEYWORD, PARAPHRASE

OUT = Path(__file__).resolve().parents[2] / "docs" / "metrics" / "quality.json"


def rounded(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    return round(value, 3) if isinstance(value, float) else value


async def retrieval(db: AsyncSession, tenant_id: Any, embedder: Embedder) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for mode in ("text", "vector", "hybrid"):
        out[mode] = {}
        for name, cases in (
            ("keyword", KEYWORD),
            ("paraphrase", PARAPHRASE),
            ("all", KEYWORD + PARAPHRASE),
        ):
            totals: dict[str, float] = defaultdict(float)
            for question, expected in cases:
                hits = await search(db, tenant_id, question, embedder, limit=10, mode=mode)
                titles = list(dict.fromkeys(h.runbook_title for h in hits))
                rank = titles.index(expected) + 1 if expected in titles else None
                totals["recall_at_1"] += rank == 1
                totals["recall_at_3"] += rank is not None and rank <= 3
                totals["mrr"] += 1 / rank if rank else 0
            out[mode][name] = {k: v / len(cases) for k, v in totals.items()} | {"n": len(cases)}
    return out


async def main(with_claude: bool) -> None:
    test, weights = prepare(TEST), Weights()
    report: dict[str, Any] = {
        "data": {
            "source": "synthetic, see backend/app/demo/scenarios.py",
            "dev_worlds": len(DEV),
            "test_worlds": len(TEST),
        },
        "correlation": {
            "fingerprint_only": score(test, by_fingerprint),
            "group_by_service": score(test, by_service),
            "sentinel": score(test, lambda p: cluster(p, weights)),
            **{
                name: score(test, lambda p, w=w: cluster(p, w))
                for name, w in ablations(weights).items()
            },
        },
    }
    incidents = main_incidents(test, weights)
    report["root_cause"] = {"n": len(incidents), **root_cause(incidents)}

    embedder = make_embedder(get_settings())
    async with session_factory()() as db, db.begin():
        tenant_id = await create_tenant(db, "Evaluation")
        report["retrieval"] = {"embedder": embedder.name} | await retrieval(db, tenant_id, embedder)

        # End to end, on every incident including noise: was a runbook suggested, and was it
        # right? Compared with always suggesting the top hit.
        everything = all_incidents(test, weights)
        with_fit = sum(fitting is not None for fitting, _ in everything)
        counts = dict.fromkeys(("always", "with_cutoff"), (0, 0))
        for fitting, e in everything:
            query = search_query(e.groups, rank_root_services(e)[0])
            hits = await search(db, tenant_id, query, embedder)
            kept = [h for h in hits if h.similarity >= embedder.min_similarity]
            for name, found in (("always", hits), ("with_cutoff", kept)):
                if found:
                    shown, right = counts[name]
                    counts[name] = shown + 1, right + (found[0].runbook_title == fitting)
        report["runbook_suggestions"] = {
            "incidents": len(everything),
            "incidents_with_a_fitting_runbook": with_fit,
            **{
                name: {"shown": shown, "precision": right / shown, "coverage": right / with_fit}
                for name, (shown, right) in counts.items()
            },
        }

        if with_claude:
            analyzer, right, local, failed = ClaudeAnalyzer(get_settings()), 0, 0, 0
            for root, alerts in incidents[:40]:
                e = evidence(alerts)
                likely = rank_root_services(e)[0]
                local += likely == root
                e.chunks.extend(
                    await find_runbooks(db, tenant_id, search_query(e.groups, likely), embedder)
                )
                try:
                    right += (await analyzer.analyze(e)).draft.root_service == root
                except AnalysisFailed:
                    failed += 1
            report["claude_root_cause"] = {
                "n": 40,
                "model": analyzer.model,
                "claude": right / 40,
                "local_rules": local / 40,
                "failed": failed,
            }
        await db.execute(delete(Tenant).where(Tenant.id == tenant_id))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rounded(report), indent=2) + "\n")
    print(json.dumps(rounded(report), indent=2))


async def _run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--claude", action="store_true")
    args = parser.parse_args()
    if args.claude and not get_settings().anthropic_api_key:
        parser.error("--claude needs SENTINEL_ANTHROPIC_API_KEY")
    try:
        await main(args.claude)
    finally:
        await dispose()


if __name__ == "__main__":
    asyncio.run(_run())
