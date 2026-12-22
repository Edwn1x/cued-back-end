# Coach changelog

One line per change to what the coach is sent or how it is asked to answer: prompt text, tool text, the model, reply effort and other reply settings. Written for the founder, newest first. The daily batch (`scripts/daily_batch.py`) adds a line for every pull request it ships, taken from the `Changelog:` line in that pull request's description; a change made any other way (a real bug fix, a Railway variable) gets its line added by hand. `CLAUDE.md` has the rule.

<!-- newest first; the daily batch adds lines below this one -->
- 2026-12-22 · the coach now gets one short guide to everything the iMessage thread can do, built around "what is the least this person has to do?", and three new abilities: it can fix a wrong word in a text it just sent, send dates as a calendar file they tap to add (several in one), and send a text with confetti or fireworks for a real milestone, at most once a week (#528)
- 2026-12-22 · a repeating reminder now stops by itself when the reason it was set is over (like study pings after the semester ends), and the coach tells the person once and brings them back when classes start or when they ask; each school's term dates are now looked up once on the school's own site and shared by every student there (#530)
- 2026-12-21 · nine of the coach's tools each gain a sentence or two that until now lived only in its main instructions (for example, never save a body weight as a memory; never send a new workout card just to swap one lift). Nothing is removed yet, so replies should not change. (#519)
- 2026-12-21 · a text that lands after the coach has started acting is folded into the same reply for everyone, not only the founder's number, so a quick follow-up gets one answer instead of two (#523)
- 2026-12-21 · the coach can now send a chart picture of someone's numbers over days (food against their targets, weight, sleep, steps, a lift) when they ask for one or when a trend is the point (#525)
- 2026-12-17 · A text that lands after the coach has started acting is folded into the same reply instead of getting a second one. On for the founder's number only (Railway: LATE_TEXT_FOLD_ENABLED, LATE_TEXT_FOLD_USER_IDS). (#517)
- 2026-12-17 · Reply effort went from low to medium for everyone, so the coach thinks before answering; replies got slower (Railway: AGENT_LOOP_EFFORT=medium; founder approved). (#512)
- 2026-12-17 · The pause between the bubbles of one reply is shorter: 0.25 to 0.75s, was 0.5 to 1.75s. (#512)
- 2026-12-17 · "Facts, not orders", batch 1: five places in the prompt state the fact and drop the instruction. (#507)
- 2026-12-17 · No check-in decision between midnight and 6am their time unless they texted in the last 90 minutes; a cheaper model's opinion is recorded beside each check-in decision without being used. (#506)
- 2026-12-17 · Billing only, same words: the reply's context is cached within a turn, and the check-in's fixed instructions are cached for everyone. (#503)
