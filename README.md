# JUIA — JCL Utility Intelligence Agent

A locally-run AI agent that decodes IBM mainframe JCL utility steps into
plain English business rules and generates modern PySpark equivalents.

---

## What Problem This Solves

Every mainframe batch job contains utility steps — DFSORT, IDCAMS, IEBGENER,
IEBCOPY — that hold critical business logic inside control cards. These steps
are ignored by every existing COBOL migration tool. A JCL job with 25 steps
might have 18 utility steps and 4 COBOL steps. The industry migrates the 4
COBOL steps and leaves the 18 utility steps as undocumented tribal knowledge.

JUIA reads a JCL job, attempts to decode supported utility steps, and produces:

- Plain English business rule for each step
- Data lineage diagram showing file flow across all steps
- PySpark equivalent code per step
- A structured migration specification document (`.md`)

---

## Tech Stack

| Component | Technology |
|---|---|
| LLM | Claude API (`claude-sonnet-4-6`) via Anthropic |
| Vector Database | ChromaDB (local, no Docker required) |
| Embeddings | `sentence-transformers` — `all-MiniLM-L6-v2` (local CPU) |
| PDF Processing | `pypdf` |
| Session Memory | SQLite (built into Python) |
| API Framework | FastAPI + local HTML/CSS/JavaScript interface |
| Language | Python 3.12-3.14 (3.13 recommended) |
| Environment | Windows PowerShell or Linux/Codespaces, venv |

---

## Project Structure

```text
juia/
├── agent/                        # Parser, decoder, generator, validator,
│   ├── main.py                   # output writers, and SQLite run store
│   ├── parser/
│   ├── decoder/
│   ├── generator/
│   ├── validator/
│   ├── memory/
│   └── output/
├── web/                          # Phase 8 FastAPI server and static interface
├── docs/                         # Front end design
├── scripts/                      # Corpus tools, legacy phase drivers,
│   ├── run_all_jcl.sh            # and sequential batch wrappers
│   └── run_all_jcl.ps1
├── tests/                        # Automated regression tests
├── jcl/
│   ├── DATE.jcl
│   ├── IFTRAIL.jcl
│   └── TEST.jcl                # Stable nine-step demo/test input
├── cntl/                         # External SYSIN members for the sample
├── corpus/
│   ├── raw/                      # Source manuals
│   ├── extracted/                # Focused PDFs for corpus ingestion
│   ├── synthetic/                # Annotated patterns for ingestion
│   └── vectordb/                 # Generated locally; ignored by Git
├── outputs/                      # Per-run results and SQLite run index
├── requirements.txt
└── README.md
```

The local front end runs through `web.app`. A backend installation needs `agent/`,
`requirements.txt`, the input JCL and CNTL files, an ingested local
`corpus/vectordb/`, a writable output directory, and `ANTHROPIC_API_KEY` in the
runtime environment. Generated PySpark requires a separately configured Spark
runtime and input/output storage before execution.

---

## Setup

### Prerequisites

- Python 3.12-3.14; Python 3.13 is the recommended default in .python-version
- Bash on Linux/Codespaces or PowerShell on Windows for batch operation
- Anthropic API key available to the process as `ANTHROPIC_API_KEY`

### First-Time Setup

From the project root, create a virtual environment and install dependencies:

```bash
# Linux / Codespaces
python3.13 -m venv venv
source venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
```

```powershell
# Windows PowerShell
py -3.13 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --require-hashes -r requirements.txt
```

### API key

Provide `ANTHROPIC_API_KEY` through the Codespaces or host environment before
running a live conversion. The application reads `os.environ` directly; it
does not automatically load a `.env` file. Do not commit credentials.

### Reproducible dependencies

`pyproject.toml` declares the dependencies and supported Python range.
`uv.lock` locks direct and transitive versions across that range.
`requirements.txt` is exported from the lock with exact versions and artifact
hashes, so the pip installation commands above require those hashes.
Commit all three files when dependencies change. The full application still
requires an ingested corpus and API credentials for a live conversion.

