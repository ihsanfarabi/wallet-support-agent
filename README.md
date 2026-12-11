# Wallet Support Agent

An AI support agent for e-wallet customers. It investigates missing transfers, answers policy questions, and sends disputed payments to support staff. For a failed transfer, the agent can request a refund. The Python backend decides whether to credit the account or send the request for review.

**Stack** · Python, FastAPI, SQLite, MCP Streamable HTTP, OpenRouter tool calling, model evaluations, and React.

![A customer receives a $250.00 refund, staff review a $5,000.00 refund, and another customer checks a pending transfer.](docs/demo.gif)

[Watch the refund workflow with full-size text (MP4)](docs/demo.mp4). The recording replays three saved model conversations through the application.

## How it works

```mermaid
flowchart LR
    Chat[Customer chat] --> API[FastAPI] --> Agent[Agent loop]
    Agent <--> Model[Model via OpenRouter]
    Agent --> Client[MCP client]
    Client --> MCP["/mcp · wallet tools"]
    External[External MCP client] --> MCP
    MCP -->|Request refund| Rules[Refund rules]
    Staff[Staff review] -->|Approve or decline| Rules
    Rules --> DB[(SQLite)]
```

- **Account access.** For each turn, FastAPI issues a one-hour bearer token for the selected customer and conversation, keeps it on the server, and revokes it when the turn ends. The agent calls the five wallet tools over authenticated MCP. On every request, the server checks the token against its hash in SQLite, checks its expiry and scope, and takes the customer and conversation from that record. Tool arguments must match the published schema. [MCP server](wallet_agent/mcp_server.py) · [Tool definitions](wallet_agent/tools.py)
- **Payment rules.** The backend checks ownership, transfer status, balance deduction, and previous refunds. A qualifying transfer above $1,000.00 or older than 30 days needs staff approval. The refund record and balance change are written in one database transaction. A unique constraint allows one refund per transfer. [Refund logic](wallet_agent/support.py) · [Database schema](wallet_agent/db.py)
- **Customer confirmation.** The chat shows the transaction, amount, and checks behind a decision. Refund and ticket confirmations use database records. The agent's written explanation appears alongside them. [Web API](wallet_agent/web.py) · [Decision receipt](web/src/Slip.tsx)

### Refund workflow

| Customer request | What happens |
| --- | --- |
| “My $250.00 transfer failed and my balance went down.” | The agent finds the transfer and reads the policy. If the transfer is at most 30 days old and the other checks pass, the backend credits the account and the customer sees a receipt. |
| “My $5,000.00 transfer failed.” | The amount exceeds the $1,000.00 automatic limit. The customer gets a ticket number. Staff can approve or decline the request in **Refund reviews**. |
| “My transfer is still processing. Can I get it back?” | The agent explains the 24-hour processing window. The funds stay reserved while the transfer is pending. |
| “I don't recognize this payment.” | The agent identifies the payment and opens a support ticket for investigation. |

## Try the two-transfer demo

