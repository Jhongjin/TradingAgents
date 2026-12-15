-- Gold lab: latest state of each MT5 account the journal imports from
-- (balance, equity, open positions, deposits/withdrawals, stop-out review).
-- Keyed by the server name's slug; no account number is stored.
-- Private like goldlab_journal: RLS on, no policy, only the server reads it.

create table if not exists public.goldlab_accounts (
    account_key varchar(64) primary key,
    payload_json jsonb not null default '{}'::jsonb,
    updated_at timestamptz not null default now()
);

alter table public.goldlab_accounts enable row level security;