For intentional dependency edits, regenerate the lock and pip export with
the resolver version used for this change:

```bash
python -m pip install uv==0.13.10
uv lock
uv export --locked --no-emit-project --no-header --output-file requirements.txt
```

To intentionally upgrade already locked versions, use `uv lock --upgrade`,
then export again, review the dependency diff, and run the regression suite.
See the [uv locking documentation](https://docs.astral.sh/uv/concepts/projects/sync/).

The lightweight test group runs the offline suite without installing the
embedding stack or downloading a model:

```bash
uv sync --locked --only-group test
uv run --locked --only-group test python -B -m unittest discover -s tests
```

This test environment is separate from a full application environment.
`httpx` supports the web route tests.

---

## Recommended run and test order

Run all commands from the project root. After the first-time setup above,
use this sequence:

| Order | Action | Required inputs | Expected result |
|---|---|---|---|
| 1 | Run the offline regression suite below | Test dependencies, repository files, `jcl/TEST.jcl`, and `cntl/` | `Ran ... tests` followed by `OK`; exit code 0 |
| 2 | Run `python scripts/test_parser.py` | Sample JCL and its two CNTL members | Nine classified steps, both external SYSIN members resolved, no missing SYSIN members |
| 3 | Prepare the corpus: extract if needed, then ingest | Four extracted manual PDFs and three synthetic pattern files; full application dependencies | A populated `juia_corpus` collection in `corpus/vectordb/` |
| 4 | Run `python scripts/verify_rag.py` | Populated vector database and local embedding model | Retrieval summary and `outputs/rag_verification_report.txt`; inspect ratings and expected source matches |
| 5 | Optionally run the live phase checks in the order below | Corpus, API key, sample JCL/CNTL, and the preceding phase's outputs | Decoded JSON, generated code, validation report, and assembled specification |
| 6 | Run the end-to-end CLI or web workflow below | One JCL job, all referenced control cards, corpus, and API key | A fresh run ID and artifacts under `outputs/<job_name>/<run_id>/` |
| 7 | Review the new run's results | Its `result.json`, `validation.json`, code, lineage, and specification | Identify errors, manual steps, review steps, and unverified cross-step contracts |

Corpus extraction and ingestion are setup work, not tests to repeat for every
job. After setup, the normal sequence is **offline tests -> end-to-end run ->
review outputs**. Repeat ingestion and retrieval verification when the corpus
changes. The live phase checks are useful for diagnosing one phase; the
orchestrator runs those phases itself and does not consume their shared files.

### Offline regression tests

With the full application virtual environment active:

```bash
python -B -m unittest discover -s tests -v
```

For a lightweight test-only installation, use the `uv` commands in
[Reproducible dependencies](#reproducible-dependencies). Those commands manage
`.venv`; the full pip setup above uses `venv`. Reactivate the full environment
before ingestion or live conversion.

The tests in `tests/` are independent: **there is no required execution order**
and none consumes output from another test. They use mocked API/model/database
components and temporary output folders. They need no API key, downloaded
embedding model, populated vector database, running web server, Spark runtime,
or saved conversion artifacts. Success is `OK` with exit code 0. Some tests
deliberately exercise failures and print `[ERROR]`, `FAIL`, or correction
messages from mocked components; judge the final unittest summary and process
exit code. Resolve any failures/errors reported by unittest before a live run.

To diagnose failures by layer, run the following groups in this suggested
order instead of discovery. Together they cover all current test modules.

| Group | Test modules | What they check |
|---|---|---|
| 1. Inputs and corpus recovery | `test_parser_contracts`, `test_jcl_inputs`, `test_control_card_integrity`, `test_ingestion_recovery` | JCL parsing, control-card resolution/order, unsupported constructs, and safe recovery of interrupted ingestion |
| 2. AI responses and generated files | `test_ai_response_contracts`, `test_generator_paths`, `test_correction_loop` | Response structure, static checks, output isolation, correction retries, and preservation of code on invalid corrections |
| 3. Outputs and shared datasets | `test_lineage`, `test_output_contract`, `test_cross_step_contract` | Dataset flow, specification output, shared paths/keys, placeholders, and recognizable semantic hazards |
| 4. Integrated backend | `test_orchestrator`, `test_run_integrity`, `test_skipped_result` | Mocked end-to-end handoffs, run status/artifacts, saved-run lookup, and skipped-step handling |
| 5. Web interface | `test_web` | HTTP routes, uploads, readiness, task handling, saved runs, and artifact access using a test client |

```bash
# 1. Inputs and corpus recovery
python -B -m unittest tests.test_parser_contracts tests.test_jcl_inputs tests.test_control_card_integrity tests.test_ingestion_recovery -v
# 2. AI responses and generated files
python -B -m unittest tests.test_ai_response_contracts tests.test_generator_paths tests.test_correction_loop -v
# 3. Outputs and shared datasets
python -B -m unittest tests.test_lineage tests.test_output_contract tests.test_cross_step_contract -v
# 4. Integrated backend
python -B -m unittest tests.test_orchestrator tests.test_run_integrity tests.test_skipped_result -v
# 5. Web interface
python -B -m unittest tests.test_web -v
```

These `python` commands work in both PowerShell and Bash. To run one module,
for example, use `python -B -m unittest tests.test_parser_contracts -v`.

## Preparing the corpus and checking individual phases

All commands run from the project root with the venv active.

### Step 1 — Extract targeted chapters from IBM manuals

```bash
python scripts/extract_chapters.py
```

Reads raw PDFs from `corpus/raw/`, extracts targeted chapters,
writes focused PDFs to `corpus/extracted/`.

Run once. Re-run only if raw PDFs change.

Skip extraction if the four required PDFs already exist in `corpus/extracted/`.
If extraction is needed, the script expects these exact source filenames and
the editions/page ranges configured in `scripts/extract_chapters.py`:

| Input in `corpus/raw/` | Output in `corpus/extracted/` |
|---|---|
| `icea100_v3r2.pdf` | `dfsort_apg_extract.pdf` |
| `idau100_v3r2.pdf` | `dfsmdfp_utilities_extract.pdf` |
| `ieab600_v2r3.pdf` | `mvs_jcl_reference_extract.pdf` |
| `idai200_v2r4.pdf` | `idcams_extract.pdf` |

Verify the physical page ranges before using a different manual edition.
The script can print missing-file errors and still reach its completion
message; check that all four expected output files were actually produced.

### Step 2 — Ingest corpus into ChromaDB

```bash
python scripts/ingest_corpus.py
```

Reads the four PDFs listed above from `corpus/extracted/` and
`dfsort_patterns.txt`, `idcams_patterns.txt`, and `iebgener_patterns.txt`
from `corpus/synthetic/`, as configured in the script's file maps.
Splits into 1000-character overlapping chunks.
Generates embeddings using `all-MiniLM-L6-v2`.
Loads everything into ChromaDB at `corpus/vectordb/`.

First run downloads the embedding model (~90MB).
Processing ~900 pages takes approximately 5-15 minutes.

Key settings at the top of the script:

| Setting | Default | Effect |
|---|---|---|
| `RESET_DATABASE` | `False` | Keep the existing collection; use `--reset` for an explicit rebuild |
| `CHUNK_SIZE` | `1000` | Characters per chunk |
| `CHUNK_OVERLAP` | `200` | Overlap between chunks |

Use `python scripts/ingest_corpus.py --reset` only when the existing collection
must be rebuilt. That option deletes the current collection before ingesting it.

A normal rerun repairs interrupted ingestion without resetting the collection.
Each chunk records a document fingerprint and expected chunk count; a source
is complete only when every expected chunk ID is present with consistent
metadata. Unchanged complete sources are skipped. Partial, legacy, or changed
sources are rebuilt individually, preserving other sources. Existing collections
created before this manifest was added receive a one-time rebuild per source
the next time ingestion runs.


### Step 3 — Verify retrieval quality

```bash
python scripts/verify_rag.py
```

Runs 18 test queries covering all 7 source documents.
Prints relevance scores and source matches to screen.
Writes full report to `outputs/rag_verification_report.txt`.

Check that all seven configured sources are present with nonzero chunk counts.
Verification prints ratings and source hits for review; it does not enforce
the quality target with a failing process exit code. Ingestion also prints
missing-source errors and continues, so a completion message alone does not
confirm that the whole corpus was loaded.

**Healthy output**: 80%+ queries rated GOOD or EXCELLENT with correct
source match. If results are poor, increase `CHUNK_SIZE` to 1200 in
`ingest_corpus.py` and re-ingest.

### Optional phase checks: exact order, inputs, and outputs

The five `scripts/test_*.py` files are sample phase drivers. Run them in this
order when you want to inspect each phase separately. Only the parser is
fully offline. The decoder needs the populated corpus/model and API key;
generation and validation need the API key and make live API calls. Output
assembly uses local files. Use the full application environment for these
drivers.

| Order | Command | Inputs | Expected output/check |
|---|---|---|---|
| 1 | `python scripts/test_parser.py` | `jcl/TEST.jcl`, `cntl/WIREEXT.cntl`, `cntl/WIRESPL.cntl` | Console only: nine steps; 3 IDCAMS, 3 DFSORT, 2 IEBGENER, 1 PROGRAM; no unresolved external SYSIN |
| 2 | `python scripts/test_decoder.py` | Same JCL/CNTL, corpus/model, `ANTHROPIC_API_KEY` | `outputs/test_jcl_decoded.json`: nine step entries, normally six decoded and three skipped; no decode errors |
| 3 | `python scripts/test_generator.py` | Decoded JSON from step 2, original JCL/CNTL, API key | Up to six current files in `outputs/pyspark/`; with successful generation, the six filenames shown in [Sample Run Output](#sample-run-output) |
| 4 | `python scripts/test_validator.py` | Decoded JSON, original JCL/CNTL, generated `.py` files, API key | `outputs/validation_report.json`; inspect each step's status, issues, and correction history; code may be corrected in place |
| 5 | `python scripts/test_output.py` | Decoded JSON, original JCL/CNTL, generated code, validation report | `outputs/test_jcl_migration_spec.md` and `outputs/test_jcl_lineage.mmd` |

```bash
python scripts/test_parser.py
# Prepare/verify the corpus and provide the API key before continuing.
python scripts/test_decoder.py
python scripts/test_generator.py
python scripts/test_validator.py
python scripts/test_output.py
```

Inspect each phase's output before continuing. These drivers reuse shared
filenames; existing files can be from an older run, and some error paths
print an error and return without a nonzero exit code. Output assembly can
also proceed without a validation report. Check the current phase's console
summary, file timestamps, and JSON contents rather than treating file presence
or exit code 0 as proof of success. If decoding or generation fails, stop and
resolve it before using downstream reports.

## End-to-end workflow

### Required inputs

| Input | Sample / expected format | Purpose |
|---|---|---|
| JCL job | `jcl/TEST.jcl`; one job per invocation | JOB identity, ordered EXEC steps, DD statements, and inline control cards |
| External control cards | `cntl/WIREEXT.cntl` and `cntl/WIRESPL.cntl` for the sample | Resolve `SYS2.CNTL(WIREEXT)` and `SYS2.CNTL(WIRESPL)` locally; include every referenced control member for your own job |
| Reference corpus | Populated `corpus/vectordb/`, collection `juia_corpus` | Retrieve utility documentation and examples |
| Embedding model | `all-MiniLM-L6-v2`, downloaded on first use if needed | Embed retrieval queries locally |
| API credentials | `ANTHROPIC_API_KEY` in the same shell/server environment | Live decoding, generation, validation, and correction |
| Output directory | `outputs` by default; must be writable | Store run artifacts and the local SQLite run index |

The conversion reads JCL and control-card text. It does not connect to z/OS,
read the actual datasets named by DD statements, execute the JCL, or run the
generated PySpark. Business data is required later for a separate Spark
runtime test. No copybook or transaction-data argument is accepted by this CLI.

For your own job, replace `jcl/TEST.jcl` with its path and `cntl` with its
control-card folder. Member files can use `.cntl`, `.jcl`, `.txt`, or no
extension; see the parser's resolution rules for ambiguous library/member
names. Missing control cards must be resolved before interpreting the job as
fully migrated.

### Run one job and inspect the result

From the project root, with dependencies installed, the vector database
populated, and `ANTHROPIC_API_KEY` available in the environment:

```bash
python -m agent.main jcl/TEST.jcl --cntl-folder cntl --output-folder outputs
```

The backend performs **parse/classify -> retrieve/decode -> generate ->
validate/correct -> check cross-step contracts -> write lineage/specification
and save the result**. It prints phase progress followed by the result JSON;
the whole console stream is not a JSON-only file. Copy `run_id` from the
result and inspect the corresponding fresh run folder.

For example, in PowerShell, replacing `RUN_ID` with that value:

```powershell
$runFolder = 'outputs/MYTEST/RUN_ID'
$result = Get-Content -LiteralPath "$runFolder/result.json" -Raw | ConvertFrom-Json
$result | Select-Object run_id, job_name, status, review_required, runtime_verified
$result.step_statuses | Format-Table
$result.errors
$result.warnings
$result.manual_steps
$result.review_steps
$result.cross_step_validation
Get-Content -LiteralPath "$runFolder/validation.json" -Raw
```

If setup failed before reports were generated, start with `result.json`;
`validation.json` and the other artifacts may not exist for that run.

| Artifact in the run folder | Expected contents |
|---|---|
| `result.json` | Run ID, JOB name, overall status, per-step statuses, errors/warnings, manual/review steps, cross-step report, and artifact paths |
| `decoded.json` | JOB name and decoded/skipped step interpretations |
| `validation.json` | Per-generated-step validation results and cross-step contract report |
| `lineage.mmd` | Mermaid source for the job's dataset flow |
| `migration_spec.md` | Assembled business rules, lineage, validation details, and code references |
| `pyspark/*.py` | Generated utility implementations; skipped/manual steps do not get scripts |

The sample has nine steps. If its six supported steps decode and generate
successfully, expect six scripts: STEP010, STEP020, STEP030, STEP040, STEP070,
and STEP090. STEP050 and STEP080 (dummy IEBGENER copies) and STEP060 (ACCTPAY
program) are skipped and recorded as manual work. With no errors, this sample
therefore finishes **`incomplete` with exit code 1**. Model/API/static-check
errors or conflicting cross-step contracts can instead make it `failed`.
The exact generated code and validation findings can vary between live calls.
An older saved sample's `success` value is historical; use a fresh run to
assess the current implementation.

| Overall result | CLI exit code | Interpretation / next action |
|---|---|---|
| `success` | 0 | No errors or incomplete work recorded; still inspect `review_required` and `review_steps` |
| `incomplete` | 1 | Inspect warnings, manual steps, unresolved controls, unsupported JCL, and UNVERIFIED cross-step contracts |
| `failed` | 1 | Inspect `errors` and per-step statuses; fix setup/API/generation/validation/contract failures and rerun |

Even `success` can contain `REVIEW` steps after correction retries and does
not prove Spark execution. `runtime_verified` remains `false`. To accept the
migration for execution, configure actual storage mappings, record layouts
and encodings, keys, Spark/Delta dependencies, and representative input data;
implement the manual steps, run the job steps in dependency order, and compare
records, amounts, grouping, filtering, and output layouts with agreed expected
results. This repository does not currently provide an automated Spark data
execution/reconciliation command.

### Local web interface

Start the server from the project root:

```bash
python -m uvicorn web.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`. Choose one `.jcl` job and optionally attach
external CNTL members (`.jcl`, `.txt`, or `.cntl`). If no CNTL files are
attached, the server uses the local `cntl/` folder. The interface shows recent
runs, accepts a saved run ID, and exposes each run's steps, validation details,
lineage flow, and artifacts. Viewing saved runs does not require an API key or
vector database; creating a new conversion requires both. The server runs one
conversion at a time and shows queued/running state without claiming per-step
progress. Its live task state is in memory, while completed run results remain
in `outputs/`.

For the sample, select `jcl/TEST.jcl`; either attach both `WIREEXT.cntl` and
`WIRESPL.cntl`, or attach none to use the local `cntl/` folder. If you attach
any CNTL files, they replace the local folder for that task, so supply every
member the job needs. Submit the conversion, wait for the queued/running task
to finish, then open its saved run. Check the same statuses and artifacts as
in the CLI workflow; the sample's manual steps still make it incomplete.
An HTTP readiness response or a saved-run page alone does not verify live
model access or a successful conversion. Stop the local server with Ctrl+C.

The design and route contract are in `docs/frontend-design.md`. The
interface is intended for local use; bind to `127.0.0.1` unless a separate
deployment adds access controls.

Each invocation writes to `outputs/<job_name>/<run_id>/`, including generated
PySpark files, decoded and validation JSON, a Mermaid diagram, and a migration
specification. Each run also has a `result.json`, including runs that fail
before generation. The SQLite index at `outputs/sessions.db` stores the same
structured result. Run folders can be committed, but the mutable SQLite index
is Git-ignored. To retrieve a completed, incomplete, or failed run:

```bash
python -m agent.main --get-run RUN_ID --output-folder outputs
```

If the local SQLite index is missing, retrieval searches committed run folders
for the matching `result.json`. The generated PySpark files are conversion
artifacts for review. A run's validation status does not establish that the
scripts execute together against a configured Spark and Delta environment.
The result records `runtime_verified: false` and
`validation_method: model_review_and_static_checks` until a separate Spark run
has verified behavior against representative data.

To convert a folder of JCL files sequentially, use the platform wrapper.
Both wrappers scan recursively for `.jcl` files, continue after a failed or
incomplete job, and exit nonzero if any job did not succeed. They default to
`jcl/`. Each job still gets
its own run folder; batch console logs and a summary are written under
`outputs/batch_logs/<batch-id>/` by default.

The PowerShell wrapper writes `summary.csv`; the Bash wrapper writes
`summary.tsv`. Both include each input path, exit code, and numbered console
log path. A batch exits 1 if any job is incomplete or failed, including the
expected manual work in `TEST.jcl`; inspect each run's `result.json` to tell
those outcomes apart.

```bash
# Linux / Codespaces (after activating the virtual environment)
bash scripts/run_all_jcl.sh --jcl-folder jcl --cntl-folder cntl --output-folder outputs
```

```powershell
# Windows PowerShell (after activating the virtual environment)
.\scripts\run_all_jcl.ps1 -JclFolder jcl -CntlFolder cntl -OutputFolder outputs
```

An explicit JCL folder is optional when using either default folder. CNTL
members are resolved from the single CNTL folder as each JCL is processed;
they do not need separate invocations.

### Why the TEST.jcl sample is used in tests

`jcl/TEST.jcl` is a fixed regression input. The automated
tests assert its nine named steps, dataset lineage, generated-step counts, and
`MYTEST` job identity; `tests/sample_steps.py` builds mocked decoder results
from that JCL and the sample members in `cntl/`. This gives the tests a known
expected result without requiring an API key, vector database, or a manually
created decoded JSON fixture. The five older `scripts/test_*.py` phase drivers
also hardcode that file and write to shared sample paths under `outputs/`.

The production entry point does not require this filename. Pass any JCL file
to `python -m agent.main`, or give a JCL folder to a batch wrapper. Moving or
removing the sample requires updating the phase drivers and the tests that
refer to it; adding a new production JCL does not require a new test script.

The result status is `success`, `incomplete`, or `failed`. An unresolved
external SYSIN or a PROGRAM/dummy IEBGENER step that remains a manual migration
task marks the run incomplete; setup, decode, generation, or validation errors
mark it failed. Inspect `manual_steps` and each entry in `steps` to see what
still needs implementation. A step still failing validation after all three
correction attempts is marked `REVIEW` and listed in `review_steps`; the run
is `success` only when no other errors or incomplete steps remain. Such a
script still requires human review before use. Each run owns its generated
scripts and validation report; the main correction loop does not create source
backups or `.validated` markers. Validation is a Claude and static review of
generated code, not execution in Spark. The older `scripts/test_*.py` phase
drivers write to shared sample paths under `outputs/`; use `python -m agent.main`
for new job runs.

The `cross_step_validation` field checks explicit generated path and primary
key contracts for datasets shared between steps. It also flags known
placeholder paths and two recognizable semantic hazards. Conflicting
explicit contracts fail the run; relationships that cannot be checked from
static source leave the run incomplete. The same cross-step report is saved in
`validation.json`; recognized single-step hazards are also sent to the
correction loop even if the model review says PASS. Dynamic storage mappings,
full DataFrame schemas, and real input/output behavior still require a configured
Spark integration test.

For shared datasets, every participating generated step must expose a storage
path. If any step declares a primary key, the remaining participants must
declare it too. Missing declarations leave the contract UNVERIFIED even when
two other steps agree; explicit conflicts still fail the run.

Control-card DD concatenations are preserved in JCL order, including mixed
inline records and external members. Every member must resolve before a
step can be generated. ICETOOL USING(xxxx) control DDs (xxxxCNTL) and
supplied JNF1CNTL, JNF2CNTL, and SYMNAMES cards are resolved and included
in decoding, generation, validation, and correction. Their contents and
source datasets are recorded in control_cards in the decoded result.
Missing or unresolved auxiliary cards mark the run incomplete before model
calls. JOB-level COND parameters, including those on continuation lines,
also mark the run incomplete because job-level conditional execution is
not implemented.

Inline parsing follows JES2 rules: DD * ends at the next JCL statement
beginning with // even when a custom DLM is specified. Use DD DATA when //
records are part of the input dataset. Explicit custom delimiters still end
their corresponding in-stream dataset. See the
[IBM DD * reference](https://www.ibm.com/docs/en/zos/3.1.0?topic=statement-parameter).

DD DATA preserves records beginning with // as input data, including embedded
JOB and EXEC cards, until its default or DLM delimiter. Parameter continuations
are read before data starts. See the
[IBM DD DATA reference](https://www.ibm.com/docs/en/zos/2.5.0?topic=statement-data-parameter).

Recent runs merge the SQLite index and saved result folders, deduplicate by
run ID, then apply the display limit. Copied runs remain visible after a new
local run creates an index.

---

## RAG Corpus

### IBM Manuals (extracted chapters only)

| File | Manual | Pages Extracted |
|---|---|---|
| `dfsort_apg_extract.pdf` | DFSORT Application Programming Guide (SC23-6878) | 527 |
| `dfsmdfp_utilities_extract.pdf` | DFSMSdfp Utilities (SC23-6864) | 83 |
| `mvs_jcl_reference_extract.pdf` | MVS JCL Reference (SA23-1385) | 140 |
| `idcams_extract.pdf` | DFSMS Access Method Services (SC23-6846) | 161 |

Chapters selected cover: INCLUDE/OMIT/SORT/OUTFIL/OUTREC/INREC/JOINKEYS/ICETOOL
for DFSORT; REPRO/DEFINE CLUSTER/DELETE/LISTCAT for IDCAMS; IEBGENER/IEBCOPY
for utilities; DD/EXEC/DCB/DISP/IF-THEN-ELSE for JCL.

Chapters excluded: installation, performance tuning, user exit routines,
abend recovery, tape utilities — none contain control card business logic.

### Synthetic Pattern Files

| File | Patterns | Coverage |
|---|---|---|
| `dfsort_patterns.txt` | 14 | INCLUDE filters, OUTFIL splits, SORT/SUM aggregation, JOINKEYS, ICETOOL |
| `idcams_patterns.txt` | 10 | REPRO load/extract/replace, DEFINE CLUSTER, DELETE/DEFINE, modal IF-THEN-ELSE |
| `iebgener_patterns.txt` | 10 | Straight copy, GENERATE/RECORD field extraction, header/trailer, ICEGENER |

Each pattern contains: actual control cards, record layout (offsets/lengths/formats),
plain English business rule, PySpark or Python modern equivalent.

---

## Development Status

```
Phase 0  Foundation (folder structure, venv, PDF extraction)  COMPLETE
Phase 1  RAG Layer  (ChromaDB ingest + verification)          IMPLEMENTED; LOCAL DB REQUIRED
Phase 2  JCL Parser (jcl_splitter + utility_classifier)       IMPLEMENTED
Phase 3  Decoder    (RAG retrieval + Claude API decode)        IMPLEMENTED
Phase 4  Generator  (PySpark code generation)                  IMPLEMENTED
Phase 5  Validator  (Claude review + self-correction)          IMPLEMENTED
Phase 6  Output     (md_writer + Mermaid diagram)              IMPLEMENTED
Phase 7  Orchestrator (main.py + SQLite session memory)        IMPLEMENTED
Phase 8  Frontend   (FastAPI + HTML interface)                 IMPLEMENTED
```

The integrated backend has automated tests with mocked API calls. Live runs
require a populated local vector database and `ANTHROPIC_API_KEY` in the
runtime environment. Inspect each run's `result.json` and `validation.json`
for its actual outcome; the presence of generated files alone does not mean
all steps passed validation.

---

## Utilities Supported

| Utility | PGM= values | Business logic decoded |
|---|---|---|
| DFSORT | `SORT`, `DFSORT` | INCLUDE/OMIT filters, SORT keys, OUTFIL splits, OUTREC/INREC reformatting, SUM aggregation, JOINKEYS joins |
| ICETOOL | `ICETOOL` | SELECT, STATS, SPLICE, UNIQUE, SORT, COUNT operators |
| IDCAMS | `IDCAMS` | REPRO (load/extract), DEFINE CLUSTER, DELETE, LISTCAT, modal IF-THEN-ELSE |
| IEBGENER | `IEBGENER`, `ICEGENER` | Straight copy, GENERATE/RECORD field selection and reformatting |
| IEBCOPY | `IEBCOPY` | Member SELECT/EXCLUDE, COPY/MERGE operations |

---

## Sample Run Output

For `jcl/TEST.jcl`, the JOB name is `MYTEST`. The
orchestrator creates a fresh run folder each time:

```text
outputs/MYTEST/<run_id>/
├── result.json
├── decoded.json
├── validation.json
├── lineage.mmd
├── migration_spec.md
└── pyspark/
    ├── STEP010_IDCAMS.py
    ├── STEP020_IDCAMS.py
    ├── STEP030_DFSORT.py
    ├── STEP040_DFSORT.py
    ├── STEP070_DFSORT.py
    └── STEP090_IDCAMS.py
```

The local `outputs/sessions.db` indexes run results and is not committed. The
shared files in `outputs/`
and `outputs/pyspark/` are from the older phase drivers. Automated tests
build mocked decoder responses from the current sample JCL, so those shared
files are not needed for the Phase 7 workflow or its test suite. A fresh
conversion creates a new run ID and new scripts. Use the run's `decoded.json`
and `result.json` when assessing that conversion. `--get-run` can read a
committed `result.json` when the SQLite index is absent and resolves saved
artifact paths against the current output folder when the run is opened from
another checkout. A fresh run does not change artifacts in earlier run folders.

---

## Notes

- Parsing, vector retrieval, and artifact writing run locally. Decoding,
  generation, correction, and validation send relevant content to Anthropic.
- The embedding model may be downloaded from Hugging Face on first use.
- `.env` and `corpus/vectordb/` are Git-ignored; API keys belong in the
  runtime environment or a secret manager.
