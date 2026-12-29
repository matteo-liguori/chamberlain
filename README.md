# Chamberlain

Too much email? Chamberlain lets your AI agent (Claude, Codex or another) look after your mail and
calendars for you, and makes sure it never sends anything to other people behind your back.

Here's what you get:

- **One report a day.** What came in, what matters and what's coming up, in plain words. You can even
  have it read to you.
- **Mail and calendars kept tidy.** The agent files mail, drafts replies, spots clashes, and remembers
  where everything stands and what's still to do.
- **One place to decide.** Drafts, questions and reminders wait for you on one page. Edit, approve or
  bin them.
- **Someone to ask.** Type or just talk to your agent, on your PC, laptop or phone.

It all runs on your own computer. One thing to know: your agent reads the mail it works on, so the
company behind it sees that mail too.

## How it works

1. Chamberlain connects to your mail through Thunderbird, and to your calendars.
2. A few times a day, at times you pick, your agent does a round. Chamberlain hands it a short list of
   what's new or due.
3. The agent gets on with it and writes your report. Anything that would reach another person waits
   for your click, unless you've already said that kind of thing is fine.
4. You look at one page, the viewer, whenever it suits you.

## Features

### The viewer

- **Needs you.** Drafts to approve, permissions to confirm, questions and reminders.
- **The report,** today's or any earlier day's, with **Read aloud**. Sort something out in the chat and
  the agent updates the text.
- **The calendar,** with all your accounts together, coloured by category.
- **Cards.** One for each thing you're dealing with, with its mail, events and next steps.
- **Chat** with the agent, by typing or by voice.
- **Emails in full.** Click a link in the report or the chat to open the email and its attachments.
- **Easy on the eyes.** Large type, open spacing and soft colours, light or dark.
- **On your phone and laptop too,** over your own Tailscale network. It's off until you
  [set it up](docs/configuration.md#tailnet_name-the-viewer-on-your-phone-and-laptop).

Voice input and Read aloud are optional, and their models run on your own computer.

### Safety

- **Nothing goes out without you.** Mail to other people, and calendar changes that tell them, need
  your click or a standing permission you confirmed. Drafts, filing and your own calendar don't.
- **Mail can't boss your agent about.** Nothing written in an email, an invitation or a web page can
  give permission for anything.
- **Nothing gets sent twice.** Every send is written down first and checked afterwards. If it's not
  clear whether one went out, Chamberlain looks in the mailbox instead of sending it again.
- **Unread stays unread,** unless you'd rather it didn't.
- **Everything is logged,** every change and every permission.
- **Your passwords stay in your system's own credential store.**

These rules cover what Chamberlain's own tools do, not anything else your agent can use.

### Also handy

- **Works with** Gmail, Microsoft 365 and IMAP mail, and Google, iCloud and Microsoft 365 calendars,
  on Windows and Mac.
- **Clean-up rules** that move old mail to Trash. They're off by default: [docs/cleanup.md](docs/cleanup.md).
- **Export** a conversation as one zip, with `chamberlain export thread <Message-ID>`.
- **Found a bug, or got an idea?** Tell your agent. The report waits in Needs you, where you can edit it
  and submit it on GitHub, or not.

## Getting started

The easy way: give your agent the [agent setup guide](docs/setup-agent.md) and let it do the work. It
only asks you for the bits that need you, like signing in.

<details>
<summary>Rather do it by hand? Here are the steps</summary>

Use a new, empty data root. Pass it to every command with `--data <folder>`, or set
`CHAMBERLAIN_DATA` once, as the commands below assume. The folder must be outside the code checkout:
Chamberlain refuses to start when the data root is inside the folder that holds the code or
inside its Git work tree, so private mail can never be committed by accident.

1. Install. Python 3.12 or later, and Node 26 for the Thunderbird add-on (22.13 is the oldest that
   works). On macOS or Linux the folder is `.venv/bin`, not `.venv/Scripts`.

   ```
   python -m venv .venv
   .venv/Scripts/python -m pip install -e .
   .venv/Scripts/python -m pip install -e ".[dictation,read-aloud]"   # optional: voice input, Read aloud
   ```

   The `chamberlain` command is then in the same folder.

2. Thunderbird add-on. The setup command builds the add-on and writes the native host
   manifest. With `--register` it shows how it would point Thunderbird at the manifest (the
   Windows registry value, or the Mac manifest folder); add `--apply` to do it.

   ```
   chamberlain setup thunderbird --register
   chamberlain setup thunderbird --register --apply
   ```

   Then install the built package in Thunderbird (Add-ons Manager, Install Add-on From File), and
   name your mailboxes in `config/connections.yaml` ([docs/configuration.md](docs/configuration.md)).

   To update the add-on later, never use the Add-ons Manager: run
   `chamberlain addon update --restart`. It builds the package, closes Thunderbird normally,
   replaces the add-on file in every profile that has it, and starts Thunderbird again.

3. Calendars, if you use them. Each is a guided command that saves secrets only in the
   operating system's credential store.

   ```
   chamberlain setup google client
   chamberlain setup google link you@example.com
   chamberlain setup icloud credential   # iCloud
   chamberlain setup icloud register
   ```

4. Your agent. `chamberlain setup agent codex --apply` connects Codex, and
   `chamberlain setup agent claude --project <folder> --apply` connects Claude Code in that folder.
   See [docs/agents.md](docs/agents.md).

5. Scheduling. `chamberlain schedule install --apply` registers the hourly tick (plus one run
   before each pass), and `chamberlain schedule prompts` prints the agent automations for the passes
   in `connections.yaml`. See [docs/scheduling.md](docs/scheduling.md).

6. Viewer. `chamberlain viewer` opens it.

Check the result with `chamberlain config validate` and `chamberlain doctor --metrics`.

</details>

## More

- How it is built: [docs/design.md](docs/design.md)
- What the agent may never do: [docs/safety.md](docs/safety.md)
- When you need to click: [docs/permissions.md](docs/permissions.md)
- Every setting: [docs/configuration.md](docs/configuration.md)
- Moving from Outlook Automation: [docs/cutover.md](docs/cutover.md)
- Working on Chamberlain: [dev/README.md](dev/README.md)
- Third-party notices: [NOTICE.md](NOTICE.md)
