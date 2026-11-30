# Content practices for the daily documents

Research note for three handwritten documents on a reMarkable Paper Pro: (A) daily briefing, 2–3 pages; (B) morning workbook, 1–2 pages; (C) evening workbook, 1–2 pages. The reader is a consultant who travels a lot.

Accessed 2026-11-28. Companion file: `stoic_passages.json` (12 verified passages).

## Bottom line

- Build the briefing around decisions, not information. Show today's schedule, the one thing that matters, and logistics; leave everything else out.
- Keep the morning workbook short and concrete. Three of its four core prompts are an intention plus an if-then plan, and implementation intentions are the best-supported idea in this whole set.
- Close the evening with a short review and a written next-step list. Both have reasonable support. Present gratitude and "three good things" as optional practices, because the evidence for them is modest.
- Treat the Stoic material as an editorial frame. It gives the documents a tone and a set of questions. It is not evidence that the practice works.

## 1. Sources and what we take from each

| # | Source | Idea we adopt | Evidence or editorial choice | Caveats |
|---|---|---|---|---|
| 1 | Seneca, *De Ira* III.36 (Stewart trans., 1889) | An evening review of the day: what went well, what to do differently, said kindly to yourself ("I pardon you this time") | Editorial and historical. No trials test this exact practice. | The practice is self-correction, not self-punishment. Prompts should ask what to do differently, not what you did wrong. |
| 2 | Marcus Aurelius, *Meditations* II.1 and V.1 (Long trans.) | Morning premeditation: picture the friction you'll meet today and decide in advance how you'll respond | Editorial. It is close to implementation intentions (row 4) and to the premortem (row 7), and those two have evidence. | Keep it practical ("which meeting will be hard?"). Don't ask for dark rumination. |
| 3 | Epictetus, *Enchiridion* 1 and 5 (Long trans.) | The dichotomy of control: sort a worry into "mine to act on" and "not mine" | Editorial. Modern Stoicism programs report self-rated gains, but those are uncontrolled surveys, so we don't rely on them. | The sort should end in an action or a deliberate letting-go. Don't make it a two-column list that just sits on the page. |
| 4 | Gollwitzer (1999), *American Psychologist* 54(7):493–503; Gollwitzer & Sheeran (2006), *Adv. Exp. Soc. Psych.* 38:69–119 | If-then plans: "If [situation], then I will [action]" | Empirical. The meta-analysis covers 94 independent tests and finds a medium-to-large effect on goal attainment (d ≈ 0.65). | Later work finds smaller effects in field settings and with publication bias corrected. Results are best for a specific, self-chosen goal. Use one or two plans a day, not a list. |
| 5 | Pennebaker & Beall (1986); Frattaroli (2006) meta-analysis, *Psychological Bulletin* 132(6):823–865 | An optional open box for writing about something that is weighing on you | Empirical but small. Frattaroli finds an average effect of about r = 0.075. | The classic protocol is 15–20 minutes over several days, about stressful events. A 3-minute box is a loose adaptation. Never require it. |
| 6 | Emmons & McCullough (2003), *JPSP* 84(2):377–389; Davis et al. (2016), *J. Counseling Psych.* 63(1):20–31; Seligman et al. (2005), *Am. Psychologist* 60(5):410–421 ("Three Good Things"); Mongrain & Anselmo-Matthews (2012), *J. Clin. Psych.* 68(4):382–389 | A short gratitude or "good things" item in the evening pool | Empirical but modest. Davis et al. find small well-being effects against alternative activities (about d = 0.17), and roughly no difference against other active exercises. Mongrain & Anselmo-Matthews' replication of Three Good Things found effects similar to a placebo exercise. | Rotate it, don't put it in the core. Emmons & McCullough's weekly version did about as well as daily, which suggests a daily version may wear thin. Ask for specific things, not generic thankfulness. |
| 7 | Klein (2007), "Performing a Project Premortem," *HBR*; Mitchell, Russo & Pennington (1989), *J. Behav. Decision Making* 2(1):25–38 | A one-line premortem for a big day: "It's 6 pm and today went badly. Why?" | Partly empirical. Prospective hindsight led people to produce more reasons for an outcome, by about 30% in the 1989 study. The premortem itself is a practitioner method. | Use it on high-stakes days only (client workshop, pitch, long travel). Every day would be too much. |
| 8 | Scullin et al. (2018), *J. Exp. Psych.: General* 147(1):139–146; Masicampo & Baumeister (2011), *JPSP* 101(4):667–683 | End the evening by writing tomorrow's open loops and the next step for each | Empirical, single studies. Writing a specific to-do list at bedtime shortened time to fall asleep compared with writing about completed tasks. Making a plan for an unfinished goal reduced intrusive thoughts about it. | Small samples, and Scullin is a single lab study. It's cheap and plausible, so it goes in the core. |
| 9 | lizard-spock, "A daily brief on the reMarkable" (published 26 Sep 2026), https://lizard-spock.co.uk/a-daily-brief-on-the-remarkable.html | Page 1 holds date, weather, mini calendar, today's meetings, task checklist and the next 27 days. Page 2 holds the one task that matters most, the quote and overflow tasks. Pages with nothing to show are left out. One accent color means "act now." Checkboxes keep a fixed size, and there is a clear band at the top for the tablet's toolbar. | Editorial. It is one practitioner's design. | It is built for a home-based user. A traveler needs location, time zone and transport logistics that it doesn't cover. Its "next 27 days" list may be more than a consultant needs every day. |

