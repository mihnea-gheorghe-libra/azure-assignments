# The corpus — Libra Bank deposits and savings

Sixteen fabricated documents covering one narrow domain: **retail term deposits
and savings accounts**. Everything here is invented. No real customer data, no
real internal document, no real bank's terms. Names, rates, fees and thresholds
were chosen to be plausible and internally consistent, and nothing more.

The domain is deliberately narrow. A corpus spanning cards, mortgages, deposits
and complaints would let almost any question be answered by *some* document, and
retrieval failures would be hard to attribute. Sixteen documents about one
product family means near-duplicates actually compete with each other, which is
where retrieval gets interesting.

## The documents

| # | File | doc_id | Product | Effective | Status |
|---|---|---|---|---|---|
| 01 | `01-term-deposits-overview.md` | `dep-overview` | term-deposits | 2026-01-01 | current |
| 02 | `02-term-deposit-rates-2025.md` | `dep-rates-2025` | term-deposits | 2025-01-01 | **superseded** |
| 03 | `03-term-deposit-rates-2026.md` | `dep-rates-2026` | term-deposits | 2026-01-01 | current |
| 04 | `04-early-withdrawal-penalties.md` | `dep-penalties` | term-deposits | 2026-01-01 | current |
| 05 | `05-opening-a-term-deposit.md` | `dep-open-procedure` | term-deposits | 2026-01-15 | current |
| 06 | `06-breaking-a-deposit-early.md` | `dep-break-procedure` | term-deposits | 2026-01-01 | current |
| 07 | `07-savings-account-overview.md` | `sav-overview` | savings | 2026-01-15 | current |
| 08 | `08-savings-account-rates-2026.md` | `sav-rates-2026` | savings | 2026-01-15 | current |
| 09 | `09-minimum-balance-policy-v2.md` | `dep-minimums-v2` | deposits-general | 2025-03-01 | **superseded** |
| 10 | `10-minimum-balance-policy-v3.md` | `dep-minimums-v3` | deposits-general | 2026-01-15 | current |
| 11 | `11-deposit-eligibility.md` | `dep-eligibility` | deposits-general | 2026-01-01 | current |
| 12 | `12-joint-and-minor-accounts.md` | `dep-joint-minor` | deposits-general | 2026-01-01 | current |
| 13 | `13-deposit-guarantee-fund.md` | `dep-guarantee` | deposits-general | 2026-01-01 | current |
| 14 | `14-automatic-rollover.md` | `dep-rollover` | term-deposits | 2026-01-01 | current |
| 15 | `15-interest-payment-and-taxation.md` | `dep-interest-tax` | deposits-general | 2026-01-01 | current |
| 16 | `16-fees-and-charges.md` | `dep-fees` | deposits-general | 2026-01-01 | current |

Every file carries a YAML header with `title`, `doc_id`, `product`, `audience`,
`effective`, `version` and `status`; superseded documents also carry `expires`
and `superseded_by`, and their replacements carry `supersedes`. The loader turns
all of these into Qdrant payload fields, which is what makes filtering possible
at all.

## The seven cases, and which document carries each

All seven are present.

### 1. A precise number — vector search is vague about exact tokens

**`04-early-withdrawal-penalties.md`.** The penalty scale is three exact bands
(0%, the 0.25% sight rate, 40% of the contracted rate) plus a fixed break fee of
75 RON / 15 EUR / 18 USD. Also `15-interest-payment-and-taxation.md`, where the
withholding tax is exactly 10% and the monthly-payout option costs exactly 0.15
percentage points.

These are the numbers a paraphrased question will retrieve the *topic* of while
missing the *figure*, and they are why a chunk that splits a table from its
heading is so damaging.

### 2. Two documents that must be combined

Several pairs, on purpose:

- **Eligibility + rates** — `11-deposit-eligibility.md` says a 16-year-old is
  restricted to RON and a maximum 12-month term; `03-term-deposit-rates-2026.md`
  says what the 12-month RON rate is. Neither document alone answers "can my
  16-year-old open a deposit and at what rate".
