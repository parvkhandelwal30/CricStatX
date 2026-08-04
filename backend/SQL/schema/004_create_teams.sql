CREATE TABLE teams (

    team_id          SERIAL PRIMARY KEY,

    team_name        VARCHAR(100) NOT NULL UNIQUE,

    short_name       VARCHAR(10),

    home_city        VARCHAR(100),

    founded_year     SMALLINT,

    logo_url         TEXT
);