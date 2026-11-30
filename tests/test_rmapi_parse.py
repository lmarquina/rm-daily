"""Regression: rmapi v0.0.35 `ls` prints `[f]\tname` lines (no --json); IDs come from `stat`."""
from rmdaily import remarkable as r


def test_ls_parses_plain_listing_and_stats_for_ids(monkeypatch):
    calls = []

    def fake_run(args, cwd=None, timeout=180):
        calls.append(args)
        if args[0] == "ls":
            return "[d]\t2026-11\n[f]\tMorning 2026-11-29\n[d]\ttrash\n"
        if args[0] == "stat":
            name = args[1].rsplit("/", 1)[1]
            typ = "DocumentType" if name.startswith("Morning") else "CollectionType"
            return f'{{"ID": "id-{name}", "Name": "{name}", "Type": "{typ}", "Parent": "p", "ModifiedClient": "t"}}'
        raise AssertionError(args)

    monkeypatch.setattr(r, "_run", fake_run)
    out = r.ls("/Daily-Test")
    assert [(e.id, e.name, e.type) for e in out] == [
        ("id-2026-11", "2026-11", "CollectionType"),
        ("id-Morning 2026-11-29", "Morning 2026-11-29", "DocumentType"),
        ("id-trash", "trash", "CollectionType"),  # only root trash is hidden
    ]
    assert all("--json" not in a for a in calls)
    calls.clear()
    cheap = r.ls("/", with_ids=False)
    assert [e.name for e in cheap] == ["2026-11", "Morning 2026-11-29"] and calls == [["ls", "/"]]
