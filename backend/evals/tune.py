"""Grid search for correlation weights. DEV seeds only: python -m evals.tune"""

from datetime import timedelta
from itertools import product

from app.ai.correlation import Weights
from evals.correlation import DEV, cluster, prepare, score


def main() -> None:
    dev = prepare(DEV)
    results = []
    for text, recency, threshold, minutes in product(
        (0.1, 0.2, 0.3, 0.4, 0.5),
        (0.1, 0.2, 0.3, 0.4),
        (0.5, 0.55, 0.6, 0.65, 0.7, 0.75),
        (10, 15, 20, 30),
    ):
        w = Weights(
            text=text,
            topology=round(1 - text - recency, 2),
            recency=recency,
            threshold=threshold,
            window=timedelta(minutes=minutes),
        )
        results.append((score(dev, lambda p, w=w: cluster(p, w))["f1"], w))
    results.sort(key=lambda r: -r[0])
    for f1, w in results[:8]:
        print(f"{f1:.4f}  {w}")


if __name__ == "__main__":
    main()
