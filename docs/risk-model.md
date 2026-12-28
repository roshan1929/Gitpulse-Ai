# How the commit risk model works

## In one paragraph

We took 106,674 real commits from Apache projects. For each one we know whether it later turned
out to contain a bug. We measured 13 simple facts about every commit, such as lines added and how
often its files had changed before. A model learned from commits made up to 2014 which facts go
together with bugs. We then tested it on commits from 2017 to 2019 that it had never seen.

## Results on the newest commits

30,111 test commits, of which 19.3% are buggy.

| Method | PR-AUC | ROC-AUC | Precision | Recall | F1 |
|---|---|---|---|---|---|
| **Gradient Boosting (chosen)** | **0.504** | **0.808** | 0.363 | 0.802 | 0.500 |
| Random Forest | 0.492 | 0.801 | 0.358 | 0.797 | 0.494 |
| Logistic Regression | 0.477 | 0.790 | 0.349 | 0.785 | 0.483 |
| Decision Tree | 0.446 | 0.785 | 0.376 | 0.746 | 0.500 |
| Rule: "big commits are risky" | 0.440 | 0.769 | 0.324 | 0.793 | 0.460 |
| Random guessing | 0.193 | 0.500 | | | |

Gradient Boosting was chosen on the 2015-2016 commits, before looking at the test years.

What the levels mean on the test commits:

| Level | Share of commits | Really buggy |
|---|---|---|
| Low | 47% | 5% |
| Medium | 31% | 20% |
| High | 22% | 49% |

**The honest summary:** the model is useful for deciding what to review first. It is better than
the size rule, but not by a lot (0.504 against 0.440). Most of what makes a commit risky is its size.
About half of the "high" commits are not known to be buggy, so a high score means "look at this
carefully", never "this is broken".

## Does CodeBERT help?

CodeBERT is a model that has already read a large amount of code. We used it as published, without
training it further. It turns the Java lines a commit added and removed (up to 256 tokens, or word
pieces) into 768 numbers. We squeeze those into 64 with a method called PCA, add our 13 readable
facts, and give everything to a Random Forest.

Reading the code takes time, so we used a random sample: 12,000 commits to train, 4,000 to choose
settings and 8,000 to test, from the same years as before. All rows below use the same test commits.

| Model | PR-AUC | ROC-AUC | F1 |
|---|---|---|---|
| Random Forest, 13 readable facts | 0.488 | 0.800 | 0.500 |
| Random Forest, CodeBERT only | 0.315 | 0.697 | 0.411 |
| **Random Forest, readable facts + CodeBERT** | **0.477** | **0.810** | **0.516** |
| Rule: "big commits are risky" | 0.437 | 0.772 | 0.474 |
| Gradient Boosting, 13 facts, trained on all 52,133 commits | 0.506 | 0.813 | |

**Answer: no clear gain.** Adding CodeBERT raised ROC-AUC by 0.009, a small but real gain (95% range
0.006 to 0.013). PR-AUC moved down by 0.011, which is within the noise (95% range -0.024 to +0.002).
The Gradient Boosting model without CodeBERT scored at least as well on both, partly because
it is cheap enough to train on every commit.

So the project contains both. The readable model is the default because it is faster and needs no
477 MB download. `RiskModel(codebert=True)` switches CodeBERT on. Showing that a heavier model was
tested fairly and did not clearly win is a proper research result.

**Why might it not help more?** We did not check the causes. Likely ones are that CodeBERT was not
retrained for this task, that it sees only the first part of a long change, and that it does not see
the rest of the file.

**How are its reasons shown?** Its 64 numbers mean nothing to a person. Their SHAP effects are added
into one reason called "the code itself".

## Words to know for the viva

- **Precision:** of the commits we flagged, how many were really buggy.
- **Recall:** of the really buggy commits, how many we flagged.
- **F1:** one number that is high only when precision and recall are both high.
- **ROC-AUC:** take one buggy and one clean commit at random. This is the chance that the model
  gives the buggy one the higher score. 0.5 is a coin toss.
- **PR-AUC:** precision averaged over all levels of recall. It suits our data because buggy commits
  are the minority. Random guessing scores 0.193 here.
- **Why not accuracy?** Calling every commit clean would be 81% accurate and find no bugs.
- **SHAP:** splits one score into a push up or down from each fact. It explains what the *model*
  used. It does not prove what *caused* a bug.

## Decisions an examiner may ask about

**Why split by date?** In real use the model always judges the future. A random split would let it
learn from 2019 commits to judge 2015 ones, which looks better than it is.

**Why did we drop the dataset's `fix` column?** It leaks the answer. The authors left ordinary
bug-fixing commits out of the "clean" group, so 73% of commits marked `fix` are buggy, against 21%
of the rest. With that column PR-AUC jumps from 0.504 to 0.699, but only because of how the data was
collected.

**Why did we measure the commits again?** The app must measure new commits exactly as the training
data was measured. We could match the dataset's size numbers (lines and files, over 99.9% equal) but
not several of its history numbers. So we kept its labels and calculated the 13 facts with our own
code. The published numbers give nearly the same result (PR-AUC 0.509, ROC-AUC 0.806).

**Does it work on a project it has never seen?** On other Apache projects, yes. We trained without
each project in turn and tested on it. ROC-AUC was between 0.71 and 0.86.

## Limits to state openly

1. **Labels are not perfect.** They come from an automatic method (SZZ) that traces a bug fix back to
   the commit that last changed those lines. It makes mistakes.
2. **Recent bugs are still hidden.** Only 10% of 2019 commits are marked buggy, against 27% in 2017,
   partly because their bugs had not been found yet.
3. **Scores run high as percentages.** On 2015-2016 commits a score of 0.3 did mean about 3 in 10. On
   2017-2019 the average score was 0.31 while 0.19 were marked buggy. Use scores to rank and compare
   commits, not as exact chances.
4. **Mostly Java.** Every training commit changes Java. Other languages are untested, and the scorer
   says so when a commit has no Java files.
5. **Some reasons look odd.** The model often lowers the risk of an author with no earlier commits.
   That is a pattern in this data, not advice about people. Do not use scores to judge developers.
6. **Bugs are not vulnerabilities.** Security problems come from the separate scanner.
