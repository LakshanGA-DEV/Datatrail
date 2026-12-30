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
| `table.py` | Reads CSV, TSV, JSON and Parquet into one canonical form. Its SHA-256 is the version |
| `evalset.py` | Turns rows into questions. The same plan on the same version gives the same cases |
| `pipeline.py` | The four steps, the rules of the gate, matching rows between versions |
| `blame.py` | Agent, or data? Pure functions without a database |
| `db.py` | The shared record: trails, versions, pins, runs, cases, reviews |
| `jobs.py` | Long steps in the background, one at a time for each dataset |
| `main.py`, `views.py` | The JSON API |
| `agent.py` | Free test agents |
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
| Your own rules | warn, or block if you say so | the same | the same |

DataSentinel adds its own checks and the label check. BLOCK has no override. The first lock is in DataTrail, the second in AgentOps: `datatrail setup`
turns on *Only evaluate on checked data* for the project, and then AgentOps refuses every test set without a passing verdict.

## Matching rows

A failure is about a row of one version. What another version says about the same record counts only when the record is found again: by the key, or,
without a key, at the same place with unchanged inputs. Rows that cannot be matched stay open.

## Security

- Listens on 127.0.0.1. Requests for other host names are refused, and every change needs a header that other websites cannot send.
- The pages load nothing from other servers. A Content Security Policy allows no foreign and no inline scripts.
- Downloads only from links that DataFindr inspected, only https, with a size limit, and the hash has to match.
- API keys are in `.env` with access for the owner only. The key for DataSentinel can edit but not administer. The one for AgentOps can store test
  sets, start runs and read results.
