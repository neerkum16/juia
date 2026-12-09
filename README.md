# JUIA — JCL Utility Intelligence Agent

JUIA reads an IBM mainframe JCL job, decodes the business logic inside its utility steps
(DFSORT, ICETOOL, IDCAMS, IEBGENER, IEBCOPY), and produces PySpark equivalents, a data
lineage diagram, and a migration specification. Parsing, retrieval, and artifact writing run
locally. Decoding, generation, correction, and validation call the Claude API.

**Status: generated code is reviewed, not executed.** Every run records
`runtime_verified: false` and `validation_method: model_review_and_static_checks`. Treat all
generated PySpark as a draft that requires human review and a Spark test run. See
[Known limitations](#11-known-limitations).

---

## Contents

1. [Overview](#1-overview)
2. [How it works](#2-how-it-works)
3. [Requirements](#3-requirements)
4. [Installation](#4-installation)
5. [Build the knowledge base](#5-build-the-knowledge-base)
6. [Convert a JCL job](#6-convert-a-jcl-job)
7. [Web interface](#7-web-interface)
8. [Tests](#8-tests)
9. [Legacy phase drivers](#9-legacy-phase-drivers)
10. [Reference](#10-reference)
11. [Known limitations](#11-known-limitations)
12. [Data handling and security](#12-data-handling-and-security)
13. [Troubleshooting](#13-troubleshooting)
14. [Development status](#14-development-status)
15. [License and notices](#15-license-and-notices)

---

## 1. Overview

A batch job often contains more utility steps than program steps. Control cards in those
utility steps hold filters, sort keys, record splits, aggregations, and file-loading rules.
COBOL migration tooling rarely documents them, so the logic survives only in the JCL.

JUIA targets that gap. For each supported utility step it produces:

- A plain-English business rule.
- The key fields (offset, length, format, business meaning) the control cards reference.
- A PySpark function that implements the rule.
- A validation record (model review plus static checks).
- A data lineage diagram for the whole job (Mermaid).
- A Markdown migration specification for the whole job.

JUIA does not:

- Decode COBOL, Assembler, or PL/I program steps. They are listed as manual work.
- Generate packed-decimal decoding or EBCDIC transcoding. Generated functions expect
  decoded numeric columns and transcoded text.
- Execute generated code.

---

## 2. How it works

```
 JCL file ──► Parser ──► Classifier ──► Decoder ──► Generator ──► Validator ──► Output
 (+ cntl/)    steps,      DFSORT,        RAG +       one PySpark    model review,   spec .md,
              DD, SYSIN   IDCAMS, ...    Claude      file / step    correction,     lineage .mmd,
                                                                    cross-step      result.json,
                                                                    checks          SQLite index
                                  ▲
                                  │
                       ChromaDB: IBM manual excerpts + synthetic pattern files
```

| Stage | Location | Behavior |
|---|---|---|
| Parse | `agent/parser/` | Splits JCL into steps. Reads DD statements. Collects SYSIN from inline data (`DD *`), from an external member resolved in `cntl/`, or records `DUMMY` / none. |
| Classify | `agent/parser/` | Maps `PGM=` to DFSORT, ICETOOL, IDCAMS, IEBGENER, IEBCOPY, or PROGRAM. Falls back to SYSIN keywords. |
| Decode | `agent/decoder/` | Retrieves relevant manual chunks from ChromaDB, filtered by utility. Sends the control cards plus chunks to Claude. Returns a structured decode. Straight copies (`SYSIN DD DUMMY`) and PROGRAM steps skip the model. |
| Generate | `agent/generator/` | Produces one documented PySpark module per decoded step. |
| Validate | `agent/validator/` | Reviews each module against the original control cards. On failure, requests corrections, up to three attempts. A step still failing is marked `REVIEW`. Checks explicit path and key contracts shared between steps. |
| Output | `agent/output/`, `agent/memory/` | Writes the spec, lineage diagram, JSON results, and a SQLite run index. |
| Orchestrate | `agent/main.py` | Runs the stages per job, writes one folder per run, assigns the final status. |

---

## 3. Requirements

- Python 3.14.2 (the version this project is tested with).
- An Anthropic API key in the `ANTHROPIC_API_KEY` environment variable.
- Internet access for the first embedding-model download and for API calls.
- The four IBM manuals listed in [`corpus/README.md`](corpus/README.md). They are not stored
  in this repository.
- Linux or Codespaces with Bash, or Windows PowerShell.
- Optional: a Spark runtime and JDK, only to execute the generated PySpark. JUIA itself does
  not need them.

---

## 4. Installation

Run all commands from the project root.

```bash
# Linux / Codespaces
python -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
```

```powershell
# Windows PowerShell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt
```

If PowerShell blocks activation: `Set-ExecutionPolicy -Scope Process RemoteSigned`.

Installing CPU-only `torch` first avoids several GB of CUDA packages the embedding model does
not use. If no CPU wheel exists for your Python version, run only
`python -m pip install -r requirements.txt`.

Verify the install:

```bash
python -m pip check
```

### API key

The application reads `os.environ` directly. It does not load `.env`.

```bash
# Linux
export ANTHROPIC_API_KEY="your_key"
```
```powershell
# Windows PowerShell
$env:ANTHROPIC_API_KEY = "your_key"
```

In Codespaces, add `ANTHROPIC_API_KEY` as a Codespaces secret for the repository and restart
the codespace. Check without printing the key:

```bash
python -c "import os; print('key set' if os.environ.get('ANTHROPIC_API_KEY') else 'key MISSING')"
```

### Dependency files

`requirements.txt` lists the direct dependencies. `requirements.lock` holds the exact versions
from a working environment (Python 3.14.2, Linux, CPU-only torch). To reproduce it exactly:

```bash
python -m pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock
```

### Fresh clones

`venv/` and `corpus/vectordb/` are not in the repository. After cloning, create the
environment and rebuild the knowledge base ([Section 5](#5-build-the-knowledge-base)).

---

## 5. Build the knowledge base

The knowledge base is a local ChromaDB collection (`juia_corpus`) built from excerpts of four
IBM manuals plus annotated pattern files. Build it once per clone.

### Step 1: Obtain the manuals

Download the four PDFs listed in [`corpus/README.md`](corpus/README.md) into `corpus/raw/`
using the filenames shown there. The page ranges in `scripts/extract_chapters.py` assume those
exact editions.

### Step 2: Extract targeted chapters

```bash
python scripts/extract_chapters.py
```

Writes four focused PDFs to `corpus/extracted/`. Expected pages: 527, 83, 140, 161. Any
`[WARN]` or `[ERROR]` line means a page range does not fit the source edition. Skip this step
if `corpus/extracted/` already holds the four PDFs.

### Step 3: Ingest into ChromaDB

```bash
python scripts/ingest_corpus.py            # keeps an existing collection
python scripts/ingest_corpus.py --reset    # deletes the collection and rebuilds
```

Splits text into 1,000-character chunks with 200-character overlap, embeds each chunk with
`all-MiniLM-L6-v2` on CPU, and stores chunks in `corpus/vectordb/`. The first run downloads
the model (about 90 MB). Expect about 5 minutes on a 2-core Codespace and about 2,885 chunks
for the current corpus.

| Setting (top of script) | Default | Effect |
|---|---|---|
| `RESET_DATABASE` | `False` | Keep the collection; `--reset` forces a rebuild |
| `CHUNK_SIZE` | `1000` | Characters per chunk |
| `CHUNK_OVERLAP` | `200` | Overlap between consecutive chunks |

Confirm the collection:

```bash
python -c "import chromadb; print(chromadb.PersistentClient(path='corpus/vectordb').get_collection('juia_corpus').count())"
```

### Step 4: Verify retrieval

```bash
python scripts/verify_rag.py
```

Runs 18 queries across all seven sources, prints scores and source matches, and writes
`outputs/rag_verification_report.txt`. Pass criterion: at least 80% of queries rated GOOD or
better. Reference result: 18 of 18 GOOD or better, 16 to 17 of 18 with the expected source on
top. If scores fall, raise `CHUNK_SIZE` to 1200 and re-ingest with `--reset`.

---

## 6. Convert a JCL job

```bash
python -m agent.main jcl/TEST.jcl --cntl-folder cntl --output-folder outputs
```

Requires `ANTHROPIC_API_KEY` and a populated `corpus/vectordb/`.

### Inputs

- A JCL file. Any path works; `jcl/TEST.jcl` is the regression sample (JOB name `MYTEST`,
  nine steps).
- Optional external SYSIN members in `--cntl-folder`.

External SYSIN resolution: `//SYSIN DD DSN=LIB.NAME(MEMBER)` resolves to
`cntl/MEMBER.cntl`. The resolver also tries `.jcl`, `.txt`, and no extension, and matches the
member name in lower case. A sequential `DSN=A.B.C` resolves to `cntl/A.B.C.cntl`. An
unresolved member marks the run `incomplete`.

### Outputs

Each invocation writes a new folder:

```
outputs/<job_name>/<run_id>/
├── result.json          final status, per-step status, manual_steps, review_steps,
│                        cross_step_validation, runtime_verified, validation_method
├── decoded.json         structured decode for each step
├── validation.json      per-step checks, issues, correction history, cross-step report
├── lineage.mmd          Mermaid data lineage
├── migration_spec.md    full migration specification
└── pyspark/
    ├── STEP010_IDCAMS.py
    └── ...              one file per decoded step
```

`outputs/sessions.db` indexes the same results and is not tracked.

### Run status

| Status | Condition |
|---|---|
| `success` | No errors, no incomplete steps, no review steps |
| `incomplete` | An external SYSIN is unresolved, or a PROGRAM step (or other step) remains a manual migration task |
| `failed` | A setup, decode, generation, or validation error occurred |

A step that still fails validation after three correction attempts is marked `REVIEW` and
listed in `review_steps`. Its script requires human review before use. `jcl/TEST.jcl`
contains a PROGRAM step, so `incomplete` is the expected status for that sample. Read
`manual_steps` and `steps` in `result.json` for what remains.

### Retrieve a saved run

```bash
python -m agent.main --get-run RUN_ID --output-folder outputs
```

If the SQLite index is missing, the lookup searches run folders for a matching `result.json`.

### Convert a folder of jobs

```bash
# Linux / Codespaces
bash scripts/run_all_jcl.sh --jcl-folder jcl --cntl-folder cntl --output-folder outputs
```
```powershell
# Windows PowerShell
.\scripts\run_all_jcl.ps1 -JclFolder jcl -CntlFolder cntl -OutputFolder outputs
```

Scans recursively for `.jcl` files and processes them one at a time. A failed or incomplete
job does not stop the batch. The script exits nonzero if any job is not `success`. Logs and a
summary go to `outputs/batch_logs/<batch-id>/`. CNTL members resolve from the single CNTL
folder for every job.

### API usage

For N decoded steps, one run makes at least 3N calls (decode, generate, validate) and at most
about 9N calls (three correction rounds of two calls each). The nine-step sample has six
decoded steps: about 18 to 54 calls. Steps with `SYSIN DD DUMMY` and PROGRAM steps make none.

---

## 7. Web interface

```bash
python -m uvicorn web.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`.

- Select one `.jcl` job. Optionally attach CNTL members (`.jcl`, `.txt`, `.cntl`). Without
  attachments the server uses the local `cntl/` folder.
- The page lists recent runs, accepts a saved run ID, and shows steps, validation details,
  lineage, and artifacts.
- Viewing saved runs needs no API key and no vector database. Creating a conversion needs both.
- One conversion runs at a time. The page shows queued or running state, not per-step progress.
  Live task state is in memory; completed results persist in `outputs/`.
- The interface is for local use. Keep the bind address at `127.0.0.1`. Adding any
  deployment requires separate access controls.

In Codespaces, open the forwarded URL from the Ports tab and keep port visibility Private. If
the forwarded URL does not respond, start the server with `--host 0.0.0.0`.

The design and route contract are in `docs/phase8-frontend-design.md`.

---

## 8. Tests

```bash
python -m unittest discover -s tests -t . -v
```

The suite uses `unittest` and mocks the Claude API. It needs no API key and no vector
database. Fixtures come from `jcl/TEST.jcl` and the members in `cntl/` through
`tests/sample_steps.py`, which builds mocked decoder responses.

Test modules cover, by name: parser contracts, JCL inputs, control-card integrity, AI response
contracts, generator paths, correction loop, cross-step contract, lineage, output contract,
orchestrator, run integrity, skipped results, ingestion recovery, and web routes.

The tests assert the sample's nine named steps, dataset lineage, generated-step counts, and
the `MYTEST` job identity. Moving or editing `jcl/TEST.jcl` requires updating them.

---

## 9. Legacy phase drivers

Five scripts predate the orchestrator. Each runs one stage against `jcl/TEST.jcl` and
reads or writes shared files under `outputs/`. They are for stage-by-stage debugging. Use
`python -m agent.main` for new jobs.

| Order | Script | Needs | Produces |
|---|---|---|---|
| 1 | `scripts/test_parser.py` | JCL, `cntl/` | Console report of parsed and classified steps |
| 2 | `scripts/test_decoder.py` | API key, vector database | Decoded JSON in `outputs/` |
| 3 | `scripts/test_generator.py` | Decoded JSON, API key | `outputs/pyspark/STEP*_*.py` |
| 4 | `scripts/test_validator.py` | Generated files, decoded JSON, API key | `outputs/validation_report.json` |
| 5 | `scripts/test_output.py` | Decoded JSON, validation report, generated files | Spec and lineage files in `outputs/` |

Run them in order. Each reads the previous script's files. After `test_generator.py`, check
that each generated file closes cleanly: `tail -n 3 outputs/pyspark/*.py`. To force a full
re-validation, delete the markers first: `rm -f outputs/pyspark/*.validated`.

---

## 10. Reference

### Supported utilities

| Utility | `PGM=` values | Decoded |
|---|---|---|
| DFSORT | `SORT`, `DFSORT` | INCLUDE / OMIT filters, SORT keys, OUTFIL splits, OUTREC / INREC reformatting, SUM aggregation, JOINKEYS |
| ICETOOL | `ICETOOL` | SELECT, STATS, SPLICE, UNIQUE, SORT, COUNT |
| IDCAMS | `IDCAMS` | REPRO, DEFINE CLUSTER, DELETE, LISTCAT, modal IF-THEN-ELSE |
| IEBGENER | `IEBGENER`, `ICEGENER` | Straight copy; GENERATE / RECORD field selection |
| IEBCOPY | `IEBCOPY` | Member SELECT / EXCLUDE, COPY / MERGE |

### SYSIN sources recorded per step

| Value | Meaning |
|---|---|
| `inline` | Control cards read from the JCL (`DD *`) |
| `external_resolved` | Member found in `cntl/` |
| `external_unresolved` | Member not found; the step is not decoded |
| `dummy` | `DD DUMMY`; no control cards |
| `none` | The step has no SYSIN DD |

### Repository layout

```
juia/
├── agent/
│   ├── main.py                orchestrator and command-line entry point
│   ├── parser/                JCL splitter, utility classifier
│   ├── decoder/               RAG retrieval, Claude decoding
│   ├── generator/             PySpark generation
│   ├── validator/             model review, correction loop, cross-step checks
│   ├── memory/                SQLite run store
│   └── output/                Markdown spec, Mermaid lineage
├── web/                       FastAPI app and static front end
├── docs/                      front-end design and route contract
├── scripts/
│   ├── extract_chapters.py    corpus: slice manuals
│   ├── ingest_corpus.py       corpus: chunk, embed, store
│   ├── verify_rag.py          corpus: retrieval check
│   ├── test_parser.py ... test_output.py    legacy phase drivers
│   ├── run_all_jcl.sh         batch wrapper (Bash)
│   └── run_all_jcl.ps1        batch wrapper (PowerShell)
├── tests/                     unittest suite
├── jcl/                       DATE.jcl, IFTRAIL.jcl, TEST.jcl
├── cntl/                      external SYSIN members for the samples
├── corpus/
│   ├── README.md              manual sources and editions
│   ├── raw/                   downloaded manuals (not tracked)
│   ├── extracted/             excerpt PDFs (not tracked)
│   ├── synthetic/             annotated pattern files (tracked)
│   └── vectordb/              ChromaDB data (not tracked)
├── outputs/                   per-run results, batch logs, SQLite index
├── requirements.txt           direct dependencies
├── requirements.lock          exact versions from a working environment
└── README.md
```

### Corpus contents

| Excerpt | Source manual | Release | Pages extracted |
|---|---|---|---|
| `dfsort_apg_extract.pdf` | DFSORT Application Programming Guide | z/OS 3.2 | 527 |
| `dfsmdfp_utilities_extract.pdf` | DFSMSdfp Utilities | z/OS 3.2 | 83 |
| `mvs_jcl_reference_extract.pdf` | MVS JCL Reference | z/OS 2.3 | 140 |
| `idcams_extract.pdf` | DFSMS Access Method Services Commands | z/OS 2.4 | 161 |

Selected chapters cover INCLUDE, OMIT, SORT, SUM, OUTFIL, INREC, OUTREC, JOINKEYS, and
ICETOOL for DFSORT; REPRO, DEFINE CLUSTER, DELETE, LISTCAT, and modal commands for IDCAMS;
IEBGENER and IEBCOPY; and DD, EXEC, DCB, DISP, and IF/THEN/ELSE for JCL. Excluded: installation,
tuning, user exits, abend recovery, and tape utilities.

| Synthetic file | Patterns | Coverage |
|---|---|---|
| `dfsort_patterns.txt` | 14 | INCLUDE filters, OUTFIL splits, SORT / SUM, JOINKEYS, ICETOOL |
| `idcams_patterns.txt` | 10 | REPRO load / extract / replace, DEFINE CLUSTER, DELETE / DEFINE, modal IF-THEN-ELSE |
| `iebgener_patterns.txt` | 10 | Straight copy, GENERATE / RECORD, header and trailer, ICEGENER |

Each pattern holds the control cards, the record layout, the business rule, and a modern
equivalent.

---

## 11. Known limitations

- **Generated code is not executed.** Validation is a model review plus static checks. Run
  the scripts against representative data in a configured Spark environment before use.
- **Character sort order differs.** DFSORT sorts and compares CH fields in EBCDIC collating
  sequence: lowercase, then uppercase, then digits. Spark string sorting on UTF-8 orders
  digits, then uppercase, then lowercase. Mixed alphanumeric keys sort differently after
  transcoding unless the code sorts on EBCDIC-encoded bytes.
- **Equal-key order is not preserved.** DFSORT's EQUALS / NOEQUALS options govern it. Spark
  `orderBy` guarantees no stable order across partitions.
- **Numeric preconditions.** Generated functions expect packed-decimal and zoned-decimal
  fields already decoded to numbers, and character fields already transcoded. Invalid PD or
  ZD data is a data-exception condition on the mainframe; a Spark cast yields null and a
  filter then drops the row.
- **Partial record layouts.** Only fields referenced by the control cards are described.
  Full layouts need copybooks.
- **VSAM semantics.** KSDS and ESDS operations map to table operations. Key-sequenced access
  behavior has no direct equivalent.
- **PROGRAM steps** are not decoded.
- **Corpus editions are mixed** (z/OS 3.2, 2.3, and 2.4 manuals). Behavior documented for
  one release may differ in another.
- **Single-user web server.** One conversion at a time, local use only.
- **Model name is fixed in source** (`claude-sonnet-4-6` as configured), and token usage is
  not yet recorded per run.

### Planned work

- Executed semantic tests: expected outputs for each supported statement, run against the
  generated functions, gating `runtime_verified`.
- Single configurable model setting, per-call usage logging, explicit client timeouts.
- Continuous integration running the unit suite on every push.
- Web hardening checks: filename sanitising, run ID validation, artifact path containment,
  upload size limits.
- Move the legacy phase drivers out of `scripts/` test-style names.
- Track only curated example runs under `outputs/`.

---

## 12. Data handling and security

- Control cards, JCL content, and generated code are sent to Anthropic during decode,
  generation, correction, and validation. Use synthetic or approved JCL only.
- Parsing, vector retrieval, and artifact writing run locally. The embedding model downloads
  from Hugging Face on first use.
- `ANTHROPIC_API_KEY` belongs in the process environment or a secret manager. `.env` is
  git-ignored but is not read by the application. Never commit credentials.
- The web server has no authentication. Bind it to `127.0.0.1`.
- IBM manuals and excerpts derived from them are not redistributed. `corpus/raw/` and
  `corpus/extracted/*.pdf` are git-ignored.
- Run folders under `outputs/` contain generated code and decoded business rules. Review them
  before sharing.

---

## 13. Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `CERTIFICATE_VERIFY_FAILED` downloading the model | Corporate proxy re-signs HTTPS | Run in Codespaces, or download the model files in a browser and point `EMBEDDING_MODEL_NAME` in `scripts/ingest_corpus.py` and the retriever at the local folder |
| Key check prints `MISSING` in Codespaces | Secret added after the codespace started, or not attached to the repo | Attach the secret to the repo; restart the codespace |
| `Collection 'juia_corpus' not found` | Knowledge base not built on this clone | `python scripts/ingest_corpus.py` |
| `extract_chapters.py` prints `[WARN]` or wrong page counts | Manual edition differs from the one in `corpus/README.md` | Download the listed editions, or re-verify every page range |
| Generated `.py` ends mid-statement | Output token limit too low | Raise the limit in the generator; regenerate |
| `pip install` fails with a hash or no-matching-distribution error | Python version outside the tested one | Use Python 3.14.2 |
| Run status is `incomplete` | Unresolved SYSIN, or a PROGRAM step | Read `manual_steps` in `result.json`; add missing members to `cntl/` |
| Step marked `REVIEW` | Failed validation after three corrections | Review the script and `validation.json` manually |
| Web page cannot be reached in Codespaces | Port not forwarded or bound to loopback | Ports tab, visibility Private; or `--host 0.0.0.0` |
| `git push` returns Internal Server Error | GitHub incident | Check githubstatus.com; retry |

---

## 14. Development status

| Phase | Component | State |
|---|---|---|
| 0 | Folder structure, environment, PDF extraction | Complete |
| 1 | Knowledge base: ingestion and retrieval verification | Implemented; local database required |
| 2 | JCL parser and utility classifier | Implemented |
| 3 | Decoder: RAG retrieval and Claude decoding | Implemented |
| 4 | PySpark generator | Implemented |
| 5 | Validator: model review and correction loop | Implemented |
| 6 | Output: Markdown spec and Mermaid lineage | Implemented |
| 7 | Orchestrator and SQLite run store | Implemented |
| 8 | FastAPI web interface | Implemented |

Automated tests use mocked API calls. A live run's actual outcome is in its `result.json` and
`validation.json`. The presence of generated files does not mean every step passed.

---

## 15. License and notices

No license has been specified. All rights are reserved by the author until a `LICENSE` file is
added.

IBM, z/OS, DFSORT, DFSMS, and related product names are trademarks of IBM Corp. JUIA is not
affiliated with or endorsed by IBM or Anthropic. IBM documentation is subject to IBM's terms;
this repository does not redistribute it.