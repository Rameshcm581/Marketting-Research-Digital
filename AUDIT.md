# Auditing stored records

`audit records` looks for metrics that may be misclassified and for synthetic data
in real projects. It is **read-only**: it never edits, retracts or deletes.

## Why

Newer rules apply only to **new** records. Anything saved by an earlier version, or
entered in a way the rules cannot judge, is left as it was and may still count as
keyword support.

**No real research database has been audited yet.** None was found while this was
built, so the command has been tested only on databases made for testing. Do not
assume that existing records are correct.

## Procedure

1. **Find every database you use.** The default is `data/research.db` under the
   folder you ran commands from. Check `PR_DATABASE_PATH`, any `.env`, and any
   `--db` value you have used.
2. **Stop other commands** that might write to it.
3. **Run the audit** for each database:

   ```bash
   uv run pr-assistant --db /path/to/research.db audit records
   ```

   The database files (including the `-wal` log, which can hold recent changes) are
   copied with ordinary file reads into a temporary folder that only you can read.
   SQLite opens only the copy, and the folder is removed afterwards. You do not
   need to run `init-db` first: older schema versions can be audited. If the
   database changes during the copy, the command stops; run it again. If it is
   interrupted, a folder named `pr-audit-…` may be left in your temporary
   directory; delete it, because it holds your data.
4. **Review every finding** against the original source. The output includes your
   source titles, so treat it as private.
5. **Decide yourself.** If a record is wrong, retract it with a reason, then record
   or import it correctly. Retraction keeps history and removes keyword support:

   ```bash
   uv run pr-assistant --db /path/to/research.db evidence retract 12 --reason "..."
   uv run pr-assistant --db /path/to/research.db source retract 3 --reason "..."
   ```

   Retraction needs an upgraded database (`init-db`, **after a backup**).
6. **Run the audit again** and keep a note of what you checked and why. A retracted
   record stays in the report, marked as retracted.

## What is checked

| Level | Finding |
|-------|---------|
| LIKELY WRONG | A search-volume record tied to Google Trends: Trends source type, or Trends named in the title, publisher, URL, reference, method note, or the excerpt of a hand-added record |
| LIKELY WRONG | A real project holding the shipped sample figures, figures identified as synthetic in a sample project, or a source flagged synthetic |
| REVIEW | Another metric tied to Google Trends (for example `monthly searches`) |
| REVIEW | `relative_interest` outside a Trends source or outside 0–100 |
| REVIEW | Search volume imported from a file named like a Trends export (`time_series_…`, `multiTimeline`) |
| REVIEW | A real import with the same figures as a sample-project import; any override reason is shown |
| REVIEW | Some figures identical to shipped sample figures (possibly an edited copy); a source description that mentions synthetic or sample data |
| WEAK HINT | Imported volumes all within 0–100 with a highest of exactly 100, like an index. This proves nothing |

Each finding shows the project, source and record IDs, and how many of those
records currently count as keyword support.

## What it cannot show

- Where a number came from, when nothing describes it. Trends figures typed in
  with silent metadata look like any other figures.
- Whether any figure is true.
- Synthetic data that was never marked, declared or shipped with the application.
- Edited copies of data other than the shipped samples.
- Records without a metric, such as excerpts alone, except for synthetic flags and
  wording on their source.
- Matches between batches compare **stored numbers**. `<1` cells are never stored,
  so two exports that differ only there look the same.

**No findings does not mean the records are correct.**