- **Penalties + rates** — `04` gives the penalty bands as a *proportion* of the
  contracted rate. The contracted rate itself is only in `02` or `03`. Any
  question about what breaking a deposit actually costs in lei needs both, plus
  arithmetic.
- **Guarantee + balances** — `13-deposit-guarantee-fund.md` gives a per-depositor
  ceiling that must be applied across totals the customer states in the question.
- **Rollover + minimums** — `14-automatic-rollover.md` says a deposit below the
  current minimum cannot roll over; `10-minimum-balance-policy-v3.md` says what
  that minimum now is.

### 3. Near-duplicates that differ

**`02-term-deposit-rates-2025.md` against `03-term-deposit-rates-2026.md`.**
Same structure, same headings, same currencies, same terms, same table shape —
different numbers in every cell. Embedded, these two are extremely close
together, and a query about "the 12-month rate" has no semantic reason to prefer
one over the other. Only the metadata distinguishes them, which is the entire
argument for storing `effective` and `status` in the payload.

The same trap exists a second time between `09-minimum-balance-policy-v2.md` and
`10-minimum-balance-policy-v3.md`.

### 4. A long procedure with steps

**`05-opening-a-term-deposit.md`** (ten numbered steps for the branch flow, plus
a separate app flow) and **`06-breaking-a-deposit-early.md`** (nine steps).

Both are longer than any single chunk at the default sizes, so naive chunking
will cut them — and cutting a numbered procedure between step 5 and step 6
produces a chunk that reads like a complete answer while missing half the
instruction.

### 5. A table

**`03`** and **`02`** (rate tables per currency and tier), **`08-savings-account-rates-2026.md`**
(tiered balance bands), **`16-fees-and-charges.md`** (a sixteen-row fee
schedule), and the penalty table in **`04`**.

`16` is the worst case on purpose: a long table whose rows are meaningless
without the header row, so any chunk boundary that lands inside it produces rows
of numbers with no idea what they charge for.

### 6. Contradiction across versions

**`09-minimum-balance-policy-v2.md` versus `10-minimum-balance-policy-v3.md`.**
The minimum placement on a RON term deposit went from 1,000 RON to 2,500 RON on
15 January 2026; the savings minimum balance went from 500 RON to 1,000 RON and
the maintenance fee from 5 RON to 7 RON; the new-account fee waiver went from
three months to six.

Both documents are in the corpus and both are true — of different dates. Asked
"what is the minimum to open a deposit", a pipeline with no notion of `effective`
or `status` has a coin-flip between them, and no way to tell it picked wrong.

The rate sheets in case 3 carry the same contradiction in a second place, so a
fix has to work generally rather than for one document pair.

### 7. Something deliberately absent

The corpus covers deposits and savings and **nothing else**. These topics appear
nowhere in it, and a question about any of them must be refused rather than
answered from an adjacent document:

- **student loans** — the bank does not offer them at all
- mortgages and any other lending
- cards, current account operations, payments and transfers to third parties
- investment funds, shares, bonds, and anything with market risk
- cryptocurrency
- private pensions
- insurance
- business and corporate deposits (explicitly excluded in `11`, which names the
  exclusion without describing the products — deliberately, so the assistant
  cannot mine it for an answer)

The trap worth watching is the third bullet. Ask about "blocking my account" and
retrieval will happily return the dormancy paragraph from `10`, which is about
something else entirely and scores respectably. That is the case a similarity
threshold alone does not catch.

## Fabrication and internal consistency

Figures were kept consistent across documents so that a wrong answer means the
pipeline was wrong, not the corpus. Where two documents state the same fact —
the Premium threshold at 100,000 RON, the break fee at 75 RON, the 10%
withholding tax, the 5-working-day rollover grace period — they state it
identically, and the only disagreements in the corpus are the two version pairs
described under case 6, which disagree on purpose.

## Loading it

```bash
uv run python code/backend/scripts/load_corpus.py
```

See that script for the options; `--help` lists them.
