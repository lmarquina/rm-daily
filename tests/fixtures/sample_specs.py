"""FIXTURE specs for layout review only. Not real context; never counts as an integration test."""
from rmdaily.models import Block, DocSpec, Item

def morning():
    return DocSpec(workspace_id="fixture", artifact_type="morning", artifact_id="art_fixture_m", local_date="2026-11-30",
        title="Monday, 30 November", subtitle="Denver · 4 meetings · first at 09:30 · FIXTURE", as_of="2026-11-30T06:40:00-07:00",
        page_limit=2, blocks=[
        Block(kind="prompt", module="checkin", prompt_id="morning.energy_rating", title="Energy right now", input_type="rating5"),
        Block(kind="prompt", module="checkin", prompt_id="morning.sleep_rating", title="Sleep last night", input_type="rating5", priority=2),
        Block(kind="prompt", module="intention", prompt_id="morning.intention_primary", title="The one thing that would make today a good day", input_type="line",
              reference_label="You wrote, Sunday evening", reference="finish the deck outline before lunch", refs=["obs_x"]),
        Block(kind="prompt", module="obstacle", prompt_id="morning.ifthen_obstacle", title="Most likely obstacle today, and my plan", input_type="ifthen"),
        Block(kind="prompt", module="control", prompt_id="morning.control_sort", title="One worry — what's mine to act on, and what isn't?", input_type="split2", labels=["Mine to act on","Not mine"]),
        Block(kind="prompt", module="focus", prompt_id="morning.difficult_moment", title="Which conversation may be hard? How do I want to show up?", input_type="box_s", priority=3),
        Block(kind="passage", module="passage", passage_id="epictetus.enchiridion.1.opening", priority=2,
              text="Of things some are in our power, and others are not. In our power are opinion, movement towards a thing, desire, aversion (turning from a thing); and in a word, whatever are our own acts.",
              attribution="Epictetus, Enchiridion 1 · trans. George Long (1877)"),
        Block(kind="prompt", module="free", prompt_id="morning.free_note", title="Anything on my mind", input_type="sketch", priority=3, min_height=120),
    ])

def briefing():
    return DocSpec(workspace_id="fixture", artifact_type="briefing", artifact_id="art_fixture_b", local_date="2026-11-30",
        title="Monday, 30 November", subtitle="Week 49 · Denver (MST) · FIXTURE DATA", as_of="2026-11-30T06:40:00-07:00", page_limit=3, blocks=[
        Block(kind="paragraph", module="at_a_glance", title="At a glance", text="Four meetings, the first at 09:30. A two-hour open block after lunch is the best time for the deck outline you carried over from Sunday."),
        Block(kind="schedule", module="meetings", title="Today", items=[
            Item(meta="09:30", text="Client steering call", flag="act"), Item(meta="11:00", text="1:1 with Dana — Zoom"),
            Item(meta="13:00–15:00", text="Open block"), Item(meta="16:00", text="Vendor review, room 4B")]),
        Block(kind="checklist", module="priorities", title="Priorities", items=[
            Item(text="Finish deck outline (carried from your Sunday evening note)", meta="task.1"), Item(text="Reply to the proposal question from Friday", meta="task.2")]),
        Block(kind="list", module="updates", title="Needs a reply", priority=2, items=[Item(text="Contract redline returned — decision on clause 7", meta="email · Fri 16:20", flag="act")]),
        Block(kind="list", module="llm_work", title="Yesterday with Claude", priority=2, items=[Item(text="Worked on a reMarkable daily pilot; open question: Cowork folder access", meta="Claude Code · 2 sessions")]),
        Block(kind="status", module="coverage", text="Sources: Google Calendar ok · Gmail ok (2 threads) · Claude Code ok · ChatGPT/Claude web: not connected", priority=1),
        Block(kind="notes", module="capture", prompt_id="briefing.capture_notes", title="Notes & captures", min_height=110),
    ])
