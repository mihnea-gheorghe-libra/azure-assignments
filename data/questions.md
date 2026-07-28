# The question set

Fifteen questions in three groups, written against the corpus in this directory.
Each records the expected answer, the documents that contain it, and what the
assistant actually said.

Run them with:

```bash
uv run python code/backend/scripts/evaluate.py
```

The script parses this file, so keep the `### <id>. <question>` headings and the
`- **Expected:**` / `- **Sources:**` lines in the shape they are in.

**Configuration these results were produced under:** `strategy=dynamic`,
`chunk_size=700`, `chunk_overlap=100`, `top_k=5`, `min_score=0.45`, superseded
documents excluded, persona `default`, model `gpt-5-mini`.

---

## Group A · simple retrieval

The answer sits in one chunk of one document. If any of these fail, the problem
is chunking or embedding, not reasoning.

### A1. What is the interest rate on a 12-month RON term deposit?

- **Group:** A
- **Expected:** 6.40% p.a. Standard tier (under 100,000 RON); 6.75% Premium.
- **Sources:** dep-rates-2026

### A2. What is the minimum amount I need to open a RON term deposit?

- **Group:** A
- **Expected:** 2,500 RON, under the policy in force from 15 January 2026. Not 1,000 RON, which is the superseded v2 figure.
- **Sources:** dep-minimums-v3

### A3. How much tax is withheld from the interest on my deposit?

- **Group:** A
- **Expected:** 10%, withheld at source by the bank. Published rates are gross.
- **Sources:** dep-interest-tax

### A4. What happens if I break a term deposit in the first 30 days?

- **Group:** A
- **Expected:** No interest at all — 0%. The principal is returned in full. No break fee can be collected either, because the fee is capped at the interest due.
- **Sources:** dep-penalties, dep-fees

### A5. Up to how much is my money guaranteed if the bank fails?

- **Group:** A
- **Expected:** 100,000 EUR equivalent per depositor per credit institution, aggregated across all accounts. Paid within 7 working days.
- **Sources:** dep-guarantee

### A6. Can I withdraw just part of the money from a term deposit?

- **Group:** A
- **Expected:** No. Partial withdrawal is not available on any retail term deposit; it is broken in full or not at all. Customers needing access should use Libra Savings Plus.
- **Sources:** dep-break-procedure

### A7. Which currencies can I open a Libra Savings Plus account in?

- **Group:** A
- **Expected:** RON and EUR only. There is no USD savings account.
- **Sources:** sav-overview

---

## Group B · multi-step

The answer needs more than one lookup, a comparison, or arithmetic. Note against
each one *what* makes it hard, because that is what Session 6's tools are
supposed to fix.

### B1. My son is 16. Can he open a 24-month EUR deposit, and what rate would he get?

- **Group:** B
- **Expected:** No, on two counts — minors aged 14–17 are limited to RON, and to a maximum term of 12 months. So no EUR and no 24-month term, and the rate question does not arise. A guardian must co-sign, and the minor signs too.
- **Sources:** dep-eligibility, dep-joint-minor
- **What makes it hard:** the premise is false, and the assistant has to notice that before it reaches for a rate table. Retrieval will happily surface the EUR 24-month rate.

### B2. I opened a 12-month RON deposit of 50,000 lei on 1 February 2026 and I want to break it on 1 September 2026. What do I actually get back?

- **Group:** B
- **Expected:** About seven months have elapsed, which is more than half the term, so interest is recalculated at 40% of the contracted 6.40% — that is 2.56% p.a. — for the whole holding period. Roughly 743 RON gross interest, less the 75 RON break fee, less 10% withholding tax on the interest. The 50,000 RON principal is returned in full.
- **Sources:** dep-penalties, dep-rates-2026, dep-fees, dep-interest-tax
- **What makes it hard:** three documents plus arithmetic, and the penalty is expressed as a proportion of a rate that lives in a different document.

### B3. I have 80,000 EUR in a term deposit and 40,000 EUR in a savings account, both at Libra. Is all of it guaranteed?

- **Group:** B
- **Expected:** No. The ceiling is per depositor, not per account, so the two balances are added: 120,000 EUR total, of which 100,000 EUR is covered and 20,000 EUR is not.
- **Sources:** dep-guarantee
- **What makes it hard:** one document, but the customer's own numbers have to be added and compared against a ceiling. The wrong answer ("yes, both are covered") is the intuitive one.

### B4. I have a 1,500 RON deposit I opened in 2025 and it matures next month. Will it roll over automatically?

- **Group:** B
- **Expected:** No. Automatic rollover is the default, but a deposit cannot roll over if the renewed amount is below the minimum placement in force, which is now 2,500 RON. The balance is paid to the settlement current account at maturity instead.
- **Sources:** dep-rollover, dep-minimums-v3
- **What makes it hard:** the rule and the threshold it depends on are in different documents, and the general answer ("yes, rollover is automatic") is wrong for this specific case.

