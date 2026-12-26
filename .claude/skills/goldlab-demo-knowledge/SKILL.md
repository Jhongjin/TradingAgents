---
name: goldlab-demo-knowledge
description: Read, study or extend the gold-lab AI demo trader's knowledge base (wiki, market study, shadow outcomes, evidence gate). Use when asked how the demo AI is learning, what it believes about a setup, to research a new trigger or hypothesis, or to change how the knowledge is gated. Demo account only; never touches order code.
---

# Gold lab demo trader — knowledge base

The engine (`goldlab/demo_trader.py`) trades a DEMO account and reviews every closed trade.
`goldlab/demo_knowledge.py` turns that into knowledge. Data lives in `logs/demo-trader/`
(gitignored, local only).

## Read first
1. `logs/demo-trader/wiki/index.md` — table of contents, counts.
2. `logs/demo-trader/wiki/README.md` — who writes what and the gate rules.
3. `logs/demo-trader/wiki/stats/triggers.md` — one-year replay of every trigger (code).
4. `logs/demo-trader/wiki/stats/live.md` — demo trades by setup and shadow scoring (code).
5. `logs/demo-trader/wiki/stats/experiments.md` — offline experiments and what was rejected (multiple-testing q, CatBoost: no edge). Read before proposing a new library or model; `scripts/goldlab_edge_check.py` reruns them in a throwaway `uv run --with catboost` env, never the engine venv.

"Stable" study rows = same sign in both halves AND Benjamini-Hochberg q <= 0.10 over all rows with n >= 50. A new study re-gates the wiki for free (`regate`).
5. `logs/demo-trader/wiki/setups/*.md`, `rules.md`, `hypotheses.md` — the curator model's beliefs.
Source of truth for the model-written parts is `logs/demo-trader/knowledge.json`; the md is rendered from it.

## Commands (repo root, `.codex-test-venv\Scripts\python.exe`, load `.env` first)
- `-m goldlab.demo_trader study` — replay triggers over M5 history. Free. Runs weekly by itself.
- `-m goldlab.demo_trader wiki` — re-render md. Free.
- `-m goldlab.demo_trader rulebook` — one curator call (Opus, about $0.15) rewriting setups, rules, hypotheses. Counts toward the $2/day demo cap. Runs by itself every 5 reviews; run by hand only when asked.
- `-m goldlab.demo_trader report` — the Korean report.

## Rules that must hold
- Numbers come from code. A model-written number is never evidence.
- Evidence keys: `T:<closed trade id>`, `S:<study row key>`, `L:<setup name>`. The gate drops rules without valid evidence and downgrades 유효/버림 to 관찰 중 unless 5+ demo trades or a stable study row (n≥50, both halves beyond ±0.10R vs baseline, same sign) back it.
- Study rows are many simultaneous tests: treat a single stable row as a lead, not proof.
- No order code in `demo_knowledge.py` (test enforces). No account number, login or server name in any file sent to a model.
- To change the bracket, stability bar or gate, edit constants in `demo_knowledge.py`, run `tests/test_goldlab_demo_knowledge.py`, then `study`.
- Human-facing pages (web) are a later stage; do not build them unless asked.

## Several symbols (12-21)
One engine per symbol (GOLDLAB_DEMO_SYMBOLS, default XAUUSD,NAS100), started by automation/goldlab_demo_trader_loop.py. Gold data stays in logs/demo-trader; other symbols use logs/demo-trader-<symbol> with their own trades, study and wiki. All share logs/demo-trader/costs.jsonl, so the daily caps cover every symbol together. A per-symbol localhost port stops a twin engine. Run CLI commands for a symbol with GOLDLAB_DEMO_SYMBOL, GOLDLAB_DEMO_DIR and GOLDLAB_DEMO_COSTS set the same way.

## Logic v2 (2026-12-26, operator approved) — evaluation in progress
Why: 46 v1 trades and a one-year replay showed no edge in the triggers or in the model's picks (`experiments.md`, 2026-12-26).
- Only signals that agree with the H1 trend are asked about. Code sets stop 3 ATR, target 4.5 ATR and closes after 8 hours (96 M5 bars). The model answers enter or wait.
- `KNOWLEDGE_FROZEN` in `demo_trader.py`: no curator, no rulebook command, no weekly study until the verdict. Do not change v2 constants, prompt or rulebook mid-evaluation; that restarts the count.
- No-AI control: `demo_knowledge.control_run` takes every v2 signal under the same one-position and daily limits. Read it with `-m goldlab.demo_trader evaluate` (free, read-only, both symbols pooled).
- Verdict: interim look at 100 closed v2 AI trades (both symbols), decision at 300. If the AI does not beat the control, drop the AI decision.
- v2 trades carry `"logic": "v2"`. v1 records are copied to `logs/archive-demo-v1-2026-12-26/` and stay in the live folders too.
- One-year replay of the control: `scripts/goldlab_v2_replay.py`. Expect about +0.01R (gold) and +0.07R (NAS100) per trade, not more.
