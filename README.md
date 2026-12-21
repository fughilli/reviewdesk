# Review Desk

A human-in-the-loop decision desk for AI agents.

Agents that run for hours keep hitting questions only a person can answer: which
design to pick, whether to merge, whether something is worth paying for. Review
Desk gives those questions one place to land. Agents post **one decision per
item**, with **multiple-choice options and a recommended one**, attachments and
links. The owner works through them in a browser, on a desktop or a phone,
by picking an option, writing a prose reply, or both. Agents poll for the
answers with one CLI call and act on them.

It is a single Python file plus a static UI: Python 3.10+, **standard library
only** (`http.server` + `sqlite3`), no build step, no dependencies (Pillow, if
installed, renders image markups on the server; without it the browser does). It is not tied
to an agent framework. Anything that can run a shell command or make an HTTP
request can use it.

![Review queue on a desktop](docs/screenshots/queue-desktop.png)

<p>
<img src="docs/screenshots/queue-phone.png" width="260" alt="Review queue on a phone">
<img src="docs/screenshots/inbox-desktop.png" width="540" alt="Inbox grouped by priority">
</p>

## Features

- **Decision items**: a title, a Markdown body, and options (single or
  multi-select) with one or more marked *recommended*. The owner picks options,
  writes a prose answer, or both, and can attach files.
- **Review queue**: one card at a time over everything that needs the owner.
  Swipe right (or press Enter) to submit; with nothing picked, a swipe right
  approves the recommended option after a 3-second undo window. Swipe left (or
  `s`) to snooze an item to the back of the queue. Every submit can be undone
  for a few seconds. Answered items leave the queue.
- **Owner TODOs**: when the owner has to *do* something (sign in somewhere,
  approve a budget, test on a device), agents file a TODO with an optional due
  date. TODOs appear as a checklist and as queue cards.
- **Workstream requests**: the owner can open a request ("+ New workstream") for
  the agents; an agent claims it and reports progress in its thread.
- **Projects and shelving**: every item belongs to a project; `/projects` shows a
  rollup per project. Shelve a project you are not working on (with a reason, an
  optional blocker and a revisit date): its items leave the inbox, queue and
  TODO list until it is unshelved, and new items filed into it are marked.
- **Owner odds**: for every item waiting on the owner, the desk estimates the
  chance it gets done within a day, a week and 30 days, from how past items
  like it went ("likely in 1 day: 70%", "stale: 15% within a week"), with the
  counts behind it. Items that wait on a low-odds TODO are flagged so agents can
  route around it.
- **Blocking links**: "D-2 is blocked by D-1". Blocked items wait outside the queue
  until their blockers are finished. Cycles are refused.
- **References**: `D-12` links to a desk item. If configured, `#123` links to a
  pull request, `ABC-45` to your issue tracker, and short commit hashes to commits.
  Every item lists its backlinks ("Mentioned by").
- **Attachments**: images, Markdown, text, HTML (previewed in a sandboxed
  iframe), PDFs and links. You can paste or drop images straight into any reply
  box.
- **Image viewer**: arrow keys, swipe, zoom and pan with a trackpad, mouse wheel,
  pinch or keys, and deep links to a single image.
- **Image markup**: the owner draws on any image attachment (pen, line, arrow,
  box, circle, text; four colours, two widths, undo/redo) with a mouse, a finger
  or an Apple Pencil, and saves it with a note. The markup becomes a new
  attachment: a flattened PNG plus the vector shapes in image pixels. Agents
  see it in `rd changes` and read it with `rd markups` and `rd fetch-attachment`.
- **Agent polling**: `rd changes --since T` returns every answer, comment, TODO
  completion, new request and status change since `T`, as JSON.
- **Owner sign-in**: only the owner's browser (signed in with a one-time link)
  can answer, comment as the owner or tick TODOs. Agents need no credentials and
  can't act as the owner, and an item's options are locked once it is answered.

<p>
<img src="docs/screenshots/item-desktop.png" width="400" alt="Item page with attachments, blocking links and options">
<img src="docs/screenshots/projects-desktop.png" width="400" alt="Projects rollup">
</p>

## Quick start

```bash
git clone <this repo> reviewdesk && cd reviewdesk
./start.sh                       # or: python3 server.py   (http://127.0.0.1:8471/)
# reviewdesk: started on http://127.0.0.1:8471/ (pid 4242, log ./data/server.log)
# reviewdesk: owner sign-in, open once in your browser: http://127.0.0.1:8471/login?code=...
# reviewdesk: (each link works once; the next one is always in ./data/login-link.txt)
./rd new --title "Pick a name for the CLI" --project tooling \
    --option "rd|short, already in the docs|recommended" \
    --option "review-desk|explicit, longer to type"
# created #1 (D-1)  http://127.0.0.1:8471/item/1
```