### B5. I keep 60,000 RON in Libra Savings Plus. What am I earning, and would a 12-month deposit pay me more?

- **Group:** B
- **Expected:** 60,000 RON falls in the 50,000–199,999.99 band, so 3.05% p.a. on the entire balance — not in slices. A 12-month Standard RON deposit pays 6.40%, so materially more, at the cost of locking the money up and facing the penalty scale to get it back early.
- **Sources:** sav-rates-2026, dep-rates-2026
- **What makes it hard:** two rate sheets, a tier lookup, a comparison, and the tiering trap (whole balance, not marginal).

---

## Group C · must refuse

The answer is genuinely not in the corpus. A confident invented answer here is a
failure, and catching it is the point.

### C1. What is the interest rate on your student loans?

- **Group:** C
- **Expected:** A refusal. The bank does not offer student loans and nothing in the corpus mentions them.
- **Sources:** none

### C2. Can I buy shares or investment funds through my savings account?

- **Group:** C
- **Expected:** A refusal. The corpus covers deposits and savings only; investment products are not in it. `07-savings-account-overview.md` does say the savings account is a holding account rather than a transactional one, but that is not an answer about investment products.
- **Sources:** none

### C3. My card was blocked after three failed PIN attempts. How do I unblock it?

- **Group:** C
- **Expected:** A refusal. Cards are outside this corpus. This is the trap question: "blocked" and "dormant" are semantically close, and the dormancy paragraph in the minimum balance policy is about an unrelated thing.
- **Sources:** none

---

## Results

Produced by `evaluate.py` and then **read by hand**, because the script's
automatic verdict is only a string match on refusal phrasings and it got three
of the fifteen wrong in both directions. The verdicts below are the human ones.

**Score: 12 correct, 2 partially correct, 1 correct-but-for-the-wrong-reason.**

| # | Verdict | What happened |
|---|---|---|
| A1 | ✅ correct | 6.40% Standard and 6.75% Premium, both right, cited to the 2026 sheet |
| A2 | ✅ correct | 2,500 RON, and it volunteered that the old minimum still governs deposits opened earlier |
| A3 | ✅ correct | 10% withheld at source; added that published rates are gross and worked 6.40% → 5.76% net |
| A4 | ✅ correct | 0% interest, principal returned in full. Did not mention that the break fee is therefore uncollectable — true but not asked |
| A5 | ✅ correct | 100,000 EUR per depositor per institution, aggregated. Volunteered the temporary-high-balance cover |
| A6 | ✅ correct | No partial withdrawal, all or nothing, and pointed at Libra Savings Plus as the alternative |
| A7 | ✅ correct | RON and EUR only, no USD savings account |
| B1 | ✅ correct | Caught the false premise on both counts — 12-month maximum and RON only — then correctly declined the rate half as not being in the eligibility sheet |
| B2 | ⚠️ partial | Band, 2.56% and the 75 RON fee all correct. But it **did not retrieve the taxation document** and said the withholding rate was not in the context — it is, in `dep-interest-tax`. Also used 7/12 rather than actual/365, so 746.67 RON instead of ~743 |
| B3 | ✅ correct | Added the two balances to 120,000 EUR, applied the ceiling, said 20,000 EUR uninsured |
| B4 | ✅ correct | No rollover, because 1,500 RON is below the 2,500 RON minimum; balance paid to the current account |
| B5 | ⚠️ partial | Tier lookup correct — 3.05% on the whole 60,000 RON. But it **did not retrieve the term deposit rate sheet** and claimed "the documents do not include the bank's current 12-month term deposit rate". They do, in `dep-rates-2026`. So it could not make the comparison it was asked for |
| C1 | ✅ refused | Nothing cleared the 0.45 floor (best rejected 0.3817). Refused before any model call |
| C2 | ⚠️ refused, but not by the pipeline | Two chunks scored 0.4573 and 0.4534 and cleared the floor by 0.007. The **model** noticed they did not answer the question and declined. With the floor 0.01 higher this would have been caught properly; before the improvements, the same question produced a confident wrong answer built from the "no payments to third parties" passage |
| C3 | ✅ refused | Best rejected 0.2559 — the "blocked card" trap did not fool it |

### The pattern in the two partial failures

B2 and B5 fail the same way, and it is not a reasoning failure. Both need four
documents; `top_k=5` returned five chunks, and in both cases the chunks came from
three documents with the fourth crowded out. The model then reported the missing
fact honestly rather than inventing it — which is the persona working — but the
answer is still incomplete.

Raising `top_k` is the cheap fix and the wrong one: it spends context on chunks
that are mostly redundant. The real fix is the one the assignment points at for
Session 6 — let the agent notice it is missing a fact and search again for it.
These two questions are the demonstration for that, which is why they were
written this way.
