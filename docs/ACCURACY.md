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
wrong data were only "open". These labels are wrong in a systematic way, and no statistic sees that by itself. This is why DataTrail says "open" and not "the agent", and why it learns
from what a person corrects, see [below](#learning-from-a-persons-corrections).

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

## Learning from a person's corrections

The label check cannot see a mistake that runs through the data. A person can, and after some answers DataTrail finds more rows of the same kind. For this
measurement a "person" who knows the truth went through 30, 60 or 100 random rows. Then the rows that DataTrail named among the **others** were
compared with the truth. The 24 tables were put aside before
the method was tuned; only the limit for accepting at once came later. Seattle weather was used while building it, so its rows say less. `scripts/measure_learning.py` repeats it, and the raw numbers are in
[results/learning.json](results/learning.json).

| Data | Rows looked at | It answers | Wrong labels before | Named rows really wrong | Wrong rows found | Of the first 50 | Suggested label right | Accepted at once, right |
|---|--:|--:|--:|--:|--:|--:|--:|--:|
| Seattle weather, real errors | 30 | 10 of 20 | 27% | 67% | 79% | 100% | 99% | 100.0% of 276 |
| Seattle weather, real errors | 60 | 18 of 20 | 27% | 72% | 80% | 100% | 99% | 99.3% of 862 |
| Seattle weather, real errors | 100 | 20 of 20 | 27% | 78% | 82% | 100% | 99% | 99.8% of 1,661 |
| 24 tables, a mistake with a pattern | 30 | 7 of 24 | 24% | 78% | 94% | 89% | 100% | 96.9% of 130 |
| 24 tables, a mistake with a pattern | 60 | 9 of 24 | 19% | 84% | 96% | 96% | 100% | 97.1% of 239 |
| 24 tables, a mistake with a pattern | 100 | 15 of 24 | 16% | 86% | 96% | 94% | 100% | 98.2% of 437 |
| 24 tables, a pattern and 5% by chance | 30 | 7 of 24 | 24% | 81% | 90% | 95% | 100% | 94.5% of 146 |
| 24 tables, a pattern and 5% by chance | 60 | 10 of 24 | 23% | 84% | 88% | 94% | 99% | 98.8% of 256 |
| 24 tables, a pattern and 5% by chance | 100 | 16 of 24 | 18% | 84% | 82% | 93% | 97% | 97.5% of 479 |
| 24 tables, 5% by chance only | 30 | 0 of 24 | – | – | – | – | – | – |
| 24 tables, 5% by chance only | 60 | 1 of 24 | 5% | 97% | 48% | 97% | 100% | 100.0% of 3 |
| 24 tables, 5% by chance only | 100 | 1 of 24 | 5% | 93% | 58% | 93% | 97% | – |

- **It only answers when it holds.** DataTrail tests itself on the person's own answers. Below 4 hits or 60% precision it says "no pattern that holds" and
  names nobody. The other columns are computed from the runs in which it answered, so they do not describe the runs in which it stayed silent.
- **Without a pattern it stays silent** in 70 of 72 runs. In the 2 others the rows it named were 97% and 93% right.
- **The surest ones first.** Suggestions can be accepted all at once, but at most four for each wrong label that the person confirmed. A first version only
  asked for a chance of 90%. After 40 answers it accepted 359 labels on Seattle weather, and 74 of them were wrong. That is why the limit exists.

**In the whole workflow.** On Seattle weather, before anybody looked at a row, 12 of the 72 failures that came from the data were suspected. After 100 random rows it was
63 of the 66 that were left (95%). The price: 67 suspicions on failures whose label was right, so 48% of the suspicions held. A suspicion is a reason to look, not a verdict.

**How many labels are wrong?** The same 100 rows gave an estimate of 24%, with a 95% range from 17% to 33%. The truth is 26.8%.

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

## Ideas that did not work

If three different agents give the same answer and the label says something else, is the label wrong? It sounds convincing, and the first version
counted it as a suspicion. On Seattle weather it was right in 18 of 102 cases where it was the only hint. Among failures without any hint, 42 of 89
came from the data. So agreement pointed the wrong way: the agents had learned the same mistakes. It is now only mentioned, and accuses nobody.

On Seattle weather, a suspicion from a person's corrections was right in 654 of 662 cases when the agent had answered exactly the suggested label, and in 10 of 653
otherwise. That looked like a rule. On the 24 other tables there was no difference (65% and 62%), so it is not one. Such failures are only listed first.

For the label check of DataSentinel, five other kinds of models and learning twice were tried next to the two forests, on 41 tables. The best mixture, with a
support vector machine, was then fitted and compared on 57 tables, each judged with numbers from the others. F1 went from 0.663 to 0.661 with 5% of the
labels swapped, and from 0.624 to 0.655 with 2%. That is not worth a second kind of model, so the check stayed as it is.

## Limits

- The "person" in the measurements makes no mistakes. Real ones do.
- One real case and six planted ones are few. The test agents are simple models, not language models.
- "Right" for Seattle weather means that it agrees with the publisher's current file, which may hold errors of its own.
