-- Hermes Trading — Supabase schema migration
-- Adds the columns the trading loop writes to the `trades` table.
-- Idempotent: safe to re-run.
--
-- Apply via Supabase SQL editor or:
--   supabase db push   (if using Supabase CLI)
--
-- Columns mirror the payload in hermes_trading/loop.py (run_loop -> trade dict).

-- The trading loop generates IDs like "BTC/USDT_binance_1779717158".
-- Make sure the id column is text, not uuid, so those inserts succeed.
-- (If the table pre-exists with id::uuid, this ALTER converts it.)
do $$
begin
    if exists (
        select 1 from information_schema.columns
        where table_schema = 'public' and table_name = 'trades'
          and column_name = 'id' and data_type = 'uuid'
    ) then
        alter table public.trades alter column id drop default;
        alter table public.trades alter column id type text using id::text;
    end if;
end$$;

create table if not exists public.trades (
    id              text primary key,
    asset           text,

    exchange        text,
    direction       text,
    entry_price     double precision,
    stop_loss       double precision,
    take_profit     double precision,
    regime          text,
    strategy_version text,
    created_at      timestamptz default now(),
    closed_at       timestamptz,
    exit_price      double precision,
    pnl_pct         double precision,
    exit_reason     text
);

-- Add the columns that PostgREST has been complaining about.
alter table public.trades
    add column if not exists position_size_pct double precision,
    add column if not exists trade_ref         text;

create index if not exists trades_trade_ref_idx on public.trades(trade_ref);


-- Optional but recommended: capture the rest of the payload so reflection
-- has full context. Comment out anything you don't want persisted.
alter table public.trades
    add column if not exists signals_fired   jsonb,
    add column if not exists entry_atr       double precision,
    add column if not exists bars_held       integer,
    add column if not exists mode            text;

-- Errors table referenced by loop.py
create table if not exists public.errors (
    id           bigserial primary key,
    adapter      text,
    error_type   text,
    message      text,
    resolved     boolean default false,
    created_at   timestamptz default now()
);

-- Force PostgREST to refresh its schema cache so PGRST204 stops firing.
notify pgrst, 'reload schema';