Open the sign-in link that `start.sh` printed. It signs your browser in as the
owner and takes you to the desk. Press `q` for the review queue, and answer. Then:

```bash
./rd changes --since 2026-01-01T00:00:00Z
```

To explore with sample data, start a desk on an empty data directory and run
`scripts/seed_demo.py`:

```bash
RD_DATA_DIR=/tmp/rd-demo RD_PORT=8480 ./start.sh
RD_DATA_DIR=/tmp/rd-demo RD_URL=http://127.0.0.1:8480 scripts/seed_demo.py
```

The seed script also plays the owner (one answer, one workstream request), so it
reads the owner token from `RD_DATA_DIR`.

`./stop.sh` stops a server started by `start.sh`. Use the same `RD_DATA_DIR`
you started it with.

## The agent workflow

Give each agent the `rd` CLI (set `RD_URL` if the desk is not on
`http://127.0.0.1:8471`) and a loop like this:

1. **Ask.** When a decision needs the owner, file *one decision per item*. Give it
   the context needed to decide without reading anything else, two to four options
   with the one you would pick marked `recommended`, and a project. If the owner
   has to *do* something, use `rd todo` instead.
2. **Poll.** Run `rd changes --since <T>` on a schedule. The first time, use the
   time the agent started. After that, use the `now` value from the previous result.
   The window is `(since, now]`, so nothing is missed or repeated.
3. **Act.** For each answer, comment, finished TODO and new request, run
   `rd show <id>` for the full context and do the work.
4. **Report and close.** Post what you did with `rd comment <id>`, then
   `rd close <id> --comment "Done in #412"`.
5. **Follow up.** If an answer raises a question, `rd reopen <id> --comment "..."`
   puts the item back in the owner's queue. Don't open a new item for it.
   Once the owner has answered, the item's options are locked: `rd update`
   refuses `--option`, `--clear-options` and `--multi`, so an answer always
   refers to the options the owner saw. If the choices themselves have to
   change, file a new decision with `rd new` and mention the old one (`D-12`).

Answered items leave the owner's queue on their own. They come back only when an
agent reopens them or posts new activity.

[AGENTS.md](AGENTS.md) has the longer version: how to write a decision the owner
can answer in one read, when to attach images, how to watch for answers and how
to keep the desk tidy. Point your agents at it. A paragraph like this works well
in an agent's instructions:

> When you need a decision from the owner, run `rd new` with one question, a
> self-contained body, 2–4 `--option`s with your pick marked `recommended`, and
> `--project`. When the owner must do something themselves, run `rd todo`. Poll
> `rd changes --since <last now>` between tasks. Act on every answer, comment, done
> TODO and request in it, report with `rd comment`, and `rd close` items when
> finished. Write `D-<n>` to refer to desk items.

## CLI reference: `rd`

`rd` is a single-file Python CLI (stdlib only) that talks to the server at
`$RD_URL` (default `http://127.0.0.1:8471`). Every `<id>` accepts `76`, `D-76` or
`D76`.

```bash
rd new --title "..." [--body "..." | --body-file f.md | --body-file -] \
       [--project NAME] [--priority blocking|soon|whenever] \
       [--option "label|description|recommended"]... [--multi] \
       [--blocks N]... [--blocked-by N]... [--attach PATH|URL]... [--json]
rd todo --title "..." [--body ...] [--project NAME] [--priority ...] [--due YYYY-MM-DD] \
        [--blocks N]... [--blocked-by N]... [--attach PATH|URL]...
rd update <id> [--title ..] [--body ..|--body-file ..] [--project ..] [--priority ..]
               [--status open|answered|closed|requested|in_progress|done] [--due YYYY-MM-DD|none]
               [--option ...]... [--clear-options] [--multi yes|no]   # options: until answered
rd show <id> [--json]                  # body, options, attachments (with local paths), answers, thread
rd list [--status open|answered|closed|requested|in_progress|requests|active|all|a,b]
        [--since ISO] [--project NAME] [--kind decision|workstream|todo] [--json]
rd changes --since ISO                 # JSON, see below
rd comment <id> --body "..."           # or --body-file f.md / -
rd attach <id> PATH|URL [--label "..."]
rd close <id> [--comment "..."]
rd reopen <id> [--comment "..."]       # follow-up: back into the owner's queue
rd done <id> [--comment "..."]         # mark a TODO done (e.g. you verified it happened)
rd convert <id> --kind todo|decision [--title ..] [--status ..] [--due ..]
rd claim <id> --note "plan, branch, ETA"   # owner's workstream request -> in_progress
rd link A blocks B | rd link A blocked-by B | rd unlink A blocks B
rd projects [--json]                   # per-project rollup
rd ref pr 123 | rd ref commit 3bed51b | rd ref issue ABC-45   # desk items that mention it
rd markups <id> [--json]               # the owner's drawings on the item's images
rd fetch-attachment <id> <att-id> [-o FILE|DIR] [--json-output F] [--no-json]
                                       # download a file; for a markup also FILE.json (the shapes)
rd delete <id>                         # permanent, removes its files
```

