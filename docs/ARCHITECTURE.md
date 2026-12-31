# Architecture

```mermaid
flowchart LR
  P[Pages] --> T[DataTrail :8100]
  T -->|search, inspect| F[DataFindr :8102]
  T -->|upload, contract, analysis| S[DataSentinel :8101]
  T -->|test set, run, results| O[AgentOps :8103]
  T --- D[(own SQLite and version files)]
  O -->|question| A[Your agents]
```

DataTrail is a client of three APIs. It does not import their code or open their databases, and they do not know each other.

| Module | Does |
|---|---|
| `apps.py` | The three clients, and the download of the file that DataFindr inspected |
| `table.py` | Reads CSV, TSV, Excel, JSON and Parquet, also zipped, into one canonical form. Its SHA-256 is the version |
| `evalset.py` | Turns rows into questions. The same plan on the same version gives the same cases |
| `pipeline.py` | The four steps, the rules of the gate, matching rows between versions |
| `blame.py` | Agent, or data? Pure functions without a database |
| `review.py` | Rows to look at, the estimate of wrong labels, the comparison of two versions |
| `learn.py` | Finds more rows like the ones that a person corrected |
| `practice.py` | Agents that DataTrail answers for itself: the free test agents, and answers from a file |
| `db.py` | The shared record: trails, versions, pins, runs, cases, reviews |
| `jobs.py` | Long steps in the background, one at a time for each dataset. A run goes on after a restart |
| `main.py`, `views.py` | The JSON API |
| `agent.py` | What the free test agents know, and how a question is read |
| `cli.py` | `datatrail setup`, `serve`, `check` and `agent` |
| `static/` | The pages. Plain JavaScript modules, no build step |

## The record

- **dataset_id**: provider and name from DataFindr's catalogue, or `upload:<file name>`.
- **version**: `v1`, `v2` … for people, the SHA-256 of the canonical rows for machines. The same rows are the same version, whatever the file format.
- **verdict**: decided by DataSentinel for this version only.

AgentOps stores all of it with the test set, together with the score, the findings and the hash of the decision.

## The gate

The contract is made from the plan, so nobody has to write one:

| Rule | Copy that should be identical | Correction | First version |
|---|---|---|---|
| The columns of the question exist, every row has a label, the key does not repeat | blocks | blocks | blocks |
| Only known labels | blocks | blocks | |
| Every row equals the trusted version | blocks | lists the changes | |
| At least 90% of the rows are still there | | blocks | |
| Values that the agent sees are as before (needs a key) | blocks | lists the changes | |
| The label is not a word such as `NA` or `null` | warns | warns | warns |
| Your own rules | warn, or block if you say so | the same | the same |

DataSentinel adds its own checks and the label check. BLOCK has no override. The first lock is in DataTrail, the second in AgentOps: `datatrail setup`
turns on *Only evaluate on checked data* for the project, and then AgentOps refuses every test set without a passing verdict.

## Matching rows

A failure is about a row of one version. What another version says about the same record counts only when the record is found again: by the key, or,
without a key, by what the agent sees of it: at the same place, or at another place when only one row in each version looks like that. Rows that cannot
be matched stay open. Dates and numbers may be written in another way, `2012/01/02` or `2012-01-02`, but `007` stays another ID than `7`.

## Labels keep their spelling

`None`, `NA`, `True`, `1.0` and `007` mean something else to a program that reads numbers. When a label column holds a word that usually means "missing",
DataTrail asks DataSentinel to keep this column as text. Allowed values are compared by what they mean, so a file with `1.0` and one with `1` agree.

## Agents without a server

The free test agents and the answers from a file are ordinary HTTP agents for AgentOps. Their address is in DataTrail, under `/practice/`, and names the
dataset, so an agent never answers the questions of another one. A question that a file does not answer is a failure without an answer.

## Security

- Listens on 127.0.0.1. Requests for other host names are refused, and every change needs a header that other websites cannot send. Only `/practice/` works without it: AgentOps asks
  the test agents there, and asking changes nothing.
- The pages load nothing from other servers. A Content Security Policy allows no foreign and no inline scripts.
- Downloads only from links that DataFindr inspected, only https, with a size limit, and the hash has to match.
- API keys are in `.env` with access for the owner only. The key for DataSentinel can edit but not administer. The one for AgentOps can store test
  sets, connect agents, start runs and read results.
- Uploaded archives and workbooks are unpacked in memory with a size limit. Nothing is written to a path from inside an archive.
