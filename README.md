# Initiative

A [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) plugin that keeps track of your goals, promises and
reminders in a private journal on your machine, and tells you on time in your Hermes Inbox.

**It understands and writes Spanish.** The tools accept text in any language, but reading requests from chat and
every notice are in Spanish. [Resumen en español](#en-español).

> [!WARNING]
> Early software, first public release. Only tested on Linux with Hermes Agent 1.0.6. It relies on some Hermes
> internals, so a Hermes update can break it.

## What it does

- **Reminders you ask for in a private chat**, such as «Recuérdame mañana a las 9 pagar la luz», arrive once, in your Inbox.
- **Things you owe or are waiting for** are saved when a message opens with phrases such as «tengo que…», «debo…»,
  «le prometí…» or «me deben…», without asking first. See and close them with `/initiative`.
- **Goals, promises and decisions** are kept with their history, and shown to the assistant in your own chats.
- **`/initiative`** lists what is pending, with buttons to close or postpone.
- **It follows up until you close it.** After a reminder or a dated promise, it asks whether it is done: three hours later, a day
  after that and three days after that. What others owe you gets more time. If you never answer, the third question is the last.
- **`/initiative próximo`** shows what comes next and what waits for you; **`/initiative por qué`** explains a notice.
- **A Brief at 08:00** covers goals that have stalled and, if you connect them, related notes and calendar events. It
  stays silent when there is nothing to say.

It works in private chats from Hermes Desktop, the iOS app and the web app. **It does not work in the terminal**, in groups or
in messaging apps.

A message whose delivery cannot be confirmed is never sent again on its own. Instead, a separate notice in your Inbox names
the reminder once, and `/initiative` marks it. A repeating reminder goes on with its next date.

When a reminder has no hour Initiative can understand, your Inbox says so, and `/initiative` lets you give it one. If the
assistant already asked you in the chat, that notice waits half an hour. Requests such as «avísame cuando termine…» are left to
the assistant and are not reported.

Questions come between 10:00 and 20:00, in at most three messages a day of up to three matters each. They need no model. Answer with
the buttons in `/initiative`, or tell the assistant. Series, goals and requests more than a week old are not asked about.

## Install

```sh
hermes plugins install luisced/hermes-initiative --enable
hermes initiative setup --timezone America/Mexico_City
```

Then restart the Hermes gateway. It needs Linux or macOS, the `default` profile and `plugins.isolation: in_process`
(the Hermes default).

Run `setup` again after every plugin update, including automatic ones: the routines use their own copy of the code,
checked before each run. `status` tells you when that copy is behind.

| Command | What it does |
|---|---|
| `hermes initiative status` | What is installed and when it last ran |
| `hermes initiative pause` / `resume` | Stop and restart deliveries |
| `hermes initiative uninstall` | Remove routines and launchers; your journal stays |

Run `uninstall` **before** `hermes plugins remove initiative`; otherwise the routines keep running.

«Pausa initiative» in a private chat also pauses it, without a notice in the Inbox. Only `hermes initiative resume` starts it again.

## Options

All of them belong to `hermes initiative setup`, and are kept until you change them.

| Option | Default | Meaning |
|---|---|---|
| `--timezone` | this computer's | Used for every hour you mention |
| `--assistant` | `hermes` | The name you call your assistant by |
| `--vault` | none | Folder of Markdown notes the Brief may read; `none` disconnects it |
| `--meetings` | none | Folder of meeting notes inside the vault; repeat for more, `none` for no folder |
| `--followups` | `on` | Ask whether reminders and promises are done; `off` only reminds |
| `--model` | none | See below |

Meeting notes are named `2027-01-08 - Title.md`, and only what sits between `<!-- notes:generated:start -->` and
`<!-- notes:generated:end -->` is read, under headings such as `## Acciones` and `## Decisiones`.

### Model

Without `--model`, the routines send no chat text to any model, and reminders still work. With one, Conversations may
send recent text from your private chats to that model through your Hermes `openai-codex` login, to suggest
commitments you did not ask to save and to draft small pieces of work. No other provider is supported yet.

## Your data

- The journal is a SQLite file in `~/.hermes/plugin-data/initiative-conversations/`, readable only by you. It is **not
  encrypted**.
- There is no telemetry. Notices only go to your own Inbox.
- Goals and pending items are added to the prompt of your private chats, so your usual chat model sees them.
- The Brief looks up recent goals and commitments, including what others have owed you for up to four weeks, by one or two words of their text, which may be a person's or a
  company's name. **This happens even without `--model`**, and includes commitments saved from your chats. It uses only
  what is set up:
  - **Hindsight**, when Hermes has it configured. Your Hindsight server may be on another machine.
  - **Google Calendar**, through the Composio CLI. It is off until you create a `radar-calendars` file in the journal
    folder, with permission 0600 and one or two connection ids, such as `["ca_example"]`. An invalid file is ignored.
  - To turn all of this off, create an empty file named `radar-off` in the journal folder.
- If the Hyperactive plugin is installed, its history is copied into the journal and kept up to date. Its own data is not
  changed unless you hand its notices over to Initiative.
- Messages that look like they hold a password or key are refused. This is a filter, not a guarantee: do not type
  secrets in chat.

## Known limits

- Some hours are misread. «Mañana a las 08:00 comprar boletos para ir al cine en la noche» is saved for 20:00. Check the
  hour the first times you use it.
- The Brief is often empty.
- If every routine fails, nothing reaches your Inbox to say so. `hermes initiative status` shows it.
- It does not close anything by itself, and it cannot see that you already did something: it asks.

## Development

```sh
python -m unittest discover -s tests -t .
```

Tests use a disposable home. Those that need Hermes are skipped unless you run them with Hermes' own Python.
`initiative/` holds the journal, tools and setup; `ops/` holds the scheduled routines.

Ideas came from Hyperactive and Hermes Proactive Radar; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Licensed under [MIT](LICENSE).

## En español

Initiative guarda tus metas, promesas y recordatorios en un diario privado en tu equipo y te avisa a tiempo en el Inbox
de Hermes. Pídelo hablando normal: «Recuérdame mañana a las 9 pagar la luz». Con `/initiative` ves lo pendiente y lo
cierras o pospones con un botón.

Se instala con los dos comandos de [Install](#install); después reinicia el gateway de Hermes. Si no eliges un modelo,
las rutinas no mandan texto de tus chats a ninguno. Todavía confunde algunas horas, así que revisa las primeras.