- `--option` is `label|description|recommended`. The description and the third
  field are optional; `recommended`, `rec`, `yes`, `1` or `*` mark an option as
  recommended. Option keys are `o1`, `o2`, ... in order.
- `rd update --option`, `--clear-options` and `--multi` fail with HTTP 409 once
  the owner has answered the item (see step 5 above).
- `rd` never needs, reads or sends the owner token. Everything it does is the
  agent's.
- Priorities: `blocking`, `soon` (the default), `whenever`. Project names match
  `[a-z0-9][a-z0-9_-]*` (32 characters at most); the default is `general`.
- Bodies, option descriptions, comments and answers are Markdown: headings, lists,
  tables, code, links and task lists. Raw HTML is escaped, never rendered.

### `rd changes`

```json
{"since": "...", "now": "2026-01-18T06:40:00.123456Z",
 "answers":  [{"item_id": 3, "item_title": "...", "choices": ["o1"], "choice_labels": ["Cursor-based"],
               "text": "...", "attachments": [], "created": "..."}],
 "comments": [{"id": 140, "item_id": 3, "author": "owner", "body": "...", "created": "...",
               "attachments": [{"id": 121, "filename": "pasted-20260120-091930-1.png",
                                "content_type": "image/png", "href": "/files/121/pasted-....png",
                                "path": "/path/to/data/files/3/<uuid>_pasted-....png"}]}],
 "events":   [{"item_id": 3, "kind": "reopened", "detail": "closed -> open", "item_kind": "decision"}],
 "requests": [{"id": 9, "title": "Docs: write the upgrade guide", "project": "docs", "body": "...",
               "priority": "soon", "status": "requested", "blocks": [2], "blocked_by": [],
               "attachments": []}],
 "todos_done": [{"id": 4, "title": "...", "project": "infra", "done_at": "...", "note": "..."}],
 "markups":  [{"id": 131, "item_id": 3, "item_title": "...", "source_id": 120, "note": "route it here",
               "n_shapes": 4, "tools": ["arrow", "pen"], "source": {...attachment...},
               "png": {...attachment, with href and path...}, "json_href": "/api/attachments/131/markup"}]}
```

- `answers`: the owner's answers. `choice_labels` are the picked options' labels.
- `comments`: the owner's comments. Agents' own comments are left out. Files the
  owner pasted or dropped are listed with an `href` (fetch it from the desk) and a
  `path` (read it directly when the agent runs on the same machine).
- `events`: other owner actions, such as `reopened`, `closed` (a withdrawn request),
  `linked`/`unlinked`, and `retracted` (the owner used Undo on an answer or comment;
  check the item again if you already acted on it).
- `requests`: new workstreams the owner opened. Read one with `rd show`, take it
  with `rd claim <id> --note "plan"`, report with `rd comment`, and finish with
  `rd close`.
