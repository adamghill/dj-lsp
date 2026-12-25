# Follow-ups

Known bugs and gaps in the ORM support, from the review of
[#1](https://github.com/adamghill/dj-lsp/pull/1) on 2026-12-21. Delete an entry when it's fixed; a
choice between alternatives gets an ADR in [adr/](adr/README.md).

## Completions
- **Only the first call in a chain is recognised.** `Book.objects.filter(...).exclude(` and
  `Book.objects.all().filter(` give nothing: `ParsoParser._extract_orm_call_info` matches
  `Model.manager.operation(` once, and `_find_argument_range` returns the first argument list.
- **A nested query completes the outer model.** In
  `Book.objects.filter(author__in=Author.objects.filter(` the fields are `Book`'s:
  `DocumentCache.get_orm_context_at_position` returns the first match, not the innermost.
- **An unclosed call after an assignment gives nothing:** `x = Book.objects.filter(` with no `)`.
  Editors that close brackets for you hide this.
- **`create`, `update`, `get_or_create`, `update_or_create` and `aggregate` give nothing.** They're
  missing from the lists in `ManagerCapabilityAnalyzer._discover_operations`.
- **Operations that take strings get keyword arguments.** `order_by("` inserts `title=` inside the
  quotes; so do `values`, `values_list`, `only`, `defer`, `select_related` and `prefetch_related`.
- **After `=`, fields are offered as values:** `filter(title=`.
- **`name__isnull` offers to replace itself with `True` or `False`,** which belong after the `=`.
- **A half-typed path gives nothing when completion is asked for again:** `author__na`,
  `title__ico`.

## Models
- **Models with the same class name in two apps overwrite each other,** because they're keyed by
  class name. The file's imports could tell them apart (`ParsoParser.analyze_imports`, unused).
  Found by reading the code, not reproduced.

## VS Code extension
- **The bundled packages override the project's.** `vscode/vendor` comes before the project's
  site-packages on `PYTHONPATH`, so its `typing_extensions` and `attrs` are the ones the project's
  code imports. An older bundled copy could break the project's own imports. The child process
  ([0001](adr/0001-load-models-in-a-child-process.md)) could be given a different order.
- **The bundled packages ship without their license files:** attrs, cattrs, lsprotocol, parso,
  pygls and typing_extensions in `vscode/vendor`.

## Documentation text
- **23 links in the generated catalogs are malformed,** where a Sphinx link wraps over two lines,
  e.g. `[database backend\nnotes </ref/databases>](...)` in `CharField`. The fix belongs in
  `generator/common.py`; then run `just catalog`.

## Performance
- **The whole file is parsed on every change:** about 45 ms for 1,000 lines and 250 ms for 5,000.
  Parsing only when a completion or hover is asked for would avoid most of it.

- **Completion responses are large:** about 280 KB for `User.objects.filter(`, because every item
  carries its full documentation. `completionItem/resolve` would send it only for the item the
  editor highlights.

## Unused code
- In `ParsoParser`: `get_completion_context`, `extract_field_name_at_position`, `analyze_imports`
  and the `resolve_*self*` methods (so `self.objects` isn't resolved to its class).
