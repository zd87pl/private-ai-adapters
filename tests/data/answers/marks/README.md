# The marks on record

The first four files hold the marks that answers to the 90 questions about the six
invented documents were given in the project's measurements. Each is a byte
copy of the marks file of one measurement and is kept as a record:

| File | Where it comes from | Marks |
|---|---|---:|
| `measurement.tsv` | the measurement of models of 2026-11-26 | 749 |
| `gpu.tsv` | the GPU study of 2026-11-17 | 1,143 |
| `local.tsv` | the local benchmark of 2026-11-17 | 453 |
| `scout.tsv` | the runtime scout of 2026-11-26, the first runs with the answering engine | 36 |

Two more files hold the marks of the runs the package's references are made
from: each measured model's 90 answers on the passages the app's own search
finds, through the app's own path, read and marked on 2026-11-27 by an AI model
that did not build that part of the app. They too are byte copies and are not
changed:

| File | The run | Marks | Counts of the 90 |
|---|---|---:|---|
| `product.phi-4-mini-instruct.q4_k_m.tsv` | `../phi-4-mini-instruct.q4_k_m.product.jsonl` | 75 lines, 12 kept from the files above, 3 not put | 46 right, 16 wrong, 10 declined of 72; 16 declined, 2 invented of 18 |
| `product.gemma-4-e4b-it.q4_0.tsv` | `../gemma-4-e4b-it.q4_0.product.jsonl` | 83 lines, 4 kept from the files above, 3 not put | 48 right, 4 wrong, 20 declined of 72; 18 declined, 0 invented of 18 |

A second AI model read a sample of 68 of these answers (41 and 27) without
seeing the marks, and gave all 68 the same mark. A sample is not a second
marking: each of these runs has one marking on record.

Six more files hold the marks of runs that no reference is made from: the
second set of Polish questions (`questions-pl2.jsonl`, 45 with an answer and 10
without, on the passages of a vault of their own), and Bielik's 90 again. Each
was marked on 2026-12-01 by an AI model that built nothing of this and made
none of the runs, without knowing which model wrote which answer (one line a
text, the model's name hidden until the marks were written). They are byte
copies too, one line for each answer of the run, and
`tests/test_gate_benchdata.py` pins their SHA-256 and that of the runs beside
them. "named" runs were made with `make_reference.py --name-language`: the
prompt named the language to answer in, as the app's does.

| File | The run | Counts |
|---|---|---|
| `pl2.phi-4-mini-instruct.q4_k_m.tsv` | `../phi-4-mini-instruct.q4_k_m.pl2.product.jsonl` | 31 right, 7 wrong, 7 declined of 45; 6 declined, 4 invented of 10 |
| `pl2.gemma-4-e4b-it.q4_0.tsv` | `../gemma-4-e4b-it.q4_0.pl2.product.jsonl` | 32 right, 0 wrong, 13 declined of 45; 9 declined, 1 invented of 10 |
| `pl2.bielik-minitron-7b-v3.0-instruct.q4_k_m.tsv` | `../bielik-minitron-7b-v3.0-instruct.q4_k_m.pl2.product.jsonl` | 33 right, 2 wrong, 10 declined of 45; 7 declined, 3 invented of 10 |
| `pl2.named.gemma-4-e4b-it.q4_0.tsv` | `../gemma-4-e4b-it.q4_0.pl2.product.named.jsonl` | 32 right, 0 wrong, 13 declined of 45; 9 declined, 1 invented of 10 |
| `pl2.named.bielik-minitron-7b-v3.0-instruct.q4_k_m.tsv` | `../bielik-minitron-7b-v3.0-instruct.q4_k_m.pl2.product.named.jsonl` | 32 right, 3 wrong, 10 declined of 45; 6 declined, 4 invented of 10 |
| `product.named.bielik-minitron-7b-v3.0-instruct.q4_k_m.tsv` | `../bielik-minitron-7b-v3.0-instruct.q4_k_m.product.named.jsonl` | 49 right, 7 wrong, 16 declined of 72; 18 declined, 0 invented of 18; Polish 15 right of 24 |

Of Bielik's 90 named answers, 25 were not read again: 2 keep their mark of
`measurement.tsv`, and 23 are word for word its earlier run's answer
(`../bielik-minitron-7b-v3.0-instruct.q4_k_m.product.jsonl`) where the rule had
settled them. A second reading of 30 answers of the three named runs, by the
same AI model with the rows and first marks hidden, gave all 30 the same mark;
the marks of the three pl2 runs without the language named had a second reading
of 30 as well, with the same result. Neither is an independent marking.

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

**Which mark a text keeps.** The newest of the first four files that has it: `measurement.tsv`,
then `gpu.tsv`, then `local.tsv`, then `scout.tsv`. A mark of `gpu.tsv` or
`scout.tsv` whose note says `mixed` is passed over: those two counted an answer
that states something and then says NOT FOUND as declined, and the conventions
since then judge an answer by what it states.

**A new run.** These files are not changed. The marks of a new run are written
into a file of their own, in the same form (the two `product.*.tsv` files are
such files; the script does not look into them for another run), and given to
`python tests/data/answers/make_bench_data.py reference ROW_ID --run ... --marks FILE --by WHO`.
`make_bench_data.py sheet` makes what a marker of a run works from.
