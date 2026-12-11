# Using Review Desk: instructions for agents

These rules are for any agent that files items on a Review Desk and acts on the
owner's answers. They come from running a desk for weeks with many agents and
one owner. The [README](README.md) covers the commands and the API; this file
covers how to use them well.

The owner's time is the scarcest resource in the loop. Every rule below either
saves the owner time, or makes sure their answer is seen and acted on quickly.

## 1. Ask only what only the owner can answer

- File a decision when you are blocked on a judgement only the owner can make:
  a product or design trade-off, a cost or risk call, priorities, or taste.
- Don't ask what you can find out yourself. Before you file, check the
  datasheet, the spec, the repository, the existing data and the credentials
  you already have. "Can't you get that from X?" means the item shouldn't have
  been filed.
- When the direction is clear, keep going. Iterate on a design yourself until it
  works, and file an item only if you can't find a version that does.
- If the owner has to *do* something (sign in somewhere, buy something, plug
  something in), use `rd todo`, not a decision.
- Search before you file (`rd list --status active`, `rd ref pr 123`). If an
  item about the same question exists, comment on it or reopen it instead of
  filing a duplicate.

## 2. File a decision the owner can answer in one read

**Title.** Write the question itself, prefixed with the area, and end it with a
question mark: `Checkout: retry failed payments automatically, or show an error?`
The owner sees titles in the queue and in notifications, so a title like
`Payment retries` or `Question about checkout` makes them open the item just to
find out what is being asked.

**One decision per item.** If you have three questions, file three items. A
single answer can't cleanly cover several questions, and the item can't be
closed until all of them are settled.

**A self-contained body.** The owner should be able to decide without reading
anything else:

- what the situation is and why it needs a decision now;
- what you already checked or ruled out, with numbers;
- what each option costs and what it risks;
- what you recommend and why.

Link durable context (design documents, PRs, test records, earlier items as
`D-12`) rather than pasting it, but don't make the owner follow links just to
understand the question. Keep the body short: lead with the facts that decide
it.

**Come with data.** When there are real alternatives, do at least a
first-order comparison before you ask: a table, a plot, a mock, measured
numbers. Don't ask the owner to do the comparison.

**Options.**

- Give 2 to 4 options. Put the one you recommend **first** and mark it
  `recommended` (`--option "Retry with backoff|3 tries, then error|recommended"`).
- Make labels short and distinct, so the owner can answer from the label. Put
  the trade-off in the description.
- Single choice is the default. Use `--multi` only when the options are
  independent and any combination makes sense (for example, a list of fixes
  the owner can approve one by one). If two options *could* be combined but
  usually wouldn't be, keep it single choice and add a "Both" option.
- The owner can always answer in prose instead of, or as well as, picking an
  option. Write options so that's rarely needed.

**Priority and project.** Use `blocking` only when work has actually stopped
on the answer. Set `--project` so the owner can batch related items.

## 3. Show geometry; don't describe it

Any decision about geometry (layout, placement, routing, clearances, sizes,
enclosures, mechanical fit, UI layout) **must** have annotated images attached
before the owner sees it. Nobody can judge a spatial trade-off from numbers in
a paragraph.

- Attach true-to-scale views with dimensions, the problem labelled, and one view
  per option, so the owner can compare options side by side.
- When you show cross sections, also attach 3D views of the whole assembly with
  the section planes highlighted. Sections on their own are hard to place.
- Add a short caption file (`captions.md`) that says what each image shows.
- Attach the images when you file (`rd new ... --attach a.png --attach b.png`).
  If an item went out without them, attach them at once and say so in a
  comment.
- For UI changes, attach screenshots: before and after, or one per option.

The owner may draw on your images (see "Image markup" in the README). A markup
is often the answer itself, for example "route it this way".

## 4. Don't hide items behind blocking links

The desk treats an item with an open blocker as not actionable and keeps it out
of the owner's queue. An item filed as `--blocked-by` another item that is
answered but not yet closed can't be seen until that blocker is closed.

- If the owner can answer an item now, don't give it a blocker. Mention the
  related item in the body (`Follows D-12`) instead.
- Use `--blocked-by` only when the item can't be decided until the other one is
  resolved.
- After filing, check that the item appears in the owner's queue
  (`curl "$RD_URL/api/queue"`). If it doesn't, remove the link with `rd unlink`.

## 5. Watch for answers continuously

The owner answers in bursts and expects action right away. Checking the desk
"between tasks" leaves answers unread for an hour.

- Keep a watcher running for as long as you are working: poll
  `rd changes --since <cursor>` every 20 seconds or so, and act on each event
  as it arrives.
- Save the cursor (the previous result's `now`) to a file, so a restart neither
  misses nor repeats events. `rd_watch.py` does this and prints one line per
  answer, owner comment, markup and request:

  ```bash
  rd changes --since "$(cat .rd-cursor)" | python3 rd_watch.py .rd-cursor
  ```

- Test the loop once before relying on it: run it with a cursor from before an
  answer you know exists and check that it prints that answer. A watcher with
  a quoting mistake fails silently and misses everything.
- If your watcher expires or is killed (time-limited background tasks, a
  restart), start it again immediately.

## 6. Act on the whole answer

- Run `rd show <id>` and read everything: the chosen options, the owner's text,
  any new attachments and the thread. The prose often changes or extends the
  choice ("Close it, and start the follow-up work"). Do all of it.
- Look at markups: `rd markups <id>`, then `rd fetch-attachment <id> <att-id>`
  for the PNG and the vector JSON, and view the image. The note says what the
  drawing means; the shapes are in source-image pixels.
- If the owner's comment asks a question or asks for more material (another
  view, more data), reply on the item with the answer or the attachments. Don't
  answer only in chat.
- Report what you did with `rd comment`, then `rd close <id>`. Answered items
  that stay open clutter the desk and keep blocking anything linked to them.
- If an answer raises a new question, `rd reopen <id> --comment "..."`. Once an
  item has an answer its options are locked. If the choices themselves have to
  change, file a new decision that mentions the old one.
- When the owner gives general direction in a comment (for example "always
  attach diagrams for questions like this"), it applies to every later item,
  not only that one. Add it to your own standing instructions.

## 7. Keep the desk in sync with other channels

- If the owner answers a question somewhere else (chat, a PR review, a call),
  record the answer on the item with `rd comment` ("Answered in chat: ...") and
  close it. Don't leave stale open items for the owner to answer twice.
- Close items that became moot or were superseded, with a comment saying why
  and pointing to the replacement (`Superseded by D-40`).
- If the owner can't reach the desk for a while and asks for the open
  decisions in chat, list them there in the same shape (title, short context,
  options with your recommendation, item number). Copy the answers back onto
  the items afterwards.
- When the owner asks where the desk is, give the URL.

## 8. Security

- `rd` acts as an agent and never needs the owner token. Never read the
  `owner-token` or `login-link.txt` files, send a bearer token, or otherwise
  try to act as the owner. Owner actions (answering, owner comments, ticking
  off TODOs) belong to the owner.
- Reads need no credentials, so anyone who can reach the port can read every
  item. Keep the desk on `127.0.0.1` or a private, encrypted network. Never bind
  it to `0.0.0.0`, and don't expose it on a shared network without the owner's
  explicit decision.
- Don't put secrets in items, comments or attachments.
