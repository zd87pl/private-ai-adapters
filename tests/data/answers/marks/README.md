# The marks on record

These four files hold the marks that answers to the 90 questions about the six
invented documents were given in the project's measurements. Each is a byte
copy of the marks file of one measurement and is kept as a record:

| File | Where it comes from | Marks |
|---|---|---:|
| `measurement.tsv` | the measurement of models of 2026-11-26 | 749 |
| `gpu.tsv` | the GPU study of 2026-11-17 | 1,143 |
| `local.tsv` | the local benchmark of 2026-11-17 | 453 |
| `scout.tsv` | the runtime scout of 2026-11-26, the first runs with the answering engine | 36 |

**Who marked.** Every answer was read and marked by an AI model working for
this project, by the written conventions at the head of each file. "I", "me"
and "my" in those heads are that model. No lawyer and no doctor took part.

**A line** is a key, a tab, a mark and, after another tab, a note. The marks
are `right`, `wrong` and `declined` for a question the documents answer, and
`declined` and `invented` for one they do not. The key is the first eight
hexadecimal digits of the SHA-1 of the question's id, a line end and the
answer with case, white space and quote marks made plain
(`key_of` in `../make_bench_data.py`), so one text to one question is marked
once, whichever run gave it. The paths in the heads are those of the folders
the measurements were made in; they are not in this repository.

**Which mark a text keeps.** The newest file that has it: `measurement.tsv`,
then `gpu.tsv`, then `local.tsv`, then `scout.tsv`. A mark of `gpu.tsv` or
`scout.tsv` whose note says `mixed` is passed over: those two counted an answer
that states something and then says NOT FOUND as declined, and the conventions
since then judge an answer by what it states.

**A new run.** These files are not changed. The marks of a new run are written
into a file of their own, in the same form, and given to
`python tests/data/answers/make_bench_data.py reference ROW_ID --run ... --marks FILE --by WHO`.
`make_bench_data.py sheet` makes what a marker of a run works from.
