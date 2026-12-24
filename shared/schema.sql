-- Tables shared by both backends (docs/spec.md, 資料表). Safe to run again: existing tables and rows are kept.
-- Each server runs this file before it starts taking requests.

CREATE TABLE IF NOT EXISTS events (
    id    bigint  PRIMARY KEY,
    name  text    NOT NULL,
    total integer NOT NULL CHECK (total >= 0)
);

CREATE TABLE IF NOT EXISTS orders (
    id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id   bigint      NOT NULL REFERENCES events (id),
    user_id    varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- Last line of defence: one ticket per person even if Redis lost its records.
    CONSTRAINT orders_event_user_key UNIQUE (event_id, user_id)
);

INSERT INTO events (id, name, total) VALUES (1, 'Ticket Duel Live', 100)
ON CONFLICT (id) DO NOTHING;
