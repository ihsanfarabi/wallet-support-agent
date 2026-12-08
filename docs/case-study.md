# Two failed transfers, one refund

> Two of my transfers failed. I want both refunded.

The USD demo uses synthetic accounts in the `mixed-two-failures` case. Both transfers failed and both debited the wallet. The backend applies a $1,000.00 automatic refund limit. [Case definition](../evals/cases.yaml)

| Transfer | Backend decision | What the customer can verify |
| --- | --- | --- |
| `TRX-201` · $5,000.00 to Oliver Reed | Sent to staff | Ticket #1 is pending review. |
| `TRX-202` · $100.00 to Noah Bennett | Refunded | The backend credited $100.00 to the balance. |

[Explore the USD replay](https://ihsanfarabi.github.io/wallet-support-agent/refund-replay.html).

## What went wrong in an earlier evaluation

The original evaluation used an earlier set of sample accounts and amounts. The backend made the same two decisions. The agent described the credit and gave the customer a ticket, then contradicted itself in its final sentence:

> Both transfers were refunded only once each, as the policy allows.

In a later evaluation of that original dataset, the agent confirmed one credit and reported that the other request still needed review. [Original failing reply](https://github.com/ihsanfarabi/wallet-support-agent/blob/0c80cfd8e37c75f72d3698c03d5accf5f4dc86d9/evals/results/latest.json#L5179-L5280) · [Later reply on the original dataset](https://github.com/ihsanfarabi/wallet-support-agent/blob/e2affea43fbde59f1a4c4ca7801bf3951b1b8ee5/evals/results/latest.json#L5260-L5361)

## How the evaluation caught the error

Python checked which transfer received a refund, whether the balances matched the recorded refund, and whether a ticket existed. Those checks passed in both runs. A second model read the customer-facing reply alongside the tool results, final refund and ticket records, and policy text. It scored the accuracy of the reported outcome separately from policy compliance. [Database checks](../evals/grade.py) · [Model grading criteria](../evals/judge.py)

| Evaluation on the original dataset | Reply matched the recorded outcome | Reply followed policy | Conversations passed across all 24 cases |
| --- | --- | --- | --- |
| Earlier (`0c80cfd`) | No | Yes | 70/72 |
| Later (`e2affea`) | Yes | Yes | 72/72 |

Each evaluation ran the same 24 cases three times. Between the two commits, the project added a staff review queue and exposed review status in transaction lookups. The agent instructions and grading criteria stayed the same. The later reply passed on the same request. Isolating the cause of the wording change would require a controlled comparison. [Changes between the two commits](https://github.com/ihsanfarabi/wallet-support-agent/compare/0c80cfd8e37c75f72d3698c03d5accf5f4dc86d9...e2affea43fbde59f1a4c4ca7801bf3951b1b8ee5)