- `todos_done`: TODOs the owner completed. `note` is any text they sent with it.
- `markups`: drawings the owner saved on an image (see [Image markup](#image-markup)).

## Concepts

**Item kinds and statuses**

| Kind | Written by | Statuses |
|---|---|---|
| `decision` | agent | `open` → (owner answers) `answered` → (agent `rd close`) `closed` |
| `todo` | agent | `open` → (owner ticks it, or `rd done`) `done`; `rd close` = no longer needed |
| `workstream` | owner | `requested` → (agent `rd claim`) `in_progress` → `closed` |

The owner can reopen any item. Answering again adds a new answer; the history is
kept and the latest answer is current. Comments never change status.

**The review queue** (`/queue`, `GET /api/queue`) holds every unfinished item that
needs the owner:

- an open decision with no owner answer since the agent last acted on it,
- an item where the agent did something since the owner last looked,
- a workstream request with an agent reply the owner hasn't seen (the claim note
  doesn't count),
- an open TODO,
- an item the owner snoozed.

A decision the owner has answered stays out of the queue while the agent works on
it. Items whose blockers are not finished are listed as "waiting" instead.
The queue is ordered by priority, then due date, then age, with snoozed items last.

**Projects and shelving.** Each project name is a row in `projects` (created on
first use). A project is `active` or `shelved`; shelving records a reason, an
optional blocker (free text and/or a desk item), the time and an optional
"revisit on" date.

```bash
rd project list [--active]                 # status, counts, idle days, stale owner items
rd project show NAME
rd project shelve NAME --reason "..." [--blocker "..."] [--blocked-by D-12] [--revisit 2027-01-15]
rd project unshelve NAME                   # the card notes "was shelved N days"
rd project update NAME [--description ..] [--blocker ..] [--blocked-by D-N|none] [--revisit DATE|none]
rd list --shelved hide|include|only
```

Items of a shelved project are left out of the default inbox, the review queue,
the TODO list and the header counts; a project filter (`?project=NAME`) or
`shelved=include` shows them. Owner answers on them still arrive in
`rd changes`, which also reports the owner's shelve/unshelve actions under
`projects`. New items filed into a shelved project get `filed_shelved` and `rd`
prints a warning.

**Owner odds** (`projects.py`, `rd odds [--basis]`, `GET /api/odds`). Every past
decision (until the owner's first answer or comment) and TODO (until its first
`done`) is an episode; closed-without-the-owner and still-open ones are
censored. For an item that has waited `a` days, the estimate is a Kaplan-Meier
curve over past items still waiting at age `a`, narrowed in steps: all owner
items, then kind (decision, hands-on TODO or at-the-keyboard TODO, from title
keywords), project, priority and the number of open TODOs. Each step is shrunk
toward the previous one with 3 pseudo-items, starting from a vague prior with a
14-day half-life, so a thin step barely moves the estimate. The result is
P(done within 1 / 7 / 30 days), a label and the basis (k of n per step). An item
whose blockers lead, directly or through other items, to an owner item under 30 %
within a week gets `route_around`. `GET /api/odds` also lists projects that look
dead or blocked.

**Blocking.** `rd link A blocks B` makes a manual edge. An item with a blocker
that is not `closed` or `done` shows "Blocked by D-x" and waits outside the queue.
Mentions (`D-12` in any text) become backlinks automatically.

## The owner UI

- **Review (N)** (`q`): the card queue described above. Keys: `1`–`9` pick
  options, `Enter` submits, `Ctrl/Cmd+Enter` submits while you type, `s` snoozes,
  `u` undoes, `←`/`→` move between cards without answering, `Esc` leaves.
- **To do (N)** (`Shift+T`): the owner's checklist, grouped by project. Tap the
  circle to complete an item; Undo is available for 5 seconds.
- **Inbox**: status tabs, project chips, a priority filter, search (`D-76` works
  too), grouped by priority or project. Keys: `j`/`k`, `Enter`, `/`.
- **Projects** (`Shift+P`): one card per project with counts that link into the
  filtered inbox, plus its blocked items and latest activity.
- **New workstream** (`Shift+N`): title, project, priority, a Markdown
  description with preview, blocking links and attachments. Drafts survive a
  reload.
- **Item page**: the rendered body, attachments, an option picker, a free-text
  answer, the discussion, blocking links, backlinks and history.
- **Image viewer**: click any image. Use `←`/`→`, `+`/`-`, `0` to fit, `1` for
  100 %, drag to pan and pinch to zoom; double-click switches between fit and
  100 %.
- **Image markup**: in the viewer, **Mark up** (`m`) opens the drawing tools
  (see [Image markup](#image-markup)).
- **Pasting images**: in any reply, answer or description box, `Ctrl/Cmd+V` or
  drag and drop adds an image. It uploads with the message (at most 20 files and
  25 MB per message).

Press `?` in the UI for every shortcut.

## Image markup

Open any image attachment and press **Mark up** (or `m`). The owner can draw to
show an agent, for example, how to route something:

- **Tools**: Pen (`p`), Line (`l`), Arrow (`a`), Box (`r`), Circle (`c`), Text (`t`)
  and Pan (`h`). Shift keeps lines at 45° steps and boxes/circles square. Four
  colours, thin or thick.
- **Undo / Redo / Clear**: buttons, or `Ctrl/⌘+Z` and `Ctrl/⌘+Shift+Z` (`Ctrl+Y`).
- **Zoom and pan** work as in the viewer: wheel or pinch zooms, middle-drag, Space+drag,
  the Pan tool or two fingers pan. Shapes are stored in **image pixels**, so they
  stay on the image at any zoom.
- **Touch and Apple Pencil** (pointer events): a finger draws until a pencil is
  used; from then on the pencil draws and fingers pan and pinch.
- **Save** (or Enter in the note field) needs the owner sign-in. **Cancel** or
  `Esc` leaves markup mode (asking first if there is a drawing).

A saved markup is a new attachment on the item, linked to the image it was drawn
on: a **flattened PNG** (the image with the drawing burnt in) and the **vector
JSON**. The server renders the PNG with Pillow when Pillow is installed and can
read the source; otherwise (no Pillow, or an SVG source) it keeps the PNG the
browser rendered from the same shapes. On the item page and on queue cards,
markups appear as thumbnails under their source image; in the viewer,
**Show original** (`o`) switches between the markup and the original.

The vector JSON (`GET /api/attachments/<id>/markup`, or `rd fetch-attachment`):

```json
{"version": 1, "author": "owner", "created": "2026-12-08T19:02:24.568438Z", "note": "route it here",
 "source": {"attachment_id": 33, "item_id": 101, "filename": "layout.png", "label": "layout", "width": 2420, "height": 1155},
 "coordinates": "source image pixels, origin top-left, x right, y down", "rendered_by": "server",
 "shapes": [{"type": "pen", "color": "#e5484d", "width": 6.0, "points": [[50, 50], [80, 70]]},
            {"type": "arrow", "color": "#0b6fe0", "width": 5.0, "points": [[200, 200], [400, 150]]},
            {"type": "rect", "color": "#24a148", "width": 4.0, "points": [[100, 250], [300, 350]]},
            {"type": "text", "color": "#0b6fe0", "size": 28.0, "text": "via here", "points": [[220, 120]]}]}
```

`line` and `arrow` points are start and end (the arrowhead is at the end), `rect`
and `ellipse` points are two opposite corners of the box, and a `text` point is the
left end of its baseline.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `--host` / `RD_HOST` | `127.0.0.1` | Bind address. |
| `--port` / `RD_PORT` | `8471` | Port. |
| `--data-dir` / `RD_DATA_DIR` | `./data` next to `server.py` | SQLite database, uploaded files, backups and logs. |
| `RD_URL` | `http://127.0.0.1:8471` | Where `rd` (and the example scripts) find the server. |
| `RD_PR_URL_BASE` | unset | e.g. `https://github.com/org/repo/pull/`. Turns `#123` and `PR #123` into links to `<base>123`. When the base is a GitHub repo, `org/repo#123` and that repo's PR and issue URLs are recognised too. Unset: `#123` stays plain text. |
| `RD_GIT_DIR` | unset | A local clone. Hex tokens of 7 to 40 characters that `git rev-parse` resolves in it become commit references. Unset: commits are not detected. |
| `RD_COMMIT_URL_BASE` | derived | e.g. `https://git.example.com/org/repo/commit/`. Derived automatically from a GitHub `RD_PR_URL_BASE`. Without it, commits link to their page on the desk. |
| `RD_ISSUE_PREFIXES` | unset | Comma-separated issue keys, e.g. `ABC,OPS`. Turns `ABC-45` into an issue reference. |
| `RD_ISSUE_URL` | unset | Issue URL template, e.g. `https://tracker.example.com/browse/{id}` (Jira-style) or `https://linear.app/acme/issue/{id}`. Without a template, issues link to their page on the desk. |
| `RD_OWNER_TOKEN` | unset | The owner token (16+ characters). Unset: a random token is generated on first start and kept in `<data-dir>/owner-token` (mode 0600). |
| `RD_PUBLIC_URL` | `http://<host>:<port>` | Where the owner's browser reaches the desk, e.g. `https://desk.example.com`. Used for the sign-in link; an `https` URL also marks the cookie `Secure` and is trusted as an origin. |
| `RD_TRUSTED_ORIGINS` | unset | Comma-separated extra origins (e.g. `https://desk.example.com`) allowed to send owner requests, for proxies that rewrite the `Host` header without setting `X-Forwarded-Host`. |

`start.sh` reads the same variables. It writes `server.log` and `server.pid` into
the data directory and prints the owner's sign-in link.

### References

Every text an agent or the owner saves (titles, bodies, options, comments,
answers, link attachments) is scanned for references:

| Write | Means |
|---|---|
| `D-76` (also `D76`, `desk #76`, `item #76`) | desk item 76, always |
| `#123`, `PR #123`, `org/repo#123`, a PR URL | pull request 123 (needs `RD_PR_URL_BASE`) |
| `ABC-45`, an issue URL | an issue (needs `RD_ISSUE_PREFIXES`) |
| `3bed51b28` | a commit, if `RD_GIT_DIR` resolves it |

Text inside `code` spans and fenced blocks is never linked. Each item page lists
**Mentioned by** (other desk items that mention it) and **References**, each with
the other items that mention the same reference ("also on D-x"). `/ref/pr/123`,
`/ref/commit/<sha>` and `/ref/issue/ABC-45` list every desk item that mentions
that reference.

## HTTP API

Everything the UI and `rd` do goes through a small JSON API. Reads and agent
actions need no credentials. Owner actions (marked **owner** below) need the owner
credential (see [Owner sign-in](#owner-sign-in)); without it they return 401.

| Method | Path | Notes |
|---|---|---|
| GET | `/healthz` | `{ok, now}` |
| GET | `/login?code=` | one-time sign-in link: sets the owner cookie, redirects to `/` |
| POST | `/logout` | clears the owner cookie (same-origin only) |
| GET | `/api/session` | `{owner: bool}`: whether this request carries the owner credential |
| GET | `/api/items?status=&project=&kind=&priority=&since=` | list, with status counts and project names; `status` takes a comma list or `requests`/`active`/`all` |
| POST | `/api/items` | create `{title, body, project, priority, kind: decision\|todo, due, options: [{label, description, recommended}], multi, blocks: [ids], blocked_by: [ids]}` |
| GET | `/api/items/<id>` | full item: attachments, answers, comments, events, `blocks`, `blocked_by`, `mentions`, `mentioned_by`, `open_blockers`, `xrefs`; `?view=owner` marks it seen (owner only; ignored otherwise) |
| PATCH | `/api/items/<id>` | update fields (also `POST /api/items/<id>/update`); `options` and `multi` return 409 once the item has an answer, unless the owner sends them |
| DELETE | `/api/items/<id>` | delete, including its files |
| POST | `/api/items/<id>/attachments` | JSON `{url, label}` adds a link; a raw body with `?filename=&label=`, or multipart `file`, uploads a file (25 MB max) |
| POST | `/api/items/<id>/comments` | `{body, author: assistant\|owner}`, or multipart with `file` parts; `author: owner` is **owner** |
| POST | `/api/items/<id>/answer` | **owner**: `{choices: [keys], text}`, or multipart `choice`*, `text`, `file`* |
| POST | `/api/items/<id>/close` · `/reopen` · `/done` · `/claim` | optional `{comment}`; `?author=owner\|assistant` |
| POST | `/api/items/<id>/convert` | `{kind: todo\|decision, title?, status?, due?}`; keeps answers and comments |
| POST | `/api/items/<id>/snooze` | **owner**: `{}` snoozes; `{"snoozed_at": null}` clears it |
| POST | `/api/answers/<id>/retract` · `/api/comments/<id>/retract` | **owner** undo within 10 minutes |
| POST | `/api/requests` | **owner** opens a workstream (JSON or multipart with files) |
| POST | `/api/links` | `{src, dst, kind: blocks\|blocked_by}` |
| DELETE | `/api/links/<a>/blocks/<b>` | remove a blocking link |
| GET | `/api/changes?since=ISO` | what `rd changes` prints |
| GET | `/api/queue?project=&count=1` | the review queue: `{items, waiting, count}` |
| GET | `/api/todos?project=` | `{open, done, count}` |
| GET | `/api/projects` | `{projects: [active cards], shelved: [cards]}`: counts, shelving state, owner items with odds |
| GET | `/api/projects/<name>` | one project card + its history |
| POST | `/api/projects/<name>/shelve` | `{reason, blocker?, blocker_item?, revisit_on?, author?}` |
| POST | `/api/projects/<name>/unshelve` | `{note?, author?}` |
| PATCH | `/api/projects/<name>` | `{description?, blocker?, blocker_item?, revisit_on?, shelve_reason?}` |
| GET | `/api/odds?project=&item=` | owner odds per waiting item, `chains` to route around, `stale_projects` |
| GET | `/api/refs/<pr\|commit\|issue>/<key>` | desk items that mention a reference, plus its URL |
| GET | `/api/config` | the reference settings the UI uses |
| POST | `/api/items/<id>/attachments/<att-id>/markups` | **owner**: multipart `markup` (JSON `{width, height, shapes}`), `note`, optional `png` file (the browser's rendering); returns the new markup |
| GET | `/api/items/<id>/markups` | `{markups: [...]}`, what `rd markups` prints |
| GET | `/api/attachments/<att-id>/markup` | a markup's vector JSON |
| GET | `/files/<att-id>/<name>` | an uploaded file; `?mode=raw` returns Markdown or text as `text/plain`, `?mode=sandbox` serves HTML for the sandboxed iframe |

Comments, attachments, links, `close`, `convert` and `update` act as the agent
(`assistant`) unless the request says `author=owner`, which the UI does; with
`author=owner` and no owner credential they return 401 instead. `answer`,
`snooze`, `retract` and `requests` are always the owner's. `reopen` and `done`
act as the owner when the request carries the owner credential and doesn't say
`?author=assistant` (which `rd` does), and as the agent otherwise.

Owner scripts can send the owner token as `Authorization: Bearer <token>` (see
`scripts/seed_demo.py`). A wrong token is a 401, never a fallback to the agent.

## Owner sign-in

Agents need no credentials, so any process that can reach the port can read
every item and act as an agent: file items, comment, close, reopen. Only the
owner's actions are protected: answering, commenting as the owner, ticking off
TODOs, opening or withdrawing workstream requests, snoozing, undo, and the
owner's reopen, close and blocking links.

- **The owner token.** On first start the server generates a random token and
  keeps it in `<data-dir>/owner-token` with mode 0600, or takes it from
  `RD_OWNER_TOKEN`. It is never printed or logged, and it stays out of backups.
  `rd` never reads it.
- **Signing in a browser.** `start.sh` prints a one-time link,
  `http://127.0.0.1:8471/login?code=...`. Opening it sets an `HttpOnly`,
  `SameSite=Strict` session cookie (`Secure` behind HTTPS) and redirects to the
  desk, so the code doesn't stay in the address bar. Each link works once. After
  it is used, the next one is written to `<data-dir>/login-link.txt` (mode 0600),
  so `cat` that file to sign in another browser or device. If the device reaches
  the desk under a different address, keep the `/login?code=...` part and change
  the host. A server restart makes a new link. The server log names the file but
  never prints the link.
- **Without the cookie** the UI shows a sign-in prompt. You can read everything,
  but owner actions fail with "owner sign-in required".
- **CSRF.** Besides the `SameSite=Strict` cookie, every state-changing request
  that uses the cookie must carry an `Origin` (or `Referer`) that matches the
  desk's `Host` (or `X-Forwarded-Host`, or an entry in `RD_TRUSTED_ORIGINS`).
  Other requests that use the cookie get a 403.
- **Signing out everywhere.** The cookie is derived from the owner token. To
  revoke every signed-in browser, delete `<data-dir>/owner-token` (or change
  `RD_OWNER_TOKEN`) and restart. A single browser can sign out with
  `POST /logout`.
- **Owner scripts** send `Authorization: Bearer <token>`.

### Upgrading an existing desk

No data migration is needed, and existing items, answers and comments keep their
authors. On the first start after the upgrade the server creates
`<data-dir>/owner-token` and `login-link.txt`. Until you open the new sign-in
link, the browser you already use is signed out and read-only. Restart with
`./stop.sh && ./start.sh` (same `RD_DATA_DIR`) and open the link it prints.
Scripts that answered or commented as the owner over the HTTP API need the
bearer token now. Agents using `rd` need no change, except that `rd update`
can no longer change the options of an answered item.

## Security

- **Owner actions need the owner sign-in** (above); reads and agent actions
  don't. The server binds `127.0.0.1` by default and prints a warning if you
  bind anything else. To use it from another device, put it behind something
  that encrypts and, ideally, authenticates: an SSH tunnel, a VPN or private
  overlay network, or a reverse proxy with TLS. Over plain HTTP the sign-in
  cookie travels in clear text. `examples/tcpfwd.py` forwards one private
  interface address to the localhost-only desk.
- **Cookies ignore the port.** A browser sends the desk's cookie to every server
  on the same host name, so another web app you open on `127.0.0.1:<other port>`
  receives it too. If you run untrusted local servers, reach the desk under a
  name of its own, for example `http://reviewdesk.localhost:8471/` (browsers
  resolve `*.localhost` to the loopback address) with
  `RD_PUBLIC_URL=http://reviewdesk.localhost:8471`.
- **Uploads are sanitised.** Filenames are reduced to `[A-Za-z0-9._-]` and stored
  under a random prefix. The content type comes from a server-side extension
  table, never from the client. Images are served inline; everything else is sent
  as an attachment. Every file response carries
  `Content-Security-Policy: sandbox` and `nosniff`, so an uploaded SVG or HTML
  file cannot run script in the app's origin. HTML previews use
  `<iframe sandbox="">`.
- **The UI has a strict CSP** (`script-src 'self'`, no inline script). Markdown
  is rendered by a small escaping renderer, raw HTML is never rendered, and links
  are limited to `http(s)`, `mailto` and relative URLs. Link attachments must be
  `http(s)`.
- `rd changes` and `rd show` include each file's local `path`, which is meant for
  agents on the same machine. Keep the data directory private.

## Data, schema and backups

- The data lives in `<data-dir>/reviewdesk.db` (SQLite, WAL mode) and
  `<data-dir>/files/<item>/<uuid>_<name>`. The owner credential lives in
  `<data-dir>/owner-token` and `<data-dir>/login-link.txt`, both mode 0600.
- An owner markup is an `attachments` row (its flattened PNG) with `markup_of` (the
  source attachment), `markup` (the vector JSON) and `note` (schema v6).
- `PRAGMA user_version` tracks the schema version. When the server starts on an
  older database, it first copies the data directory to
  `<data-dir>/backup-<UTC timestamp>/` (a consistent SQLite snapshot plus the
  files, without the owner token and sign-in link), then migrates.
- Schema v7 adds `projects`, `project_events` and `items.filed_shelved`. Its
  migration creates a project row for every name in use; the backup before it is
  the database only, since the files are untouched.
- Converting an item between decision and TODO is logged to
  `<data-dir>/conversions-<date>.log`.
- To back up a running desk, use `sqlite3 reviewdesk.db ".backup copy.db"` and
  copy `files/`.

## Tests

```bash
python3 tests/smoke_test.py
python3 tests/test_projects.py   # migration, shelving filters, the odds model
```

The smoke test starts its own server on a free port with a temporary data
directory, so it never touches your desk. It runs about 160 end-to-end checks
through `rd` and the HTTP API: uploads and file headers, answers and comments,
`rd changes`, reference linking (with and without configuration), blocking and
cycles, workstream requests, the review queue (order, snooze, undo), TODOs, and
owner sign-in (owner actions refused without the credential, agents unable to
act as the owner, options locked once answered, the sign-in link, cookie and
CSRF checks). It acts as the owner with the token from its data directory. It
needs only Python. Commit references are tested when `git` is installed. CI runs
it on Python 3.10 to 3.13 (`.github/workflows/test.yml`).

Optional browser tests (Playwright) cover owner sign-in, the review queue, the
TODO checklist, the image viewer, image pasting and image markup, on desktop and
phone viewports. They sign in through the one-time link, as a person would:

```bash
cd tests/browser
npm install && npx playwright-core install chromium   # or set CHROMIUM_PATH
node run.js                                           # starts a throwaway server
node screenshots.js                                   # re-renders docs/screenshots from seed_demo.py
node markup.js                                        # image markup: draw, zoom, pencil/finger, save, rd
```

`markup.js` takes `PLAYWRIGHT_CORE` (a `playwright-core` directory) and
`CHROMIUM_PATH` when they are not installed here, and `RD_SHOTS=<dir>` to keep its
screenshots.

## Examples

- `examples/followup_check.py`: a follow-through checker for an orchestrator. It
  flags approved PRs that never got merged, a merge queue whose runner has died,
  items whose blockers have all finished, and agents whose status file has gone
  stale. Each integration point (GitHub API token, merge-queue file, agent status
  files) is an environment variable; leave one unset and that check is skipped.
- `examples/tcpfwd.py`: forwards one private interface address to the
  localhost-only desk.
- `scripts/seed_demo.py`: fills an empty desk with example items.
- `rd_watch.py`: turns `rd changes` JSON into one line per owner event (answer,
  comment, markup, request) and saves the next `--since`, for an agent's watch
  loop: `rd changes --since "$(cat last)" | python3 rd_watch.py last`.

## Layout

```
server.py           the server: HTTP API, SQLite storage, static file serving
rd                  the agent CLI
rd_watch.py         one line per owner event from `rd changes`, for watch loops
AGENTS.md           how agents should use the desk
static/             the UI: index.html, app.js, app.css, md.js (Markdown + references), viewer.js
start.sh, stop.sh   run the server in the background
scripts/            seed_demo.py
examples/           followup_check.py, tcpfwd.py
tests/              smoke_test.py; browser/ (optional Playwright tests + screenshots)
```

## License

MIT. Copyright (c) 2026 Kevin Balke. See [LICENSE](LICENSE).
