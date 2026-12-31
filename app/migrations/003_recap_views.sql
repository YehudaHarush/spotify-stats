-- Which monthly recaps were opened. Only the newest finished month can be shown as new.
CREATE TABLE recap_views (
    month     date PRIMARY KEY,                -- first day of the month
    opened_at timestamptz NOT NULL DEFAULT now()
);