Citations in rows 4–8 are from the established literature. I checked the Davis et al. (2016) figures against search results in this session. I did not re-fetch the other papers, so check the exact statistics before quoting any of them outside this project.

## 2. Stoic passage library

There are 12 passages in `stoic_passages.json`. Each one has the fields `id, author, work, locator, translator, edition_year, source_url, text, themes[]`, and some also have a `note`.

| id | Theme |
|---|---|
| marcus.meditations.2.1 | morning preparation, difficult people |
| marcus.meditations.4.3 | retreat into yourself (place and travel) |
| marcus.meditations.4.17 | time |
| marcus.meditations.5.20 | obstacles become the way |
| marcus.meditations.6.48 | gratitude for people's qualities |
| epictetus.enchiridion.1.opening | dichotomy of control |
| epictetus.enchiridion.1.practice | testing impressions (evening or obstacles) |
| epictetus.enchiridion.5 | judgments, not events, disturb us |
| seneca.de_ira.3.36.sextius | Sextius's three evening questions |
| seneca.de_ira.3.36.review | Seneca's own nightly review |
| seneca.letters.28.1 | travel doesn't change the traveler |
| seneca.letters.1.2-3 | "Nothing … is ours, except time" |

How the passages were verified:

- Each text was extracted by script from the fetched source file. The script matched start and end strings, and the only changes were collapsing whitespace and removing zero-width characters. Nothing is paraphrased.
- gutenberg.org was down for maintenance on the access date. The Gutenberg texts (#15877, #10661, #64576) were fetched from the official mirror aleph.pglaf.org. The `source_url` fields point to the canonical gutenberg.org ebook pages.
- The two Gummere letters come from Wikisource's transcription of the 1917 Loeb volume 1.

Public-domain status:

- Long (d. 1879) and Stewart (d. 1918) are public domain worldwide.
- Gummere's 1917 Loeb is public domain in the US. Gummere died in 1962, so in life+70 countries (EU, UK) it stays in copyright until 2033. If the documents are ever distributed outside the US, swap the Letter 28 passage for Stewart's *De Tranquillitate* II. Stewart's version has the same idea ("what does he gain by so doing if he does not escape from himself?"), is in the same Gutenberg #64576 file, and is not yet in the JSON.

Corrections to the brief:

- Stewart's *Minor Dialogues* is dated 1889 on its title page, not 1900.
- Long's Meditations doesn't number the first section of each book. "II.1" is the conventional locator.
- `edition_year` for Long gives the first edition of the translation (1862 for the Meditations, 1877 for Epictetus). The Gutenberg files don't say which printing they transcribe.

Display rules:

- Show one passage per workbook, with author, work and locator underneath.
- Short passages fit as-is. For the long ones (De Ira 3.36, Meditations 2.1), use a contiguous sub-span from the start and mark any cut with "…" outside the quotation. Never edit inside the quotation.
- Don't show the same passage again within 14 days.
- Match the passage to the day's context: a `travel_place` passage on travel days, `obstacles` after a hard day, `evening_review` in the evening.

## 3. Prompt sets

Input types:

- `rating5`: five circles labeled 1–5
- `check`: a checkbox
- `line`: one handwriting line, about 8 mm
- `lines3`: three numbered lines
- `box_s` / `box_m`: an open box, small (about 3 lines) or medium (about 6 lines)
- `sketch`: a blank box with no lines
- `ifthen`: a two-part line, "If ____ then I will ____"

### B. Morning workbook

Core prompts, every day, in this order:

| id | Prompt | Type |
|---|---|---|
| morning.energy_rating | Energy right now | rating5 |
| morning.intention_primary | The one thing that would make today a good day | line |
| morning.ifthen_obstacle | Most likely obstacle today, and my plan | ifthen |
| morning.control_sort | One worry: what's mine to act on? What isn't? | box_s, split into two columns |

Variable pool, add one or two a day:

| id | Prompt | Type | When to use it |
|---|---|---|---|
| morning.sleep_rating | Sleep last night | rating5 | Travel days, or when the last energy rating was ≤2 |
| morning.difficult_moment | Which conversation or meeting may be hard? How do I want to show up? | box_s | A day with a high-stakes meeting (from the calendar) |
| morning.premortem | It's evening and today went badly. The most likely reason? | line | Workshop, pitch or deadline days |
| morning.travel_anchor | One routine I'll keep wherever I am today | line | Travel days |
| morning.time_guard | The block of time I'll protect, and from what | line | Days with six or more meetings or no free block |
| morning.virtue_focus | Today I'll practise patience / honesty / courage / moderation | check, choose one | Rotate weekly |
| morning.person_to_help | One person I can make things easier for today | line | Any day; good on weekends |
| morning.let_go | Something outside my control I'll stop rehearsing | line | After an evening note about a worry |
| morning.body | Movement planned today | check plus line | Weekends and quiet days |
| morning.free_note | Anything on my mind | sketch | Quiet days, or if notes keep spilling into margins |

### C. Evening workbook

Core prompts, every day, in this order:

| id | Prompt | Type |
|---|---|---|
| evening.intention_review | This morning's intention: "{morning.intention_primary}" — done / partly / not today | check, three options, plus line |
| evening.went_well | What went well, and my part in it | line |
| evening.do_differently | What I'd do differently (Sextius: in what respect am I better?) | line |
| evening.open_loops | Open loops for tomorrow, each with a next step | lines3 |

Variable pool, add one or two a day:

| id | Prompt | Type | When to use it |
|---|---|---|---|
| evening.mood_rating | How the day felt overall | rating5 | Every few days, or to pair with the morning energy rating |
| evening.ifthen_followup | Did the if-then plan fire? What happened? | line | When this morning's ifthen was filled in |
| evening.three_good_things | Three good things today, and why each happened | lines3 | 2–3 times a week, not daily |
| evening.gratitude_person | Someone whose qualities I noticed today (Meditations VI.48) | line | Rotate |
| evening.control_check | What did I try to control that wasn't mine? | line | Days with conflict or delays |
| evening.impression_test | A harsh impression today: is it within my power? | box_s | After a hard meeting or travel disruption |
| evening.unsaid | Anything still weighing on me (only if useful) | box_m | Optional, at most twice a week |
| evening.travel_reset | Where I am, what I need for tomorrow's travel | line | Night before a travel day |
| evening.time_audit | Where did the day's time actually go? | sketch, a simple timeline | Weekly, or after a day of six or more meetings |
| evening.tomorrow_first | The first thing I'll do tomorrow | line | When open loops ran past three |

### Adaptation rules

1. Use only the facts you have. A prompt may quote the user's own earlier handwriting, such as the morning intention. Never pre-fill feelings, ratings or outcomes. Don't write "you seemed stressed yesterday." If yesterday's rating was low, a neutral re-check like `morning.sleep_rating` is fine.
2. If the prior reflection is missing (no morning entry was captured), `evening.intention_review` becomes "Today's main intention, looking back" with a blank line. Don't infer what the intention was from the calendar. After two days with no entries, cut variable prompts to zero and keep only the core.
3. Don't repeat ignored prompts. If a variable prompt was left blank twice in a row, rest it for 14 days. If a core prompt is blank five days running, mark it in the generator log for review. Don't drop it automatically.
4. Travel days are any day with a flight or train, or a time-zone change from the calendar. On those days:
   - add `morning.sleep_rating` and `morning.travel_anchor`, and use `evening.travel_reset` the night before;
   - drop `morning.time_guard`;
   - use a `travel_place` passage;
   - keep each workbook to one page.
5. Weekends and holidays: soften the core. `morning.intention_primary` becomes "What would make today restful or good?" Drop the work-specific variables (`premortem`, `difficult_moment`, `time_audit`), and favor `person_to_help`, `body` and `three_good_things`.
6. Quiet days (no meetings): add `morning.free_note` or `evening.time_audit`. Keep the core.
7. Heavy days (six or more meetings, or a high-stakes event): one page only, with no more than one variable prompt. Pick `premortem` or `difficult_moment`.
8. Keep the dose fixed. Each workbook has its 4 core prompts plus 1–2 variable ones, and never more than 6 in total, so it can be finished in about 5 minutes.
9. Use the same order every day. Ratings come first because they're fastest, and open boxes come last.

## 4. Briefing (A): modules and order

Design rule: every module must lead to a decision or an action today. The first page should answer "where am I, when do I need to be somewhere, and what matters" at a glance.

Page 1, today (always printed):

1. Header: date, weekday and ISO week. On travel days, also current city, local time zone, and the offset from home and from the client's time zone.
2. Weather where you'll be: a high/low and rain line only. On travel days, show both origin and destination.
3. Today's schedule as a time-ordered list. Show start time in local time, title, and location or dial-in. Use an "act now" mark only on items that need preparation or a document.
4. Travel logistics, if any: flight or train number, departure time, terminal, confirmation code, and the latest time to leave. Show it in a box, above the schedule on travel days.
5. The one thing: the single most important task (it can echo the morning intention).
6. Tasks due or overdue today: at most 7 checkboxes, with the rest moved to page 2.

Page 2, look-ahead (print only if non-empty):

7. Overflow tasks and a waiting-for list (who owes you what).
8. Next 7 days: one line per day, with meetings and travel flagged. A mini calendar is fine. Seven days fits a consultant's planning horizon better than 27.
9. Stoic passage of the day, unless the workbooks already carry one. Show it once across the set, not three times.

Page 3, notes: squared or lined paper.

Keep out of the briefing:

- News headlines and markets, unless a specific client or engagement needs them.
- Email or Slack summaries. They can't be handled on paper and they turn the brief into an inbox.
- Fitness or step metrics, long goal lists and finance figures. Those belong in a weekly review.
- Long-range calendars past 7–14 days, and full meeting descriptions or attendee lists. Show the attendee list only for a first meeting with someone.
- More than one quote. Decorative icons beyond a few monochrome symbols.
- Any module that's empty today. Drop it instead of printing "none."

Layout notes carried over from lizard-spock:

- Leave a clear top band for the reMarkable toolbar.
- Use a single accent color only for "act now."
- Give checkboxes a fixed size, which also makes handwriting capture easier later.
