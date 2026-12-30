# Accuracy

How often is the answer right? Everything here ran through the four real applications with `scripts/live_path.py`. The raw results are in
[results/live.json](results/live.json).

## A real case: Seattle weather

Nothing was planted. The file that catalogues link to (`62f0609f7871…`) and the publisher's current one (`0845078a290b…`) differ in 391 of 1,461
labels; the measurements are the same. Three test agents answered the same 200 questions.

| | Failures | Data | Agent | Both | Suspected | Open |
|---|--:|--:|--:|--:|--:|--:|
| Before anybody settled a label | 203 | 0 | 0 | 0 | 12 | 191 |
| With the publisher's current file | 203 | 67 | 131 | 5 | 0 | 0 |

**The proof.** The agents answered the same questions again on the corrected version. All 67 failures put down to the data were gone. All 136
others were still there. The split was right for every one of the 203.

**What stayed hidden.** 69 answers had passed only because agent and label were wrong in the same way. On correct labels these agents fail more
often than the first test showed (205 instead of 203), because they learned from the same wrong labels.

**What the first look missed.** Before the correction, 12 failures were suspected, and all 12 suspicions were right. But 60 of the 72 failures that involved
wrong data were only "open". These labels are wrong in a systematic way, and no statistic sees that. This is why DataTrail says "open" and not "the agent".

## Tables where we know the truth

Six public tables that were not used to tune anything. We swapped 5% of the labels between rows, let the pipeline run, and compared its answers with
what we had swapped. The numbers are for the first test agent, a random forest that learned from rows outside the test.

| Table | Labels swapped | Verdict | Label check | Failures | From the data | Suspected | Of these right | Right cause after the correction |
|---|--:|---|---|--:|--:|--:|--:|--:|
| Car evaluation | 88 of 1,728 | WARNING | reliable | 22 | 8 | 6 | 6 | 22 of 22 |
| Palmer penguins | 18 of 344 | WARNING | reliable | 44 | 13 | 11 | 11 | 44 of 44 |
| Mushrooms | 150 of 3,000 | WARNING | reliable | 16 | 16 | 16 | 16 | 16 of 16 |
| Chess endgames | 150 of 3,000 | WARNING | reliable | 16 | 15 | 15 | 15 | 16 of 16 |
| Soybean diseases | 34 of 675 | WARNING | reliable | 45 | 18 | 17 | 16 | 45 of 45 |
| Red wine quality | 80 of 1,599 | PASS | none | 97 | 9 | 0 | 0 | 97 of 97 |
| **Together** | | | | **240** | **79** | **65** | **64** | **240 of 240** |

- **A suspicion is usually right** when labels are wrong here and there: 64 of 65 (98%). It finds 64 of the 79 failures that came from the data (81%).
- **It can find nothing.** For the red wines the other columns say too little about the label. The check notices that itself, names nobody, and the
  dataset passes although 80 labels are wrong. PASS means that no check found a problem, not that there is none.
- **Once labels are settled, the cause was right every time.** That follows from the rules in `blame.py`, and this is the test that the whole chain keeps them.

How well the label check works on 19 tables and texts is in
[DataSentinel's documentation](https://github.com/LakshanGA-DEV/datasentiel/blob/main/docs/LABEL_CHECK.md).

## The gate

Damaged copies of Seattle weather, checked against the version they were made from:

| Damage | Verdict | Reached AgentOps |
|---|---|---|
| One label swapped for another that also occurs | BLOCK | no |
| 5% of the labels swapped | BLOCK | no |
| 5% of the labels removed | BLOCK | no |
| 5% of the rows repeated | BLOCK | no |
| The label column dropped | BLOCK | no |

A swapped copy of each of the six tables was blocked too. This works because there is a trusted version to compare with. The very first version of a
dataset has none: there only rules, the general checks and the label check can help.

## An idea that did not work

If three different agents give the same answer and the label says something else, is the label wrong? It sounds convincing, and the first version
counted it as a suspicion. On Seattle weather it was right in 18 of 102 cases where it was the only hint. Among failures without any hint, 42 of 89
came from the data. So agreement pointed the wrong way: the agents had learned the same mistakes. It is now only mentioned, and accuses nobody.

## Limits

- One real case and six planted ones are few. The test agents are simple models, not language models.
- "Right" for Seattle weather means that it agrees with the publisher's current file, which may hold errors of its own.
