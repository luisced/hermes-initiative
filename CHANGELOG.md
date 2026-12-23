# Changelog

## Unreleased

- Banner and icon, and a reorganised README.
- Contributing guide, security policy, and issue and pull request templates.

## 1.1.0 (2026-12-23)

- **It follows up.** After a reminder or a dated promise, it asks whether it is done, three times at most.
  `--followups off` goes back to reminders only.
- **It can look before asking**, with `--evidence` and a model: your later chats, ticked-off actions in meeting notes, or mail headers.
  It never closes anything by itself.
- **It can write a first version**, with `--drafts on` and a model. Nothing is sent.
- **Reminders are not lost in silence.** The Inbox says when an hour was not understood or a delivery could not be confirmed.
- **Pausing is explicit.** Only a message that is just the order pauses Initiative, and the Inbox confirms it. Before, a sentence that
  mentioned Initiative could pause every notice.
- `/initiative próximo`, `/initiative por qué` and `/initiative borrador`.
- Tests run on Linux and macOS for every pull request.

After updating, run `hermes initiative setup` again.

## 1.0.0 (2026-12-22)

- First public version: private journal, reminders from chat, goals, promises and decisions, `/initiative`, and a morning Brief.
