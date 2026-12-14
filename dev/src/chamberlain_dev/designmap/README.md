# Design map

A one-file page: the real code as a layered, clickable map (Code view), with proposed designs laid
over it (Algorithm and Roadmap views, and a Today / With this proposal switch at every level).
Drag boxes to rearrange them; point at a box and its arrows in (blue) and out (orange) get bold.
Ported from another project of the owner's; this page explains how to use it here. Run every
command from the repository root; the hand-written part lives in `docs/designmap/`.

## Rebuild

```
python -m chamberlain_dev.designmap                                   # docs/designmap/dist/index.html, a file you can open
python -m chamberlain_dev.designmap --artifact --out page.html               # the bare page for the Artifact tool
python -m chamberlain_dev.designmap --check                                  # validate and print the findings only
```

Standard library only. The one outside piece is the layout library `web/vendor/dagre.min.js`
(placement of boxes only; see `web/vendor/README.md`), copied into the page, so the page needs no
network.

## Commands

```
python -m chamberlain_dev.designmap --check                      what is worth a look, with what to do about it
python -m chamberlain_dev.designmap format                       the plan format and every editor command on one screen
python -m chamberlain_dev.designmap list NAME | show NAME:ID     review a plan without opening the file
python -m chamberlain_dev.designmap apply FILE                   a batch of editor commands, all or nothing
python -m chamberlain_dev.designmap new | add | set | remove | flow | option ...     the plan editor
python -m chamberlain_dev.designmap report | attach ...          put a report or a file into a plan folder
python -m chamberlain_dev.designmap show NAME:ID [--full]        a node with its report, attachments and rules
python -m chamberlain_dev.designmap confirm NAME:s1 | --all      record that an explanation was re-read
```

## A plan is a folder

Everything about a plan lives once in `docs/designmap/proposals/NAME/`, and the page and the commands read it
from there:

```
plan.toml          the spine: tracks, packages, steps, decisions, touches (written by the editor only)
reports/ID.md      end-of-work report of package, step or decision ID, three layers:
                   ## In plain words | ## Headline results | ## Technical detail
docs/ID/*.md       derivations, specs, results and hand-overs that belong to node ID
rules/*.md         rules and procedure that are not about one node; "Applies to: s1, stage:writes" or "all"
```

The page shows, on the node, the report (plain words and results open, the technical layer
folded), the files attached to it (each folds open), the rules that apply to it, and its branch
card (`record=` on the entry, a path in the repository). The part "Rules and
procedure" above Checks lists the rules with the boxes they affect; a stage's panel lists the
rules that name it. `show NAME:ID --full` prints the same for an agent.

```
report NAME:ID FILE [--keep]       write FILE in as the report (it needs the three ## sections); the
                                   source is removed unless --keep; --template prints the skeleton
attach NAME:ID FILE [--name N] [--keep] [--replace]    FILE becomes docs/ID/N.md
attach NAME FILE --rules --applies s1,stage:writes      FILE becomes rules/N.md (Applies to: is set for you)
remove NAME:docs/ID/FILE | NAME:rules/FILE | report NAME:ID --remove
```

Text files are edited in place afterwards; only their placing goes through the editor. `--check`
lists what hangs loose: done packages with no report (`noreport`), reports missing a layer
(`layers`) or of packages that are not done (`oldreport`), files in no node's folder or rules with
no `Applies to:` (`unattached`), and links to a file, node or record card that does not exist
(`dangling`). A node with a report or attachments cannot be removed until they are.

## The plan editor

Plans are written only through the editor, never by typing TOML. It reads a proposal, changes it
in memory and writes it back in one canonical layout (fixed key order, one key per line; comments
are not kept), so two editors never produce diff noise. Every call or batch is checked once at the
end by loading the whole map; if anything fails, every file is restored and the error names the
line of the batch. `format` prints the syntax. In short:

```
new NAME --title T [--summary S] [--replace] [--bare]      start, or start over
add NAME package|step|decision|track ID key=value ... [--after ID]
add NAME touch key=value ...        (new=true stage=... [branch=...] / id=... title=... for a module with no name yet)
set NAME key=value ...              the header        set NAME:ID | NAME:track:ID | NAME:touch:TARGET[#2] key=value ...
remove NAME:ID | ...                refused, naming them, while other entries still refer to it
flow NAME today|proposal add|remove a>b c>d
option NAME:ID add label=.. effect=.. | remove LABEL | replace LABEL label=..
```

A value is exactly the text after `key=` (commas, quotes, `=` and brackets are fine); a list value
separates items with commas and writes a comma inside an item as `\,`; `key=` with nothing after
it removes the key; `commit=HEAD` records the current commit. A batch file has one command per
line in the same syntax (shell-style quoting, `#` at the start of a line is a comment). Changing a
text field drops the entry's `checked`, so the text gets checked against the code again.
`set stage:ID` and `set support:ID` change `architecture.toml` in place and keep its comments.

## Rule pins

Small pins on a box mark code that falls short of the code-shape checks the map runs: D (a module
with no docstring), T (public functions without full type hints), I (star, dynamic or `__init__`
imports), M (patching a project module). A stage's pins add up its modules. They are information,
never a failure.

## Where the words on the page come from

1. Structure (modules, classes, functions, sizes, imports, and the arrows from supporting code to
   stages): read from the code on every build. Never written by hand.
2. What a module, class or function does: the first sentence of its docstring. Where there is none,
   the page says "No description in the code"; the Checks panel counts them per stage.
3. Explanations that belong to no single file (what a stage is for, proposals, decisions): written
   by hand in `architecture.toml` and `proposals/*/plan.toml`, kept few. Every one names the modules it
   is about; the Checks panel lists those that name none.

## Keeping the hand-written part honest

- A module named in a file that does not exist is an error. A module in no stage and no group (and
  not under `ignore`) is a finding.
- Each explanation may carry `checked = "<commit>"`: the newest commit that touched its modules
  when someone last read the text against the code. If a newer commit touches those modules, the
  page marks the explanation "code changed since this was written" and lists it under Checks.
  Re-read it, then run:

  ```
  python -m chamberlain_dev.designmap confirm stage:writes whatsapp:s1
  python -m chamberlain_dev.designmap confirm --all        # only after re-reading everything
  ```

  Without git the check is skipped and the page says so.
- Findings never stop a build: they are shown. Errors (unknown module, dependency cycle, duplicate
  id) do. `--check` fails only on such an error.

## Add a proposal

`python -m chamberlain_dev.designmap new NAME --title "..."`, then `add` its tracks, packages, steps,
decisions and touches (or put the commands in a batch file and `apply` it). A proposal adds only
four kinds of thing: steps (with `flow` arrows), packages (track, status, depends, work, evidence,
commit when done), decisions (question, options and what each changes, who decides, what it blocks,
open or settled) and touches (a module or stage that is added, changed, removed or only read).
Every step and package is `detail=sketch` (a title and an intent sentence; dashed on the page; no
check looks at it) or `detailed`. Name a file only if the plan, the code or a branch names it;
otherwise add a sketch module (a touch with `id` and `title`, no `target`). Optional
`record=PATH` on any entry links a longer story elsewhere in the repository.

## Ids

Every box has a short stable id with a Copy button: `stage:writes`,
`module:src/chamberlain/safety/policy.py`, `whatsapp:s1`. The page's address (`#...`) is the
id with other characters turned into hyphens.

## Left out on purpose

Tests, the `dev/` package and the add-on's TypeScript are not drawn.
Function-to-function call arrows are not drawn; if wanted they should come from the language-server
tooling, not from a call analysis written here.
