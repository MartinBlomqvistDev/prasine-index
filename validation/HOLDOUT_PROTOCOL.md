# Holdout against regulator decisions: protocol

Written on 21 December 2026, before any case was run. The commit that adds this
file is the record of what was decided in advance. Nothing below changes after
the first case is run; a change would be a new protocol with its own date.

Two things were changed later the same day, still before any case was run. The
judge became `claude-opus-5-6`, released that day, in place of
`claude-opus-5-5`, because version 3 of the index moved to it. The limit on
company names was rewritten once the cases had been collected.

## Question

When a consumer or advertising regulator has decided whether a company's
environmental claim misled consumers, does the Prasine Index score of the same
claim, made without that decision, point the same way?

A regulator judges whether consumers were misled. Prasine Index judges how
public records relate to a claim. The two can disagree for good reasons, so the
agreement rate measures how far the index can stand in for a regulator's
reading. It does not measure whether either is right.

## Cases

The cases are listed in `validation/holdout_cases.yaml`. Each holds the
regulator, the case reference, the decision date, the company, the claim as the
decision quotes it, the outcome and a link to the decision. The list is
committed before the first case is run, and no case is added or removed after
that. A case whose claim the pipeline cannot assess stays in the list and is
reported as a failure.

No case is in `ingest/enforcement_records.py`, so the decision is not among the
records the judge sees. Other enforcement records about the same company stay
in, because the published index would see them too.

## How each case is run

- The claim text is the claim as the decision quotes it, unchanged.
- The company name is the name in the decision.
- The source document step is off. The decision is the only document the cases
  link to, and the judge must not read it.
- The TPI source is off, as in every run made while TPI's licence terms are
  open.
- Every other source and rule is the code at the commit that runs the cases.
- The judge is the one version 3 uses: `claude-opus-5-6`, five runs of each
  claim through the Message Batches API, and the run with the median score is
  the claim's score. A run that fails is sent again once; a claim with fewer
  than three scored runs is reported as a failure.
- When the extraction step splits a quoted claim into several claims, the
  highest score among them is the case's score, as the published company score
  starts from the highest-scoring claims.

## Agreement rule

| Outcome of the decision | Agrees when the score is |
|---|---|
| Upheld or partly upheld | 41 or higher (Not fully supported and above) |
| Not upheld | 40 or lower (Not covered by public records and below) |

## What is reported

- The agreement rate over all cases scored, with a 95 % Wilson interval.
- The rate separately for upheld and for not upheld cases.
- Every case's score, band and outcome, in a table.
- How many upheld cases score 21 to 40, Not covered by public records, because
  that band says the records hold nothing on the claim rather than that the
  claim is supported.
- The number of failures and why each failed.
- The cost of the run.

The result is published whatever it shows.

## Known limits

- The judge model may have read some of these decisions in its training data.
  The run cannot rule that out. Its training data runs to October 2026, and 69
  of the 70 decisions are older than that.
- The company is named as the decision names it, often a national subsidiary
  or a trading name ("Ford Motor Company Ltd t/a Ford") rather than the group
  the registers list, and 11 of the 70 cases concern small or mid-sized firms
  or public bodies. Where the registers match no record to that name, the
  score can only say that the records hold nothing on the claim.
- The cases were collected by searching published decisions, so they are not a
  random sample of all environmental claims.
