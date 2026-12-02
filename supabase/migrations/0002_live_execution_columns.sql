-- Hermes Trading — live execution columns
-- Adds the cross-margin live-fill fields the loop writes once execution.venue=margin.
-- Idempotent: safe to re-run.
--
-- Apply via Supabase SQL editor or:
--   supabase db push   (if using Supabase CLI)
--
-- WHY THIS MATTERS (live safety):
-- On restart the loop recovers open positions from Supabase FIRST. Without
-- live_qty persisted, a recovered position is treated as paper and is NEVER
-- flattened on the exchange — a borrowed cross-margin short could be left open
-- and unmanaged. These columns mirror the live-fill fields set in
-- hermes_trading/loop.py (_open_position_live -> trade dict).

alter table public.trades
    add column if not exists live_qty               double precision,
    add column if not exists exchange_order_id      text,
    add column if not exists exchange_stop_order_id text,
    add column if not exists leverage               integer;

-- Force PostgREST to refresh its schema cache so PGRST204/400 stops firing.
notify pgrst, 'reload schema';
