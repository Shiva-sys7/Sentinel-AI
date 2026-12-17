from pathlib import Path


def load_runbooks() -> list[tuple[str, str, str]]:
    """Returns (title, service, body) for each sample runbook."""
    out = []
    for part in ("\n" + (Path(__file__).parent / "runbooks.md").read_text()).split("\n# ")[1:]:
        head, _, body = part.partition("\n")
        title, service = (s.strip() for s in head.split("|"))
        out.append((title, service, body.strip()))
    return out
