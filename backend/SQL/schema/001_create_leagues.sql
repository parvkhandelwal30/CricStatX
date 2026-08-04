CREATE TABLE leagues (
    league_id      SERIAL PRIMARY KEY,
    name           VARCHAR(100) NOT NULL,
    short_name     VARCHAR(20) NOT NULL UNIQUE,
    country        VARCHAR(100)
);