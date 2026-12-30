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

## A real example

The Seattle weather table is used in many tutorials. The copy that catalogues link to is old: its publisher has since changed 391 of 1,461 labels.
Nothing in this example was planted.

- Three small test agents answered 200 questions each and failed **203** times.
- With the publisher's current file as a second version: **67 failures came from the data, 131 from the agents, 5 from both.**
- To prove it, the same questions ran on the corrected version. All 67 were gone, and all 136 others were still there.
- 69 answers had passed only because the label was wrong in the same way.

All numbers are in [docs/ACCURACY.md](docs/ACCURACY.md), with what does **not** work well.

## Screenshots

![A finished trail: 20 of 125 failures came from the data](docs/screenshots/trace.webp)

<details>
<summary>A blocked copy, the questions, the search, and a phone</summary>

![A copy with one swapped label is blocked](docs/screenshots/blocked.webp)
![Rows become questions](docs/screenshots/plan.webp)
![Search results with open scores](docs/screenshots/search.webp)

<img src="docs/screenshots/trace-phone.webp" alt="A trail on a phone" width="300">

</details>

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

Without Docker, set `DS_DATABASE_URL` and `DS_REDIS_URL` to a running PostgreSQL and Redis. With `--pages` the pages of DataSentinel (port 3001)
and AgentOps (port 3003) start too; these need Node.js.

### Your first trail

1. Open the workbench, search for `Seattle weather` and choose **Use this one**.
2. DataTrail proposes the question. Add a rule if you know one, for example `if precipitation > 0 then weather != 'sun'`. Start the check.
3. No agent yet? In a second window: `uv run datatrail agent <trail id> --email you@example.com`. It adds two free test agents to AgentOps.
   Your own agents go into AgentOps, project *DataTrail*.
4. Run the test set. The failures are open or suspected at first, because nobody has settled a label.
5. Settle rows yourself, or choose **Bring a corrected version → Use the publisher's current file**.
6. Try **Corrupt it**: a copy with one swapped label is blocked.

## How it decides

| Answer | Needs |
|---|---|
| **data** | The right label is settled, it differs from the label in the test, and the agent gave the right one |
| **agent** | The label is settled and was right |
| **both** | The label was wrong, and the agent gave something else again |
| **data suspected** | The row breaks a rule, or the label check doubts it. Nobody has settled it |
| **open** | Nothing speaks against the row, and nobody has confirmed it |

A label is settled by a person or by a corrected file, and the evidence always names which. DataTrail never blames the agent only because nothing
speaks against the data. Silent label errors look exactly like that.

## Limits

- A corrected file can be wrong too. DataTrail shows who said it, not who is right.
- Errors that run through a whole dataset are not found by statistics. They need a rule, a trusted version or a person.
- Test sets are made from tables where one column holds the right answer. Free-form answers are compared as text.
- There is no login. It listens on this computer only and is not made to be put on the internet.

## For developers

```bash
uv run pytest -q                 # 61 tests, without the other three
uv run python scripts/live_path.py --email you@example.com --quick    # through the real ones
uv run python scripts/click_through.py --email you@example.com        # the same in a browser
```

[Architecture](docs/ARCHITECTURE.md) · [Accuracy](docs/ACCURACY.md) · [Design](docs/DESIGN.md) · the API is described at `/api/docs`

## Licence

MIT. The typefaces Archivo and IBM Plex Mono are under the SIL Open Font License, in `datatrail/static/fonts`.
