-- Lyric Match: Supabase schema. Idempotent: safe to run again in the SQL editor.
--
-- Only the backend touches these tables, with the service-role key (which
-- bypasses RLS). RLS is enabled with NO policies, and every privilege is
-- revoked from the anon/authenticated roles, so the public Supabase API keys
-- can read or write nothing (even if RLS were switched off by mistake).
-- gen_random_uuid() is built in (PostgreSQL 13+); no extension is needed.

-- Persistent snippet cache: generated lyric snippets per catalogue song.
create table if not exists public.snippets (
    id          bigint generated always as identity primary key,
    song_key    text not null check (char_length(song_key) between 3 and 300),  -- "title|artist"
    title       text not null,
    artist      text not null,
    language    text not null check (language in ('en', 'hi')),
    pack_id     text,
    lyrics      text not null check (char_length(lyrics) between 1 and 500),
    lyrics_hash text generated always as (md5(lyrics)) stored,
    provider    text not null default 'unknown',
    created_at  timestamptz not null default now(),
    constraint snippets_song_lyrics_unique unique (song_key, lyrics_hash)
);

create index if not exists snippets_song_key_created_idx
    on public.snippets (song_key, created_at desc);

-- Leaderboard. One row per submitted game; the fingerprint (sha256 of the
-- server-side game id) makes resubmitting the same game a conflict.
create table if not exists public.scores (
    id          uuid primary key default gen_random_uuid(),
    name        text not null check (char_length(name) between 1 and 20),
    mode        text not null check (mode in ('type', 'choice')),
    score       integer not null check (score >= 0),
    correct     integer not null check (correct >= 0),
    rounds      integer not null check (rounds between 1 and 50),
    fingerprint text not null,
    created_at  timestamptz not null default now(),
    constraint scores_fingerprint_unique unique (fingerprint),
    constraint scores_correct_le_rounds check (correct <= rounds)
);

create index if not exists scores_mode_score_idx
    on public.scores (mode, score desc, created_at asc);
create index if not exists scores_mode_created_idx
    on public.scores (mode, created_at desc);

-- Daily LLM call budget shared by every backend process (survives restarts).
create table if not exists public.llm_usage (
    day  date primary key,
    used integer not null default 0 check (used >= 0)
);

-- Game state, only with GAME_STORE=supabase (the default keeps it in process
-- memory). The backend writes with optimistic versioning (PATCH ... where
-- version = n) and deletes rows older than two hours.
create table if not exists public.game_states (
    id          text primary key check (char_length(id) between 16 and 64),
    state       jsonb not null,
    version     integer not null default 0,
    created_at  timestamptz not null default now()
);

create index if not exists game_states_created_idx on public.game_states (created_at);

alter table public.snippets enable row level security;
alter table public.scores enable row level security;
alter table public.llm_usage enable row level security;
alter table public.game_states enable row level security;

revoke all on table public.snippets, public.scores, public.llm_usage, public.game_states
    from anon, authenticated;
revoke all on all sequences in schema public from anon, authenticated;
alter default privileges in schema public revoke all on tables from anon, authenticated;
alter default privileges in schema public revoke all on sequences from anon, authenticated;
alter default privileges in schema public revoke execute on functions from public, anon, authenticated;

-- Competition rank ("1, 2, 2, 4") of a score within a mode, all time:
-- 1 + number of strictly higher scores. Called as POST /rest/v1/rpc/score_rank.
create or replace function public.score_rank(p_mode text, p_score integer)
returns bigint
language sql
stable
set search_path = public
as $$
    select 1 + count(*) from public.scores where mode = p_mode and score > p_score;
$$;

revoke all on function public.score_rank(text, integer) from public, anon, authenticated;
grant execute on function public.score_rank(text, integer) to service_role;

-- Atomically take one LLM call from today's (UTC) budget. Returns false once
-- p_limit calls were taken today. Called as POST /rest/v1/rpc/consume_llm_call
-- with {"p_limit": n}; concurrent callers serialise on the day's row.
create or replace function public.consume_llm_call(p_limit integer)
returns boolean
language plpgsql
volatile
set search_path = public
as $$
declare
    v_used integer;
begin
    if p_limit is null or p_limit <= 0 then
        return false;
    end if;
    insert into public.llm_usage as u (day, used)
    values ((now() at time zone 'utc')::date, 1)
    on conflict (day) do update set used = u.used + 1 where u.used < p_limit
    returning u.used into v_used;
    return v_used is not null;
end;
$$;

revoke all on function public.consume_llm_call(integer) from public, anon, authenticated;
grant execute on function public.consume_llm_call(integer) to service_role;
