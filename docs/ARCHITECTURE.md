# Architecture, in plain words

Open [`architecture.drawio`](architecture.drawio) in draw.io (desktop app, VS Code extension
or app.diagrams.net) for the full diagram. The same flow, simplified:

```mermaid
flowchart LR
    subgraph IN[Inputs]
        R[(Client requests)]
        B[(Campaign briefs)]
        D[(7 SQLite tables)]
        M[(Ad images & videos)]
    end
    subgraph CR[Creative intelligence · cached once]
        MI[Media inspector<br/>ffmpeg + Claude vision]
        RU[Creative rubric<br/>Claude, per campaign]
        CC[(Creative cache)]
        MI --> RU --> CC
    end
    subgraph P[Per-request pipeline]
        T[1 Evidence tools<br/>Python]
        PA[2 Parse<br/>Claude]
        PL[3 Planner<br/>Python]
        F[4 Facts<br/>Python]
        N[5 Narrate<br/>Claude]
        V[6 Validate & assemble<br/>Python]
        T --> PA --> PL --> F --> N --> V
    end
    R & B & D --> T
    M --> MI
    CC -. creative cards .-> PA & N
    V --> O[/output.csv/] & TR[/traces/]
    O & TR --> E[Evaluator<br/>independent SQL]
    D -. re-derive .-> E
    E --> EV[/evaluation.md/]
    LLM[[LLM client · structured outputs · cache · Batch API]] -.-> PA & N & MI & RU
    LLM -.-> U[/usage_report.md/]
```

Green boxes in the diagram are plain Python (they cost no tokens and always give the same
answer). Purple boxes call Claude. Blue are the supplied inputs; orange are the files the
system produces.

## The components

**Inputs.** Each client request is a question ("which ad should we fund, where, and how
much?") with a budget, a cutoff date (`as_of`), the result the client wants to improve
(the *primary metric*, e.g. cost per fulfilled order) and a second metric they must protect
(the *secondary limit*, e.g. returns at or below 8%). The SQLite tables hold where ads ran,
what they cost, what happened afterwards, spend limits, completed A/B tests and video
engagement by second.

**1 · Evidence tools** (`tools.py`). Like an analyst pulling the right folders before a
meeting. For one request it fetches the brief, the markets and placements in scope, every
delivery that ran there, the outcome and secondary reports, spend limits, A/B tests and
video segment data. Anything dated after the cutoff is *labelled* as late rather than
hidden, so later steps can prove they ignored it.

**Media inspector** (`media.py`). Claude can look at images but not play videos, so each
video is cut into one frame per second, every frame is stamped with its time (`t=00:04`),
and frames are tiled nine to a sheet. Claude describes each creative once: scenes with
start and end times, on-screen text, when the product and call to action first appear, and
anything naming a city or language. The description is saved and reused by every request
that mentions that ad.

**Creative rubric** (`agent.py → campaign_rubric`). Once per campaign, Claude scores each ad
0–2 on six questions a creative strategist would ask: does it ask for the action that counts,
is the offer clear, does the product show up early, does the button fit the goal, does the
format fit the placement, does it fit the market and language. It also notes the weakest
detail (an exact copy line, image detail or timestamp). The score helps choose what to fix
or test; it never overrules the performance numbers.

**2 · Parse** (Claude). Client questions hide important terms in prose: "$22 per unit for
ad_09", "book at most one block, no partial blocks", "the shared cap for both ads is $120",
"only English body copy is approved", "each test arm costs $25 and needs two days of
review". Claude turns these into a small, typed JSON object. It is told to extract only
what is written and to ignore terms that are not yet in force at the cutoff. It does not
decide anything.

**3 · Planner** (`planner.py`). The decision-maker, in plain code. For every ad in every
eligible placement it takes the latest settled result before the cutoff. Results that are
still pending, missing, or that break the secondary limit cannot be funded. The survivors
are ranked by the client's goal (cheapest per outcome, most net value per dollar, or most
outcomes per dollar), and money is poured into the best option until it hits whichever
limit comes first: budget left, the placement's cap, the ad's own cap, or a shared cap.
Then the next best option, and so on. Whatever cannot be backed by evidence stays
unallocated. This reproduces all 37 worked example plans exactly.

**4 · Facts** (`facts.py`). Computes every number the answer will quote: each option's
cost per outcome and secondary rate with its counts, how close it is to the limit and what
one more bad event would do, the totals for each arm of a completed A/B test (pooling arms
that ran in several deliveries), what a proposed test would cost (both arms plus fees) and
whether it fits the money left and the deadline, video segment click rates, and the core
citations.

**5 · Narrate** (Claude). Writes the parts a person reads: what each completed test showed
and whether it changes the plan, a proposed follow-up test (what changes, what stays fixed,
what result would switch the plan), creative edits citing an exact timestamp or copy line,
extra citations, and a short rationale. It receives the computed facts and is told never to
change a number.

**6 · Validate & assemble.** Before anything is written, code overwrites test cost fields
with the computed ones, drops any citation that is not a real record of the case, removes
invalid comparison IDs, and assembles the CSV row. A full trace of every step is saved.

**LLM client** (`llm.py`). One gateway for all Claude calls: forces JSON that matches a
schema, keeps the shared instructions in the prompt cache, stores every answer on disk so a
rerun costs nothing, can send hundreds of calls as one Message Batch at half price, and logs
every token for the usage report.

**Evaluator** (`evaluate.py`). An independent reviewer. It does not reuse the planner; it
queries the raw tables itself and checks each case on three levels: did the agent gather and
cite the right evidence from before the cutoff, are its numbers and test claims correct, and
does the final plan respect budget, eligibility, every cap and the secondary limit while not
leaving a better option unfunded. It writes one verdict per case.
