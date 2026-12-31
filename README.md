# DataTrail

**Did my agent fail because of the agent, or because of the data?** DataTrail joins my three projects
[DataFindr](https://github.com/LakshanGA-DEV/dataset-retrieval), [DataSentinel](https://github.com/LakshanGA-DEV/datasentiel) and
[AgentOps](https://github.com/LakshanGA-DEV/Agentops) into one workflow that can answer that, with evidence.

[![CI](https://github.com/LakshanGA-DEV/Datatrail/actions/workflows/ci.yml/badge.svg)](https://github.com/LakshanGA-DEV/Datatrail/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)

![DataTrail](docs/screenshots/landing.webp)

## Why I built it

An agent gives the "wrong" answer in a test. Usually everybody starts to improve the agent. But sometimes the answer was right and the label in
the test set was wrong.

DataFindr can find a dataset, DataSentinel can say whether to trust it, AgentOps can say that the agent failed. None of them alone can say whose
fault it was. For that, the dataset that was found, the one that was checked and the one that was used for the test have to be provably the same.

## What happens

| | | Hands over |
|---|---|---|
| **1 Find** | DataFindr finds a public dataset. It says so when a catalogue links to an old copy. | dataset ID, file, hash |
| **2 Verify** | DataSentinel checks this exact version: PASS, WARNING or BLOCK. | the verdict |
| **3 Evaluate** | AgentOps stores the approved version as a test set and runs agents on it. | every answer |
| **4 Trace** | DataTrail walks each failure back to its row and says what is known about it. | the answer, with evidence |

The three applications are **connected, not merged**. Each keeps its code, database, login and pages. They share one small record:

```json
{ "dataset_id": "library:vega/seattle-weather", "version": "v1", "sha256": "62f0609f7871…", "verdict": "WARNING" }
```

A changed file is a new version, never an edit. A blocked version cannot become a test set: DataTrail does not send it, and AgentOps refuses it.

## What it does

- **Reads your files:** CSV, TSV, Excel, JSON, JSON Lines and Parquet, also zipped, up to 500,000 rows. Or it finds a public dataset for your project.
- **Blocks bad data before it costs you anything.** Missing or unknown labels, repeated keys, lost rows, and any difference from a version you trust.
- **Shows the rows to look at,** the most doubtful first, one at a time and quick to answer.
- **Estimates how many labels are wrong** in the whole dataset from a random sample, with a 95% range.
- **Learns from your corrections.** After some answers it finds more rows with the same kind of mistake, and suggests the right label.
- **Compares two versions** record by record, also when the order changed.
- **Tests any agent:** one that answers over HTTP, the answers of any model as a file, or two free test agents with one click.
- **Shows more than a rate:** the range, each label by itself, missing answers, right answers in the wrong format, and the score with settled labels put right.
- **Says whose fault each failure was,** and says "not settled" when nobody can know.
- **Works in scripts:** `datatrail check` answers with an exit code.

## A real example

The Seattle weather table is used in many tutorials. The copy that catalogues link to is old: its publisher has since changed 391 of 1,461 labels.
Nothing in this example was planted.

- Three small test agents answered 200 questions each and failed **203** times.
- With the publisher's current file as a second version: **67 failures came from the data, 131 from the agents, 5 from both.**
- To prove it, the same questions ran on the corrected version. All 67 were gone, and all 136 others were still there.
- 69 answers had passed only because the label was wrong in the same way.
- Without the publisher's file, automatic checks suspected only 12 of the 72 failures that involved wrong data. After a person had gone through 100
  random rows, DataTrail suspected 63 of the 66 that were left. About half of all its suspicions held, so they still need a look.

All numbers are in [docs/ACCURACY.md](docs/ACCURACY.md), with what does **not** work well.

## Screenshots

Every feature, step by step. All pictures come from one real run through the four applications, taken by `scripts/click_through.py`.

### 1. Find

| | |
|---|---|
| ![Search by project title, with every score open](docs/screenshots/search.webp) **Search by project title, with every score open** | ![All your datasets and where they stand](docs/screenshots/datasets.webp) **All your datasets and where they stand** |

### 2. Verify

DataTrail proposes the question, the key and the test size. You check it and may add rules of your own.

| | |
|---|---|
| ![Rows become questions](docs/screenshots/plan.webp) **Rows become questions** | ![Rows to look at, the most doubtful first](docs/screenshots/review.webp) **Rows to look at, the most doubtful first** |
| ![A random sample estimates how many labels are wrong](docs/screenshots/sample.webp) **A random sample estimates how many labels are wrong** | ![It finds more rows like the ones you corrected](docs/screenshots/similar.webp) **It finds more rows like the ones you corrected** |
| ![What changed between two versions](docs/screenshots/changes.webp) **What changed between two versions** | ![A copy with one swapped label is blocked](docs/screenshots/blocked.webp) **A copy with one swapped label is blocked** |

### 3. Evaluate

| | |
|---|---|
| ![Free test agents, answers from a file, or your own agent](docs/screenshots/agents.webp) **Free test agents, answers from a file, or your own agent** | ![Progress, and a way to stop](docs/screenshots/running.webp) **Progress, and a way to stop** |
| ![Scores with ranges, and how each label does](docs/screenshots/scores.webp) **Scores with ranges, and how each label does** |  |

### 4. Trace

| | |
|---|---|
| ![Each failure, walked back to its row](docs/screenshots/trace.webp) **Each failure, walked back to its row** | ![Nobody knows yet? You decide](docs/screenshots/settle.webp) **Nobody knows yet? You decide** |
| ![Versions, corrections, deliberate damage and the report](docs/screenshots/versions.webp) **Versions, corrections, deliberate damage and the report** |  |

### On a phone

<p>
  <img src="docs/screenshots/landing-phone.webp" width="200" alt="Landing page on a phone">
  <img src="docs/screenshots/workbench-phone.webp" width="200" alt="Search on a phone">
  <img src="docs/screenshots/plan-phone.webp" width="200" alt="Questions on a phone">
  <img src="docs/screenshots/review-phone.webp" width="200" alt="Rows to look at on a phone">
  <img src="docs/screenshots/trace-phone.webp" width="200" alt="A trail on a phone">
  <img src="docs/screenshots/blocked-phone.webp" width="200" alt="A blocked copy on a phone">
</p>

## Start it

You need [uv](https://docs.astral.sh/uv/) and Docker (for the database of DataSentinel). Put the four repositories next to each other:

```bash
git clone https://github.com/LakshanGA-DEV/dataset-retrieval.git
git clone https://github.com/LakshanGA-DEV/datasentiel.git
git clone https://github.com/LakshanGA-DEV/Agentops.git agentops
git clone https://github.com/LakshanGA-DEV/Datatrail.git datatrail

cd datatrail
uv sync --all-extras
uv run python scripts/start.py
```

The first start installs the others and asks for an e-mail address and a password. That makes one account in DataSentinel and one in AgentOps, on
your computer only. The keys go into `.env`, which only you can read. Then open **http://127.0.0.1:8100**.

Later, update all four with `git pull` and start again. Your trails stay. If a new version asks for it, run `uv run datatrail setup --email <your address>`
once while everything is running. It keeps the project and makes new keys.

Without Docker, set `DS_DATABASE_URL` and `DS_REDIS_URL` to a running PostgreSQL and Redis. With `--pages` the pages of DataSentinel (port 3001)
and AgentOps (port 3003) start too; these need Node.js.

### Your first trail

1. Open the workbench, search for `Seattle weather` and choose **Use this one**.
2. DataTrail proposes the question. Add a rule if you know one, for example `if precipitation > 0 then weather != 'sun'`. Start the check.
3. **Look at the rows yourself.** Go through some of the random sample. You see how many labels are wrong, and after 20 answers with at least 4 wrong
   labels, *Like your corrections* shows more of them.
4. No agent yet? **Add two test agents**, or download the questions, let your model answer them, and bring the file back. Your own agents go into
   AgentOps, project *DataTrail*.
5. Run the test set. Failures are open or suspected as long as nobody has settled the label.
6. Settle rows, **make the corrected version**, or choose **Bring a corrected version → Use the publisher's current file**.
7. Try **Corrupt it**: a copy with one swapped label is blocked.

## Use it in your project

`datatrail check` puts a file through the same gate, for a script, a commit hook or a nightly job. DataTrail has to be running.

```bash
uv run datatrail check labels.csv --label category --key id          # a new dataset
uv run datatrail check labels.csv --dataset 501bb10a592c4e83         # against the version you trust (ID from its address)
uv run datatrail check labels.csv --dataset 501bb10a592c4e83 --exact # it must be an identical copy
```

Exit code 0: it may be used. 1: it is blocked. 2: it could not be checked. `--strict` also stops at a warning, `--rule` adds a rule that must hold, and
`--json` prints everything.

To test a model that runs anywhere, take the questions as CSV or JSON Lines, fill the column `answer`, and upload the file. Rows are found again by `row`.

## How it decides

| Answer | Needs |
|---|---|
| **data** | The right label is settled, it differs from the label in the test, and the agent gave the right one |
| **agent** | The label is settled and was right, or the agent gave the label with other words around it, or no answer |
| **both** | The label was wrong, and the agent gave something else again |
| **data suspected** | The row breaks a rule, the label check doubts it, or it looks like rows that a person corrected. Nobody has settled it |
| **open** | Nothing speaks against the row, and nobody has confirmed it |

A label is settled by a person or by a corrected file, and the evidence always names which. DataTrail never blames the agent only because nothing
speaks against the data. Silent label errors look exactly like that.

## Limits

- A corrected file can be wrong too. DataTrail shows who said it, not who is right.
- Errors that run through a whole dataset are not found by statistics alone. They need a rule, a trusted version or a person. With a person, DataTrail can
  learn them, but it stays silent when it sees no pattern that holds.
- Suggestions are suggestions. Accepting many at once is quick and less safe than looking, so DataTrail limits how many, and marks them.
- Test sets are made from tables where one column holds the right answer, with at most 5,000 questions. Free-form answers are compared as text.
- There is no login. It listens on this computer only and is not made to be put on the internet.

## For developers

```bash
uv run pytest -q                                   # 125 tests, without the other three
uv run python scripts/live_path.py --quick         # through the real ones, while scripts/start.py runs
uv run python scripts/click_through.py             # the same in a browser, with every feature
uv run python scripts/measure_learning.py          # how well it learns from corrections
```

GitHub runs the tests, the real path and the browser on every change, together with the other three repositories.

[Architecture](docs/ARCHITECTURE.md) · [Accuracy](docs/ACCURACY.md) · [Design](docs/DESIGN.md) · the API is described at `/api/docs`

## Licence

MIT. The typefaces Archivo and IBM Plex Mono are under the SIL Open Font License, in `datatrail/static/fonts`.
