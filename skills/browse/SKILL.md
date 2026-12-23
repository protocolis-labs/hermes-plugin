---
name: browse
description: "The full Protocolis operation card: the loop, every operation and its arguments, how to read a reply, and the patterns for filters, sign-in and finishing. Load it before a multi-step task on a website with the protocolis tool."
---

# Protocolis: the operation card

> This card is part of the Protocolis engine, © 2026 Protocolis LLC, and is licensed under the Business
> Source License 1.1 with the engine. It is not covered by this plugin's MIT licence.

Every operation below goes in the `calls` list of the `protocolis` tool, for example
`{"calls":[{"op":"search","text":"..."},{"op":"extract"}]}`. Where the card writes
`apc '<json>' '<json>'`, that is one tool call with those objects in `calls`, in the same order.
Keep one `session` label for a task so the calls share a page.

`apc '<json>' '<json>' …` runs in order; acts stop at the first `ok:false`, the looks after it still run;
`{"op":"help","topic":"OP"}` explains an op.

## The loop
1. `{"op":"navigate","url":"…","task":"<task, word for word>","then":"describe"}` — see
   conditions and page.
2. Act by the page's words, every step you can name in ONE call: fill, check, clickPhrase,
   search, refine act where they land; others need a look:
   `apc '{"op":"search","text":"…"}' '{"op":"extract"}'`;
   `"then":"describe" | "read" | "extract" | {"find":"words"}` shows result.
3. Read: `extract` (records), `find` (lines around words), `read`.
4. Replies end with `▸` conditions (held, set: unproven, open) and `next`.
5. `extract` and `find` leave what they read on screen. If your rules say the page you leave must show
   the result, end with ONE call: the read that shows the answer, then
   `{"op":"finish","text":["each value, as the page says it"]}` (one screen for what fits; `next`: the rest).
   finish says: done: cN held; unmet: cN, its op; finished; cN not checkable.

## Ops
| op | arguments | answer |
|---|---|---|
| navigate | url, task?, then? | url; conditions |
| describe | query?, links? | fields, controls, links, dialogs, facets |
| read | limit? | text |
| extract | what?, fields?, pages?, where? {field: words|{min,max}}, sort? | records or rows; count; next page |
| find | text, around? | lines, context |
| fill | label, value, within?, pick?, typeOnly? | value; `pick` chooses; `chosen`/`options` |
| search | text, then? | sent; where it lands |
| refine | filters {facet: words|{min,max}}, sort? | held, or why not |
| check | phrase, checked? | checked |
| clickPhrase | phrase, within?, pick?, then? | activated; `appeared`; `opened` |
| submit | label?, value? | sent; reply |
| press | key (Enter…), label? | pressed; appeared |
| scroll | to? (`"bottom"`, words) | revealed, atEnd |
| eval | source (JS, DOM only) | result |
| finish | text or what, from? | shown |
| dismiss | | closes what blocks |
Also: back, forward, hover, drag, upload, waitFor, verify (help OP).

## Evidence
- `ok:true`: it happened. `ok:false`: `available` (labels),
  `candidates` (several match: add `within:"its row's words"` or `pick`).
- `refine`, `search`, `fill` not ok with a `by hand` line in the reply: run its calls as they stand, once,
  before any other act.
- A reply shows the page now: act on it; look again only on `unsettled`, cut, short. `eval` only for
  what no op shows.
- Never repeat an uncertain act (timeout, `unconfirmed`): look first.
- Use a checked operation when one fits. Report what its receipt establishes, including a refusal.
  When only a page script can perform the action, its effect is unchecked.
- `restarting` or `restarted` (errors): not failed: wait, describe; blank: navigate.

## Patterns
- `taskDone`: `VERIFIED-DONE` is proven; `NOT VERIFIED` lists needs (`check`, `next`).
- Conditions (price, date, rating, brand): the site's filters and sort (`refine`), not
  search words. Cheapest, newest, top-rated: `refine {"sort":…}`, first result. None there:
  `extract {"where":{"date":{"min":"YYYY-MM-DD"}}}` or `"sort":"-date"` on records read.
- Secrets: never read them (`help broker`); cards, addresses: `help personal`.
- A saved card, through this plugin: the fill answers `broker_relay_required` and fills nothing.
  Call `brokerTransferComplete` with its `transferSession` and `transferId`: your user is asked
  yes or no in the chat. One yes is one purchase. Never send `relayApproved`; on a no, stop.
- Sign in with `signIn`; no `eval` on a sign-in page first; no window unless the person asks.
