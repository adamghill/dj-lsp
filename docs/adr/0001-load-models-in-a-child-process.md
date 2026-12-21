# 0001. Load models in a child process

Status: Accepted · 2026-12-21 · [#1](https://github.com/adamghill/dj-lsp/pull/1)

## Context
ORM completions need the project's models, and reading them means running `django.setup()`. The
server used to do that in its own process. Django can set its app registry up only once per
process, so:

- a syntax error in the project at the first load broke ORM features until the server restarted
  (every later attempt raised `populate() isn't reentrant`);
- a model edited after the load was never seen;
- a `print()` in the project's settings could write into the LSP message stream on stdout.

## Decision
`dj_lsp.orm.model_worker` runs in a child process, with the server's interpreter and path. It sets
Django up, turns the models into plain values (`ModelInfo`) and pickles them to the server, which
never sets Django up itself.

The first ORM request loads the models. Saving a file that Django imported loads them again in a
background thread, and the old models are served until the new ones arrive. A failed load keeps the
last good models, and is retried on the next save or after 30 seconds.

## Alternatives
- **Reset Django's registry in place and import the project again.** It relies on private registry
  state, and some C extensions can't be imported twice.
- **Restart the whole server.** The editor would lose the server's state, and VS Code stops
  restarting a server that exits repeatedly.
- **Read the models from source with parso.** No Django setup, but it misses inherited fields,
  swapped models, reverse relations and fields added by third-party apps.

## Consequences
- `ModelInfo` and what it holds must stay plain values that pickle: `str()` translated text, and no
  field or manager instances.
- Each reload costs a full Django startup, in the background. The first one still blocks the server,
  as it did before (for at most 60 seconds).
- Editing a file outside the editor isn't noticed until a project file is saved.
