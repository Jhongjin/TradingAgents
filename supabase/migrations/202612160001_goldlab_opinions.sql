-- Gold lab: "의견 받기" requests. The chart page queues one (a trade plan plus the
-- symbol and timeframe), the operator's machine builds the evidence pack, runs the
-- three-model review and stores the result here. Private: RLS on, no policy.

create table if not exists public.goldlab_opinions (
    opinion_id varchar(36) primary key,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    status varchar(16) not null default 'queued',
    symbol varchar(16) not null,
    request_json jsonb not null default '{}'::jsonb,
    result_json jsonb,
    cost_usd double precision not null default 0
);

create index if not exists goldlab_opinions_created_idx on public.goldlab_opinions (created_at desc);
create index if not exists goldlab_opinions_status_idx on public.goldlab_opinions (status, created_at);

alter table public.goldlab_opinions enable row level security;