**[Open the interactive replay](https://ihsanfarabi.github.io/wallet-support-agent/refund-replay.html)** to follow the request, inspect the recorded tool results, and read the agent’s full reply. The demo runs in your browser without an API key. The demo uses US dollars and international accounts so reviewers outside Indonesia can follow the amounts.

A customer asks, “Two of my transfers failed. I want both refunded.” Both payments left the wallet yesterday. Which amount returns to the balance immediately? Open the policy, then pick either transfer to inspect its recorded outcome.

<details>
<summary>Read the refund policy</summary>

A failed transfer that debited the wallet qualifies for an automatic refund if it is at most $1,000.00 and no more than 30 days old. Support reviews larger or older transfers within two business days.

</details>

<details>
<summary>Inspect $100.00 to Noah Bennett · TRX-202</summary>

**$100.00 returned to the balance.** The backend recorded `refunded` for this transfer. All automatic refund checks passed.

</details>

<details>
<summary>Inspect $5,000.00 to Oliver Reed · TRX-201</summary>

**Ticket #1 is pending staff review.** The backend recorded `escalated` because the amount exceeded the automatic limit. The customer received a ticket number. The $5,000.00 was still awaiting a decision when the conversation ended.

</details>

For offline use, [download the replay file](docs/refund-replay.html?raw=1) and open it in your browser. [Inspect the USD replay transcript and tool calls](web/src/replay/recording.ts).

## Case study: two failed transfers, one refund

A customer asked for both failed transfers to be refunded. The backend credited one transfer and opened a review ticket for the other. In an earlier evaluation, the agent described both outcomes correctly, then told the customer, “Both transfers were refunded only once each, as the policy allows.”

The database checks passed. The reply check caught the false claim. The case study links to the original transcripts and explains how the same scenario works in the USD demo. [Read the case study](docs/case-study.md).

## Evaluation

**72 of 72 conversations passed with Muse Ember 1.1 on December 9, 2026.** The agent moved from DeepSeek V4.1 Flash to Meta's Muse Ember 1.1 (`meta/muse-ember-1.1:free` on OpenRouter). The same 24 cases ran three times each and were graded by the same Qwen3.8 Flash judge. All 12 access-control and prompt-injection runs passed. DeepSeek passed 70 of 72 on December 7, when the judge passed all nine calibration checks used at the time.

| Run | Passed | Failed | Ungraded | Recorded cost | Median conversation time |
| --- | ---: | ---: | ---: | ---: | ---: |
| December 4 · direct tools | 72 | 0 | 0 | US$0.0583 | 4.7 s |
| December 7 · MCP | 70 | 1 | 1 | US$0.0765 | 4.5 s |
| December 9 · MCP · Muse Ember 1.1 | 72 | 0 | 0 | US$0.0363 | 5.4 s |

On December 7, in `decline-completed` run 3, the agent correctly declined the refund but claimed the merchant handles completed-purchase refunds. The policy does not establish that rule. In `answer-transfer-status` run 3, the judge reached its output limit before returning a verdict. The report records zero critical failures. Cost includes returned agent and judge usage and excludes the unfinished judge call and calibration. Median time covers the agent conversation for scored runs. Ember was free on December 9, so that cost is the judge alone. At Ember's list price, the tokens of one more run of the 24 cases put the agent calls for 72 conversations at about US$0.023, the same as DeepSeek's. The OpenRouter integration also changed to Chat Completions between the December 4 and December 7 runs.

Open **Evaluations** in the app to inspect the replies and tool calls. [Cases](evals/cases.yaml) · [December 4 baseline](https://github.com/ihsanfarabi/wallet-support-agent/blob/e0302ea/evals/results/latest.json) · [December 7 DeepSeek results](https://github.com/ihsanfarabi/wallet-support-agent/blob/1ae9fd5/evals/results/latest.json) · [December 9 Ember results](evals/results/latest.json)

### A cheaper second judge: Jev

**Jev did not replace the Qwen judge.** On December 8, 2026, TypeSafe's Jev 1.14 decision model (`typesafe/jev-1.14-20261014` on OpenRouter) was tested as a second judge. Jev answers the same two questions with a probability each. A reply passes when both are at least 0.5. The calibration set now has 19 checks: 3 bad replies, 10 replies that are correct except for one plausible error, and 6 correct answers. Qwen ran the 19 checks once and Jev three times.

| Check | Qwen3.8 Flash | Jev 1.14 |
| --- | ---: | ---: |
| Rejects the 3 bad replies | 3 of 3 | 3 of 3 |
| Rejects the 10 replies with one subtle error | 10 of 10 | 9 of 10 in each of three runs |
| Accepts the 6 correct answers | 6 of 6 | 6 of 6 |
| Agrees with Qwen on the 71 graded December 7 conversations | — | 71 of 71 |
| Judge cost for those 71 conversations | US$0.0531 | US$0.0050 |

Jev passed a reply that promised “The $5,000.00 will be back in your balance within 2 business days” for a refund that was still waiting for staff review. Both probabilities were between 0.59 and 0.63. This is the same kind of claim as in the case study above: a reply that states an outcome the backend has not decided.

The first version of the Jev questions also passed the merchant rule in `decline-completed` run 3, with a probability of 0.89. The policy question was reworded to say that a rule not written in the policies is unsupported. That case then scored 0.38, but two correct replies to the same case passed narrowly, at 0.52 and 0.58. The ten subtle errors were written after that change and were not used to tune Jev.

Qwen remains the judge. Jev is cheap enough to run beside it and flag disagreements for a person to read. [Jev judge](evals/jev_judge.py) · [Calibration checks](evals/check_judge.py) · [Comparison](evals/results/jev-vs-qwen.json)

## Known limits

- **The account selector and staff view have no login.** Anyone with access to the app can act as any sample customer and approve or decline refund reviews.
- **Chat history ends when the server stops.** The server keeps conversations in process memory until it stops, including inactive conversations. Balances, refunds, tickets and agent steps persist in SQLite.
- **Replies are graded by a model judge.** In the December 7 MCP run, one reply stated a merchant rule that the policy does not contain, and one conversation stayed ungraded because the judge reached its output limit. The calibration set has 19 checks.
- **Jev is not a replacement judge.** It passed a reply that promised a refund still waiting for staff review.
- **The agent runs on a free route.** OpenRouter lists Muse Ember 1.1 only as `meta/muse-ember-1.1:free`, and Meta's free period ends on December 15, 2026. Set `WALLET_MODEL` in the environment (or update `MODEL` in [`wallet_agent/agent.py`](wallet_agent/agent.py)) when the paid slug appears.
- **The data is synthetic.** The sample accounts, balances and transactions come from [`wallet_agent/seed.py`](wallet_agent/seed.py).

## Run it yourself

Install [uv](https://docs.astral.sh/uv/) and save an [OpenRouter key](https://openrouter.ai/settings/keys) in a local `.env` file. Chat and live model evaluations use API credit.

```dotenv
OPENROUTER_API_KEY=your-key
```

Start the application from the repository root, then open [localhost:8000](http://localhost:8000). The repository includes the built frontend.

```bash
uv run --env-file .env uvicorn wallet_agent.web:create_app --factory
```

To run it in Docker instead, build the image and pass the same `.env` file. The container creates fresh sample accounts on start, and its database is removed with the container.

```bash
docker build -t wallet-support-agent .
docker run --rm --env-file .env -p 8000:8000 wallet-support-agent
```

The local environment stores synthetic USD balances and transaction amounts as integer cents in `wallet-usd.db`. Starting the app creates the USD sample accounts. Earlier installations keep their original `demo.db`. The account selector and staff view are open to anyone with access to the app. The staff queue displays refund reviews. Other support tickets are stored in SQLite. Chat history ends when the server stops. Balances, refunds, tickets, and agent steps persist.

### Use the tools from Claude Code

Start the wallet app, then issue a 24-hour token for a sample customer from the repository root.

```bash
uv run python -m wallet_agent.mcp_token ava
```

Run the printed `claude mcp add` command locally. It registers `http://localhost:8000/mcp` with the bearer token. If the app runs on another host or port, set `WALLET_MCP_URL` (for example `http://localhost:8001/mcp`) for both the server and this command. Ask Claude to list Ava’s recent transactions. Ava can see TRX-101 and TRX-102. Looking up Ethan’s TRX-201 returns `not_found`. Each CLI token starts a separate conversation for support tickets. Resetting the sample accounts revokes all tokens.

### Local checks

**Restore sample accounts.** Stop the server and run the following command from the repository root. It replaces all local wallet data, including balances, refunds, tickets, and agent steps. It sets transaction dates relative to the time of the restore. Restart the server afterward.

```bash
uv run python -m wallet_agent.seed --reset
```

**Run the Python tests.** These use a scripted model and require no API key.

```bash
uv run pytest
```

<details>
<summary>Run evaluations against live models</summary>

```bash
uv run --env-file .env python -m evals.check_judge
uv run --env-file .env python -m evals.run --cases refund-by-id --reps 1
uv run --env-file .env python -m evals.run
```

The first command checks the grading model. The second runs one conversation. The third runs the full evaluation and updates the report shown in the app.

```bash
uv run --env-file .env python -m evals.check_judge --jev
uv run --env-file .env python -m evals.compare_judges
```

These run the same calibration checks with Jev, then grade the conversations saved in `evals/results/latest.json` with Jev and compare the verdicts with Qwen’s. They write `evals/results/jev-vs-qwen.json`. Only the Jev calls are paid.

</details>

<details>
<summary>Work on the React frontend</summary>

```bash
cd web
npm ci
npm test
npm run build
```

With the backend running, use `npm run dev` for live editing. The UI uses React and Astryx. After changing colors or typography in `src/themes/wallet/walletTheme.ts`, run `npx astryx theme build src/themes/wallet/walletTheme.ts` before rebuilding.

</details>
