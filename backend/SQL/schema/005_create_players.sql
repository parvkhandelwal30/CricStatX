CREATE TABLE players (

    player_id          SERIAL PRIMARY KEY,

    cricsheet_id       VARCHAR(20) UNIQUE NOT NULL,

    full_name          VARCHAR(120) NOT NULL,

    batting_style      VARCHAR(30),

    bowling_style      VARCHAR(50),

    playing_role       VARCHAR(50),

    nationality        VARCHAR(50),

    date_of_birth      DATE
);